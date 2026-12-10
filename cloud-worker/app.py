import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath

import requests
import torch

from studio_session import build_engineering_action_plan, build_studio_session, read_production_type_from_zip, write_mixdown_handoff
from stem_qc import inspect_stem, probe_audio
from vocal_layers import resolve_vocal_pair

API_BASE = os.environ["STEM_API_BASE"].rstrip("/")
TOKEN = ""
POLL_SECONDS = int(os.getenv("STEM_POLL_SECONDS", "8"))
MODEL_DEFAULT = os.getenv("STEM_MODEL", "htdemucs_6s")
MAX_TRACKS = int(os.getenv("STEM_MAX_TRACKS", "20"))
MAX_UNPACKED_BYTES = int(os.getenv("STEM_MAX_UNPACKED_BYTES", str(1024 * 1024 * 1024)))
AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus"}
SESSION_ASSET_EXTENSIONS = {".mid", ".midi", ".txt", ".pdf", ".json", ".xml", ".csv", ".als", ".flp", ".rpp", ".ptx", ".song", ".cpr", ".nfo", ".md"}
MAX_SESSION_FILES = int(os.getenv("STEM_MAX_SESSION_FILES", "250"))
STEMS = ["vocals", "drums", "bass", "guitar", "piano", "other"]
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "STEM-GitHub-Actions-Worker/1.0"})
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("stem-worker")
torch.set_num_threads(max(1, int(os.getenv("STEM_CPU_THREADS", "2"))))


def obtain_oidc_token():
    request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not request_url or not request_token:
        raise RuntimeError("GitHub Actions OIDC token request is unavailable; check id-token: write permission.")
    separator = "&" if "?" in request_url else "?"
    response = requests.get(request_url + separator + "audience=stem-worker",
                            headers={"Authorization": "Bearer " + request_token}, timeout=30)
    response.raise_for_status()
    token = response.json().get("value")
    if not token:
        raise RuntimeError("GitHub Actions did not return an OIDC identity token.")
    SESSION.headers["Authorization"] = "Bearer " + token
    return token


def api(method, path, **kwargs):
    obtain_oidc_token()
    response = SESSION.request(method, API_BASE + path, timeout=kwargs.pop("timeout", 60), **kwargs)
    response.raise_for_status()
    return response


def safe_track_name(value):
    name = Path(value).stem
    cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name).strip("._")
    return (cleaned or "track")[:100]


def download_input(job, target):
    response = requests.get(job["inputUrl"], stream=True, timeout=(30, 600))
    response.raise_for_status()
    with target.open("wb") as out:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if chunk:
                out.write(chunk)


def extract_tracks(source, job, work):
    tracks = []
    session_assets = work / "session-assets"
    session_assets.mkdir(parents=True, exist_ok=True)
    if job.get("sourceType") != "zip" and source.suffix.lower() != ".zip":
        if source.suffix.lower() not in AUDIO_EXTENSIONS:
            raise ValueError("Unsupported audio format.")
        return [source]
    total = 0
    file_count = 0
    with zipfile.ZipFile(source) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            relative = PurePosixPath(info.filename)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"Unsafe ZIP path rejected: {info.filename[:120]}")
            file_count += 1
            if file_count > MAX_SESSION_FILES:
                raise ValueError(f"ZIP contains more than {MAX_SESSION_FILES} files.")
            total += info.file_size
            if total > MAX_UNPACKED_BYTES:
                raise ValueError("ZIP exceeds the free worker's unpacked-size limit.")
            extension = relative.suffix.lower()
            if extension not in AUDIO_EXTENSIONS and extension not in SESSION_ASSET_EXTENSIONS:
                continue
            if extension in AUDIO_EXTENSIONS:
                if len(tracks) >= MAX_TRACKS:
                    raise ValueError(f"ZIP contains more than {MAX_TRACKS} audio tracks.")
                target = work / "inputs" / (f"{len(tracks):03d}-" + safe_track_name(relative.name) + extension)
            else:
                safe_parts = [safe_track_name(part) for part in relative.parts[:-1]]
                target = session_assets.joinpath(*safe_parts, safe_track_name(relative.name) + extension)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            if extension in AUDIO_EXTENSIONS:
                tracks.append(target)
    if not tracks:
        raise ValueError("ZIP contains no supported audio tracks.")
    retained = [p for p in session_assets.rglob("*") if p.is_file()]
    if retained:
        destination = work / "pack" / "STEM-Studio-Session" / "Source-Session-Assets"
        destination.mkdir(parents=True, exist_ok=True)
        for asset in retained:
            target = destination / asset.relative_to(session_assets)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(asset, target)
    log.info("ZIP session retained %s source project/document assets.", len(retained))
    return tracks


def process_track(track, output_dir, model, output_format, work, index, total):
    shifts = max(1, int(os.getenv("STEM_DEMUCS_SHIFTS", "2")))
    overlap = float(os.getenv("STEM_DEMUCS_OVERLAP", "0.25"))
    command = [
        sys.executable, "-m", "demucs", "--device", "cpu", "-j", "1",
        "--shifts", str(shifts), "--overlap", str(overlap),
        "-n", model, "--out", str(output_dir), str(track)
    ]
    env = os.environ.copy()
    env.update({"OMP_NUM_THREADS": "2", "MKL_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "1"})
    log.info("Processing track %s of %s with %s (shifts=%s): %s", index, total, model, shifts, track.name)
    subprocess.run(command, check=True, timeout=int(os.getenv("STEM_TRACK_TIMEOUT_SECONDS", "14400")), env=env)
    result_dir = output_dir / model / track.stem
    if not result_dir.is_dir():
        raise RuntimeError("Demucs did not create its expected output directory.")

    track_dir = work / "pack" / safe_track_name(track.name)
    track_dir.mkdir(parents=True, exist_ok=True)
    source_info = probe_audio(track)
    source_duration = source_info["duration_seconds"]
    if source_duration <= 0:
        raise RuntimeError(f"Could not read the source duration for {track.name}.")

    stem_reports = []
    missing = []
    for stem in STEMS:
        demucs_wav = result_dir / f"{stem}.wav"
        if not demucs_wav.is_file() or demucs_wav.stat().st_size <= 44:
            missing.append(stem)
            continue

        destination = track_dir / f"{safe_track_name(track.name)}_{stem}.wav"
        # Keep a lossless, timeline-aligned WAV as the Engineering Room master.
        # Use 24-bit PCM where it fits the private-storage object limit; long
        # sessions fall back to 16-bit PCM, then 44.1 kHz 16-bit if necessary.
        encodings = [
            (48000, "pcm_s24le"),
            (48000, "pcm_s16le"),
            (44100, "pcm_s16le"),
        ]
        selected_rate = None
        selected_codec = None
        for sample_rate, codec in encodings:
            subprocess.run([
                "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(demucs_wav),
                "-map", "0:a:0", "-af", f"aresample={sample_rate}:async=1:first_pts=0,apad",
                "-t", f"{source_duration:.6f}", "-ac", "2", "-ar", str(sample_rate),
                "-c:a", codec, str(destination)
            ], check=True, timeout=3600)
            if destination.is_file() and destination.stat().st_size <= 47 * 1024 * 1024:
                selected_rate, selected_codec = sample_rate, codec
                break
        if selected_rate is None:
            raise RuntimeError(f"The aligned WAV for {stem} on {track.name} exceeds the safe private-storage size limit.")
        if destination.stat().st_size <= 44:
            raise RuntimeError(f"The exported {stem} WAV is empty for {track.name}.")

        if output_format == "mp3":
            mp3_destination = track_dir / f"{safe_track_name(track.name)}_{stem}.mp3"
            subprocess.run([
                "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(destination),
                "-map", "0:a:0", "-codec:a", "libmp3lame", "-b:a", "320k",
                str(mp3_destination)
            ], check=True, timeout=3600)
            if not mp3_destination.is_file() or mp3_destination.stat().st_size <= 44:
                raise RuntimeError(f"The MP3 preview for {stem} on {track.name} is empty.")

        metrics = inspect_stem(track, destination, stem, track.name)
        metrics["export_codec"] = selected_codec
        metrics["export_size_bytes"] = destination.stat().st_size
        stem_reports.append(metrics)
        log.info("Stem QC %s / %s: status=%s rms=%s dBFS gaps=%s",
                 track.name, stem, metrics["status"], metrics["rms_dbfs"],
                 len(metrics["possible_dropout_regions"]))

    if missing or len(stem_reports) != len(STEMS):
        raise RuntimeError(
            f"Demucs did not return all six usable stems for {track.name}; missing: "
            + (", ".join(missing) if missing else "one or more exports failed")
        )
    return stem_reports



VOCAL_LAYER_MODELS = {
    "dereverb": "UVR-De-Reverb-aufr33-jarredou.pth",
    "lead_backing": "UVR_MDXNET_KARA_2.onnx",
}
VOCAL_LAYER_STEMS = ("vocals_dry", "vocals_reverb", "lead_vocals", "backing_vocals")


VOCAL_LAYER_MODEL_SHA256 = {
    "UVR-De-Reverb-aufr33-jarredou.pth": "fff726b0adf09f2eadc2151645557db81e1a01fe15d91f9bbbfa9b50a007f1fd",
    "UVR_MDXNET_KARA_2.onnx": "bf32e15105a09c0f7dddd2b67346146334d6f3ecb399ed7638eba2ab07cbf5f4",
}


def verify_vocal_model(model_dir, model_filename):
    expected = VOCAL_LAYER_MODEL_SHA256[model_filename]
    matches = list(model_dir.rglob(model_filename))
    if not matches:
        raise RuntimeError(f"Vocal model {model_filename} was not found in the configured model cache.")
    digest = hashlib.sha256()
    with matches[0].open("rb") as model_file:
        for chunk in iter(lambda: model_file.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != expected:
        raise RuntimeError(f"Vocal model checksum mismatch for {model_filename}; refusing unverified weights.")
    log.info("Verified vocal model %s SHA-256 %s", model_filename, actual)


def _resolve_separator_output(value, output_dir):
    path = Path(value)
    if not path.is_absolute():
        path = output_dir / path
    if not path.is_file() or path.stat().st_size <= 44:
        raise RuntimeError(f"Vocal separator returned a missing or empty file: {path.name}")
    return path


def process_vocal_layers(vocal_path, track, track_dir, source_duration, output_format):
    """Add dry/reverb and lead/backing layers without modifying Demucs' six stems."""
    from audio_separator.separator import Separator

    # Keep model intermediates outside pack/ so the customer ZIP contains
    # only the six primary stems, the four final vocal layers and source assets.
    output_dir = track_dir.parent.parent / "vocal-layer-models" / track_dir.name
    output_dir.mkdir(parents=True, exist_ok=True)
    model_dir = Path(os.getenv("AUDIO_SEPARATOR_MODEL_DIR", "/tmp/audio-separator-models")).expanduser()
    model_dir.mkdir(parents=True, exist_ok=True)
    separator = Separator(
        output_dir=str(output_dir),
        output_format="WAV",
        sample_rate=44100,
        model_file_dir=str(model_dir),
    )

    # Stage one separates the combined vocal stem into a dry vocal reference
    # and its reverb/residual return. The original Demucs vocals.wav remains untouched.
    separator.load_model(model_filename=VOCAL_LAYER_MODELS["dereverb"])
    verify_vocal_model(model_dir, VOCAL_LAYER_MODELS["dereverb"])
    raw_dry, raw_reverb = separator.separate(str(vocal_path))
    dry_path, reverb_path = resolve_vocal_pair(
        [_resolve_separator_output(x, output_dir) for x in (raw_dry, raw_reverb)],
        "dry", "reverb"
    )

    # Stage two splits the dry vocal into backing and lead performances.
    separator.load_model(model_filename=VOCAL_LAYER_MODELS["lead_backing"])
    verify_vocal_model(model_dir, VOCAL_LAYER_MODELS["lead_backing"])
    raw_backing, raw_lead = separator.separate(str(dry_path))
    backing_path, lead_path = resolve_vocal_pair(
        [_resolve_separator_output(x, output_dir) for x in (raw_backing, raw_lead)],
        "backing", "lead"
    )

    sources = {
        "vocals_dry": dry_path,
        "vocals_reverb": reverb_path,
        "lead_vocals": lead_path,
        "backing_vocals": backing_path,
    }
    reports = []
    safe_name = safe_track_name(track.name)
    for stem, source in sources.items():
        destination = track_dir / f"{safe_name}_{stem}.wav"
        # Keep each layer sample-aligned to the source track. Prefer 48 kHz
        # 24-bit PCM like the six primary stems; fall back only when the private
        # 50 MiB object cap requires it for longer recordings.
        encodings = [
            (48000, "pcm_s24le"),
            (48000, "pcm_s16le"),
            (44100, "pcm_s16le"),
            (32000, "pcm_s16le"),
            (24000, "pcm_s16le"),
            (22050, "pcm_s16le"),
            (16000, "pcm_s16le"),
            (12000, "pcm_s16le"),
            (8000, "pcm_s16le"),
        ]
        selected_rate = None
        selected_codec = None
        for sample_rate, codec in encodings:
            subprocess.run([
                "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(source),
                "-map", "0:a:0", "-af", f"aresample={sample_rate}:async=1:first_pts=0,apad",
                "-t", f"{source_duration:.6f}", "-ac", "2", "-ar", str(sample_rate),
                "-c:a", codec, str(destination)
            ], check=True, timeout=3600)
            if destination.is_file() and 44 < destination.stat().st_size <= 47 * 1024 * 1024:
                selected_rate, selected_codec = sample_rate, codec
                break
        if selected_rate is None:
            raise RuntimeError(f"Could not export {stem} within the private 50 MiB storage limit.")
        report = inspect_stem(
            vocal_path, destination, stem, track.name,
            check_source_activity=(stem != "vocals_reverb"),
        )
        report["export_codec"] = selected_codec
        report["export_size_bytes"] = destination.stat().st_size
        report["role"] = {
            "lead_vocals": "lead",
            "backing_vocals": "backing",
            "vocals_dry": "full",
            "vocals_reverb": "full",
        }[stem]
        report["sample_rate_hz"] = selected_rate
        report["alignment"] = "source-start; duration-locked"
        report["file_name"] = destination.name
        reports.append(report)
        log.info("Vocal layer QC %s / %s: %s", track.name, stem, report["status"])
    return reports

def make_archive(work):
    archive_path = work / "STEM-results.zip"
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
        for item in sorted((work / "pack").rglob("*")):
            if item.is_file():
                archive.write(item, item.relative_to(work / "pack").as_posix())
    if archive_path.stat().st_size == 0:
        raise RuntimeError("The result archive is empty.")
    # Re-open the completed archive and read every member to verify its CRC
    # before uploading it as the downloadable result.
    with zipfile.ZipFile(archive_path, "r") as check:
        bad_member = check.testzip()
        if bad_member is not None:
            raise RuntimeError(f"ZIP integrity check failed for {bad_member}.")
        members = check.namelist()
        if not members:
            raise RuntimeError("The result archive contains no files.")
    log.info("ZIP integrity check passed: %s members, %s bytes", len(members), archive_path.stat().st_size)
    return archive_path


def upload_tus(upload, file_path):
    base = os.environ.get("STEM_STORAGE_URL", os.environ["STEM_SUPABASE_URL"]).rstrip("/")
    anon = os.environ["STEM_SUPABASE_ANON_KEY"]
    endpoint = base + "/storage/v1/upload/resumable"
    metadata = {
        "bucketName": upload["bucket"],
        "objectName": upload["path"],
        "contentType": upload.get("contentType") or "application/octet-stream",
        "cacheControl": "3600",
    }
    encoded = ",".join(
        key + " " + __import__("base64").b64encode(value.encode()).decode()
        for key, value in metadata.items()
    )
    size = Path(file_path).stat().st_size
    headers = {
        "Tus-Resumable": "1.0.0",
        "Upload-Length": str(size),
        "Upload-Metadata": encoded,
        # Supabase Storage's TUS endpoint validates the media type on the
        # creation request as well as on each PATCH. The POST carries no
        # payload; the actual bytes are sent below as offset+octet-stream.
        "Content-Type": "application/offset+octet-stream",
        "Authorization": "Bearer " + upload["accessToken"],
        "apikey": anon,
    }
    # Create the resumable upload with explicit TUS media type. Requests
    # otherwise omits Content-Type for an empty POST, which Storage rejects
    # with HTTP 415 Unsupported Media Type.
    response = requests.post(endpoint, headers=headers, timeout=(30, 60))
    if not response.ok:
        raise RuntimeError(
            f"Supabase TUS creation failed ({response.status_code}): "
            f"{response.text[:500]}"
        )
    location = response.headers.get("Location")
    if not location:
        raise RuntimeError("Supabase Storage did not return a resumable upload URL.")
    from urllib.parse import urljoin
    target = urljoin(endpoint, location)
    offset = int(response.headers.get("Upload-Offset", "0"))
    chunk_size = 6 * 1024 * 1024
    with open(file_path, "rb") as stream:
        while offset < size:
            stream.seek(offset)
            chunk = stream.read(min(chunk_size, size - offset))
            if not chunk:
                break
            patch_headers = {
                "Tus-Resumable": "1.0.0",
                "Upload-Offset": str(offset),
                "Content-Type": "application/offset+octet-stream",
                "Authorization": "Bearer " + upload["accessToken"],
                "apikey": anon,
            }
            patched = requests.patch(target, headers=patch_headers, data=chunk, timeout=(30, 600))
            patched.raise_for_status()
            offset = int(patched.headers.get("Upload-Offset", offset + len(chunk)))
    if offset != size:
        raise RuntimeError(f"Resumable upload incomplete: {offset} of {size} bytes.")
    return upload["path"]


def upload_result_file(job_id, file_path, content_type):
    path = Path(file_path)
    signed = api("POST", f"/api/worker/jobs/{job_id}/result-upload-url",
                 json={"fileName": path.name, "contentType": content_type}, timeout=30).json()
    upload_tus(signed, path)
    return signed["key"]


def report_failure(job_id, error):
    try:
        api("POST", f"/api/worker/jobs/{job_id}/fail", json={"error": str(error)[:900]}, timeout=30)
    except Exception:
        log.exception("Could not report failure for job %s", job_id)


def handle_studio_engineer_job(job, source, work):
    """Inspect a supplied multitrack ZIP without re-separating its already-separated stems."""
    api("POST", f"/api/worker/jobs/{job['id']}/progress",
        json={"progress": 18, "message": "Safely extracting the production ZIP and inspecting its audio tracks."})
    tracks = extract_tracks(source, job, work)
    if not tracks:
        raise RuntimeError("The ZIP did not contain supported audio tracks.")
    production_type = read_production_type_from_zip(source)
    report = build_studio_session(tracks, work, production_type=production_type)
    report["production_type"] = production_type
    readable = [track for track, asset in zip(tracks, report["assets"]) if asset.get("readable")]
    if not readable:
        raise RuntimeError("No readable audio tracks were found in this ZIP.")
    report["workflow"] = "senior-engineer-post-production-ingest"
    report["processing_mode"] = "inspect-existing-stems"
    report["demucs_reseparation"] = False
    report["source_package"] = job["name"]
    report["quality_gate"]["status"] = "HOLD_FOR_ENGINEER_REVIEW"
    report["quality_gate"]["release_ready"] = False
    report["quality_gate"]["human_signoff_required"] = True
    report["limitations"].append(
        "This ingest mode inspects and prepares supplied stems; it deliberately does not run source separation again."
    )

    handoff = work / "pack" / "STEM-Studio-Session" / "DAW-Handoff"
    handoff.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "1.0",
        "session_name": Path(job["name"]).stem,
        "source_package": job["name"],
        "timeline_origin_seconds": 0,
        "alignment_policy": "All supplied files are imported at timeline zero; preserve embedded silence and verify sync against the reference.",
        "tracks": [
            {
                "file": item["file"],
                "role_hint": item.get("filename_role_hint", "unclassified"),
                "duration_seconds": item.get("duration_seconds"),
                "sample_rate_hz": item.get("sample_rate_hz"),
                "channels": item.get("channels"),
                "readable": item.get("readable", False),
            }
            for item in report["assets"]
        ],
        "fl_studio": {
            "target_version": "21",
            "native_flp_generated": False,
            "reason": "A genuine FL Studio .flp must be authored and validated by FL Studio itself. This CPU worker does not run the proprietary DAW, and no FL Studio-authored template was supplied.",
            "handoff": "This package is prepared for FL Studio 21: import the supplied WAV/audio files at bar 1, use the CSV track map, preserve source alignment, then save the native project from FL Studio 21."
        }
    }
    manifest_path = handoff / "session-manifest.json"
    manifest_path.write_text(__import__("json").dumps(manifest, indent=2), encoding="utf-8")
    map_path = handoff / "FL-Studio-Import-Map.csv"
    import csv
    with map_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Track", "Role hint", "Timeline start (seconds)", "Duration (seconds)", "Sample rate (Hz)", "Channels", "Readable"])
        for item in manifest["tracks"]:
            writer.writerow([item["file"], item["role_hint"], 0, item["duration_seconds"] or "", item["sample_rate_hz"] or "", item["channels"] or "", item["readable"]])
    guide_path = handoff / "FL-Studio-Project-Preparation.txt"
    guide_path.write_text(
        "STEM SENIOR ENGINEER — FL STUDIO 21 HANDOFF\\n\\n"
        "The supplied ZIP was extracted and its audio tracks inspected. Existing stems were not separated again.\\n"
        "Import the original stem files into FL Studio 21 at bar 1 / timeline zero, retain their source start positions, "
        "and use the CSV map to assign track names and roles. Route each clip to a dedicated Mixer insert as required.\\n\\n"
        "This package does not contain a fabricated .flp file. A native FL Studio 21 project must be created and saved "
        "by FL Studio 21, then returned to STEM with the processed lead vocal and final mix.\\n",
        encoding="utf-8"
    )
    qc_dir = work / "pack" / "STEM-Studio-Session" / "Quality-Control"
    qc_dir.mkdir(parents=True, exist_ok=True)
    action_plan = report.get("engineering_action_plan") or build_engineering_action_plan(report.get("assets", []))
    report["engineering_action_plan"] = action_plan
    report["timeline_alignment"] = action_plan.get("timeline_alignment")
    plan_path = qc_dir / "engineering-action-plan.json"
    plan_path.write_text(__import__("json").dumps(action_plan, indent=2), encoding="utf-8")
    report_path = qc_dir / "studio-session-report.json"
    report_path.write_text(__import__("json").dumps(report, indent=2), encoding="utf-8")

    api("POST", f"/api/worker/jobs/{job['id']}/progress",
        json={"progress": 78, "message": "Senior Engineer inspection complete. Preparing the DAW handoff and quality report."})
    archive_path = make_archive(work)
    archive_key = ""
    if archive_path.stat().st_size <= 45 * 1024 * 1024:
        archive_key = upload_result_file(job["id"], archive_path, "application/zip")

    files = []
    for path, stem, content_type in [
        (report_path, "studio_report", "application/json"),
        (plan_path, "engineering_action_plan", "application/json"),
        (manifest_path, "session_manifest", "application/json"),
        (map_path, "fl_studio_import_map", "text/csv"),
        (guide_path, "engineer_guide", "text/plain"),
    ]:
        key = upload_result_file(job["id"], path, content_type)
        files.append({
            "track": "Senior Engineer",
            "stem": stem,
            "fileName": path.name,
            "key": key,
            "sizeBytes": path.stat().st_size,
            "contentType": content_type,
        })
    api("POST", f"/api/worker/jobs/{job['id']}/complete", json={
        "archiveKey": archive_key,
        "files": files,
        "model": "session-inspection",
        "outputFormat": "wav",
        "processor": "studio-engineer",
        "studioReport": report,
    }, timeout=60)
    log.info("Senior Engineer ZIP ingest complete: %s tracks; %s review items; no Demucs re-separation.",
             len(readable), len(report.get("rework_queue", [])))


def handle_job(job):
    job_id = job["id"]
    with tempfile.TemporaryDirectory(prefix="stem-github-actions-") as temp:
        work = Path(temp)
        source = work / (safe_track_name(job["name"]) + (Path(job["name"]).suffix.lower() or ".audio"))
        download_input(job, source)
        if job.get("processor") == "studio-engineer":
            handle_studio_engineer_job(job, source, work)
            return
        api("POST", f"/api/worker/jobs/{job_id}/progress", json={"progress": 15, "message": "Audio downloaded. Preparing tracks for CPU separation."})
        tracks = extract_tracks(source, job, work)
        api("POST", f"/api/worker/jobs/{job_id}/progress", json={"progress": 18, "message": "Inspecting session assets, vocal roles and engineering risks."})
        studio_report = build_studio_session(tracks, work)
        log.info("Studio inspection complete: %s assets; %s processable; %s vocal candidates; gate=%s", studio_report["asset_count"], studio_report["processable_asset_count"], len(studio_report["vocal_assets"]), studio_report["quality_gate"]["status"])
        tracks = [track for track, asset in zip(tracks, studio_report["assets"]) if asset["readable"]]
        if not tracks:
            raise RuntimeError("No readable audio tracks were found. See the studio-session QC report in the job logs.")
        output_dir = work / "demucs-output"
        output_dir.mkdir()
        model = job.get("model") or MODEL_DEFAULT
        output_format = "mp3" if job.get("outputFormat") == "mp3" else "wav"
        stem_qc_results = []
        vocal_layer_results = []
        vocal_layer_failures = []
        for index, track in enumerate(tracks, start=1):
            progress = 20 + int((index - 1) / max(1, len(tracks)) * 50)
            api("POST", f"/api/worker/jobs/{job_id}/progress", json={"progress": progress, "message": f"Separating and engineering-checking track {index} of {len(tracks)}."})
            track_stems = process_track(track, output_dir, model, output_format, work, index, len(tracks))
            stem_qc_results.extend(track_stems)

            # Run the specialist vocal pass only when the original Demucs vocal
            # stem contains a usable signal. A failure here must never discard
            # the six already-created and validated primary stems.
            vocal_qc = next((item for item in track_stems if item.get("stem") == "vocals"), None)
            vocal_file = work / "pack" / safe_track_name(track.name) / f"{safe_track_name(track.name)}_vocals.wav"
            if vocal_file.is_file() and vocal_qc and float(vocal_qc.get("rms_dbfs", -120)) > -72:
                try:
                    api("POST", f"/api/worker/jobs/{job_id}/progress", json={"progress": 72, "message": f"Extracting lead, backing, dry and reverb vocal layers from track {index} of {len(tracks)}."})
                    vocal_layer_results.extend(process_vocal_layers(
                        vocal_file, track, vocal_file.parent, probe_audio(track)["duration_seconds"], output_format
                    ))
                except Exception as exc:
                    # Do not expose a misleading partial layer set if one of the
                    # four exports or its QC check fails.
                    for layer_stem in VOCAL_LAYER_STEMS:
                        partial = vocal_file.parent / f"{safe_track_name(track.name)}_{layer_stem}.wav"
                        if partial.exists():
                            partial.unlink()
                    log.exception("Specialist vocal extraction failed for %s; retaining all six primary stems.", track.name)
                    vocal_layer_failures.append({"track": track.name, "status": "FAILED", "reason": str(exc)[:500]})
            else:
                vocal_layer_failures.append({
                    "track": track.name,
                    "status": "SKIPPED",
                    "reason": "The Demucs vocal stem was missing or did not contain enough signal for a reliable second-stage pass."
                })

        # Attach per-stem signal diagnostics to the same report consumed by the
        # Separation page and Engineering Room. Possible dropouts are never
        # silently filled; every issue is visible in the engineer rework queue.
        stem_issues = []
        for item in stem_qc_results:
            for flag in item.get("flags", []):
                stem_issues.append({
                    "file": f"{item['track']} — {item['stem']}",
                    "severity": flag.get("severity", "review"),
                    "issue": flag.get("issue", "Stem quality check"),
                    "action": flag.get("action", "Audition this stem against the original."),
                    "regions": flag.get("regions", []),
                })
        studio_report["vocal_layers"] = {
            "schema_version": "1.0",
            "model_pipeline": list(VOCAL_LAYER_MODELS.values()),
            "status": ("PARTIAL" if vocal_layer_failures else "COMPLETED") if vocal_layer_results else ("SKIPPED" if vocal_layer_failures else "NOT_RUN"),
            "layer_count": len(vocal_layer_results),
            "layers": vocal_layer_results,
            "unavailable_tracks": vocal_layer_failures,
            "limitations": [
                "Lead/backing, dry/reverb separation is model-estimated and may contain bleed or artifacts.",
                "These are additional alternatives derived from the combined Demucs vocal stem; the original vocals stem is preserved.",
                "The dry/reverb and lead/backing outputs are alternate decompositions and should not all be summed together by default."
            ]
        }
        studio_report["stem_qc"] = {
            "schema_version": "1.0",
            "automatic_checks_complete": True,
            "analysis_rate_hz": 11025,
            "stem_count": len(stem_qc_results),
            "pass_count": sum(1 for item in stem_qc_results if item["status"] == "PASS"),
            "review_count": sum(1 for item in stem_qc_results if item["status"] != "PASS"),
            "stems": stem_qc_results,
            "limitations": [
                "A possible dropout is a signal-level warning, not proof that an instrument should be present in that section.",
                "AI separation cannot recover a performance or instrument that is absent from the source.",
                "Automatic analysis cannot certify phase, musical quality, intelligibility or artistic balance."
            ]
        }
        studio_report.setdefault("rework_queue", []).extend(stem_issues)
        qc_dir = work / "pack" / "STEM-Studio-Session" / "Quality-Control"
        qc_dir.mkdir(parents=True, exist_ok=True)
        (qc_dir / "separated-stem-qc.json").write_text(
            __import__("json").dumps(studio_report["stem_qc"], indent=2), encoding="utf-8"
        )
        # Keep the canonical session report inside the downloadable ZIP in sync
        # with the QC object sent to the API result manifest.
        (qc_dir / "studio-session-report.json").write_text(
            __import__("json").dumps(studio_report, indent=2), encoding="utf-8"
        )
        qc_lines = [
            "SEPARATED STEM SIGNAL CHECK",
            f"Stems checked: {len(stem_qc_results)}",
            f"Passed: {studio_report['stem_qc']['pass_count']}",
            f"Needs review: {studio_report['stem_qc']['review_count']}",
            "",
        ]
        for item in stem_qc_results:
            qc_lines.append(
                f"{item['track']} / {item['stem']}: {item['status']} | "
                f"RMS {item['rms_dbfs']} dBFS | peak {item['sample_peak_dbfs']} dBFS | "
                f"near-silence {item['near_silence_percent']}% | "
                f"possible gaps {len(item['possible_dropout_regions'])}"
            )
            for flag in item.get("flags", []):
                qc_lines.append(f"  - {flag['severity'].upper()}: {flag['issue']} — {flag['action']}")
        (qc_dir / "separated-stem-qc.txt").write_text("\n".join(qc_lines) + "\n", encoding="utf-8")

        write_mixdown_handoff(tracks, work, model, output_format)
        api("POST", f"/api/worker/jobs/{job_id}/progress", json={"progress": 82, "message": "Separation finished. DAW handoff manifest and engineering reports prepared."})
        archive_path = make_archive(work)
        archive_key = ""
        # Supabase Free enforces a 50 MB maximum object size. Large result packs
        # are assembled in the user's browser from the individually stored stems.
        if archive_path.stat().st_size <= 45 * 1024 * 1024:
            archive_key = upload_result_file(job_id, archive_path, "application/zip")
        else:
            log.info("Result ZIP exceeds the safe single-object size; individual stems will be packaged by the browser.")
        manifest_files = []
        for stem_file in sorted((work / "pack").rglob("*")):
            if not stem_file.is_file() or stem_file.suffix.lower() not in {".wav", ".mp3"}:
                continue
            stem_basename = stem_file.stem.lower()
            stem_name = next(
                (name for name in VOCAL_LAYER_STEMS if stem_basename.endswith("_" + name)),
                stem_basename.rsplit("_", 1)[-1]
            )
            if stem_name not in STEMS and stem_name not in VOCAL_LAYER_STEMS:
                continue
            content_type = "audio/mpeg" if stem_file.suffix.lower() == ".mp3" else "audio/wav"
            object_key = upload_result_file(job_id, stem_file, content_type)
            role = {
                "lead_vocals": "lead",
                "backing_vocals": "backing",
                "vocals_dry": "full",
                "vocals_reverb": "full",
            }.get(stem_name)
            manifest_files.append({
                "track": stem_file.parent.name,
                "stem": stem_name,
                "role": role,
                "category": "vocals" if stem_name in VOCAL_LAYER_STEMS else None,
                "alignment": "source-start; duration-locked" if stem_name in VOCAL_LAYER_STEMS else "source-start; duration-locked",
                "fileName": stem_file.name,
                "key": object_key,
                "sizeBytes": stem_file.stat().st_size,
                "contentType": content_type,
            })
        api("POST", f"/api/worker/jobs/{job_id}/complete", json={
            "archiveKey": archive_key,
            "files": manifest_files,
            "model": model,
            "outputFormat": output_format,
            "studioReport": studio_report,
        }, timeout=60)
        log.info("Job %s completed: %s tracks, %s stem assets", job_id, len(tracks), len(manifest_files))


def heartbeat_loop():
    while True:
        try:
            api("POST", "/api/worker/heartbeat", timeout=20)
        except Exception:
            log.warning("Worker heartbeat failed; will retry.")
        time.sleep(30)


def claim_next_job():
    obtain_oidc_token()
    attempts = max(1, int(os.getenv("STEM_API_CLAIM_RETRIES", "5")))
    for attempt in range(1, attempts + 1):
        try:
            return SESSION.get(API_BASE + "/api/worker/jobs/next", timeout=(15, 180))
        except requests.RequestException:
            log.exception("STEM API claim attempt %s/%s failed.", attempt, attempts)
            if attempt == attempts:
                return None
            time.sleep(min(15 * attempt, 60))
    return None


def main():
    if not API_BASE.startswith("https://") and not API_BASE.startswith("http://127.0.0.1"):
        raise SystemExit("STEM_API_BASE must be an HTTPS URL.")
    obtain_oidc_token()
    log.info("STEM worker authenticated to the Supabase API; private Storage uploads use short-lived Auth sessions.")
    # Register the worker on every scheduled poll, even when the queue is empty.
    # Without this startup heartbeat, the health endpoint incorrectly reports an
    # idle-but-healthy scheduled worker as offline.
    try:
        api("POST", "/api/worker/heartbeat", timeout=20)
        log.info("STEM worker heartbeat registered.")
    except Exception:
        log.warning("Initial STEM worker heartbeat failed; job claiming will still be attempted.")
    one_shot = os.getenv("STEM_ONESHOT", "0").lower() in {"1", "true", "yes"}
    if one_shot:
        max_jobs = max(1, int(os.getenv("STEM_MAX_JOBS_PER_RUN", "3")))
        log.info("STEM GitHub Actions CPU worker started in one-shot mode; model=%s threads=%s max_jobs=%s", MODEL_DEFAULT, torch.get_num_threads(), max_jobs)
        for _ in range(max_jobs):
            try:
                response = claim_next_job()
                if response is None:
                    log.error("STEM API unavailable after all claim retries; failing this runner so the outage is visible in GitHub Actions.")
                    raise SystemExit("STEM API claim failed after all retries; queued jobs were left untouched.")
                if response.status_code == 204:
                    log.info("No queued STEM jobs. Exiting successfully.")
                    break
                response.raise_for_status()
                job = response.json()
                threading.Thread(target=heartbeat_loop, daemon=True, name="stem-heartbeat").start()
                try:
                    handle_job(job)
                except Exception as exc:
                    log.exception("Job %s failed", job.get("id"))
                    report_failure(job.get("id"), exc)
            except requests.RequestException:
                log.exception("Could not reach STEM API; ending this runner attempt.")
                raise
            except Exception:
                log.exception("Unexpected worker error; ending this runner attempt.")
                raise
        log.info("STEM GitHub Actions CPU runner finished.")
        return

    threading.Thread(target=heartbeat_loop, daemon=True, name="stem-heartbeat").start()
    log.info("STEM GitHub Actions CPU worker started in continuous mode; model=%s threads=%s", MODEL_DEFAULT, torch.get_num_threads())
    while True:
        try:
            response = claim_next_job()
            if response is None:
                time.sleep(POLL_SECONDS)
                continue
            if response.status_code == 204:
                time.sleep(POLL_SECONDS)
                continue
            response.raise_for_status()
            job = response.json()
            try:
                handle_job(job)
            except Exception as exc:
                log.exception("Job %s failed", job.get("id"))
                report_failure(job.get("id"), exc)
        except requests.RequestException:
            log.exception("Could not reach STEM API; retrying")
            time.sleep(max(POLL_SECONDS, 15))
        except Exception:
            log.exception("Unexpected worker loop error")
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
