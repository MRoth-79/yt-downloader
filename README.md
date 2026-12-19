# StreamTune

This repository is named `yt-downloader`, but the app it contains is called StreamTune.

[![CI](https://github.com/MRoth-79/yt-downloader/actions/workflows/ci.yml/badge.svg)](https://github.com/MRoth-79/yt-downloader/actions/workflows/ci.yml)

Local Streamlit app to convert authorized media sources to MP3 or MP4.

## Features

- Queue several URLs. The title, duration, and thumbnail are read when you add a link, so bad links are rejected early.
- Choose MP3 (128, 192, or 320 kbps) or MP4 (up to 4K, or best available).
- Items convert two at a time. Each item shows its own progress bar and final status.
- Failed items can be retried. Completed items are not converted again unless you change the format or quality.
- Download each file, or all files as one ZIP.
- Save all finished files into a folder you name. Folders are created in `Downloads\StreamTune` (existing files are never overwritten).
- Update yt-dlp from the Maintenance panel when sites change and downloads start failing. The update runs in the background and shows its result when it finishes. It installs into the Python environment StreamTune runs in (usually `.venv`), stays within the version range in `requirements.txt`, and takes effect after you restart StreamTune.
- The queue and finished downloads are kept after a page refresh or an app restart. Leftover download folders older than 24 hours are deleted automatically.
- Paste a playlist link to queue each of its videos (up to 200 per link). Each video gets its own progress bar and can be retried on its own. Videos already in the queue are skipped. A video link that also points into a playlist adds only that video.

## Conversion and ZIP limits

- Each item must have a known duration and be at most 2 hours. The combined duration of the items being converted cannot exceed 12 hours per batch.
- An item is limited to 512 MiB of reported download data or converted output, and a batch to 2 GiB. Some media sources only report their size late, so the app may stop an oversized item after it starts. These checks are not a hard quota on temporary disk usage.
- Before conversion, StreamTune checks the free space on the temporary drive. It budgets for input and conversion output, plus a 1 GiB reserve. If the check fails, free space or convert a smaller batch.
- The browser ZIP export is capped at 128 MiB. For larger sets, download individual files or use **Save all to folder**.

## Requirements

- Windows, macOS, or Linux
- Python 3.11 or newer
- Internet access on first run (FFmpeg is downloaded automatically when it is not installed)

## Run

Windows: double-click `StreamTune.bat`. On first run it creates a `.venv` folder in the project and installs the dependencies there.

Or from a terminal:

```powershell
cd yt-downloader
python run.py
```

`run.py` checks and installs the dependencies in `requirements.txt`, then starts the app.
StreamTune listens on `127.0.0.1` by default for use on this computer only. It does not provide sign-in; do not expose it to the network.

After code updates: hard refresh the browser (`Ctrl+F5`) or restart the app.

## Optional: sign-in cookies

Place `cookies.txt` (exported from your browser in Netscape format) in the project root for videos that require sign-in. The file is ignored by Git. Never commit it.

## Development

```powershell
pip install -r requirements-dev.txt
ruff check .
ruff format --check .
python -m pytest
```

To see test coverage per file in `src/` (including the lines that are not covered):

```powershell
python -m pytest --cov=src --cov-report=term-missing
```

## Project layout

| Path | Purpose |
| --- | --- |
| `run.py` | Installs dependencies and launches the app |
| `src/main.py` | Streamlit app wiring and conversion run logic |
| `src/limits.py` | Duration, size, and free-space checks |
| `src/state.py` | Session defaults, restore after refresh or restart, and saving (no Streamlit dependency) |
| `src/ui.py` | Queue card HTML helpers and the queue view |
| `src/downloader.py` | Download, conversion, file, and error helpers (no Streamlit dependency) |
| `src/styles.css` | Layout styles injected into the app |
| `.streamlit/config.toml` | Theme (colors, fonts, radii) |
| `tests/` | Unit tests for the helpers |

## License

StreamTune is released under the MIT License. See [LICENSE](LICENSE).
