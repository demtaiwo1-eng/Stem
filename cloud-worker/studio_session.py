"""STEM studio-session inspection and vocal-composite utilities.

This is a conservative preparation pass, not an automatic mastering engineer.
It never labels a session release-ready: human listening and sign-off remain mandatory.
"""
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

VOCAL_HINTS = re.compile(r"(vocal|vox|voice|lead|back|bgv|choir|chorus|harmon|double|adlib|ad_lib|gang)", re.I)
BACKING_HINTS = re.compile(r"(back|bgv|choir|chorus|harmon|double|gang)", re.I)


def run(command, timeout=300):
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout)


def probe(path):
    result = run([
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration,size:stream=codec_name,sample_rate,channels,bits_per_sample,bits_per_raw_sample",
        "-of", "json", str(path)
    ])
    data = json.loads(result.stdout or "{}")
    stream = next((s for s in data.get("streams", []) if s.get("codec_name")), {})
    duration = float(data.get("format", {}).get("duration") or 0)
    return {
        "file": path.name,
        "duration_seconds": round(duration, 4),
        "size_bytes": int(data.get("format", {}).get("size") or path.stat().st_size),
        "codec": stream.get("codec_name"),
        "sample_rate_hz": int(stream.get("sample_rate") or 0),
        "channels": int(stream.get("channels") or 0),
        "bits_per_sample": int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample") or 0),
        "readable": duration > 0 and path.stat().st_size > 44
    }


def loudness_probe(path):
    # EBU R128 integrated loudness and true-peak measurements; output is diagnostic only.
    result = subprocess.run(
        ["ffmpeg", "-nostats", "-hide_banner", "-i", str(path), "-filter_complex", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True, timeout=900
    )
    text = (result.stderr or "") + (result.stdout or "")
    def last(pattern):
        matches = re.findall(pattern, text, re.I)
        return float(matches[-1]) if matches else None
    return {
        "integrated_lufs": last(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS"),
        "loudness_range_lu": last(r"LRA:\s*(-?\d+(?:\.\d+)?)\s*LU"),
        "true_peak_dbtp": last(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS"),
        "measurement_exit_code": result.returncode
    }


def build_lead_vocal_comparison(assets):
    """Prepare a transparent A/B review; never invent a subjective vocal-quality score."""
    vocal_assets = [item for item in assets if item.get("readable") and VOCAL_HINTS.search(item.get("file", ""))]
    reference_terms = re.compile(r"(reference|original|guide|demo|scratch)", re.I)
    take_terms = re.compile(r"(re[-_ ]?record|retake|new[-_ ]?lead|artist[-_ ]?lead|final[-_ ]?lead|take[-_ ]?\d+)", re.I)
    reference = next((item for item in vocal_assets if reference_terms.search(item["file"])), None)
    artist_take = next((item for item in vocal_assets if take_terms.search(item["file"]) and item is not reference), None)
    reference_selection_method = "explicit_reference_filename" if reference else None
    if not reference and artist_take:
        reference = next((item for item in vocal_assets
                          if item is not artist_take and re.search(r"lead", item["file"], re.I)), None)
        if reference:
            reference_selection_method = "lead_vocal_stem_fallback"
        else:
            reference = next((item for item in vocal_assets
                              if item is not artist_take and not take_terms.search(item["file"])), None)
            if reference:
                reference_selection_method = "first_non_take_vocal_fallback"
    rubric = [
        "Pitch accuracy and intentional tuning",
        "Timing, groove and phrase alignment",
        "Tone, resonance and vocal consistency",
        "Diction, intelligibility and phrasing",
        "Dynamics, breath control and noise",
        "Emotional delivery and artistic identity",
        "Artifact-free processing and mix compatibility",
    ]
    target = "Aim for at least 60% fewer agreed, documented performance/technical defects than the reference; this is a review target, not an automatically measurable claim that the new vocal is 60% better."
    if not reference or not artist_take:
        return {
            "status": "AWAITING_ARTIST_TAKE" if reference else "AWAITING_REFERENCE_AND_ARTIST_TAKE",
            "reference_file": reference["file"] if reference else None,
            "reference_selection_method": reference_selection_method,
            "artist_take_file": artist_take["file"] if artist_take else None,
            "improvement_target": target,
            "review_rubric": rubric,
            "required_method": "Level-match the two takes, align the same song section, audition blind on headphones and monitors, then record engineer/artist ratings for each rubric item.",
            "automated_subjective_score": None,
        }
    ref_loudness = reference.get("loudness") or {}
    take_loudness = artist_take.get("loudness") or {}
    ref_lufs = ref_loudness.get("integrated_lufs")
    take_lufs = take_loudness.get("integrated_lufs")
    return {
        "status": "READY_FOR_ENGINEER_A_B_REVIEW",
        "reference_file": reference["file"],
        "reference_selection_method": reference_selection_method,
        "artist_take_file": artist_take["file"],
        "reference_duration_seconds": reference.get("duration_seconds"),
        "artist_take_duration_seconds": artist_take.get("duration_seconds"),
        "integrated_lufs": {
            "reference": ref_lufs,
            "artist_take": take_lufs,
            "difference_lu": round(take_lufs - ref_lufs, 2) if ref_lufs is not None and take_lufs is not None else None,
        },
        "true_peak_dbtp": {
            "reference": ref_loudness.get("true_peak_dbtp"),
            "artist_take": take_loudness.get("true_peak_dbtp"),
        },
        "improvement_target": target,
        "review_rubric": rubric,
        "required_method": "Level-match before comparison, align the same section, audition blind on headphones and monitors, and document engineer/artist ratings. Loudness and peak differences are technical context, not proof of better singing.",
        "automated_subjective_score": None,
    }


def read_production_type_from_zip(source):
    """Read a small optional STEM production brief without extracting arbitrary files."""
    import zipfile
    allowed = {"music", "advertisement", "jingle", "voiceover", "podcast", "other"}
    try:
        with zipfile.ZipFile(source) as archive:
            candidates = [name for name in archive.namelist()
                          if name.replace("\\", "/").lower().endswith("stem-studio-session/production-brief.json")
                          or name.lower() == "production-brief.json"]
            if not candidates:
                return "music"
            info = archive.getinfo(candidates[0])
            if info.file_size > 64 * 1024:
                return "music"
            brief = json.loads(archive.read(candidates[0]).decode("utf-8"))
            if not isinstance(brief, dict):
                return "music"
            value = str(brief.get("production_type", "music")).strip().lower()
            return value if value in allowed else "music"
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError, OSError):
        return "music"


def build_engineering_action_plan(assets, production_type="music"):
    """Create an evidence-led, non-destructive engineer work order for each supplied track."""
    allowed = {"music", "advertisement", "jingle", "voiceover", "podcast", "other"}
    production_type = production_type if production_type in allowed else "music"
    directives = {
        "music": [
            "Protect the arrangement, dynamics and emotional impact; do not force every section to the same density.",
            "Check lead-vocal intelligibility against the full instrumental and preserve instrumental detail.",
            "Prepare lossless master and platform-specific versions only after the delivery brief is confirmed.",
        ],
        "advertisement": [
            "Prioritise immediate spoken-message intelligibility and brand-name pronunciation over loudness alone.",
            "Check music and effects do not mask voiceover, legal copy or the call to action.",
            "Prepare requested short and long edits; verify the named broadcaster/platform loudness and peak specification.",
        ],
        "jingle": [
            "Prioritise hook recognition, memorable vocal phrasing and clear brand/sonic-logo presentation.",
            "Check the opening and ending work cleanly as standalone short-form assets.",
            "Prepare alternate durations and instrumental/no-vocal versions if required by the campaign brief.",
        ],
        "voiceover": [
            "Prioritise clean dialogue, natural tone, consistent proximity and intelligibility on small speakers.",
            "Inspect breaths, clicks, plosives, room tone and sibilance; avoid aggressive denoising artifacts.",
            "Keep music beds below speech and deliver the exact mono/stereo and loudness format requested.",
        ],
        "podcast": [
            "Prioritise consistent dialogue level, low noise, natural voice tone and intelligibility across speakers.",
            "Check mono compatibility and avoid music beds or effects masking speech.",
            "Match the platform's requested integrated loudness and true-peak limits; preserve a lossless archive master.",
        ],
        "other": [
            "Confirm the intended audience, playback environment and delivery specification before processing.",
            "Do not apply genre-specific processing until the source and production purpose have been identified.",
        ],
    }
    plan = []
    for asset in assets:
        name = asset.get("file", "unnamed audio")
        if not asset.get("readable"):
            plan.append({
                "file": name,
                "role": "unreadable",
                "priority": "critical",
                "status": "BLOCKED",
                "actions": ["Replace or repair this file before it enters the production mix."],
            })
            continue

        lower = name.lower()
        if re.search(r"(lead|main).*(vocal|vox)|(vocal|vox).*(lead|main)", lower):
            role = "lead_vocal"
        elif BACKING_HINTS.search(name):
            role = "backing_vocal"
        elif VOCAL_HINTS.search(name):
            role = "vocal_unclassified"
        elif re.search(r"(drum|kick|snare|perc|tom|cymbal)", lower):
            role = "drums_percussion"
        elif re.search(r"bass|sub", lower):
            role = "bass"
        elif re.search(r"guitar", lower):
            role = "guitar"
        elif re.search(r"piano|keys|keyboard|synth", lower):
            role = "keys_synth"
        else:
            role = "other_unclassified"

        actions = []
        if role in ("lead_vocal", "backing_vocal", "vocal_unclassified"):
            actions.extend([
                "Comp the strongest phrases and remove unwanted breaths/noise manually while preserving natural performance.",
                "Check pitch and timing against the instrumental; use transparent correction only where musically needed.",
                "Audition a gentle high-pass in the approximate 60–100 Hz region; set the cutoff by voice and proximity effect.",
                "Check sibilance and apply de-essing only where audible; use serial or parallel compression only after gain staging.",
                "Compare dry and processed versions at matched loudness; preserve an untouched source take.",
            ])
        elif role == "drums_percussion":
            actions.extend([
                "Check kick/snare transients, phase against other drum microphones/stems, and unwanted low-frequency rumble.",
                "Use transient shaping or parallel compression only if the arrangement needs more impact; preserve transient detail.",
                "Check cymbal harshness and stereo image in mono before widening.",
            ])
        elif role == "bass":
            actions.extend([
                "Check polarity and timing against the kick; audition the low end in mono.",
                "Remove subsonic rumble only when present and keep essential low-frequency information centred.",
                "Control uneven notes with automation or moderate compression before adding saturation.",
            ])
        elif role == "guitar":
            actions.extend([
                "Audition resonances and low-frequency masking against bass/kick; filter only unnecessary energy.",
                "Check stereo placement and mono compatibility; preserve pick/transient detail.",
            ])
        elif role == "keys_synth":
            actions.extend([
                "Check low-mid masking against vocal and bass; use arrangement-aware EQ rather than automatic scooping.",
                "Check stereo width, phase and mono fold-down, especially on wide pads and chorus layers.",
            ])
        else:
            actions.extend([
                "Identify the source by listening before assigning processing; filename classification is only a hint.",
                "Check phase, frequency masking, noise and stereo compatibility in the full arrangement.",
            ])

        loudness = asset.get("loudness") or {}
        true_peak = loudness.get("true_peak_dbtp")
        if true_peak is not None and true_peak > -1.0:
            actions.insert(0, "Reduce clip/pre-fader gain and re-check peaks; do not solve source clipping by relying on the master limiter.")
        if asset.get("sample_rate_hz", 0) and asset["sample_rate_hz"] < 44100:
            actions.append("Confirm source quality and provenance; upsampling cannot restore missing source detail.")
        if asset.get("channels") == 1:
            actions.append("Keep this source mono unless a deliberate stereo treatment is approved.")
        plan.append({
            "file": name,
            "role": role,
            "priority": "review",
            "status": "AWAITING_ENGINEER_APPROVAL",
            "source_metrics": {
                "duration_seconds": asset.get("duration_seconds"),
                "sample_rate_hz": asset.get("sample_rate_hz"),
                "channels": asset.get("channels"),
                "integrated_lufs": loudness.get("integrated_lufs"),
                "true_peak_dbtp": true_peak,
            },
            "actions": actions,
            "processing_applied": False,
            "approval_required_before_render": True,
        })

    readable = [item for item in assets if item.get("readable") and item.get("duration_seconds")]
    durations = [float(item["duration_seconds"]) for item in readable]
    spread = round(max(durations) - min(durations), 4) if durations else None
    alignment = {
        "status": "NOT_ASSESSED" if spread is None else ("DURATION_MATCH_REVIEW_PASS" if spread <= 0.05 else "DURATION_MISMATCH_REVIEW"),
        "duration_spread_seconds": spread,
        "track_count": len(readable),
        "timeline_start_policy": "Import at source timeline zero; do not shift clips automatically. Confirm alignment against transients or a reference mix.",
        "note": "Matching duration does not prove phase or musical alignment.",
    }
    return {
        "schema_version": "1.0",
        "agent": "STEM Senior Engineer",
        "production_type": production_type,
        "production_directives": directives[production_type],
        "mode": "evidence_led_non_destructive_work_order",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "automated_audio_changes_applied": False,
        "human_approval_required": True,
        "track_actions": plan,
        "timeline_alignment": alignment,
        "release_gate": "HOLD_FOR_ENGINEER_REVIEW",
        "quality_policy": "No automatic subjective quality score, no invented 60-percent improvement claim, and no destructive processing without approval.",
    }


def build_studio_session(tracks, work, production_type="music"):
    root = Path(work) / "pack" / "STEM-Studio-Session"
    report_dir = root / "Quality-Control"
    vocal_dir = root / "Vocal-Arrangements"
    report_dir.mkdir(parents=True, exist_ok=True)
    vocal_dir.mkdir(parents=True, exist_ok=True)

    assets = []
    for track in tracks:
        try:
            details = probe(track)
        except Exception as exc:
            details = {"file": Path(track).name, "duration_seconds": 0, "size_bytes": Path(track).stat().st_size, "codec": None, "sample_rate_hz": 0, "channels": 0, "bits_per_sample": 0, "readable": False, "inspection_error": str(exc)[:240]}
        details["filename_role_hint"] = (
            "vocal" if VOCAL_HINTS.search(Path(track).stem) else "unclassified"
        )
        if details["readable"]:
            try:
                details["loudness"] = loudness_probe(track)
            except Exception as exc:
                details["loudness_error"] = str(exc)[:240]
        assets.append(details)

    rates = [item["sample_rate_hz"] for item in assets if item["readable"] and item["sample_rate_hz"]]
    dominant_rate = max(set(rates), key=rates.count) if rates else None
    rework_queue = []
    for item in assets:
        if not item["readable"]:
            rework_queue.append({"file": item["file"], "severity": "critical", "issue": "Unreadable or invalid audio", "action": "Replace or repair this source file before mixing."})
            continue
        if dominant_rate and item["sample_rate_hz"] != dominant_rate:
            rework_queue.append({"file": item["file"], "severity": "review", "issue": "Sample-rate mismatch", "action": "Confirm the intended session rate and resample only if required."})
        if item["sample_rate_hz"] and item["sample_rate_hz"] < 44100:
            rework_queue.append({"file": item["file"], "severity": "review", "issue": "Source sample rate below 44.1 kHz", "action": "Check source provenance; upsampling cannot restore missing detail."})
        if item.get("loudness", {}).get("true_peak_dbtp") is not None and item["loudness"]["true_peak_dbtp"] > -1.0:
            rework_queue.append({"file": item["file"], "severity": "review", "issue": "Low peak headroom", "action": "Check for clipping and inter-sample peaks; correct gain staging before bus processing."})
        if item["channels"] == 1:
            rework_queue.append({"file": item["file"], "severity": "info", "issue": "Mono source", "action": "Confirm mono is intentional; do not create artificial stereo unless required."})
    rework_path = report_dir / "rework-queue.json"
    rework_path.write_text(json.dumps({"status": "OPEN_FOR_ENGINEER_REVIEW", "items": rework_queue}, indent=2), encoding="utf-8")
    engineering_action_plan = build_engineering_action_plan(assets, production_type=production_type)
    action_plan_path = report_dir / "engineering-action-plan.json"
    action_plan_path.write_text(json.dumps(engineering_action_plan, indent=2), encoding="utf-8")

    readable_names = {item['file'] for item in assets if item['readable']}
    vocals = [Path(t) for t in tracks if Path(t).name in readable_names and VOCAL_HINTS.search(Path(t).stem)]
    backing = [p for p in vocals if BACKING_HINTS.search(p.stem)]
    choir_output = None
    chorus_output = None
    choir_note = "No vocal assets were confidently identified by filename. Rename vocal files with lead/vox/chorus/choir/backing/harmony labels and rerun."
    if vocals:
        # The composite intentionally preserves the supplied file start positions.
        # It does not guess offsets, tempo, tuning, phase alignment or performance edits.
        inputs = []
        for vocal in vocals:
            inputs += ["-i", str(vocal)]
        mix = "amix=inputs={}:duration=longest:dropout_transition=0:normalize=0,alimiter=limit=0.95".format(len(vocals))
        output = vocal_dir / "choir-composite-all-vocals.wav"
        command = ["ffmpeg", "-nostdin", "-y", "-v", "error", *inputs,
                   "-filter_complex", mix, "-ar", "48000", "-ac", "2",
                   "-c:a", "pcm_s24le", str(output)]
        run(command, timeout=1800)
        if not output.is_file() or output.stat().st_size <= 44:
            raise RuntimeError("Vocal composite was not created or is empty.")
        choir_output = str(output.relative_to(Path(work) / "pack"))
        choir_note = (
            "Composite built from all filename-identified vocal files. "
            "Source start times were retained; no automatic alignment, tuning, phase correction, "
            "lead/backing isolation or creative harmony generation was performed. "
            "Review timing, polarity, phase, pitch and balance before use."
        )
        if backing:
            choir_note += " Backing/chorus/harmony candidates: " + ", ".join(p.name for p in backing)
            backing_inputs = []
            for vocal in backing:
                backing_inputs += ["-i", str(vocal)]
            backing_mix = "amix=inputs={}:duration=longest:dropout_transition=0:normalize=0,alimiter=limit=0.95".format(len(backing))
            chorus_file = vocal_dir / "chorus-backing-composite.wav"
            run(["ffmpeg", "-nostdin", "-y", "-v", "error", *backing_inputs,
                 "-filter_complex", backing_mix, "-ar", "48000", "-ac", "2",
                 "-c:a", "pcm_s24le", str(chorus_file)], timeout=1800)
            if not chorus_file.is_file() or chorus_file.stat().st_size <= 44:
                raise RuntimeError("Backing-vocal chorus composite was not created or is empty.")
            chorus_output = str(chorus_file.relative_to(Path(work) / "pack"))

    holds = [
        "Human critical listening on headphones and calibrated monitors",
        "Check vocal timing, phase, polarity, tuning, bleed and intelligibility",
        "Check edits, clicks, pops, noise, breaths and unwanted silence",
        "Check mono compatibility and stereo translation",
        "Compare against the supplied reference mix at matched loudness",
        "Approve artistic balance, arrangement, effects and automation",
        "Run final mix/master measurement and listen to the rendered file end-to-end",
        "Engineer sign-off and delivery-format verification"
    ]
    report = {
        "schema_version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "workflow": "studio-session-ingest-and-qc",
        "asset_count": len(assets),
        "processable_asset_count": sum(1 for item in assets if item["readable"]),
        "assets": assets,
        "production_type": production_type,
        "production_directives": engineering_action_plan["production_directives"],
        "timeline_alignment": engineering_action_plan["timeline_alignment"],
        "engineering_action_plan": engineering_action_plan,
        "lead_vocal_comparison": build_lead_vocal_comparison(assets),
        "rework_queue": rework_queue,
        "vocal_assets": [p.name for p in vocals],
        "backing_vocal_candidates": [p.name for p in backing],
        "choir_composite": choir_output,
        "chorus_backing_composite": chorus_output,
        "choir_composite_note": choir_note,
        "quality_gate": {
            "status": "HOLD_FOR_ENGINEER_REVIEW",
            "automatic_checks_complete": True,
            "human_signoff_required": True,
            "blocking_checks": holds,
            "release_ready": False,
            "failed_asset_count": sum(1 for item in assets if not item["readable"])
        },
        "limitations": [
            "Filename-based vocal classification is a hint, not source recognition.",
            "The choir composite is a sum of supplied vocals, not newly performed singers.",
            "A composite can contain phase cancellation, timing errors, clipping or masking; it must be auditioned.",
            "A technical report cannot certify artistic quality or guarantee international release acceptance."
        ]
    }
    report_path = report_dir / "studio-session-report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    summary = [
        "STEM STUDIO SESSION REPORT",
        f"Assets inspected: {len(assets)}",
        f"Vocal files identified: {len(vocals)}",
        f"Backing/chorus candidates: {len(backing)}",
        f"Choir composite: {choir_output or 'not created'}",
        "FINAL GATE: HOLD FOR ENGINEER REVIEW",
        "",
        "Automatic analysis is not a substitute for critical listening or engineer sign-off.",
        "",
        "REQUIRED HUMAN CHECKS:",
        *[f"- {item}" for item in holds],
        "",
        "ASSETS:"
    ]
    summary.extend(
        f"- {a['file']} | {a['duration_seconds']} s | {a['sample_rate_hz']} Hz | {a['channels']} ch | readable={a['readable']}"
        for a in assets
    )
    (report_dir / "studio-session-report.txt").write_text("\n".join(summary) + "\n", encoding="utf-8")
    return report


def write_mixdown_handoff(source_tracks, work, model, output_format):
    import csv
    root = Path(work) / "pack" / "STEM-Studio-Session"
    root.mkdir(parents=True, exist_ok=True)
    pack = Path(work) / "pack"
    stem_pattern = re.compile(r"_(vocals|drums|bass|guitar|piano|other)$", re.I)
    stem_files = []
    rates = []
    for path in sorted(pack.rglob("*")):
        if not path.is_file() or not stem_pattern.search(path.stem):
            continue
        details = probe(path)
        rates.append(details["sample_rate_hz"])
        stem_files.append({
            "track_folder": path.parent.relative_to(pack).as_posix(),
            "stem": stem_pattern.search(path.stem).group(1).lower(),
            "file": path.relative_to(pack).as_posix(),
            "duration_seconds": details["duration_seconds"],
            "sample_rate_hz": details["sample_rate_hz"],
            "channels": details["channels"],
            "bits_per_sample": details["bits_per_sample"]
        })
    dominant_rate = max(set(rates), key=rates.count) if rates else None
    handoff = {
        "schema_version": "1.0",
        "status": "READY_FOR_DAW_IMPORT_NOT_MIXED_OR_MASTERED",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "separation_model": model,
        "stem_output_format": output_format,
        "source_tracks": [Path(track).name for track in source_tracks],
        "recommended_session_sample_rate_hz": dominant_rate,
        "stem_files": stem_files,
        "mix_status": "NOT_MIXED",
        "master_status": "NOT_MASTERED",
        "engineer_actions": [
            "Import all stem files into a DAW and preserve their shared start position.",
            "Confirm tempo, bar alignment, source offsets and phase before editing.",
            "Set track gain and headroom before EQ, compression or bus processing.",
            "Audition every stem in solo and in context; repair separation artifacts.",
            "Build the artistic balance, automation, effects and transitions.",
            "Export the agreed lossless master and alternate deliverables.",
            "Reopen and audition the final render; complete delivery-spec and engineer sign-off."
        ],
        "limitations": [
            "Demucs stems are estimates and may contain bleed or artifacts.",
            "The handoff does not include a DAW-native project file or VST/AU plugin state.",
            "No final stereo mix or mastering processing is applied."
        ]
    }
    (root / "mixdown-handoff.json").write_text(json.dumps(handoff, indent=2), encoding="utf-8")
    with (root / "mixdown-handoff.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["track_folder", "stem", "file", "duration_seconds", "sample_rate_hz", "channels", "bits_per_sample"])
        writer.writeheader()
        writer.writerows(stem_files)
    return handoff
