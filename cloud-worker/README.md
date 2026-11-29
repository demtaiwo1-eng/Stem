# STEM GitHub Actions CPU Worker

STEM now uses an on-demand GitHub-hosted CPU runner for open-source Demucs separation. No Google Cloud VM, Google Cloud billing account, GPU, or always-on server is required.

## Architecture

1. The STEM website uploads audio to the existing Render API.
2. Render stores the original upload and queued job in the existing Neon-backed private storage.
3. Every five minutes, the GitHub Actions workflow starts a temporary Ubuntu CPU runner, checks for queued jobs, downloads audio through a short-lived signed URL, and runs Demucs.
4. The worker uploads the result archive through the authenticated Render worker API.
5. Render stores the stems in the existing private bucket; the customer previews and downloads them from STEM.

Existing Render, Neon database, object storage, job history, and customer UI are retained. The worker does not receive Neon credentials.

## Free-runner behavior and limits

- The workflow uses GitHub-hosted `ubuntu-latest` CPU runners and processes up to three queued jobs per run.
- The repository is public. GitHub documents standard `ubuntu-latest` runners in public repositories as free and unlimited; GitHub still applies platform concurrency and workflow limits. See [GitHub Actions billing and usage](https://docs.github.com/en/actions/concepts/billing-and-usage).
- The queue is checked every five minutes. Scheduled starts can occasionally be delayed by GitHub, so this is not a guaranteed real-time service.
- Jobs can wait in the queue if Actions are disabled, GitHub delays a scheduled run, or a workflow is already running.
- This is a free-tier prototype/low-volume processing design, not an unlimited production compute service. Demucs CPU processing can be slow, especially for long audio and ZIP batches.
- Workflow timeout is 350 minutes. Each individual track has a 4-hour processing timeout.
- No Google Cloud resources are created and no Google Cloud billing is enabled by this workflow.

## One-time secrets

Create one random worker token privately. In Google Cloud Shell or another trusted terminal, run:

```sh
openssl rand -hex 32
```

Copy the generated value directly into both secret settings below. Never paste it into chat, source code, a GitHub issue, or a commit.

### Render environment variables

Open the Render service `stem-api` → Environment and set:

- `STEM_WORKER_TOKEN`: the generated random token.

### GitHub Actions secret

Open the GitHub repository `demtaiwo1-eng/Stem` → Settings → Secrets and variables → Actions → New repository secret.

Create:

- Name: `STEM_WORKER_TOKEN`
- Value: the exact same random token entered in Render.

The worker workflow refuses to start if this secret is missing or shorter than 32 characters.

## Run and verify

1. Open the repository's **Actions** tab.
2. Select **STEM Free CPU Audio Worker**.
3. Choose **Run workflow** to test the worker manually.
4. Confirm the run completes. If the queue is empty, it should exit successfully after reporting that no jobs are waiting.
5. Upload a short audio file through the STEM website.
6. Confirm the job moves from queued to processing and then completed, and verify the stems can be previewed/downloaded.

Health endpoint: https://stem-api-o0ij.onrender.com/health

The health endpoint reports whether the worker token is configured and whether a runner has recently contacted the API. A runner is not permanently online; the website can still accept jobs while the runner is idle because jobs are queued for the next run.

## Worker configuration

- API: `https://stem-api-o0ij.onrender.com`
- Model: `htdemucs_6s`
- CPU threads: 2
- Runner: GitHub-hosted Ubuntu
- Job queue and private object storage: existing Neon-backed service
- Worker authentication: shared `STEM_WORKER_TOKEN` stored only in Render and GitHub Actions secrets

## Troubleshooting

- **Workflow says STEM_WORKER_TOKEN is missing:** add the same secret to the repository's Actions secrets and Render environment.
- **Uploads are accepted but remain queued:** check that GitHub Actions is enabled and the latest five-minute scheduled workflow ran successfully. GitHub may occasionally delay scheduled workflows.
- **A job fails:** inspect the workflow logs. Large files and long tracks may exceed the free runner's time or memory limits.
- **Do not enable Google Cloud billing or create a Compute Engine VM for this setup.**


## Pro studio-session preparation

ZIP uploads now run an additional session-inspection stage before Demucs separation. The worker retains supported DAW reference files (MIDI, PDF, text, JSON/XML/CSV and common project formats), inventories audio with ffprobe, and measures EBU R128 loudness/true-peak diagnostics with ffmpeg. Unsafe paths, excessive archive sizes and excessive file counts are rejected.

When source audio filenames identify vocal content (for example `Lead_Vocal.wav`, `Backing_Vox.wav`, `Choir_Harmony.wav`), the worker creates `STEM-Studio-Session/Vocal-Arrangements/choir-composite-all-vocals.wav` and, when backing/chorus/harmony takes are identified, `chorus-backing-composite.wav`. This is a composite of supplied takes, not newly generated singers or harmonies. It preserves the files' current start positions and does not perform time alignment, pitch correction, tuning, phase correction or creative arrangement. The composite must be auditioned and corrected in a DAW before it is used.

The result pack also includes `Quality-Control/studio-session-report.json` and `studio-session-report.txt`. The report status is always `HOLD_FOR_ENGINEER_REVIEW`; processing success is not final mix approval. Read the root [studio workflow](../docs/PRO_STUDIO_SESSION_WORKFLOW.md) for the required human quality gate.


A `STEM-Studio-Session/mixdown-handoff.json` and CSV list all generated stems for DAW import. The `Quality-Control/rework-queue.json` file records automatic warnings and suggested checks. These are handoff/review artifacts only; no final stereo mix or master is rendered.