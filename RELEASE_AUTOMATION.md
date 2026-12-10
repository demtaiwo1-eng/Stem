# STEM release automation

## Current production release path

The production system is split across two repositories but has one runtime contract:

- Frontend and GitHub Pages: `demtaiwo1-eng/demtaiwo1-eng.github.io`
- Supabase API and CPU worker: `demtaiwo1-eng/Stem`
- Supabase project: `eixzrtqqosbyyxxbpvjp`
- Edge Function: `stem-api`
- Private Storage bucket: `stem-audio-private`
- Public app: `https://demtaiwo1-eng.github.io/`

The active production release gate is `.github/workflows/release-gate.yml`. It runs `npm run check` and then `npm run release:gate`, which executes `scripts/production-smoke.mjs`. The smoke test verifies the live homepage, Separation page, Engineering Room, Supabase API health, database, private object storage and GitHub Actions CPU processor identity.

## Release responsibilities

1. Frontend changes are validated by the frontend JavaScript/contract checks and published by its `pages.yml` workflow.
2. Supabase Edge Function and worker changes are validated by backend CI and the worker's self-tests.
3. Backend production changes must pass the backend live smoke gate against the canonical Pages domain and the active Supabase project.
4. Real audio processing is complete only when a job record is `completed`, its manifest lists the expected files, each file downloads successfully as a valid audio file, and alignment/QC checks pass.
5. A cloud-save release is complete only after the dedicated Selenium save/reopen workflow passes with the dedicated test account.

## Secrets and public configuration

Keep service-role credentials in Supabase Edge Function secrets. Keep only the public publishable key and public project/API URLs in frontend `api-config.js`. The worker authenticates with GitHub OIDC (`id-token: write`) and must not receive the service-role key.

The following frontend repository Actions secrets are required only for the optional Selenium cloud roundtrip:
- `STEM_TEST_USERNAME`
- `STEM_TEST_PASSWORD`

Do not configure a paid Render, Neon or FAL deployment in the active release path. Older scripts and environment examples may be retained for historical compatibility, but they are not production authority.

## Fail-closed release criteria

Do not merge or declare production complete when any required syntax, browser, API, worker, upload, processing, download, persistence or restore check fails. A green deployment job proves publication only; it does not prove that a user's phone/network can reach the site or that a new customer audio job completed.
