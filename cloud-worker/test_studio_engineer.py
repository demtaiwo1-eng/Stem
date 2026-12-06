import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("STEM_API_BASE", "https://example.invalid")
import app


class SeniorEngineerZipTests(unittest.TestCase):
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
            self.assertEqual(len(payload["files"]), 4)
            self.assertTrue(payload["studioReport"]["quality_gate"]["human_signoff_required"])
            self.assertTrue((work / "pack" / "STEM-Studio-Session" / "DAW-Handoff" / "FL-Studio-Import-Map.csv").exists())


if __name__ == "__main__":
    unittest.main()
