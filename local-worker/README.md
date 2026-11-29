# STEM Local Processor for Windows

## Browser-connected local processor (existing workflow)

1. Download the STEM repository ZIP and extract it.
2. Open this folder.
3. Double-click Start-STEM-Processor.bat.
4. Allow the first-time setup to install Python packages and the Demucs model dependencies. The first setup is a large download and needs several GB of free disk space.
5. Keep the terminal window open while using the STEM website.
6. Refresh https://demtaiwo1-eng.github.io/stem.github.io/; the website should report that the local processor is connected.

The processor listens only on 127.0.0.1:8765. Browser access is restricted to the official STEM GitHub Pages origin by default. Audio is processed on this computer. Only the resulting stem files are uploaded to STEM's private storage to preserve job history and enable previews/downloads.

CPU is the default and works without a GPU, but can be slow. Do not close the processor window until separation is complete.

To stop the processor, press Ctrl+C in its terminal window.

## Standalone ZIP-to-stems worker (new option for Windows 10 / 8 GB RAM)

This folder also includes `run-stem-worker.bat` and `stem_worker.py`. This standalone tool processes a ZIP locally and creates a results ZIP without depending on the Render API. It uses a separate dependency file, `requirements-local-worker.txt`, so the existing browser-connected processor dependencies above remain unchanged.

1. Install 64-bit Python 3.10 and enable Add Python to PATH.
2. Double-click `run-stem-worker.bat`.
3. Paste the full path to a ZIP file. If multiple audio files are present, select the finished stereo mix.
4. Find four stems and QC reports in `output`.

It uses Demucs htdemucs on CPU for vocals, drums, bass and other. The first model download needs internet and several GB of free disk space. It does not upload audio or use paid services. Close other heavy applications; 8 GB is a constrained profile and processing can be slow or run out of memory on long/high-resolution mixes.

The QC report is a screening report, not proof of professional quality or international loudness compliance. Human listening for bleed, artefacts, phase, alignment and missing content is mandatory before mixdown. This standalone worker separates one selected stereo mix; it does not yet replace the browser-connected local processor or connect to the studio UI.
