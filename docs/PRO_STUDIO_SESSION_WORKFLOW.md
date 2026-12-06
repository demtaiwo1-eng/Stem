# STEM Pro Studio Session Workflow

## What a production ZIP may contain

Upload one ZIP containing aligned audio files plus supported session references:
- Audio: WAV, MP3, FLAC, M4A, AAC, OGG, OPUS
- DAW/session references: MIDI, text/Markdown, PDF, JSON/XML/CSV, Ableton ALS, FL Studio FLP, REAPER RPP, Pro Tools PTX, Studio One SONG, Cubase CPR
- Keep original track names meaningful: `Lead_Vocal.wav`, `Backing_Vox_1.wav`, `Choir_Harmony_L.wav`, `Drums_Close.wav`, `Bass_DI.wav`.

The worker currently processes up to 20 audio tracks and 250 archive files, with a 1 GiB unpacked-size ceiling by default. These are configurable through `STEM_MAX_TRACKS`, `STEM_MAX_SESSION_FILES` and `STEM_MAX_UNPACKED_BYTES`. Unsafe archive paths are rejected. Supported project/document assets are retained in the output archive; unsupported extensions are skipped.

## FL Studio 21 handoff

The Senior Engineer package targets FL Studio 21 and includes a WAV track inventory, role hints, duration/sample-rate/channel metadata, timeline-zero alignment instructions and a CSV import map. Import the WAV files into the Playlist at bar 1, route each clip to its own Mixer insert, and save the native `.flp` from FL Studio 21. STEM deliberately does not fabricate a native `.flp`: the CPU worker does not run FL Studio and no FL Studio-authored template is available to validate. The package includes the audio and import instructions so the project can be assembled safely in FL Studio 21.

## Automated preparation

1. Validate ZIP paths, archive size and track count.
2. Preserve supported project references and inspect every readable audio track with ffprobe.
3. Measure EBU R128 integrated loudness, loudness range and true peak where ffmpeg can report them.
4. Use Demucs to estimate six broad stems for each supplied audio file.
5. Identify likely vocal files from filename hints.
6. Create `Vocal-Arrangements/choir-composite-all-vocals.wav` from all identified vocals and, when backing takes are identified, `chorus-backing-composite.wav` from the backing/chorus/harmony subset. Both retain supplied start positions and use a conservative output limiter.
7. Package the QC JSON and text reports with the stems and retained project references.

## Choir composite: important limits

The composite is an arrangement reference made from the vocals already supplied. It does not create new singers, invent harmony notes, correct timing, tune performances, remove bleed, or perform phase alignment. Name vocal files clearly so they can be identified. The engineer must audition the composite and check polarity, phase, timing, pitch, balance and clipping before using it in the mix. If vocal files are trimmed to different start points, the worker cannot infer their intended bar/beat positions.

## Engineering console and release gate

The browser console tracks ZIP inspection, source separation, vocal composite creation, QC reporting and mixdown approval. The generated report deliberately ends in `HOLD_FOR_ENGINEER_REVIEW`. The automated pass is not a final-master certification.

Before release, a qualified engineer must:
- listen from beginning to end on calibrated monitors and headphones;
- check clicks, pops, noise, distortion, edits, breaths and vocal intelligibility;
- confirm tempo, bar alignment, tuning, phase and polarity;
- check mono compatibility, stereo image and translation on multiple playback systems;
- compare the mix against the supplied reference at matched loudness;
- approve balance, automation, effects, arrangement and transitions;
- measure final integrated loudness and true peak against the distributor/platform delivery brief;
- render, reopen and audition the final WAV, and verify all delivery files and metadata.

Do not hard-code a single LUFS target as universal. Loudness and true-peak delivery requirements depend on the distributor, platform, genre and mastering brief. Keep a high-resolution lossless master (commonly 24-bit WAV at the session sample rate or an agreed delivery rate); create lossy listening copies separately.

## Honest capability boundary

STEM is an engineering assistant and session-preparation workbench, not a substitute for an experienced mix/master engineer or a treated monitoring environment. AI source separation can create bleed and artifacts. No software can guarantee a faultless or universally accepted international release from arbitrary source files. The release gate must remain blocked until human review and delivery-spec verification are complete.


The pack includes `mixdown-handoff.json` and `mixdown-handoff.csv` for DAW import, plus `Quality-Control/rework-queue.json`. The web console displays the rework queue and provides links to the choir/chorus composites. This is not a finished stereo mix or mastered release.