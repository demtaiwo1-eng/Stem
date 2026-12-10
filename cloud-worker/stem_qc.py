"""Signal-integrity checks for separated STEM audio.

This module diagnoses possible dropouts; it never invents replacement audio or
silently gates/normalizes a stem. All detected issues are passed to the engineer.
"""
import array
import json
import math
import subprocess
from pathlib import Path

ANALYSIS_RATE = 11025
WINDOW_SECONDS = 0.5
SOURCE_ACTIVE_DBFS = -38.0
STEM_QUIET_DBFS = -68.0


def _run(command, timeout=900):
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout)


def probe_audio(path):
    result = _run([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "format=duration:stream=sample_rate,channels",
        "-of", "json", str(path)
    ], timeout=120)
    data = json.loads(result.stdout or "{}")
    stream = next(iter(data.get("streams", [])), {})
    duration = float(data.get("format", {}).get("duration") or 0)
    return {
        "duration_seconds": duration,
        "sample_rate_hz": int(stream.get("sample_rate") or 0),
        "channels": int(stream.get("channels") or 0),
    }


def _decode_stereo(path):
    result = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
        "-map", "0:a:0", "-f", "f32le", "-acodec", "pcm_f32le",
        "-ac", "2", "-ar", str(ANALYSIS_RATE), "pipe:1"
    ], check=True, capture_output=True, timeout=1800)
    samples = array.array("f")
    samples.frombytes(result.stdout[:len(result.stdout) - (len(result.stdout) % samples.itemsize)])
    if len(samples) < 2:
        raise RuntimeError("Audio decoded to an empty sample stream.")
    return samples


def _db(value):
    return round(20.0 * math.log10(max(float(value), 1e-9)), 2)


def _rms(values):
    if not values:
        return 0.0
    return math.sqrt(sum(value * value for value in values) / len(values))


def inspect_stem(source_path, stem_path, stem_name, track_name, check_source_activity=True):
    source_info = probe_audio(source_path)
    stem_info = probe_audio(stem_path)
    source = _decode_stereo(source_path)
    stem = _decode_stereo(stem_path)

    source_frames = len(source) // 2
    stem_frames = len(stem) // 2
    source_duration = source_frames / ANALYSIS_RATE
    stem_duration = stem_frames / ANALYSIS_RATE
    common_frames = min(source_frames, stem_frames)
    window_frames = max(1, int(ANALYSIS_RATE * WINDOW_SECONDS))

    squares = 0.0
    peak = 0.0
    near_silent = 0
    clipped = 0
    total = stem_frames * 2
    for value in stem:
        absolute = abs(value)
        squares += value * value
        peak = max(peak, absolute)
        near_silent += absolute < 0.0003162278  # -70 dBFS
        clipped += absolute >= 0.999
    rms = math.sqrt(squares / max(1, total))

    gaps = []
    active_windows = 0
    gap_start = None
    # Source-activity dropout checks are appropriate for full stems and dry/lead
    # estimates. They are not appropriate for a reverb residual: that layer is
    # expected to be sparse and quiet while the source vocal remains active.
    if check_source_activity:
        for start in range(0, common_frames, window_frames):
            end = min(common_frames, start + window_frames)
            src_mono = []
            stem_mono = []
            for frame in range(start, end):
                offset = frame * 2
                src_mono.extend((source[offset], source[offset + 1]))
                stem_mono.extend((stem[offset], stem[offset + 1]))
            source_db = _db(_rms(src_mono))
            stem_db = _db(_rms(stem_mono))
            source_active = source_db >= SOURCE_ACTIVE_DBFS
            stem_quiet = stem_db <= STEM_QUIET_DBFS
            if source_active:
                active_windows += 1
            possible_gap = source_active and stem_quiet
            if possible_gap and gap_start is None:
                gap_start = start / ANALYSIS_RATE
            if not possible_gap and gap_start is not None:
                gap_end = start / ANALYSIS_RATE
                if gap_end - gap_start >= 0.75:
                    gaps.append({"start_seconds": round(gap_start, 2), "end_seconds": round(gap_end, 2)})
                gap_start = None
        if gap_start is not None:
            gap_end = common_frames / ANALYSIS_RATE
            if gap_end - gap_start >= 0.75:
                gaps.append({"start_seconds": round(gap_start, 2), "end_seconds": round(gap_end, 2)})

    duration_delta = abs(source_duration - stem_duration)
    near_silence_percent = round(100.0 * near_silent / max(1, total), 2)
    clipping_percent = round(100.0 * clipped / max(1, total), 4)
    metrics = {
        "track": track_name,
        "stem": stem_name,
        "source_duration_seconds": round(source_info["duration_seconds"], 3),
        "stem_duration_seconds": round(stem_info["duration_seconds"], 3),
        "duration_delta_seconds": round(duration_delta, 4),
        "sample_rate_hz": stem_info["sample_rate_hz"],
        "channels": stem_info["channels"],
        "rms_dbfs": _db(rms),
        "sample_peak_dbfs": _db(peak),
        "near_silence_percent": near_silence_percent,
        "clipping_sample_percent": clipping_percent,
        "source_active_windows": active_windows,
        "source_activity_dropout_check": "APPLIED" if check_source_activity else "NOT_APPLICABLE_RESIDUAL",
        "possible_dropout_regions": gaps,
        "status": "PASS",
        "flags": [],
    }

    def flag(severity, issue, action, **extra):
        metrics["flags"].append({
            "severity": severity, "issue": issue, "action": action, **extra
        })

    if duration_delta > 0.12:
        flag("critical", "Stem duration does not match the source",
             "Recheck alignment and trim/pad against the original source before editing.")
    if stem_info["sample_rate_hz"] != 48000 or stem_info["channels"] != 2:
        flag("review", "Stem is not 48 kHz stereo",
             "Confirm the engineering session format before mixing.")
    if rms < 0.0001 or peak < 0.0005:
        flag("critical", "Stem contains no usable signal",
             "Audition the source and this stem. If the source contains this part, rerun separation; do not replace it with silence.")
    elif near_silence_percent >= 99.5:
        flag("review", "Stem is almost entirely near-silent",
             "Confirm whether this source actually contains the instrument; compare the stem against the original.")
    if gaps:
        flag("review", "Possible missing or silent sections while the source remains active",
             "Audition the flagged regions against the original. If the part is present in the source, rerun separation or repair the edit.",
             regions=gaps)
    if clipping_percent > 0.01 or peak >= 0.999:
        flag("critical", "Clipping or near-full-scale samples detected",
             "Check the original and separated audio; correct gain staging without clipping.")
    if metrics["flags"]:
        metrics["status"] = "REVIEW"
    return metrics
