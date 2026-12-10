"""Fast unit checks for the specialist vocal output mapping."""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("STEM_API_BASE", "https://example.invalid")
import app
from vocal_layers import resolve_vocal_pair


class VocalPairMappingTests(unittest.TestCase):
    def test_de_reverb_pair_is_classified_without_matching_no_reverb_as_reverb(self):
        dry, wet = resolve_vocal_pair(
            [Path("song_vocals_no_reverb.wav"), Path("song_vocals_reverb.wav")],
            "dry", "reverb",
        )
        self.assertEqual(dry.name, "song_vocals_no_reverb.wav")
        self.assertEqual(wet.name, "song_vocals_reverb.wav")

    def test_de_reverb_vocals_and_instrumental_are_dry_and_reverb(self):
        dry, reverb = resolve_vocal_pair(
            [Path("song_(Vocals).wav"), Path("song_(Instrumental).wav")],
            "dry", "reverb",
        )
        self.assertEqual(dry.name, "song_(Vocals).wav")
        self.assertEqual(reverb.name, "song_(Instrumental).wav")

    def test_de_reverb_dry_and_no_dry_names_are_not_reversed(self):
        dry, residual = resolve_vocal_pair(
            [Path("song_(No_Dry).wav"), Path("song_(Dry).wav")],
            "dry", "reverb",
        )
        self.assertEqual(dry.name, "song_(Dry).wav")
        self.assertEqual(residual.name, "song_(No_Dry).wav")

    def test_lead_and_backing_outputs_are_classified_by_name(self):
        backing, lead = resolve_vocal_pair(
            [Path("song_lead_vocals.wav"), Path("song_backing_vocals.wav")],
            "backing", "lead",
        )
        self.assertEqual(backing.name, "song_backing_vocals.wav")
        self.assertEqual(lead.name, "song_lead_vocals.wav")

    def test_karaoke_2_vocals_and_instrumental_are_lead_and_backing_on_vocal_input(self):
        backing, lead = resolve_vocal_pair(
            [Path("song_(Vocals).wav"), Path("song_(Instrumental).wav")],
            "backing", "lead",
        )
        self.assertEqual(backing.name, "song_(Instrumental).wav")
        self.assertEqual(lead.name, "song_(Vocals).wav")

    def test_documented_output_order_is_fallback_when_names_are_generic(self):
        first, second = resolve_vocal_pair(
            [Path("output_0.wav"), Path("output_1.wav")],
            "dry", "reverb",
        )
        self.assertEqual(first.name, "output_0.wav")
        self.assertEqual(second.name, "output_1.wav")

    def test_pipeline_exports_four_independent_aligned_layer_files(self):
        class FakeSeparator:
            def __init__(self, **kwargs):
                self.output_dir = Path(kwargs["output_dir"])
                self.current_model = ""

            def load_model(self, model_filename):
                self.current_model = model_filename

            def separate(self, input_path):
                if "De-Reverb" in self.current_model:
                    names = ["source_(Vocals).wav", "source_(Instrumental).wav"]
                else:
                    names = ["dry_(Vocals).wav", "dry_(Instrumental).wav"]
                outputs = []
                for name in names:
                    target = self.output_dir / name
                    target.write_bytes(b"model-output" * 20)
                    outputs.append(str(target))
                return outputs

        fake_package = types.ModuleType("audio_separator")
        fake_module = types.ModuleType("audio_separator.separator")
        fake_module.Separator = FakeSeparator
        fake_package.separator = fake_module

        def fake_ffmpeg(command, **kwargs):
            Path(command[-1]).write_bytes(b"aligned-wav" * 20)
            return types.SimpleNamespace(returncode=0)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            track_dir = root / "pack" / "source_song"
            track_dir.mkdir(parents=True)
            vocal_source = track_dir / "source_song_vocals.wav"
            vocal_source.write_bytes(b"source-audio" * 20)
            qc_modes = {}
            def fake_inspect(source, target, stem, track, check_source_activity=True):
                qc_modes[stem] = check_source_activity
                return {"track": track, "stem": stem, "status": "PASS"}
            with patch.dict(sys.modules, {
                "audio_separator": fake_package,
                "audio_separator.separator": fake_module,
            }), patch.object(app.subprocess, "run", side_effect=fake_ffmpeg), patch.object(
                app, "inspect_stem", side_effect=fake_inspect
            ), patch.object(app, "verify_vocal_model", return_value=None):
                reports = app.process_vocal_layers(
                    vocal_source, Path("source_song.wav"), track_dir, 12.0, "wav"
                )

            self.assertFalse(qc_modes["vocals_reverb"])
            self.assertTrue(all(qc_modes[name] for name in ("vocals_dry", "lead_vocals", "backing_vocals")))
            expected = {
                "source_song_vocals_dry.wav",
                "source_song_vocals_reverb.wav",
                "source_song_lead_vocals.wav",
                "source_song_backing_vocals.wav",
            }
            self.assertEqual({item.name for item in track_dir.glob("*.wav")} - {vocal_source.name}, expected)
            self.assertEqual(len(reports), 4)
            self.assertTrue(all(item["alignment"] == "source-start; duration-locked" for item in reports))
            self.assertTrue((root / "vocal-layer-models" / "source_song").exists())
            self.assertFalse((root / "pack" / "source_song" / "vocal-layer-models").exists())

    def test_karaoke_2_generic_outputs_use_instrumental_first_order(self):
        backing, lead = resolve_vocal_pair(
            [Path("output_0.wav"), Path("output_1.wav")],
            "backing", "lead",
        )
        self.assertEqual(backing.name, "output_0.wav")
        self.assertEqual(lead.name, "output_1.wav")

    def test_unexpected_output_count_is_rejected(self):
        with self.assertRaises(RuntimeError):
            resolve_vocal_pair([Path("only.wav")], "dry", "reverb")


if __name__ == "__main__":
    unittest.main()
