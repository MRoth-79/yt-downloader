from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

import downloader as dl
import limits
import settings

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
PLAYLIST_URL = "https://example.com/playlist?list=abc"
ENTRY_URLS = [f"https://example.com/watch?v={i}" for i in range(1, 4)]


def _playlist(urls=ENTRY_URLS, total=None):
    return {
        "type": "playlist",
        "title": "Mix",
        "total": total or len(urls),
        "entries": [
            {"url": url, "title": f"Song {i}", "thumbnail": "", "duration": 60 + i, "uploader": "Band"}
            for i, url in enumerate(urls, start=1)
        ],
    }


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The real Streamlit app with no network access and a throwaway session file."""
    monkeypatch.setattr(dl, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(settings, "SETTINGS_FILE", tmp_path / "preferences" / "settings.json")
    monkeypatch.setattr(dl, "STATE_FILE", dl.WORK_DIR / "session.json")
    monkeypatch.setattr(dl, "ensure_ffmpeg", lambda: str(tmp_path))
    at = AppTest.from_file(str(MAIN), default_timeout=30)
    at.run()
    assert not at.exception
    return at


def _add(at, url):
    at.text_input(key="draft_url_input").input(url)
    at.button(key="add_to_queue").click().run()
    assert not at.exception


def _toasts(at):
    return [toast.value for toast in at.toast]


def test_add_url_enqueues_every_playlist_entry(app, monkeypatch):
    seen = []
    monkeypatch.setattr(dl, "fetch_info", lambda url: seen.append(url) or _playlist())

    _add(app, PLAYLIST_URL)

    assert seen == [PLAYLIST_URL]
    assert app.session_state["queue"] == ENTRY_URLS
    states = app.session_state["item_state"]
    assert [states[url]["title"] for url in ENTRY_URLS] == ["Song 1", "Song 2", "Song 3"]
    assert {states[url]["status"] for url in ENTRY_URLS} == {dl.STATUS_PENDING}
    assert _toasts(app) == ["Added 3 items from “Mix”."]
    assert dl.load_state()["queue"] == ENTRY_URLS
    assert app.text_input(key="draft_url_input").value == ""


def test_add_url_skips_playlist_entries_already_queued(app, monkeypatch):
    monkeypatch.setattr(dl, "fetch_info", lambda url: _playlist(ENTRY_URLS[:1]))
    _add(app, PLAYLIST_URL)

    monkeypatch.setattr(dl, "fetch_info", lambda url: _playlist(total=450))
    _add(app, PLAYLIST_URL)

    assert app.session_state["queue"] == ENTRY_URLS
    assert _toasts(app) == [
        "Added 2 items from “Mix”. 1 item already in the queue was skipped. "
        f"Only the first {dl.MAX_PLAYLIST_ITEMS} of 450 items were read."
    ]

    monkeypatch.setattr(dl, "fetch_info", lambda url: _playlist())
    _add(app, PLAYLIST_URL)

    assert app.session_state["queue"] == ENTRY_URLS
    assert _toasts(app) == ["Every item from “Mix” is already in the queue."]


def test_add_url_single_video_behaviour_is_unchanged(app, monkeypatch):
    info = {"title": "Song", "thumbnail": "https://img/1.jpg", "duration": 65, "uploader": "Band"}
    monkeypatch.setattr(dl, "fetch_info", lambda url: dict(info))
    url = "https://example.com/watch?v=9&list=abc"

    _add(app, url)

    assert app.session_state["queue"] == [url]
    assert app.session_state["item_state"][url] == {
        **info,
        "status": dl.STATUS_PENDING,
        "error": "",
        "detail": "",
        "options": None,
    }
    assert _toasts(app) == [dl.playlist_notice(url)]

    _add(app, url)

    assert app.session_state["queue"] == [url]
    assert _toasts(app) == ["That link is already in the queue."]


def test_missing_result_is_retryable_and_new_result_can_be_saved(tmp_path, monkeypatch):
    work_root = tmp_path / "work"
    save_root = tmp_path / "saved"
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    original = unrelated / "item.mp3"
    original.write_bytes(b"unrelated")
    monkeypatch.setattr(dl, "WORK_DIR", work_root)
    monkeypatch.setattr(settings, "SETTINGS_FILE", tmp_path / "preferences" / "settings.json")
    monkeypatch.setattr(dl, "STATE_FILE", work_root / "session.json")
    monkeypatch.setattr(dl, "SAVE_ROOT", save_root)
    monkeypatch.setattr(dl, "ensure_ffmpeg", lambda: str(tmp_path))
    url = ENTRY_URLS[0]
    dl.save_state(
        {
            "queue": [url],
            "item_state": {url: {"title": "Track", "status": "completed", "options": ["MP3", "192"]}},
            "results": [{"url": url, "path": str(original), "workdir": str(unrelated)}],
        }
    )
    new_job = work_root / "job_retry"

    def fake_download(url, fmt, quality, on_progress, *, budget):
        new_job.mkdir()
        path = new_job / "item.mp3"
        path.write_bytes(b"new")
        return dl.Download(url, "Track", "Track.mp3", path, "audio/mpeg", new_job)

    monkeypatch.setattr(dl, "download", fake_download)
    monkeypatch.setattr(limits.shutil, "disk_usage", lambda _: SimpleNamespace(free=8 * 1024 * limits.MIB))
    app = AppTest.from_file(str(MAIN), default_timeout=30).run()
    assert not app.exception
    assert app.session_state["results"] == []
    assert app.session_state["item_state"][url]["status"] == dl.STATUS_PENDING

    app.button(key="start_conversion").click().run()
    assert not app.exception
    assert app.session_state["item_state"][url]["status"] == dl.STATUS_COMPLETED
    app.text_input(key="save_folder_name").input("Mix").run()
    app.button(key="save_to_folder").click().run()
    assert not app.exception
    saved = save_root / "Mix" / "Track.mp3"
    assert saved.read_bytes() == b"new"

    remove_button = next(button for button in app.button if button.label == "Remove")
    remove_button.click().run()
    assert not app.exception
    assert not new_job.exists()
    assert saved.read_bytes() == b"new"
    assert original.read_bytes() == b"unrelated"


def test_low_disk_shows_warning_without_starting_download(app, monkeypatch):
    url = ENTRY_URLS[0]
    app.session_state["queue"] = [url]
    app.session_state["item_state"] = {url: {"duration": 60, "title": "Track", "status": "pending"}}
    monkeypatch.setattr(limits.shutil, "disk_usage", lambda _: SimpleNamespace(free=1))
    monkeypatch.setattr(dl, "download", lambda *a, **kw: pytest.fail("No download may start on low disk"))
    app.run()

    app.button(key="start_conversion").click().run()
    assert not app.exception
    assert app.session_state["item_state"][url]["status"] == dl.STATUS_PENDING
    assert any("Not enough space" in warning.value for warning in app.warning)


@pytest.mark.parametrize("zip_limit, show_zip", [(1024, False), (4096, True)])
def test_zip_limit_shows_warning_and_keeps_individual_downloads(
    app, tmp_path, monkeypatch, zip_limit, show_zip
):
    monkeypatch.setattr(limits, "MAX_ZIP_BYTES", zip_limit)
    results = []
    for i, url in enumerate(ENTRY_URLS[:2]):
        job = dl.WORK_DIR / f"job_{i}"
        job.mkdir(parents=True)
        path = job / "item.mp3"
        path.write_bytes(b"test")
        results.append(
            {
                "url": url,
                "workdir": str(job),
                "path": str(path),
                "filename": f"Track {i}.mp3",
                "mime": "audio/mpeg",
            }
        )
    app.session_state["results"] = results

    app.run()
    assert not app.exception
    assert len(app.get("download_button")) == (3 if show_zip else 2)
    assert any("ZIP export is limited" in warning.value for warning in app.warning) is not show_zip


def _finished_results(app):
    results = []
    for i, url in enumerate(ENTRY_URLS):
        job = dl.WORK_DIR / f"job_done_{i}"
        job.mkdir(parents=True)
        path = job / "item.mp3"
        path.write_bytes(f"track {i + 1}".encode())
        results.append(
            {
                "url": url,
                "title": f"Track {i + 1}",
                "path": str(path),
                "workdir": str(job),
                "mime": "audio/mpeg",
                "filename": f"Track {i + 1}.mp3",
            }
        )
    app.session_state["results"] = results
    app.run()
    assert not app.exception
    return results


def test_shared_destination_saves_one_selected_and_all_without_duplicates(app, tmp_path):
    _finished_results(app)
    base = tmp_path / "יעד מוזיקה"
    app.text_input(key="destination_base").input(str(base)).run()
    assert not base.exists()
    assert str(base.resolve()) in [text.value for text in app.text]
    assert app.button(key="save_selected").disabled

    next(button for button in app.button if button.label == "Save Track 1.mp3 to folder").click().run()
    assert not app.exception
    assert sorted(path.name for path in base.iterdir()) == ["Track 1.mp3"]
    app.checkbox[0].check().run()
    app.checkbox[1].check().run()
    app.button(key="save_selected").click().run()
    assert not app.exception
    assert sorted(path.name for path in base.iterdir()) == ["Track 1.mp3", "Track 2.mp3"]
    assert "1 saved · 1 previously saved · 0 failed" in [msg.value for msg in app.success]

    app.button(key="save_to_folder").click().run()
    app.button(key="save_to_folder").click().run()
    assert not app.exception
    assert sorted(path.name for path in base.iterdir()) == ["Track 1.mp3", "Track 2.mp3", "Track 3.mp3"]
    assert "0 saved · 3 previously saved · 0 failed" in [msg.value for msg in app.success]
    assert len(app.get("download_button")) == 4
    assert settings.load()[0].recent_destinations == (str(base.resolve()),)
    assert settings.load()[0].default_destination == str(dl.SAVE_ROOT)


def test_set_default_recent_switch_and_new_result_do_not_reuse_old_selection(app, tmp_path):
    rows = _finished_results(app)
    default = tmp_path / "Remembered music"
    ad_hoc = tmp_path / "One-time save"
    app.text_input(key="destination_base").input(str(default)).run()
    next(button for button in app.button if button.label == "Use as default").click().run()
    assert not default.exists()
    assert settings.load()[0].default_destination == str(default.resolve())

    app.text_input(key="destination_base").input(str(ad_hoc)).run()
    app.button(key="save_to_folder").click().run()
    assert settings.load()[0].default_destination == str(default.resolve())
    app.text_input(key="destination_base").input(str(default)).run()
    app.selectbox(key="destination_recent").select(str(ad_hoc.resolve())).run()
    assert not app.exception
    assert app.text_input(key="destination_base").value == str(ad_hoc.resolve())

    app.checkbox[0].check().run()
    new_work = dl.WORK_DIR / "job_new"
    new_work.mkdir()
    new_path = new_work / "item.mp3"
    new_path.write_bytes(b"replacement")
    app.session_state["results"] = [{**rows[0], "path": str(new_path), "workdir": str(new_work)}, *rows[1:]]
    app.run()
    assert app.button(key="save_selected").disabled
    next(button for button in app.button if button.label == "Save Track 1.mp3 to folder").click().run()
    assert not app.exception
    assert (ad_hoc / "Track 1_1.mp3").read_bytes() == b"replacement"
