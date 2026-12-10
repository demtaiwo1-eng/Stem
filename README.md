# STEM Audio Workbench

STEM is a browser-based audio source-separation and Engineering Room workbench. The production interface is hosted at https://demtaiwo1-eng.github.io/. The active API, account data, project metadata and private audio storage are on Supabase project `eixzrtqqosbyyxxbpvjp`. Audio separation runs on the open-source Demucs CPU worker in GitHub Actions.

## Production architecture

- GitHub Pages serves the landing page, audio separation workspace and Engineering Room.
- Supabase Edge Function `stem-api` handles login, project access, signed uploads, job state, private downloads and worker authentication.
- Supabase Postgres stores STEM accounts, sessions, jobs, projects, assets and worker heartbeats.
- Supabase Storage bucket `stem-audio-private` remains private; the API issues short-lived signed upload/download access.
- GitHub Actions runs the free CPU Demucs worker. It authenticates to the API using GitHub OIDC; no long-lived worker service-role key is placed in the runner.
- A five-minute scheduled worker poll recovers queued jobs if immediate GitHub dispatch is unavailable. A successful run only proves the worker ran; a job is complete only when its database record and result manifest say `completed`.

The live processing path does not depend on Render, Neon or FAL. Legacy Node/Neon files are retained for historical compatibility and are not the production API path.

## Run the free local processor on Windows

1. Download the repository ZIP from GitHub and extract it.
2. Open the local-worker folder.
3. Double-click Start-STEM-Processor.bat.
4. On first run, the launcher installs open-source Demucs and its dependencies. This downloads PyTorch and audio-processing packages and can require several gigabytes of free disk space.
5. Keep the processor window open. Open STEM and refresh. The status should say the local processor is connected.
6. Upload a song or ZIP package and choose WAV or MP3.

The worker defaults to CPU mode for compatibility. CPU processing can take a long time, especially for long recordings. A compatible NVIDIA GPU can be enabled by setting STEM_DEVICE=cuda after installing the matching PyTorch build. No per-track FAL/API charge is incurred.

## Free cloud worker

The production cloud worker is the GitHub Actions CPU workflow `.github/workflows/stem-free-cpu-worker.yml`. It polls the private Supabase queue on a five-minute schedule and can also be dispatched immediately after a completed upload. It runs open-source Demucs on GitHub-hosted CPU runners; availability and processing time depend on GitHub Actions runner capacity and job limits. The Hugging Face ZeroGPU files are an optional template only and are not connected to the production frontend.

## Supabase production resources

- Project ID: `eixzrtqqosbyyxxbpvjp`
- Edge Function: `stem-api` (active)
- Private Storage bucket: `stem-audio-private`
- Worker repository: `demtaiwo1-eng/Stem`
- Frontend repository: `demtaiwo1-eng/demtaiwo1-eng.github.io`

## Server and worker configuration

Keep secrets in Supabase Edge Function secrets or GitHub Actions repository secrets; never commit them to either repository.

| Location | Variable | Purpose |
| --- | --- | --- |
| Supabase Edge Function | `SUPABASE_URL` | Project API URL |
| Supabase Edge Function | `SUPABASE_SERVICE_ROLE_KEY` | Server-side database/storage access |
| Supabase Edge Function | `GITHUB_WORKFLOW_TOKEN` | Dispatch the free CPU worker workflow |
| GitHub Actions | OIDC `id-token: write` | Short-lived worker identity; no static service-role key |
| GitHub Actions | `STEM_API_BASE` | Supabase `stem-api` endpoint |
| GitHub Actions | `STEM_SUPABASE_URL` | Supabase project URL |
| GitHub Actions | `STEM_SUPABASE_ANON_KEY` | Public publishable key for storage upload headers |

Never commit credentials, signed URLs or service-role keys. The storage bucket must remain private.

## Active Supabase API

All routes below are served by `https://eixzrtqqosbyyxxbpvjp.supabase.co/functions/v1/stem-api`.

- `GET /health` — database, private storage and worker readiness.
- `POST /api/auth/login` and `POST /api/auth/logout` — STEM account sessions.
- `POST /api/jobs/upload-url` — creates a private resumable upload reservation.
- `POST /api/jobs` — verifies the uploaded object and queues separation.
- `GET /api/jobs` and `GET /api/jobs/:id` — private job history and status.
- `GET /api/jobs/:id/results`, `/stems/:index` and `/download` — private results and authenticated downloads.
- `POST /api/jobs/:id/abort` — cancels an unfinished upload reservation.
- `/api/studio/projects/*` — private Engineering Room project save/restore and asset uploads.
- `/api/worker/*` — OIDC-protected GitHub Actions worker routes.

Incomplete upload reservations are now expired after six hours by the worker without deleting their job history.

## Output and limitations

Demucs produces estimates, not original multitrack recordings. Bleed and artifacts are possible. The six broad outputs are vocals, drums, bass, guitar, piano and other. The model does not guarantee separate lead/backing singers, ad-libs, individual drum pieces, every synth/string/brass part, or separate reverb and delay returns.

STEM account login and per-user project/job authorization are implemented in the active Edge Function. Uploads use short-lived scoped storage identities and the bucket remains private. Further production hardening should include explicit per-account quotas, scheduled retention/cleanup for old completed files, and request rate limiting. CORS is not authentication; never expose the service-role key.



## Specialist vocal layer extraction

After the six original `htdemucs_6s` stems have been created and validated, the worker runs an additional CPU vocal pass on the combined `vocals` stem. It uses the open-source `audio-separator` pipeline with a de-reverb model followed by the UVR-MDX-NET Karaoke 2 model.

When the models complete successfully, the result pack includes four additional aligned WAV tracks per source:
- `vocals_dry` — vocal estimate with reverb reduced;
- `vocals_reverb` — estimated reverb/residual return;
- `lead_vocals` — estimated lead/main vocal;
- `backing_vocals` — estimated backing vocal.


The vocal model files are checksum-verified before inference. The selected public mirrors identify the UVR De-Reverb and UVR-MDX-NET Karaoke 2 model files as MIT-licensed; their SHA-256 values are pinned in the worker. A mirror's licence label is not a substitute for confirming the original model authors' terms and provenance before commercial distribution.

These are alternative model estimates derived from the combined vocal stem. They can contain bleed and artifacts and are not guaranteed to isolate every singer, harmony, double, ad-lib or effect. The dry/reverb pair and lead/backing pair are different decompositions; do not sum all four together by default. The original six Demucs stems are never overwritten. If the specialist pass fails or the vocal stem is too quiet, the six primary stems still complete and the report records the unavailable vocal layers.

The Engineering Room imports the new files as separate vocal tracks, labels lead and backing roles, aligns each file to the source start and exposes the normal timeline editing, mute/solo, effects, cloud-save and per-file download controls. CPU inference is slower than the primary Demucs pass; model weights are cached between GitHub Actions runs.

## Pro studio session workflow

STEM now has a ZIP-session preparation and engineering-review workflow. A production ZIP can contain multiple audio tracks plus supported MIDI, text, PDF, XML/JSON/CSV and common DAW session reference files. The worker inventories audio, measures EBU R128 loudness/true-peak diagnostics, preserves supported project assets, and runs Demucs separation on the supplied audio tracks.

When vocal files are clearly named (for example `Lead_Vocal.wav`, `Backing_Vox_1.wav`, `Choir_Harmony.wav`), STEM creates a `choir-composite-all-vocals.wav` reference from all identified vocal takes and, when backing/chorus/harmony files are named, a separate `chorus-backing-composite.wav` reference. Both preserve supplied start positions. This is a composite of the provided performances; it does not invent new singers or harmonies, or automatically tune, align or phase-correct takes. Review the composite before use.

The result archive includes:
- six estimated stems for each audio source;
- a vocal composite when vocal files are identified;
- a JSON and text studio-session QC report;
- retained supported session/project reference files.

The browser engineering console exposes the processing stages and keeps the final gate on hold. Human critical listening, phase/timing checks, reference comparison, final render verification and engineer sign-off are mandatory. See [PRO_STUDIO_SESSION_WORKFLOW.md](docs/PRO_STUDIO_SESSION_WORKFLOW.md).

**Important:** Automated checks cannot guarantee a faultless or universally accepted international master. STEM does not claim a mix is release-ready merely because processing completed.


The package also contains `STEM-Studio-Session/mixdown-handoff.json` and `mixdown-handoff.csv`, which list each generated stem and provide a DAW import checklist. This is a mixdown handoff, not an automatically mixed or mastered stereo master. The QC rework queue is shown in the browser console and included as `Quality-Control/rework-queue.json`.