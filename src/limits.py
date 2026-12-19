"""Resource budgets for one local conversion batch and browser ZIP exports."""

from __future__ import annotations

import math
import shutil
from pathlib import Path
from threading import Lock

MIB = 1024**2
MAX_ITEM_BYTES = 512 * MIB
MAX_BATCH_BYTES = 2 * 1024 * MIB
MAX_ITEM_SECONDS = 2 * 60**2
MAX_BATCH_SECONDS = 12 * 60**2
DISK_RESERVE_BYTES = 1024 * MIB
MAX_ZIP_BYTES = 128 * MIB


class LimitError(ValueError):
    """A resource limit was reached. The message is safe to display in the app."""


def known_duration(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return 0
    try:
        return float(value) if math.isfinite(value) else 0
    except OverflowError:
        return 0


class ConversionBudget:
    """Track duration and media bytes across parallel jobs in one batch."""

    def __init__(self, durations: dict[str, object]):
        self._lock = Lock()
        self._duration: dict[str, float] = {}
        self._sources: dict[str, dict[str, int]] = {}
        self._output: dict[str, int] = {}
        for url, value in durations.items():
            self.check_duration(url, value)

    def check_duration(self, url: str, value: object, *, required: bool = False) -> None:
        duration = known_duration(value)
        if not duration and required:
            raise LimitError("The media duration is unknown; choose a source with a known length.")
        if duration > MAX_ITEM_SECONDS:
            raise LimitError(f"One item cannot exceed {MAX_ITEM_SECONDS // 3600} hours.")
        if duration:
            with self._lock:
                total = sum(self._duration.values()) - self._duration.get(url, 0) + duration
                if total > MAX_BATCH_SECONDS:
                    raise LimitError(f"The conversion batch cannot exceed {MAX_BATCH_SECONDS // 3600} hours.")
                self._duration[url] = duration

    def _counted_bytes(self, url: str) -> int:
        return max(sum(self._sources.get(url, {}).values()), self._output.get(url, 0))

    def _enforce_bytes(self, url: str, observed: int) -> None:
        if observed > MAX_ITEM_BYTES:
            raise LimitError(f"One item cannot exceed {MAX_ITEM_BYTES // MIB} MiB.")
        others = self._sources.keys() | self._output.keys()
        if observed + sum(self._counted_bytes(key) for key in others if key != url) > MAX_BATCH_BYTES:
            raise LimitError(f"The conversion batch cannot exceed {MAX_BATCH_BYTES // MIB} MiB.")

    def check_source_estimate(self, url: str, amount: int) -> None:
        with self._lock:
            self._enforce_bytes(url, max(amount, self._counted_bytes(url)))

    def record_part(self, url: str, name: str, amount: int) -> None:
        with self._lock:
            parts = self._sources.setdefault(url, {})
            parts[name] = max(parts.get(name, 0), amount)
            self._enforce_bytes(url, self._counted_bytes(url))

    def record_output(self, url: str, amount: int) -> None:
        with self._lock:
            self._output[url] = amount
            self._enforce_bytes(url, self._counted_bytes(url))


def prepare_conversion(work_dir: Path, durations: dict[str, object]) -> ConversionBudget:
    budget = ConversionBudget(durations)
    # Keep room for both downloaded streams and conversion/merge output, plus a reserve.
    needed = DISK_RESERVE_BYTES + 2 * min(MAX_BATCH_BYTES, len(durations) * MAX_ITEM_BYTES)
    disk_path = work_dir if work_dir.is_dir() else work_dir.parent
    try:
        free = shutil.disk_usage(disk_path).free
    except OSError as exc:
        raise LimitError("Could not check free space on the drive used for conversion.") from exc
    if free < needed:
        raise LimitError(
            f"Not enough space on the drive used for conversion ({free // MIB} MiB free; "
            f"{needed // MIB} MiB needed). Free space or convert a smaller batch."
        )
    return budget


def check_zip_size(entries: list[tuple[str, Path]]) -> None:
    # ZIP_STORED does not compress payloads. Include headroom for both ZIP headers and UTF-8 names.
    size = 1024
    for name, path in entries:
        size += path.stat().st_size + 256 + 2 * len(name.encode("utf-8"))
        if size > MAX_ZIP_BYTES:
            raise LimitError(zip_limit_message())


def zip_limit_message() -> str:
    return (
        f"ZIP export is limited to {MAX_ZIP_BYTES // MIB} MiB. "
        "Download files individually or save to a folder."
    )
