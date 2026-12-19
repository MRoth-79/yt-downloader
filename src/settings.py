"""Durable destination preferences, independent of StreamTune's temporary session."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import downloader as dl
from destinations import path_key

SETTINGS_FILE = Path.home() / ".streamtune" / "settings.json"
SETTINGS_VERSION = 1
MAX_RECENT = 5


@dataclass(frozen=True)
class Settings:
    default_destination: str
    recent_destinations: tuple[str, ...] = ()


def _absolute_path(value: object) -> bool:
    return isinstance(value, str) and "\x00" not in value and Path(value).is_absolute()


def _distinct_paths(values: list) -> tuple[str, ...]:
    paths: dict[str, str] = {}
    for value in values:
        if _absolute_path(value):
            paths.setdefault(path_key(Path(value)), value)
    return tuple(paths.values())[:MAX_RECENT]


def load() -> tuple[Settings, str]:
    fallback = Settings(str(dl.SAVE_ROOT))
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != SETTINGS_VERSION:
            raise ValueError("Unknown settings format")
        default = data.get("default_destination")
        recents = data.get("recent_destinations")
        if not _absolute_path(default) or not isinstance(recents, list):
            raise ValueError("Invalid settings")
        return Settings(default, _distinct_paths(recents)), ""
    except FileNotFoundError:
        return fallback, ""
    except (OSError, ValueError):
        return (
            fallback,
            "Could not read destination settings. The original Downloads folder is shown instead.",
        )


def remember(settings: Settings, base: Path, *, make_default: bool = False) -> Settings:
    if make_default:
        return Settings(str(base), settings.recent_destinations)
    recents = _distinct_paths([str(base), *settings.recent_destinations])
    return Settings(settings.default_destination, recents)


def save(settings: Settings) -> None:
    temporary = None
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=SETTINGS_FILE.parent, encoding="utf-8", delete=False
        ) as file:
            temporary = Path(file.name)
            json.dump(
                {
                    "version": SETTINGS_VERSION,
                    "default_destination": settings.default_destination,
                    "recent_destinations": settings.recent_destinations,
                },
                file,
                ensure_ascii=False,
            )
        os.replace(temporary, SETTINGS_FILE)
    finally:
        if temporary is not None:
            dl.remove_file(temporary)
