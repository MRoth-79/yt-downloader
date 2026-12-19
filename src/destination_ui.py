"""Streamlit controls for a shared direct-save destination and completed results."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import streamlit as st

import destinations as ds
import settings
import state as app_state


def _remember(base: Path, *, make_default: bool = False) -> None:
    session = st.session_state
    previous = session.destination_settings
    updated = settings.remember(previous, base, make_default=make_default)
    if updated == previous and not session.destination_settings_notice:
        return
    try:
        settings.save(updated)
    except OSError:
        session.destination_settings_notice = (
            "Could not write destination settings. The change was not remembered."
        )
    else:
        session.destination_settings = updated
        session.destination_settings_notice = ""
        if make_default:
            st.toast("Default destination saved.", icon=":material/check_circle:")


def _make_default() -> None:
    try:
        base = ds.resolve_destination(st.session_state.destination_base)
    except (ValueError, OSError) as exc:
        st.session_state.destination_settings_notice = str(exc)
        return
    _remember(base, make_default=True)


def _choose_recent() -> None:
    recent = st.session_state.destination_recent
    if recent is not None:
        st.session_state.destination_base = recent


def _selection_key(item: dict) -> str:
    return f"select_result_{app_state.digest(item['path'])}"


def _save(paths: list[str], preview: Path) -> None:
    session = st.session_state
    session.folder_save_report = None
    try:
        base = ds.resolve_base(session.destination_base)
        target = ds.resolve_destination(str(base), session.save_folder_name)
        if target != preview:
            raise ValueError("The destination changed. Check the final destination and try again.")
    except (ValueError, OSError) as exc:
        st.toast(str(exc), icon=":material/error:")
        return
    targets = set(paths)
    items = [item for item in session.results if item["path"] in targets]
    if not items:
        return
    report = ds.save_results(target, items, session.saved_items, lambda: app_state.persist_session(session))
    session.folder_save_report = report
    if report.saved:
        _remember(base)


def _show_report(report: ds.SaveReport) -> None:
    counts = (
        f"{len(report.saved)} saved · {len(report.previous)} previously saved · {len(report.failures)} failed"
    )
    if report.failures:
        st.warning(counts)
    else:
        st.success(counts)
    st.caption("Destination of the last save")
    st.text(str(report.destination))
    with st.expander("Save details"):
        for path in report.saved:
            st.text(f"Saved: {path.name}")
        for path in report.previous:
            st.text(
                f"Previously saved: {Path(path).name}" if path else "Previously saved (filename not recorded)"
            )
        for label, error in report.failures:
            st.text(f"Could not save {label}: {error}")
    if not report.history_persisted:
        st.warning(
            "Files were copied, but save history could not be written. "
            "Check the folder before retrying after a restart."
        )


def render(results: list[dict], read_result_path: Callable[[dict], Path]) -> None:
    session = st.session_state
    selected = [item["path"] for item in results if session.get(_selection_key(item))]
    with st.container(border=True, key="save_card"):
        st.markdown("**Save directly to a folder**")
        st.text_input(
            "Destination folder",
            key="destination_base",
            help="Enter a full path on this computer. Folders are created only when you save files.",
        )
        recents = session.destination_settings.recent_destinations
        if recents:
            st.selectbox(
                "Recent destinations", recents, index=None, key="destination_recent", on_change=_choose_recent
            )
        st.text_input("Optional subfolder", key="save_folder_name", placeholder="e.g. Road trip mix")
        st.button(
            "Use as default", on_click=_make_default, help="Remember this base folder for new sessions."
        )
        if session.destination_settings_notice:
            st.warning(session.destination_settings_notice)
        try:
            preview = ds.resolve_destination(session.destination_base, session.save_folder_name)
        except (ValueError, OSError) as exc:
            preview = None
            st.warning(str(exc))
        else:
            st.caption("Final destination")
            st.text(str(preview))
        st.button(
            f"Save selected ({len(selected)})",
            key="save_selected",
            disabled=preview is None or not selected,
            on_click=_save,
            args=(selected, preview),
            width="stretch",
        )
        st.button(
            f"Save all completed ({len(results)})",
            key="save_to_folder",
            disabled=preview is None,
            on_click=_save,
            args=([item["path"] for item in results], preview),
            icon=":material/create_new_folder:",
            width="stretch",
        )
        if session.folder_save_report is not None:
            _show_report(session.folder_save_report)

    for item in results:
        key = app_state.digest(item["path"])
        with st.container(border=True):
            st.checkbox(f"Select {item['filename']}", key=_selection_key(item))
            st.button(
                f"Save {item['filename']} to folder",
                key=f"save_item_{key}",
                disabled=preview is None,
                on_click=_save,
                args=([item["path"]], preview),
                width="stretch",
            )
            st.download_button(
                label=f"Download {item['filename']} in browser",
                data=lambda result=item: read_result_path(result).read_bytes(),
                file_name=item["filename"],
                mime=item["mime"],
                key=f"saved_dl_{key}",
                icon=":material/download:",
                width="stretch",
                on_click="ignore",
            )
