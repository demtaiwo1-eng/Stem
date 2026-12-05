"""Fast unit checks for the specialist vocal output mapping."""
import unittest
from pathlib import Path

from vocal_layers import resolve_vocal_pair


class VocalPairMappingTests(unittest.TestCase):
    def test_de_reverb_pair_is_classified_without_matching_no_reverb_as_reverb(self):
        dry, wet = resolve_vocal_pair(
            [Path("song_vocals_no_reverb.wav"), Path("song_vocals_reverb.wav")],
            "dry", "reverb",
        )
        self.assertEqual(dry.name, "song_vocals_no_reverb.wav")
        self.assertEqual(wet.name, "song_vocals_reverb.wav")

    def test_lead_and_backing_outputs_are_classified_by_name(self):
        backing, lead = resolve_vocal_pair(
            [Path("song_lead_vocals.wav"), Path("song_backing_vocals.wav")],
            "backing", "lead",
        )
        self.assertEqual(backing.name, "song_backing_vocals.wav")
        self.assertEqual(lead.name, "song_lead_vocals.wav")

    def test_documented_output_order_is_fallback_when_names_are_generic(self):
        first, second = resolve_vocal_pair(
            [Path("output_0.wav"), Path("output_1.wav")],
            "dry", "reverb",
        )
        self.assertEqual(first.name, "output_0.wav")
        self.assertEqual(second.name, "output_1.wav")

    def test_unexpected_output_count_is_rejected(self):
        with self.assertRaises(RuntimeError):
            resolve_vocal_pair([Path("only.wav")], "dry", "reverb")


if __name__ == "__main__":
    unittest.main()
