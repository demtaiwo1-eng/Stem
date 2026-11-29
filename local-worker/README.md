# STEM Free Local AI Separation Worker

Configured for Windows 10, 64-bit Python 3.10, CPU-only, and an 8 GB RAM starting point. No Render, paid APIs, subscriptions, GPU or cloud audio upload.

## Install
1. Install 64-bit Python 3.10: https://www.python.org/downloads/release/python-31011/
2. Enable **Add Python to PATH** during installation.
3. Download this repository and open its `local-worker` folder.
4. Double-click `run-stem-worker.bat`. First run installs Demucs and its FFmpeg helper and downloads the open model when needed. Allow several GB of free disk space and internet for setup.

## Use
Prepare a ZIP. Run the BAT file and paste its full path. If several audio files exist, choose the finished stereo mix, not an individual track. The worker creates vocals.wav, drums.wav, bass.wav and other.wav under `output`, plus a results ZIP and QC reports.

Supported: WAV, MP3, FLAC, M4A, AAC, OGG, OPUS, AIFF. ZIP safety limits: 300 MB compressed, 1.2 GB expanded, 250 files. Original ZIP is retained.

## 8 GB profile
CPU only; no CUDA/GPU required. One mix at a time, four-stem `htdemucs`, one shift and seven-second segments. Close browsers/DAWs and other heavy programs. Keep the PC plugged in. Processing may take hours; very long/high-resolution mixes may still exceed available memory. If so, retry after closing apps or convert the mix to a shorter stereo WAV at 44.1/48 kHz. 16 GB RAM would improve headroom but is not required to try.

## QC and limitations
QC confirms expected files and records duration and FFmpeg volume statistics. A complete set is labelled `LISTENING_REVIEW_REQUIRED`, never perfect/approved. Listen to every stem for bleed, artefacts, phase, alignment, clipping and missing musical content. Use a DAW and dedicated loudness/true-peak meter for final EBU R128/streaming checks. This worker does not certify those standards.

This first version separates one selected stereo mix. It does not yet auto-classify multitrack sessions, create choir composites, run UVR/MDX vocal enhancement, or connect to the browser studio. Browser ZIP import alone is not AI separation.
