import shutil

import pytest

import downloader as dl
import settings


def test_default_and_five_recent_paths_survive_temp_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SETTINGS_FILE", tmp_path / "prefs" / "settings.json")
    monkeypatch.setattr(dl, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(dl, "SAVE_ROOT", tmp_path / "original")
    dl.WORK_DIR.mkdir()
    start, notice = settings.load()
    assert start.default_destination == str(dl.SAVE_ROOT) and not notice
    default = tmp_path / "מוזיקה חדשה"
    preferences = settings.remember(start, default, make_default=True)
    for i in range(7):
        preferences = settings.remember(preferences, tmp_path / str(i))
    preferences = settings.remember(preferences, tmp_path / "4")
    settings.save(preferences)
    shutil.rmtree(dl.WORK_DIR)
    restored, notice = settings.load()
    assert restored.default_destination == str(default) and not notice
    assert restored.recent_destinations == tuple(str(tmp_path / str(i)) for i in (4, 6, 5, 3, 2))


def test_corrupt_settings_fall_back_and_failed_write_does_not_claim_success(tmp_path, monkeypatch):
    profile = tmp_path / "settings.json"
    profile.write_text("not JSON", encoding="utf-8")
    monkeypatch.setattr(settings, "SETTINGS_FILE", profile)
    original, warning = settings.load()
    assert original.default_destination == str(dl.SAVE_ROOT) and warning
    monkeypatch.setattr(settings.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(PermissionError):
        settings.save(original)
    assert profile.read_text(encoding="utf-8") == "not JSON"
    assert list(tmp_path.iterdir()) == [profile]
