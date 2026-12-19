"""Download, conversion, and file helpers for StreamTune.

This module intentionally does not import Streamlit, so it can be unit-tested
without starting a web server.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import static_ffmpeg
import yt_dlp
from yt_dlp.utils import sanitize_filename

import limits

PROJECT_ROOT = Path(__file__).resolve().parent.parent
COOKIES_FILE = PROJECT_ROOT / "cookies.txt"
WORK_DIR = Path(tempfile.gettempdir()) / "streamtune"
STATE_FILE = WORK_DIR / "session.json"
YTDLP_LOG_FILE = WORK_DIR / "ytdlp_update.log"
SAVE_ROOT = Path.home() / "Downloads" / "StreamTune"
JOB_MAX_AGE_HOURS = 24
# Must match the yt-dlp line in requirements.txt (a unit test checks this).
YTDLP_REQUIREMENT = "yt-dlp>=2026.10.26,<2027"
MAX_PLAYLIST_ITEMS = 200

FORMAT_MP3 = "MP3"
FORMAT_MP4 = "MP4"

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_ERROR = "error"

# Option tables: value -> label. The first entry of each table is the default.
MP3_BITRATES: dict[str, str] = {
    "192": "192 kbps (balanced)",
    "320": "320 kbps (best quality)",
    "128": "128 kbps (smallest)",
}
MP4_HEIGHTS: dict[str, str] = {
    "best": "Best available",
    "2160": "2160p (4K)",
    "1440": "1440p",
    "1080": "1080p",
    "720": "720p",
    "480": "480p",
}

MIME_TYPES = {"mp3": "audio/mpeg", "mp4": "video/mp4"}
MAX_STEM_LENGTH = 120

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_ERROR_PREFIX_RE = re.compile(r"^ERROR:\s*")
_INVALID_FOLDER_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# (substrings to look for in the lower-cased error text, friendly message)
_ERROR_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("private video",), "This video is private."),
    (
        ("sign in", "login required", "cookies", "members-only", "members only"),
        "This video requires sign-in. Add a cookies.txt file to the project root (see README).",
    ),
    (
        ("available in your country", "geo-restricted", "geo restricted", "blocked in your country"),
        "This video is blocked in your region.",
    ),
    (
        ("video unavailable", "has been removed", "no longer available", "does not exist"),
        "This video is unavailable or was removed.",
    ),
    (("unsupported url",), "This link is not supported."),
    (
        ("http error 429", "too many requests"),
        "The site is rate-limiting requests. Wait a few minutes and try again.",
    ),
    (("ffmpeg",), "FFmpeg failed while processing the file."),
]

ProgressCallback = Callable[[float | None, str], None]


@dataclass(frozen=True)
class Download:
    """A finished conversion. The file lives in ``workdir`` until it is discarded."""

    url: str
    title: str
    filename: str
    path: Path
    mime: str
    workdir: Path


# ----------------------------------------------------------------------
# Input and metadata
# ----------------------------------------------------------------------
def validate_url(raw: str | None) -> str:
    """Return the cleaned URL or raise ``ValueError`` with a user-facing message."""
    url = (raw or "").strip()
    if not url:
        raise ValueError("Paste a media URL first.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("That doesn't look like a valid http(s) URL.")
    return url


def playlist_notice(url: str) -> str:
    """Explain what happens to a video link that also points into a playlist. Empty if nothing to say."""
    query = parse_qs(urlparse(url).query)
    if "list" in query and "v" in query:
        return "Only the video in this link was added. To add the whole playlist, paste the playlist link."
    return ""


def fetch_info(url: str) -> dict:
    """Read title and preview metadata without downloading anything.

    A single video returns ``{title, thumbnail, duration, uploader}``. A playlist returns
    ``{"type": "playlist", "title", "total", "entries": [{url, title, thumbnail, duration,
    uploader}, ...]}``. Playlist entries are read flat (no request per video), and at most
    ``MAX_PLAYLIST_ITEMS`` are returned; ``total`` is the full playlist size when known.
    """
    options = _base_options()
    options.update({"extract_flat": "in_playlist", "playlistend": MAX_PLAYLIST_ITEMS})
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise ValueError("No media information was returned for this link.")
    if info.get("_type") in ("playlist", "multi_video"):
        return _playlist_info(info)
    return _media_info(info)


def _thumbnail(info: dict) -> str:
    """Return ``thumbnail``, else the last (preferred) entry of ``thumbnails``, as flat entries have."""
    if info.get("thumbnail"):
        return info["thumbnail"]
    for thumb in reversed(info.get("thumbnails") or []):
        if isinstance(thumb, dict) and thumb.get("url"):
            return thumb["url"]
    return ""


def _media_info(info: dict) -> dict:
    return {
        "title": info.get("title") or "",
        "thumbnail": _thumbnail(info),
        "duration": info.get("duration") or 0,
        "uploader": info.get("uploader") or info.get("channel") or "",
    }


def _entry_url(entry: dict) -> str:
    for key in ("url", "webpage_url"):
        try:
            return validate_url(entry.get(key))
        except ValueError:
            continue
    return ""


def _playlist_info(info: dict) -> dict:
    entries = []
    for entry in info.get("entries") or []:
        if not isinstance(entry, dict) or entry.get("_type") in ("playlist", "multi_video"):
            continue
        url = _entry_url(entry)
        if url:
            entries.append({"url": url, **_media_info(entry)})
    if not entries:
        raise ValueError("No videos that can be added were found in this playlist.")
    return {
        "type": "playlist",
        "title": info.get("title") or "",
        "total": max(info.get("playlist_count") or 0, len(entries)),
        "entries": entries,
    }


def format_duration(seconds: float | int | None) -> str:
    if not seconds:
        return ""
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def quality_label(fmt: str, quality: str) -> str:
    table = MP3_BITRATES if fmt == FORMAT_MP3 else MP4_HEIGHTS
    return table.get(quality, quality)


def needs_conversion(state: dict | None, fmt: str, quality: str) -> bool:
    """True unless the item already finished with exactly these output settings."""
    state = state or {}
    if state.get("status") != STATUS_COMPLETED:
        return True
    return tuple(state.get("options") or ()) != (fmt, quality)


# ----------------------------------------------------------------------
# Download and conversion
# ----------------------------------------------------------------------
def ensure_ffmpeg() -> str | None:
    """Make FFmpeg available on PATH (downloads a static build on first run)."""
    existing = shutil.which("ffmpeg")
    if not existing:
        try:
            static_ffmpeg.add_paths()
        except Exception:
            return None
        existing = shutil.which("ffmpeg")
    return str(Path(existing).parent) if existing else None


def cookies_path() -> str | None:
    return str(COOKIES_FILE) if COOKIES_FILE.is_file() else None


def format_selector(fmt: str, quality: str) -> str:
    """Build the yt-dlp format string for the chosen output and quality."""
    if fmt == FORMAT_MP3:
        return "bestaudio/best"
    if quality == "best":
        return "bv*+ba/b"
    # Prefer the requested height; if the source has nothing that small, take the best available.
    return f"bv*[height<={quality}]+ba/b[height<={quality}]/bv*+ba/b"


def make_workdir() -> Path:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="job_", dir=WORK_DIR))


def download(
    url: str,
    fmt: str,
    quality: str,
    on_progress: ProgressCallback | None = None,
    *,
    budget: limits.ConversionBudget | None = None,
) -> Download:
    """Download ``url`` and convert it to ``fmt``. Safe to call from worker threads."""
    workdir = make_workdir()
    try:
        return _download_into(url, fmt, quality, workdir, on_progress, budget or limits.ConversionBudget({}))
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise


def _download_into(
    url: str,
    fmt: str,
    quality: str,
    workdir: Path,
    on_progress: ProgressCallback | None,
    budget: limits.ConversionBudget,
) -> Download:
    is_mp3 = fmt == FORMAT_MP3
    ext = "mp3" if is_mp3 else "mp4"

    options = _base_options()
    options.update(
        {
            "outtmpl": str(workdir / "item.%(ext)s"),
            "format": format_selector(fmt, quality),
            "max_filesize": limits.MAX_ITEM_BYTES,
            "match_filter": _conversion_filter(url, budget),
            "progress_hooks": [_download_hook(on_progress, url, budget)],
            "postprocessor_hooks": [_postprocess_hook(on_progress)],
        }
    )
    if is_mp3:
        options["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": quality}
        ]
    else:
        options["merge_output_format"] = "mp4"

    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True) or {}

    output = workdir / f"item.{ext}"
    if not output.is_file():
        raise FileNotFoundError("No output file was produced by yt-dlp.")
    budget.record_output(url, output.stat().st_size)

    title = info.get("title") or "download"
    return Download(
        url=url,
        title=title,
        filename=f"{safe_name(title)}.{ext}",
        path=output,
        mime=MIME_TYPES[ext],
        workdir=workdir,
    )


def _base_options() -> dict:
    options: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    cookies = cookies_path()
    if cookies:
        options["cookiefile"] = cookies
    return options


def _conversion_filter(url: str, budget: limits.ConversionBudget):
    def check(info: dict, *, incomplete: bool = False) -> None:
        budget.check_duration(url, info.get("duration"), required=not incomplete)
        if not incomplete:
            sizes = [part.get("filesize") for part in (info.get("requested_formats") or [info])]
            known_bytes = sum(size for size in sizes if type(size) is int and size > 0)
            budget.check_source_estimate(url, known_bytes)

    return check


def _download_hook(on_progress: ProgressCallback | None, url: str, budget: limits.ConversionBudget):
    def hook(data: dict) -> None:
        status = data.get("status")
        downloaded = (
            data.get("downloaded_bytes") or (data.get("total_bytes") if status == "finished" else 0) or 0
        )
        if status in ("downloading", "finished") and isinstance(downloaded, int) and downloaded > 0:
            budget.record_part(url, str(data.get("filename") or "media"), downloaded)
        if on_progress is None:
            return
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            if total > 0:
                fraction = min(max(downloaded / total, 0.0), 1.0)
                on_progress(fraction, f"Downloading… {int(fraction * 100)}%")
            else:
                on_progress(None, "Downloading…")
        elif status == "finished":
            on_progress(1.0, "Download finished")

    return hook


def _postprocess_hook(on_progress: ProgressCallback | None):
    def hook(data: dict) -> None:
        if on_progress is None:
            return
        if data.get("status") == "started":
            on_progress(None, "Converting…")
        elif data.get("status") == "finished":
            on_progress(1.0, "Done")

    return hook


# ----------------------------------------------------------------------
# Files
# ----------------------------------------------------------------------
def safe_name(title: str, fallback: str = "download") -> str:
    """Turn a video title into a safe file name stem for Windows and other systems."""
    cleaned = sanitize_filename(title or "", restricted=False).strip()
    cleaned = cleaned[:MAX_STEM_LENGTH].rstrip(" .")
    if not cleaned:
        return fallback
    if cleaned.split(".")[0].upper() in _RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def unique_names(names: list[str]) -> list[str]:
    """Make names unique by appending ``_1``, ``_2`` ... before the extension."""
    used: set[str] = set()
    result: list[str] = []
    for name in names:
        stem, ext = os.path.splitext(name)
        candidate = name
        counter = 1
        while candidate in used:
            candidate = f"{stem}_{counter}{ext}"
            counter += 1
        used.add(candidate)
        result.append(candidate)
    return result


def build_zip(entries: list[tuple[str, Path]]) -> Path:
    """Store the given (file name, file path) pairs in a new ZIP and return its path.

    Media is already compressed, so the archive is stored without re-compressing.
    """
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="streamtune_", suffix=".zip", dir=WORK_DIR)
    os.close(fd)
    arcnames = unique_names([arcname for arcname, _ in entries])
    try:
        with zipfile.ZipFile(name, "w", zipfile.ZIP_STORED) as archive:
            for arcname, (_, path) in zip(arcnames, entries, strict=True):
                archive.write(path, arcname=arcname)
    except BaseException:
        remove_file(name)
        raise
    return Path(name)


def zip_bytes(entries: list[tuple[str, Path]]) -> bytes:
    """Build and serve an archive only within the browser-export memory budget."""
    limits.check_zip_size(entries)
    path = build_zip(entries)
    try:
        if path.stat().st_size > limits.MAX_ZIP_BYTES:
            raise limits.LimitError(limits.zip_limit_message())
        with path.open("rb") as archive:
            payload = archive.read(limits.MAX_ZIP_BYTES + 1)
        if len(payload) > limits.MAX_ZIP_BYTES:
            raise limits.LimitError(limits.zip_limit_message())
        return payload
    finally:
        remove_file(path)


def clean_folder_name(raw: str | None) -> str:
    """Return a safe single folder name or raise ``ValueError`` with a user-facing message."""
    name = _INVALID_FOLDER_CHARS_RE.sub("_", (raw or "").strip())
    name = name[:MAX_STEM_LENGTH].rstrip(" .")
    if not name:
        raise ValueError("Enter a folder name first.")
    if name.split(".")[0].upper() in _RESERVED_NAMES:
        name = f"_{name}"
    return name


def _free_name(directory: Path, name: str) -> str:
    """Return ``name`` or ``name_1``, ``name_2`` ... so nothing already in ``directory`` is overwritten."""
    stem, ext = os.path.splitext(name)
    candidate = name
    counter = 1
    while (directory / candidate).exists():
        candidate = f"{stem}_{counter}{ext}"
        counter += 1
    return candidate


def save_to_folder(
    entries: list[tuple[str, Path]],
    folder_name: str | None,
    root: Path | None = None,
) -> Path:
    """Copy the given (file name, file path) pairs into ``root/folder_name`` and return that folder.

    The folder is created if needed. Existing files are never overwritten.
    """
    if not entries:
        raise ValueError("There are no finished downloads to save yet.")
    target = (root or SAVE_ROOT) / clean_folder_name(folder_name)
    target.mkdir(parents=True, exist_ok=True)
    names = unique_names([name for name, _ in entries])
    for name, (_, source) in zip(names, entries, strict=True):
        shutil.copy2(source, target / _free_name(target, name))
    return target


def _work_root() -> Path | None:
    """Resolve the system temp parent, but do not follow a redirected StreamTune directory."""
    try:
        root = WORK_DIR.parent.resolve(strict=True) / WORK_DIR.name
        if WORK_DIR.resolve(strict=True) == root and root.is_dir():
            return root
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _owned_job_dir(path: str | Path) -> Path | None:
    """Return a real, direct job directory under the StreamTune work root."""
    try:
        root = _work_root()
        job = Path(path)
        if root is None or job.parent not in (WORK_DIR, root) or not job.name.startswith("job_"):
            return None
        expected = root / job.name
        if job.resolve(strict=True) == expected and expected.is_dir():
            return expected
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
    return None


def result_path(path: object, workdir: object) -> Path | None:
    """Return a persisted media path only if it is an expected file of its recorded job."""
    if not isinstance(path, str) or not isinstance(workdir, str):
        return None
    try:
        job = _owned_job_dir(workdir)
        media = Path(path)
        if job is None or media.parent not in (Path(workdir), job):
            return None
        if media.name not in ("item.mp3", "item.mp4"):
            return None
        expected = job / media.name
        if media.resolve(strict=True) == expected and expected.is_file():
            return expected
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def discard_workdir(path: str | Path) -> None:
    job = _owned_job_dir(path)
    if job is not None:
        shutil.rmtree(job, ignore_errors=True)


def remove_file(path: str | Path) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


def cleanup_old_jobs(max_age_hours: float = JOB_MAX_AGE_HOURS) -> int:
    """Delete ``job_*`` folders in WORK_DIR older than ``max_age_hours``. Returns how many were removed."""
    root = _work_root()
    if root is None:
        return 0
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for path in root.glob("job_*"):
        try:
            job = _owned_job_dir(path)
            if job is not None and job.stat().st_mtime < cutoff:
                shutil.rmtree(job)
                removed += 1
        except OSError:
            continue
    return removed


# ----------------------------------------------------------------------
# Saved session (queue and finished downloads survive a refresh or restart)
# ----------------------------------------------------------------------
def load_state() -> dict:
    try:
        root = _work_root()
        if root is None:
            return {}
        state_file = root / STATE_FILE.name
        if STATE_FILE.resolve(strict=True) != state_file or not state_file.is_file():
            return {}
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, RuntimeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(data: dict) -> None:
    """Write the session state atomically. Failing to save is not fatal, so errors are ignored."""
    temp = None
    try:
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        root = _work_root()
        if root is None:
            return
        with tempfile.NamedTemporaryFile(mode="w", dir=root, encoding="utf-8", delete=False) as file:
            temp = Path(file.name)
            json.dump(data, file, ensure_ascii=False)
        os.replace(temp, root / STATE_FILE.name)
    except OSError:
        pass
    finally:
        if temp is not None:
            remove_file(temp)


# ----------------------------------------------------------------------
# Errors and maintenance
# ----------------------------------------------------------------------
def explain_error(exc: BaseException) -> tuple[str, str]:
    """Return ``(friendly message, cleaned technical detail)`` for an exception."""
    if isinstance(exc, limits.LimitError):
        return str(exc), ""
    detail = _ANSI_RE.sub("", str(exc)).strip()
    detail = _ERROR_PREFIX_RE.sub("", detail)
    lowered = detail.lower()
    for needles, message in _ERROR_HINTS:
        if any(needle in lowered for needle in needles):
            return message, detail
    return "Conversion failed.", detail


def start_ytdlp_update() -> tuple[subprocess.Popen, Path]:
    """Start upgrading yt-dlp with pip in the background. Output goes to a log file.

    This installs into the Python environment that runs StreamTune (``sys.executable``,
    normally the project's ``.venv``), so it changes that environment for every later run.
    The upgrade stays within ``YTDLP_REQUIREMENT``, the same bounds as requirements.txt.

    The running process keeps the old version loaded. StreamTune must be restarted to use
    the new version.
    """
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    with open(YTDLP_LOG_FILE, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "pip", "install", "--upgrade", YTDLP_REQUIREMENT],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return proc, YTDLP_LOG_FILE


def ytdlp_update_message(log_path: Path) -> str:
    """Return the last non-empty line of the pip log, which is the summary."""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "No output from pip."
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "No output from pip."
