import unittest

from studio_session import build_engineering_action_plan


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

    def test_unreadable_asset_is_blocked(self):
        plan = build_engineering_action_plan([
            {"file": "broken.wav", "readable": False, "duration_seconds": 0}
        ])
        self.assertEqual(plan["track_actions"][0]["status"], "BLOCKED")
        self.assertEqual(plan["track_actions"][0]["priority"], "critical")


if __name__ == "__main__":
    unittest.main()
