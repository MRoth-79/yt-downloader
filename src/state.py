"""Session state for StreamTune: defaults, restore after a refresh or restart, and saving.

The functions take the session as a plain mapping (``st.session_state`` in the app, a ``dict``
in tests), so this module does not import Streamlit.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, MutableMapping

import destinations
import downloader as dl
import settings

PERSISTED_KEYS = ("queue", "item_state", "results", "saved_items", "saved_items_version")


def digest(url: str) -> str:
    """Short, stable key for a queued URL. Used for duplicate checks and widget keys."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]


def is_queued(queue: Iterable[str], url: str) -> bool:
    key = digest(url)
    return any(digest(queued) == key for queued in queue)


def new_item(info: Mapping) -> dict:
    """Queue entry for a link whose details were read with ``dl.fetch_info``."""
    return {
        "status": dl.STATUS_PENDING,
        "title": info.get("title") or "",
        "thumbnail": info.get("thumbnail") or "",
        "duration": info.get("duration") or 0,
        "uploader": info.get("uploader") or "",
        "error": "",
        "detail": "",
        "options": None,
    }


def enqueue(queue: list[str], item_state: dict, entries: Iterable[Mapping]) -> tuple[int, int]:
    """Append each ``{"url", "title", ...}`` entry that is not queued yet.

    Returns ``(added, duplicates)``. Duplicates (also within ``entries``) are skipped.
    """
    queued = {digest(url) for url in queue}
    added = duplicates = 0
    for entry in entries:
        url = entry["url"]
        key = digest(url)
        if key in queued:
            duplicates += 1
            continue
        queued.add(key)
        queue.append(url)
        item_state[url] = new_item(entry)
        added += 1
    return added, duplicates


def default_state() -> dict:
    """Return fresh default values. Built on every call so sessions never share lists or dicts."""
    return {
        "queue": [],
        "item_state": {},
        "results": [],
        "draft_url_input": "",
        "clear_draft": False,
        "save_folder_name": "",
        "saved_items": {},
        "saved_items_version": destinations.HISTORY_VERSION,
        "folder_save_report": None,
        "destination_settings_notice": "",
        "ytdlp_job": None,
        "toasts": [],
    }


def restore_session(data: Mapping) -> dict:
    """Rebuild the queue and keep only results belonging to a valid StreamTune job."""
    saved_states = data.get("item_state") if isinstance(data.get("item_state"), dict) else {}
    raw_queue = data.get("queue")
    queue: list[str] = []
    item_state: dict = {}
    for url in raw_queue if isinstance(raw_queue, list) else []:
        if not isinstance(url, str) or url in item_state:
            continue
        state = saved_states.get(url)
        if not isinstance(state, dict):
            continue
        queue.append(url)
        item_state[url] = state

    raw_results = data.get("results")
    results: list[dict] = []
    restored_urls: set[str] = set()
    for item in raw_results if isinstance(raw_results, list) else []:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or url not in item_state or url in restored_urls:
            continue
        path = dl.result_path(item.get("path"), item.get("workdir"))
        if path is None:
            continue
        title = item.get("title")
        title = title if isinstance(title, str) and title else "download"
        results.append(
            {
                "url": url,
                "title": title,
                "filename": f"{dl.safe_name(title)}{path.suffix}",
                # Preserve the stored source key used by saved_items; all I/O revalidates it.
                "path": item["path"],
                "mime": dl.MIME_TYPES[path.suffix[1:]],
                "workdir": item["workdir"],
            }
        )
        restored_urls.add(url)

    for url, state in item_state.items():
        status = state.get("status")
        if status == dl.STATUS_PROCESSING or (status == dl.STATUS_COMPLETED and url not in restored_urls):
            item_state[url] = {**state, "status": dl.STATUS_PENDING, "options": None}

    return {
        "queue": queue,
        "item_state": item_state,
        "results": results,
        "saved_items": destinations.migrate_history(data),
        "saved_items_version": destinations.HISTORY_VERSION,
    }


def init_session_state(session: MutableMapping) -> None:
    """Fill in missing defaults, then restore the saved session once per browser session."""
    for key, value in default_state().items():
        if key not in session:
            session[key] = value
    if "destination_settings" not in session:
        preferences, notice = settings.load()
        session["destination_settings"] = preferences
        session["destination_base"] = preferences.default_destination
        session["destination_settings_notice"] = notice
    if not session.get("restored"):
        for key, value in restore_session(dl.load_state()).items():
            session[key] = value
        session["restored"] = True


def session_snapshot(session: Mapping) -> dict:
    """Return the part of the session that is saved between runs."""
    return {key: session[key] for key in PERSISTED_KEYS}


def persist_session(session: Mapping) -> bool:
    """Save the queue and finished downloads so a refresh or restart does not lose them."""
    return dl.save_state(session_snapshot(session))
