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

from studio_session import build_studio_session, write_mixdown_handoff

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
    command = [
        sys.executable, "-m", "demucs", "--device", "cpu", "-j", "1",
        "-n", model, "--out", str(output_dir), str(track)
    ]
    env = os.environ.copy()
    env.update({"OMP_NUM_THREADS": "2", "MKL_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "1"})
    log.info("Processing track %s of %s: %s", index, total, track.name)
    subprocess.run(command, check=True, timeout=int(os.getenv("STEM_TRACK_TIMEOUT_SECONDS", "14400")), env=env)
    result_dir = output_dir / model / track.stem
    if not result_dir.is_dir():
        raise RuntimeError("Demucs did not create its expected output directory.")
    track_dir = work / "pack" / safe_track_name(track.name)
    track_dir.mkdir(parents=True, exist_ok=True)
    found = 0
    missing = []
    for stem in STEMS:
        wav = result_dir / f"{stem}.wav"
        if not wav.is_file() or wav.stat().st_size <= 44:
            missing.append(stem)
            continue
        # Confirm every expected source file is a readable, non-empty audio stream.
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(wav)],
            check=True, capture_output=True, text=True, timeout=120
        )
        try:
            duration = float(probe.stdout.strip())
        except ValueError as exc:
            raise RuntimeError(f"Demucs produced an unreadable {stem} stem for {track.name}.") from exc
        if duration <= 0:
            raise RuntimeError(f"Demucs produced an empty {stem} stem for {track.name}.")
        destination = track_dir / f"{safe_track_name(track.name)}_{stem}.{output_format}"
        if output_format == "wav":
            shutil.copy2(wav, destination)
        else:
            subprocess.run(
                ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(wav),
                 "-codec:a", "libmp3lame", "-q:a", "2", str(destination)],
                check=True, timeout=3600
            )
        if not destination.is_file() or destination.stat().st_size <= 44:
            raise RuntimeError(f"The exported {stem} stem is empty for {track.name}.")
        found += 1
    if missing or found != len(STEMS):
        raise RuntimeError(
            f"Demucs did not return all six stems for {track.name}; missing: "
            + (", ".join(missing) if missing else "unknown output")
        )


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
    }
    encoded = ",".join(
        key + " " + __import__("base64").b64encode(value.encode()).decode()
        for key, value in metadata.items()
    )
    size = Path(file_path).stat().st_size
    chunk_size = 6 * 1024 * 1024
    with open(file_path, "rb") as stream:
        first_chunk = stream.read(min(chunk_size, size))
        headers = {
            "Tus-Resumable": "1.0.0",
            "Upload-Length": str(size),
            "Upload-Metadata": encoded,
            "Content-Type": "application/offset+octet-stream",
            "Authorization": "Bearer " + upload["accessToken"],
            "apikey": anon,
        }
        response = requests.post(endpoint, headers=headers, data=first_chunk, timeout=(30, 600))
        response.raise_for_status()
        location = response.headers.get("Location")
        if not location:
            raise RuntimeError("Supabase Storage did not return a resumable upload URL.")
        from urllib.parse import urljoin
        target = urljoin(endpoint, location)
        offset = int(response.headers.get("Upload-Offset", len(first_chunk)))
        while offset < size:
            chunk = stream.read(chunk_size)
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


def handle_job(job):
    job_id = job["id"]
    with tempfile.TemporaryDirectory(prefix="stem-github-actions-") as temp:
        work = Path(temp)
        source = work / (safe_track_name(job["name"]) + (Path(job["name"]).suffix.lower() or ".audio"))
        download_input(job, source)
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
        for index, track in enumerate(tracks, start=1):
            progress = 20 + int((index - 1) / max(1, len(tracks)) * 55)
            api("POST", f"/api/worker/jobs/{job_id}/progress", json={"progress": progress, "message": f"Separating track {index} of {len(tracks)} with CPU Demucs."})
            process_track(track, output_dir, model, output_format, work, index, len(tracks))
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
            stem_name = stem_file.stem.rsplit("_", 1)[-1].lower()
            if stem_name not in STEMS:
                continue
            content_type = "audio/mpeg" if stem_file.suffix.lower() == ".mp3" else "audio/wav"
            object_key = upload_result_file(job_id, stem_file, content_type)
            manifest_files.append({
                "track": stem_file.parent.name,
                "stem": stem_name,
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
    one_shot = os.getenv("STEM_ONESHOT", "0").lower() in {"1", "true", "yes"}
    if one_shot:
        max_jobs = max(1, int(os.getenv("STEM_MAX_JOBS_PER_RUN", "3")))
        log.info("STEM GitHub Actions CPU worker started in one-shot mode; model=%s threads=%s max_jobs=%s", MODEL_DEFAULT, torch.get_num_threads(), max_jobs)
        for _ in range(max_jobs):
            try:
                response = claim_next_job()
                if response is None:
                    log.warning("STEM API unavailable after retries; leaving queued jobs for the next scheduled run.")
                    break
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
