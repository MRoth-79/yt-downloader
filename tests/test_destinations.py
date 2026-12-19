from pathlib import Path

import pytest

import destinations as ds
import downloader as dl


def _result(work: Path, index: int, *, filename: str = "Track.mp3") -> dict:
    job = work / f"job_{index}"
    job.mkdir(parents=True)
    path = job / "item.mp3"
    path.write_bytes(f"fixture {index}".encode())
    return {
        "url": "https://example.invalid/same",
        "filename": filename,
        "workdir": str(job),
        "path": str(path),
    }


def test_preview_accepts_absolute_base_with_or_without_child_without_writes(tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "WORK_DIR", tmp_path / "work")
    base = tmp_path / "מוזיקה וגיבוי"
    assert ds.resolve_destination(str(base), "") == base.resolve()
    assert ds.resolve_destination(str(base), "Mix") == (base / "Mix").resolve()
    assert not base.exists()
    with pytest.raises(ValueError, match="absolute"):
        ds.resolve_destination("relative")
    with pytest.raises(ValueError, match="single folder"):
        ds.resolve_destination(str(base), "several/folders")
    with pytest.raises(ValueError, match="outside"):
        ds.resolve_destination(str(dl.WORK_DIR / "job_test"))
    base.write_text("fixture", encoding="utf-8")
    with pytest.raises(ValueError, match="points to a file"):
        ds.resolve_destination(str(base))


def test_unavailable_destination_does_not_fall_back(tmp_path, monkeypatch):
    work = tmp_path / "work"
    monkeypatch.setattr(dl, "WORK_DIR", work)
    monkeypatch.setattr(dl, "SAVE_ROOT", tmp_path / "fallback")
    item = _result(work, 0)
    target = ds.resolve_destination(str(tmp_path / "disconnected"))
    mkdir = Path.mkdir

    def unavailable(path, *args, **kwargs):
        if path == target:
            raise PermissionError("Drive unavailable")
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", unavailable)
    report = ds.save_results(target, [item], {}, lambda: True)
    assert report.saved == []
    assert report.failures == [("Track.mp3", "Drive unavailable")]
    assert not dl.SAVE_ROOT.exists() and not target.exists()


def test_save_avoids_case_only_collisions_and_records_actual_name(tmp_path, monkeypatch):
    work = tmp_path / "work"
    monkeypatch.setattr(dl, "WORK_DIR", work)
    item = _result(work, 0, filename="song.mp3")
    target = ds.resolve_destination(str(tmp_path / "saved"))
    target.mkdir()
    original = target / "Song.mp3"
    original.write_bytes(b"existing")
    history = {}
    report = ds.save_results(target, [item], history, lambda: True)
    assert report.saved == [target / "song_1.mp3"]
    assert list(history[ds.path_key(target)].values()) == [str(report.saved[0])]
    assert original.read_bytes() == b"existing"
    dl.discard_workdir(item["workdir"])
    assert report.saved[0].read_bytes() == b"fixture 0"


def test_partial_copy_is_removed_and_retry_only_copies_misses(tmp_path, monkeypatch):
    work = tmp_path / "work"
    monkeypatch.setattr(dl, "WORK_DIR", work)
    items = [_result(work, index) for index in range(3)]
    target = ds.resolve_destination(str(tmp_path / "saved"))
    history = {}
    snapshots = []
    original = ds.shutil.copy2

    def persist():
        snapshots.append(history[ds.path_key(target)].copy())
        return True

    def fail_middle(source, staged):
        if source.parent.name == "job_1":
            staged.write_bytes(b"incomplete")
            raise OSError("Fixture copy failure")
        return original(source, staged)

    monkeypatch.setattr(ds.shutil, "copy2", fail_middle)
    first = ds.save_results(target, items, history, persist)
    assert [path.name for path in first.saved] == ["Track.mp3", "Track_1.mp3"]
    assert first.failures == [("Track.mp3", "Fixture copy failure")]
    assert [len(snapshot) for snapshot in snapshots] == [1, 2]
    assert not list(target.glob("*.part"))

    monkeypatch.setattr(ds.shutil, "copy2", original)
    second = ds.save_results(target, items, history, persist)
    assert len(second.previous) == 2 and not second.failures
    assert [path.name for path in second.saved] == ["Track_2.mp3"]
    assert second.saved[0].read_bytes() == b"fixture 1"
    assert sorted(path.read_bytes() for path in target.iterdir()) == [
        b"fixture 0",
        b"fixture 1",
        b"fixture 2",
    ]


def test_migration_marks_only_original_root_and_has_no_guessed_name(tmp_path, monkeypatch):
    work = tmp_path / "work"
    monkeypatch.setattr(dl, "WORK_DIR", work)
    monkeypatch.setattr(dl, "SAVE_ROOT", tmp_path / "old")
    item = _result(work, 0)
    legacy = {"saved_items": {"Mix": [item["path"], 4], "invalid/child": [item["path"]], "Bad": None}}
    history = ds.migrate_history(legacy)
    assert ds.migrate_history({"saved_items_version": 2, "saved_items": history}) == history
    old = ds.resolve_destination(str(dl.SAVE_ROOT), "Mix")
    planned = ds.resolve_destination(str(tmp_path / "new"), "Mix")
    assert ds.save_results(old, [item], history, lambda: True).previous == [None]
    assert not old.exists()
    assert ds.save_results(planned, [item], history, lambda: True).saved == [planned / "Track.mp3"]


def test_copy_fallback_reserves_name_and_cleans_failed_write(tmp_path, monkeypatch):
    staged = tmp_path / "copy.part"
    staged.write_bytes(b"complete")
    target = tmp_path / "Track.mp3"
    target.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        ds._copy_without_links(staged, target)
    assert target.read_bytes() == b"existing"
    target.unlink()

    def interrupted(source, output):
        output.write(b"incomplete")
        raise OSError("Fixture interruption")

    monkeypatch.setattr(ds.shutil, "copyfileobj", interrupted)
    with pytest.raises(OSError, match="Fixture interruption"):
        ds._copy_without_links(staged, target)
    assert not target.exists()
    assert staged.read_bytes() == b"complete"
