from pathlib import Path
from types import SimpleNamespace

import pytest

import downloader as dl
import limits


def test_conversion_checks_known_item_and_batch_duration(monkeypatch):
    monkeypatch.setattr(limits, "MAX_ITEM_SECONDS", 3600)
    monkeypatch.setattr(limits, "MAX_BATCH_SECONDS", 7200)
    with pytest.raises(limits.LimitError, match="One item"):
        limits.ConversionBudget({"a": 3601})
    budget = limits.ConversionBudget({"a": 3600, "b": 3600, "c": None})
    with pytest.raises(limits.LimitError, match="conversion batch"):
        budget.check_duration("c", 1, required=True)
    with pytest.raises(limits.LimitError, match="unknown"):
        budget.check_duration("c", None, required=True)
    budget.check_duration("b", 3500, required=True)
    budget.check_duration("c", 100, required=True)


def test_budget_counts_multiple_streams_and_jobs_without_double_counting_output(monkeypatch):
    monkeypatch.setattr(limits, "MAX_ITEM_BYTES", 8 * limits.MIB)
    monkeypatch.setattr(limits, "MAX_BATCH_BYTES", 12 * limits.MIB)
    budget = limits.ConversionBudget({})
    budget.record_part("a", "video", 4 * limits.MIB)
    budget.record_part("a", "video", 4 * limits.MIB)
    budget.record_part("a", "audio", 4 * limits.MIB)
    budget.record_output("a", 6 * limits.MIB)
    budget.record_part("b", "media", 4 * limits.MIB)
    with pytest.raises(limits.LimitError, match="conversion batch"):
        budget.record_part("b", "media", 5 * limits.MIB)
    with pytest.raises(limits.LimitError, match="One item"):
        budget.record_part("a", "video", 5 * limits.MIB)


def test_prepare_conversion_checks_temp_volume_and_reports_low_disk(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        limits.shutil, "disk_usage", lambda path: seen.append(path) or SimpleNamespace(free=0)
    )
    with pytest.raises(limits.LimitError, match="Not enough space"):
        limits.prepare_conversion(tmp_path / "missing_work_dir", {"a": 10})
    assert seen == [tmp_path]


@pytest.mark.parametrize("mode", ["metadata", "progress", "output"])
def test_download_stops_oversized_media_and_cleans_partial_work(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(dl, "WORK_DIR", tmp_path)
    monkeypatch.setattr(limits, "MAX_ITEM_BYTES", limits.MIB)

    class FixtureYDL:
        def __init__(self, options):
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def extract_info(self, url, *, download):
            assert download
            assert self.options["max_filesize"] == limits.MIB
            self.options["match_filter"]({}, incomplete=True)
            info = {"duration": 60}
            if mode == "metadata":
                info["requested_formats"] = [{"filesize": limits.MIB // 2}, {"filesize": limits.MIB // 2 + 1}]
            self.options["match_filter"](info, incomplete=False)
            if mode == "progress":
                self.options["progress_hooks"][0](
                    {"status": "downloading", "filename": "media", "downloaded_bytes": limits.MIB + 1}
                )
            if mode != "output":
                pytest.fail("An oversized transfer continued")
            Path(self.options["outtmpl"].replace("%(ext)s", "mp3")).write_bytes(b"a" * (limits.MIB + 1))
            return info

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FixtureYDL)
    with pytest.raises(limits.LimitError, match="One item"):
        dl.download("https://example.com/a", "MP3", "192")
    assert list(tmp_path.glob("job_*")) == []


def test_zip_rejects_large_inputs_before_building_archive(tmp_path, monkeypatch):
    path = tmp_path / "a.mp3"
    path.write_bytes(b"a" * 128)
    monkeypatch.setattr(limits, "MAX_ZIP_BYTES", 1024)
    monkeypatch.setattr(dl, "build_zip", lambda _: pytest.fail("Oversized ZIP should not be built"))
    with pytest.raises(limits.LimitError, match="ZIP export"):
        dl.zip_bytes([("a.mp3", path)])


def test_zip_rechecks_archive_after_build_and_removes_it(tmp_path, monkeypatch):
    path = tmp_path / "a.mp3"
    path.write_bytes(b"a")
    archive = tmp_path / "built.zip"
    archive.write_bytes(b"archive" * 1000)
    monkeypatch.setattr(limits, "MAX_ZIP_BYTES", 2048)
    monkeypatch.setattr(dl, "build_zip", lambda _: archive)
    with pytest.raises(limits.LimitError, match="ZIP export"):
        dl.zip_bytes([("a.mp3", path)])
    assert not archive.exists()


def test_failed_archive_build_removes_partial_file(tmp_path, monkeypatch):
    work = tmp_path / "work"
    monkeypatch.setattr(dl, "WORK_DIR", work)
    with pytest.raises(FileNotFoundError):
        dl.build_zip([("track.mp3", tmp_path / "not-present")])
    assert not list(work.glob("*.zip"))
