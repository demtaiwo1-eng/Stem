import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("STEM_API_BASE", "https://example.invalid")
import app
from studio_session import build_engineering_action_plan, build_lead_vocal_comparison


class SeniorEngineerZipTests(unittest.TestCase):
    def test_action_plan_classifies_tracks_and_keeps_processing_non_destructive(self):
        plan = build_engineering_action_plan([
            {"file": "Lead_Vocal.wav", "readable": True, "duration_seconds": 60.0,
             "sample_rate_hz": 48000, "channels": 1,
             "loudness": {"integrated_lufs": -18.0, "true_peak_dbtp": -0.5}},
            {"file": "Backing_Harmony.wav", "readable": True, "duration_seconds": 60.0,
             "sample_rate_hz": 48000, "channels": 2, "loudness": {}},
            {"file": "Drums.wav", "readable": True, "duration_seconds": 59.8,
             "sample_rate_hz": 44100, "channels": 2, "loudness": {}},
        ])
        roles = {item["file"]: item["role"] for item in plan["track_actions"]}
        self.assertEqual(roles["Lead_Vocal.wav"], "lead_vocal")
        self.assertEqual(roles["Backing_Harmony.wav"], "backing_vocal")
        self.assertEqual(roles["Drums.wav"], "drums_percussion")
        lead = next(item for item in plan["track_actions"] if item["file"] == "Lead_Vocal.wav")
        self.assertFalse(lead["processing_applied"])
        self.assertTrue(lead["approval_required_before_render"])
        self.assertEqual(plan["timeline_alignment"]["status"], "DURATION_MISMATCH_REVIEW")
        self.assertEqual(plan["release_gate"], "HOLD_FOR_ENGINEER_REVIEW")

    def test_lead_vocal_comparison_sets_human_scored_60_percent_target(self):
        report = build_lead_vocal_comparison([
            {"file": "original_reference_vocals.wav", "readable": True, "duration_seconds": 60.0,
             "loudness": {"integrated_lufs": -16.0, "true_peak_dbtp": -1.5}},
            {"file": "artist_rerecord_lead_vocals.wav", "readable": True, "duration_seconds": 60.2,
             "loudness": {"integrated_lufs": -14.0, "true_peak_dbtp": -1.0}},
        ])
        self.assertEqual(report["status"], "READY_FOR_ENGINEER_A_B_REVIEW")
        self.assertEqual(report["reference_file"], "original_reference_vocals.wav")
        self.assertEqual(report["artist_take_file"], "artist_rerecord_lead_vocals.wav")
        self.assertIn("60%", report["improvement_target"])
        self.assertIsNone(report["automated_subjective_score"])

    def test_lead_vocal_comparison_waits_for_artist_take(self):
        report = build_lead_vocal_comparison([
            {"file": "original_reference_vocals.wav", "readable": True},
        ])
        self.assertEqual(report["status"], "AWAITING_ARTIST_TAKE")
    def test_zip_inspection_creates_report_handoff_without_demucs(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            source = work / "session.zip"
            source.write_bytes(b"zip-placeholder")
            track = work / "lead_vocals.wav"
            track.write_bytes(b"RIFF" + b"0" * 64)
            archive = work / "result.zip"
            archive.write_bytes(b"PK" + b"0" * 64)
            report = {
                "asset_count": 1,
                "processable_asset_count": 1,
                "assets": [{
                    "file": "lead_vocals.wav",
                    "filename_role_hint": "vocal",
                    "duration_seconds": 12.0,
                    "sample_rate_hz": 48000,
                    "channels": 2,
                    "readable": True,
                }],
                "rework_queue": [],
                "limitations": [],
                "quality_gate": {
                    "status": "HOLD_FOR_ENGINEER_REVIEW",
                    "release_ready": False,
                    "human_signoff_required": True,
                },
            }
            with patch.object(app, "extract_tracks", return_value=[track]), \
                 patch.object(app, "build_studio_session", return_value=report), \
                 patch.object(app, "make_archive", return_value=archive), \
                 patch.object(app, "upload_result_file", side_effect=lambda job_id, path, mime: "results/" + Path(path).name), \
                 patch.object(app, "api") as api_call:
                app.handle_studio_engineer_job(
                    {"id": "00000000-0000-0000-0000-000000000001", "name": "session.zip"},
                    source,
                    work,
                )

            complete = next(call for call in api_call.call_args_list if call.args[1].endswith("/complete"))
            payload = complete.kwargs["json"]
            self.assertEqual(payload["processor"], "studio-engineer")
            self.assertFalse(payload["studioReport"]["demucs_reseparation"])
            self.assertEqual(len(payload["files"]), 5)
            self.assertTrue(payload["studioReport"]["quality_gate"]["human_signoff_required"])
            self.assertEqual(payload["studioReport"]["production_type"], "music")
            self.assertEqual(payload["studioReport"]["engineering_action_plan"]["production_type"], "music")
            self.assertTrue((work / "pack" / "STEM-Studio-Session" / "DAW-Handoff" / "FL-Studio-Import-Map.csv").exists())
            manifest = __import__("json").loads((work / "pack" / "STEM-Studio-Session" / "DAW-Handoff" / "session-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["fl_studio"]["target_version"], "21")
            self.assertFalse(manifest["fl_studio"]["native_flp_generated"])
            guide = (work / "pack" / "STEM-Studio-Session" / "DAW-Handoff" / "FL-Studio-Project-Preparation.txt").read_text(encoding="utf-8")
            self.assertIn("FL Studio 21", guide)
            self.assertIn("bar 1", guide)
            self.assertTrue((work / "pack" / "STEM-Studio-Session" / "Quality-Control" / "engineering-action-plan.json").exists())
            self.assertIn("engineering_action_plan", payload["studioReport"])


if __name__ == "__main__":
    unittest.main()
