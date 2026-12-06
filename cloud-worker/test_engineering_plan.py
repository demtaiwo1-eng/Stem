import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from studio_session import build_engineering_action_plan, build_lead_vocal_comparison, read_production_type_from_zip


class EngineeringActionPlanTests(unittest.TestCase):
    def test_role_specific_recommendations_and_headroom_flag(self):
        plan = build_engineering_action_plan([
            {
                "file": "Lead_Vocal.wav", "readable": True, "duration_seconds": 180.0,
                "sample_rate_hz": 48000, "channels": 1,
                "loudness": {"integrated_lufs": -17.0, "true_peak_dbtp": -0.4},
            },
            {
                "file": "Backing_Harmony.wav", "readable": True, "duration_seconds": 180.0,
                "sample_rate_hz": 48000, "channels": 2, "loudness": {},
            },
            {
                "file": "Drums.wav", "readable": True, "duration_seconds": 179.8,
                "sample_rate_hz": 44100, "channels": 2, "loudness": {},
            },
        ])
        tracks = {item["file"]: item for item in plan["track_actions"]}
        self.assertEqual(tracks["Lead_Vocal.wav"]["role"], "lead_vocal")
        self.assertEqual(tracks["Backing_Harmony.wav"]["role"], "backing_vocal")
        self.assertEqual(tracks["Drums.wav"]["role"], "drums_percussion")
        self.assertTrue(any("pre-fader gain" in action for action in tracks["Lead_Vocal.wav"]["actions"]))
        self.assertFalse(tracks["Lead_Vocal.wav"]["processing_applied"])
        self.assertTrue(tracks["Lead_Vocal.wav"]["approval_required_before_render"])
        self.assertEqual(plan["timeline_alignment"]["status"], "DURATION_MISMATCH_REVIEW")
        self.assertEqual(plan["release_gate"], "HOLD_FOR_ENGINEER_REVIEW")

    def test_advertisement_brief_changes_engineer_directives(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / "ad-session.zip"
            with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(
                    "STEM-Studio-Session/production-brief.json",
                    json.dumps({"production_type": "advertisement"}),
                )
            self.assertEqual(read_production_type_from_zip(package), "advertisement")
        plan = build_engineering_action_plan([], production_type="advertisement")
        self.assertEqual(plan["production_type"], "advertisement")
        self.assertTrue(any("legal copy" in item for item in plan["production_directives"]))

    def test_missing_or_invalid_production_brief_defaults_to_music(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / "plain.zip"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("notes.txt", "no production profile")
            self.assertEqual(read_production_type_from_zip(package), "music")

    def test_artist_take_matches_extracted_lead_vocal_without_manual_rename(self):
        report = build_lead_vocal_comparison([
            {
                "file": "song_lead_vocals.wav", "readable": True, "duration_seconds": 30.0,
                "loudness": {"integrated_lufs": -17.0, "true_peak_dbtp": -1.2},
            },
            {
                "file": "Lead vocal take 1.webm", "readable": True, "duration_seconds": 30.0,
                "loudness": {"integrated_lufs": -19.0, "true_peak_dbtp": -1.5},
            },
        ])
        self.assertEqual(report["status"], "READY_FOR_ENGINEER_A_B_REVIEW")
        self.assertEqual(report["reference_file"], "song_lead_vocals.wav")
        self.assertEqual(report["artist_take_file"], "Lead vocal take 1.webm")
        self.assertEqual(report["reference_selection_method"], "lead_vocal_stem_fallback")
        self.assertIsNone(report["automated_subjective_score"])

    def test_unreadable_asset_is_blocked(self):
        plan = build_engineering_action_plan([
            {"file": "broken.wav", "readable": False, "duration_seconds": 0}
        ])
        self.assertEqual(plan["track_actions"][0]["status"], "BLOCKED")
        self.assertEqual(plan["track_actions"][0]["priority"], "critical")


if __name__ == "__main__":
    unittest.main()
