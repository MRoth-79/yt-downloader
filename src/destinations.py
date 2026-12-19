"""Resolve direct-save destinations and copy completed results without overwriting files."""

from __future__ import annotations

import errno
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock

import downloader as dl

HISTORY_VERSION = 2
_COPY_LOCK = Lock()


def path_key(path: Path) -> str:
    """Match the platform's normal path casing. Callers pass resolved paths when available."""
    return os.path.normcase(os.path.normpath(path))


def resolve_base(raw: str | None) -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ValueError("Enter a valid absolute destination folder path.")
    try:
        path = Path(raw.strip()).expanduser()
        if not path.is_absolute():
            raise ValueError("Enter an absolute destination folder path.")
        base = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError("The destination path could not be resolved.") from exc
    if base.exists() and not base.is_dir():
        raise ValueError("The destination path points to a file, not a folder.")
    return base


def resolve_destination(raw_base: str | None, raw_child: str | None = None) -> Path:
    """Preview the exact path without creating directories or writing files."""
    base = resolve_base(raw_base)
    child = (raw_child or "").strip()
    if "/" in child or "\\" in child:
        raise ValueError("Use a single folder name for the optional subfolder.")
    target = resolve_base(str(base / dl.clean_folder_name(child))) if child else base
    try:
        work = dl.WORK_DIR.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(
            "StreamTune could not verify that this path is outside its temporary folder."
        ) from exc
    if target.is_relative_to(work):
        raise ValueError("Choose a destination outside StreamTune's temporary work folder.")
    return target


def _copy_without_links(staged: Path, target: Path) -> None:
    """For filesystems without links, reserve the final name exclusively before writing."""
    output = target.open("xb")
    try:
        with output, staged.open("rb") as source:
            shutil.copyfileobj(source, output)
        shutil.copystat(staged, target)
    except BaseException:
        dl.remove_file(target)
        raise


def _publish_copy(staged: Path, target: Path) -> None:
    if os.name == "nt":
        # Windows rename fails if the destination exists, including on common removable drives.
        os.rename(staged, target)
        return
    try:
        os.link(staged, target)
    except OSError as exc:
        if exc.errno not in {errno.EPERM, errno.ENOTSUP, errno.EXDEV, errno.ENOSYS}:
            raise
        _copy_without_links(staged, target)


def copy_to_destination(source: Path, name: str, destination: Path) -> Path:
    """Stage beside the final file. Claim a free name without replacing anything."""
    if not name or name in (".", "..") or "/" in name or "\\" in name or ":" in name:
        raise ValueError("The finished file has an invalid name.")
    with _COPY_LOCK:
        # Preserve the previewed identity and keep saved copies outside automatic job cleanup.
        if resolve_destination(str(destination)) != destination:
            raise ValueError("The destination changed. Check the folder path and try again.")
        destination.mkdir(parents=True, exist_ok=True)
        if resolve_destination(str(destination)) != destination:
            raise ValueError("The destination changed. Check the folder path and try again.")
        fd, temporary_name = tempfile.mkstemp(prefix=".streamtune-", suffix=".part", dir=destination)
        os.close(fd)
        staged = Path(temporary_name)
        try:
            shutil.copy2(source, staged)
            existing = {entry.name.casefold() for entry in destination.iterdir()}
            stem, extension = os.path.splitext(name)
            candidate = name
            counter = 0
            while True:
                if candidate.casefold() not in existing:
                    target = destination / candidate
                    try:
                        _publish_copy(staged, target)
                    except FileExistsError:
                        pass
                    else:
                        return target
                counter += 1
                candidate = f"{stem}_{counter}{extension}"
        finally:
            dl.remove_file(staged)


def migrate_history(data: Mapping) -> dict[str, dict[str, str | None]]:
    raw = data.get("saved_items")
    if not isinstance(raw, dict):
        return {}
    history: dict[str, dict[str, str | None]] = {}
    version = data.get("saved_items_version")
    if version == HISTORY_VERSION:
        for target, records in raw.items():
            if isinstance(target, str) and Path(target).is_absolute() and isinstance(records, dict):
                history[path_key(Path(target))] = {
                    path_key(Path(source)): output
                    for source, output in records.items()
                    if isinstance(source, str)
                    and Path(source).is_absolute()
                    and (output is None or isinstance(output, str))
                }
        return history
    if version is not None:
        return history
    for child, records in raw.items():
        if not isinstance(child, str) or not child or not isinstance(records, list):
            continue
        try:
            target = resolve_destination(str(dl.SAVE_ROOT), child)
        except ValueError:
            continue
        # Old rows did not record the actual output name. Keep the marker, not a guessed name.
        history.setdefault(path_key(target), {}).update(
            (path_key(Path(source)), None)
            for source in records
            if isinstance(source, str) and Path(source).is_absolute()
        )
    return history


@dataclass
class SaveReport:
    destination: Path
    saved: list[Path] = field(default_factory=list)
    previous: list[str | None] = field(default_factory=list)
    failures: list[tuple[str, str]] = field(default_factory=list)
    history_persisted: bool = True


def save_results(
    target: Path,
    items: list[dict],
    history: dict[str, dict[str, str | None]],
    persist: Callable[[], bool],
) -> SaveReport:
    report = SaveReport(target)
    known = history.setdefault(path_key(target), {})
    for item in items:
        label = item["filename"]
        try:
            source = dl.result_path(item.get("path"), item.get("workdir"))
            if source is None:
                raise FileNotFoundError("The converted file is no longer available. Reopen StreamTune.")
            source_id = path_key(source)
            # Old releases could store the same job via the system's temp directory alias.
            stored_id = path_key(Path(item["path"]))
            if source_id in known or stored_id in known:
                report.previous.append(known.get(source_id, known.get(stored_id)))
                continue
            saved = copy_to_destination(source, label, target)
        except (OSError, ValueError) as exc:
            report.failures.append((label, str(exc)))
            continue
        known[source_id] = str(saved)
        report.saved.append(saved)
        report.history_persisted = persist()
    return report
