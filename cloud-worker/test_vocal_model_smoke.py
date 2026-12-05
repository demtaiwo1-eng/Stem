"""Real CPU smoke test for the pinned vocal models using synthetic audio only."""
import math
import os
import struct
import tempfile
import wave
from pathlib import Path

os.environ.setdefault("STEM_API_BASE", "https://example.invalid")
from app import VOCAL_LAYER_MODELS, verify_vocal_model
from audio_separator.separator import Separator
from vocal_layers import resolve_vocal_pair


def make_test_audio(path, seconds=8, sample_rate=44100):
    frames = int(seconds * sample_rate)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        block = bytearray()
        for index in range(frames):
            time = index / sample_rate
            sample = 0.18 * math.sin(2 * math.pi * 220 * time) + 0.08 * math.sin(2 * math.pi * 440 * time)
            value = max(-32767, min(32767, int(sample * 32767)))
            block.extend(struct.pack("<hh", value, value))
        audio.writeframes(block)


def checked_paths(outputs, output_dir):
    paths = []
    for value in outputs:
        path = Path(value)
        if not path.is_absolute():
            path = output_dir / path
        if not path.is_file() or path.stat().st_size <= 44:
            raise RuntimeError(f"Model returned a missing or empty output: {path}")
        paths.append(path)
    if len(paths) != 2:
        raise RuntimeError(f"Expected two model outputs, received {len(paths)}.")
    return paths


def main():
    model_dir = Path(os.getenv("AUDIO_SEPARATOR_MODEL_DIR", "~/.cache/audio-separator")).expanduser()
    model_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stem-vocal-model-smoke-") as temporary:
        root = Path(temporary)
        output_dir = root / "outputs"
        output_dir.mkdir()
        source = root / "synthetic-vocal-test.wav"
        make_test_audio(source)
        separator = Separator(
            output_dir=str(output_dir),
            output_format="WAV",
            sample_rate=44100,
            model_file_dir=str(model_dir),
        )

        separator.load_model(model_filename=VOCAL_LAYER_MODELS["dereverb"])
        verify_vocal_model(model_dir, VOCAL_LAYER_MODELS["dereverb"])
        dry_raw, reverb_raw = checked_paths(separator.separate(str(source)), output_dir)
        dry_path, reverb_path = resolve_vocal_pair([dry_raw, reverb_raw], "dry", "reverb")

        separator.load_model(model_filename=VOCAL_LAYER_MODELS["lead_backing"])
        verify_vocal_model(model_dir, VOCAL_LAYER_MODELS["lead_backing"])
        backing_raw, lead_raw = checked_paths(separator.separate(str(dry_path)), output_dir)
        backing_path, lead_path = resolve_vocal_pair([backing_raw, lead_raw], "backing", "lead")

        for label, path in (
            ("dry vocal", dry_path),
            ("reverb residual", reverb_path),
            ("lead vocal", lead_path),
            ("backing vocal", backing_path),
        ):
            print(f"PASS {label}: {path.name} ({path.stat().st_size} bytes)")
        print("Both pinned specialist vocal models loaded and completed CPU inference.")


if __name__ == "__main__":
    main()
