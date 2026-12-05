# STEM CPU Audio Worker

The STEM frontend is hosted on GitHub Pages. The existing Supabase project provides the API, private object storage, authentication records, and job queue. Audio processing runs on temporary GitHub-hosted CPU runners; there is no Render service or always-on VM in this workflow.

## Production flow

1. The STEM website authenticates the user and requests a private signed upload URL from the Supabase Edge Function `stem-api`.
2. The browser uploads the original audio directly to the private `stem-audio-private` bucket using the signed URL.
3. The website confirms the upload with `stem-api`; the API marks the job queued in `stem_jobs`.
4. The GitHub Actions worker claims queued jobs using a GitHub OIDC identity. The Edge Function validates the issuer, audience, repository, owner, `main` ref, and exact worker workflow.
5. The worker downloads the source through a short-lived signed URL, runs Demucs, creates the specialist vocal estimates, performs signal-integrity checks, and uploads result files to private storage.
6. The API records the result manifest and signed download links. The Engineering Room imports each output as its own editable track.

## Processing outputs

The original six Demucs stems remain unchanged:

- Vocals
- Drums
- Bass
- Guitar
- Piano
- Other

The specialist vocal pass adds four separate estimates when the source contains usable vocals:

- Lead Vocals
- Backing Vocals
- Dry Vocal Layer
- Vocal Reverb Residual

The specialist outputs are model estimates, not guaranteed isolated singers or perfectly clean subgroups. Backing content may contain harmonies, doubles, ad-libs, and residual leakage. Dry and reverb-residual outputs are alternative versions; do not sum every vocal variant together by default.

## Runner and security

- Workflow: `.github/workflows/stem-free-cpu-worker.yml`
- Trigger: push to worker code, manual dispatch, and a five-minute scheduled queue poll.
- Runner: temporary GitHub-hosted Ubuntu CPU runner.
- Worker authentication: GitHub Actions OIDC with audience `stem-worker`; no shared static worker token is used.
- API: Supabase Edge Function `stem-api`.
- Private storage bucket: `stem-audio-private`.
- Job table: `public.stem_jobs`.
- Worker heartbeat: `public.stem_worker_heartbeats`.
- Worker timeout: 350 minutes per GitHub Actions run.

A push to a worker path or a manual workflow dispatch also starts a queue-drain run. The production upload API currently reports that its optional dispatch secret is absent, so this operational trigger is being used to validate queued uploads while that secret is configured.

The API can dispatch the worker immediately when its optional Edge Function secret `GITHUB_WORKFLOW_TOKEN` is configured with a GitHub token that has Actions write access to `demtaiwo1-eng/Stem`. If that secret is absent, the API still accepts the upload and leaves it queued for the scheduled five-minute worker poll. The current production API reports `missing_dispatch_secret`, so immediate dispatch is not configured; scheduled processing is the fallback.

## Model files and licensing

Model weights are downloaded into the runner cache and checked against pinned SHA-256 values before use. The selected public mirrors identify the UVR De-Reverb and UVR-MDX-NET Karaoke 2 model files as MIT-licensed. Confirm the original model authors' provenance and terms before commercial distribution; a mirror label alone is not a legal determination.

## Operations

- Check the Supabase Edge Function health route: `/health`.
- Check recent worker activity in `public.stem_worker_heartbeats`.
- Check job status in `public.stem_jobs`.
- A completed job should contain six original stems plus up to four specialist vocal estimates.
- The end-to-end browser/API test is `tests/stem_real_audio_upload.py` in the frontend repository. It uses a short public-domain vocal recording, verifies downloads and Engineering Room import, and removes its own completed test job.
