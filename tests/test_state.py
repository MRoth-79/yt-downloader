import downloader as dl
import state


def _item(status=dl.STATUS_PENDING, **extra):
    return {"status": status, "title": "Song", **extra}


# ----------------------------------------------------------------------
# digest, new_item, enqueue
# ----------------------------------------------------------------------
def test_digest_is_short_stable_and_url_specific():
    first = state.digest("https://example.com/a")
    assert first == state.digest("https://example.com/a")
    assert first != state.digest("https://example.com/b")
    assert len(first) == 12


def test_is_queued_matches_by_digest():
    assert state.is_queued(["https://a", "https://b"], "https://b")
    assert not state.is_queued(["https://a"], "https://c")
    assert not state.is_queued([], "https://a")


def test_new_item_is_pending_with_metadata_and_defaults():
    item = state.new_item({"url": "https://a", "title": "Song", "duration": 61, "uploader": None})
    assert item == {
        "status": dl.STATUS_PENDING,
        "title": "Song",
        "thumbnail": "",
        "duration": 61,
        "uploader": "",
        "error": "",
        "detail": "",
        "options": None,
    }


def test_enqueue_adds_every_new_entry_and_skips_duplicates():
    queue = ["https://a"]
    item_state = {"https://a": _item(dl.STATUS_COMPLETED)}
    entries = [
        {"url": "https://a", "title": "Already queued"},
        {"url": "https://b", "title": "B"},
        {"url": "https://c", "title": "C", "duration": 10},
        {"url": "https://b", "title": "Listed twice"},
    ]

    added, duplicates = state.enqueue(queue, item_state, entries)

    assert (added, duplicates) == (2, 2)
    assert queue == ["https://a", "https://b", "https://c"]
    assert item_state["https://a"]["status"] == dl.STATUS_COMPLETED
    assert item_state["https://b"]["title"] == "B"
    assert item_state["https://c"]["status"] == dl.STATUS_PENDING
    assert item_state["https://c"]["duration"] == 10


# ----------------------------------------------------------------------
# restore_session
# ----------------------------------------------------------------------
def test_restore_session_turns_processing_items_back_into_pending():
    data = {
        "queue": ["https://a", "https://b"],
        "item_state": {
            "https://a": _item(dl.STATUS_PROCESSING),
            "https://b": _item(dl.STATUS_COMPLETED),
        },
    }

    restored = state.restore_session(data)

    assert restored["item_state"]["https://a"]["status"] == dl.STATUS_PENDING
    assert restored["item_state"]["https://b"]["status"] == dl.STATUS_PENDING
    assert data["item_state"]["https://a"]["status"] == dl.STATUS_PROCESSING


def test_restore_session_drops_duplicates_and_malformed_entries():
    data = {
        "queue": ["https://a", "https://a", 42, "https://missing", "https://bad"],
        "item_state": {"https://a": _item(), "https://bad": "not a dict"},
    }

    restored = state.restore_session(data)

    assert restored["queue"] == ["https://a"]
    assert list(restored["item_state"]) == ["https://a"]


def test_restore_session_keeps_only_owned_results_and_resets_missing_items(tmp_path, monkeypatch):
    work = tmp_path / "work"
    job = work / "job_valid"
    job.mkdir(parents=True)
    kept = job / "item.mp3"
    kept.write_bytes(b"valid")
    outside = tmp_path / "outside"
    outside.mkdir()
    other = outside / "item.mp3"
    other.write_bytes(b"unrelated")
    monkeypatch.setattr(dl, "WORK_DIR", work)
    urls = ["https://keep", "https://gone", "https://outside", "https://mismatched"]
    data = {
        "queue": urls,
        "item_state": {url: {**_item(dl.STATUS_COMPLETED), "options": ["MP3", "192"]} for url in urls},
        "results": [
            {
                "url": urls[0],
                "path": str(kept),
                "workdir": str(job),
                "title": "Track",
                "filename": "untrusted",
            },
            {"url": urls[1], "path": str(job / "item.mp4"), "workdir": str(job)},
            {"url": urls[2], "path": str(other), "workdir": str(outside)},
            {"url": urls[3], "path": str(kept), "workdir": str(work / "job_wrong")},
            {"url": urls[0], "path": str(kept), "workdir": str(job)},
            "not a dict",
        ],
    }

    restored = state.restore_session(data)
    assert restored["results"] == [
        {
            "url": urls[0],
            "path": str(kept),
            "workdir": str(job),
            "title": "Track",
            "filename": "Track.mp3",
            "mime": "audio/mpeg",
        }
    ]
    assert not dl.needs_conversion(restored["item_state"][urls[0]], "MP3", "192")
    for url in urls[1:]:
        assert restored["item_state"][url]["status"] == dl.STATUS_PENDING
        assert dl.needs_conversion(restored["item_state"][url], "MP3", "192")
    assert outside.is_dir() and other.read_bytes() == b"unrelated"


def test_restore_session_handles_empty_or_wrongly_typed_data():
    expected = {"queue": [], "item_state": {}, "results": [], "saved_items": {}, "saved_items_version": 2}
    assert state.restore_session({}) == expected
    assert state.restore_session({"item_state": [], "saved_items": "x", "queue": None}) == expected
    assert state.restore_session({"queue": 123, "results": 456}) == expected


# ----------------------------------------------------------------------
# defaults, init, snapshot, persist
# ----------------------------------------------------------------------
def test_default_state_returns_fresh_containers():
    first = state.default_state()
    second = state.default_state()
    first["queue"].append("https://a")
    assert second["queue"] == []


def test_init_session_state_fills_defaults_and_restores_once(monkeypatch):
    saved = {"queue": ["https://a"], "item_state": {"https://a": _item(dl.STATUS_PROCESSING)}}
    calls = []
    monkeypatch.setattr(dl, "load_state", lambda: calls.append(1) or saved)
    session = {"draft_url_input": "kept"}

    state.init_session_state(session)
    state.init_session_state(session)

    assert calls == [1]
    assert session["restored"] is True
    assert session["draft_url_input"] == "kept"
    assert session["queue"] == ["https://a"]
    assert session["item_state"]["https://a"]["status"] == dl.STATUS_PENDING
    assert session["ytdlp_job"] is None


def test_session_snapshot_keeps_only_persisted_keys():
    session = {**state.default_state(), "queue": ["https://a"], "restored": True}
    snapshot = state.session_snapshot(session)
    assert set(snapshot) == set(state.PERSISTED_KEYS)
    assert snapshot["queue"] == ["https://a"]


def test_persist_then_restore_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "WORK_DIR", tmp_path)
    monkeypatch.setattr(dl, "STATE_FILE", tmp_path / "session.json")
    session = state.default_state()
    session["queue"] = ["https://a"]
    session["item_state"] = {"https://a": _item(dl.STATUS_PROCESSING)}

    state.persist_session(session)
    restored = state.restore_session(dl.load_state())

    assert restored["queue"] == ["https://a"]
    assert restored["item_state"]["https://a"]["status"] == dl.STATUS_PENDING
