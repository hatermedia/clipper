from __future__ import annotations

import inspect
from pathlib import Path

import pytest

PySide6 = pytest.importorskip("PySide6")

import os  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from clipper.desktop import MainWindow, PendingVerifyWorker  # noqa: E402
from clipper.update import ReleaseInfo  # noqa: E402


@pytest.fixture
def qapp():
    """A real QApplication so predicates run against real Qt objects.

    Function-scoped and torn down afterwards: ``clipper.desktop.main()``
    constructs its own QApplication, and two singletons cannot coexist.
    """

    created = QApplication.instance() is None
    app = QApplication.instance() or QApplication([])
    yield app
    if created:
        app.quit()
        app.shutdown()
        del app


def test_screen_clamp_uses_logical_available_geometry() -> None:
    source = inspect.getsource(MainWindow._clamp_to_screen)
    assert "availableGeometry()" in source
    assert "devicePixelRatioF" not in source
    assert "/ self.devicePixelRatio" not in source


def test_titlebar_hit_testing_uses_laid_out_header_and_widgets() -> None:
    source = inspect.getsource(MainWindow.nativeEvent)
    assert "_header_layout" in source
    assert "childAt" in source
    assert "QAbstractButton" in source


def test_update_button_has_no_mnemonic_ampersand() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert 'setText("Restart and install")' in source
    assert "Restart & install" not in source


def test_tooltips_have_delay_and_click_guards() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "self._show_timer.setInterval(1000)" in source
    assert "self._hide_timer.setInterval(500)" in source
    assert "QWidget#TitleBar" in source
    assert "QToolTip.showText" in source


def test_highlights_are_flat_and_use_inline_player() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "InlineClipPreview" in source
    assert "setRootIsDecorated(False)" in source
    assert "itemClicked.connect" not in source
    assert "_open_clip_preview" not in source
    assert "self.preview_player.load" in source


def test_ai_setup_uses_managed_runtime_not_an_ollama_installer() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "OllamaInstallWorker" not in source
    assert "Install Ollama" not in source
    assert "install_prerequisite" not in source
    assert "LlamaInstallWorker" in source
    assert "ai_setup_progress" in source
    assert "https://ollama.com/download" not in source


def test_browse_and_drop_zone_open_native_pickers_directly() -> None:
    source = inspect.getsource(MainWindow.choose_input)
    assert "choose_folder" in source
    assert "QMenu" not in source
    full = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "self.drop.clicked.connect(self.choose_video)" in full
    assert "QFileDialog.getExistingDirectory" in full
    assert "QFileDialog.getOpenFileName" in full


def test_legacy_ai_mode_and_game_picker_are_removed() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "Fast review" not in source
    assert "Lite review" not in source
    assert "legacy peak-only" not in source
    assert "self.ai_game" not in source
    assert "self.ai_mode." not in source
    assert "self.ai." not in source
    assert "ai_game=\"auto\"" in source
    assert "ai_mode=\"director\"" in source
    assert "Local AI director" in source
    assert "is_supported_vision_model" in source
    assert "QInputDialog.getItem" in source
    assert "launch_ollama_server" in source
    assert "self.left_scroll" in source
    assert "Other local models" not in source
    assert "Custom model" not in source


def test_frame_accurate_reencode_and_discord_copy_are_removed() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "Frame-accurate re-encode" not in source
    assert "self.reencode" not in source
    assert "Discord" not in source
    assert "Lossless cuts" in source
    assert "heuristic-only" not in source
    assert "turn off" not in source.lower()


def test_export_summary_names_the_single_audio_track_for_every_format(qapp) -> None:
    from types import SimpleNamespace

    from PySide6.QtWidgets import QComboBox, QLabel

    from clipper.presets import preset_choices

    widgets = SimpleNamespace(
        export_preset=QComboBox(), export_note=QLabel(), reframe_mode=QComboBox(), _job_running=False,
    )
    for preset in preset_choices():
        widgets.export_preset.addItem(preset.label, preset.id)
        widgets.export_preset.setCurrentIndex(widgets.export_preset.count() - 1)
        MainWindow._export_preset_changed(widgets)
        assert "First audio track only" in widgets.export_note.text()
        assert "first audio track" in widgets.export_note.toolTip()
        if preset.lossless:
            assert "earlier footage" in widgets.export_note.toolTip()


def test_update_flow_persists_and_resumes_pending_installer() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "_resume_pending_update" in source
    assert "save_pending_update" in source
    assert "load_pending_update" in source
    assert "cached_installer_path" in source
    assert "launch_installer" in source
    update_source = (Path(inspect.getsourcefile(MainWindow)).parent / "update.py").read_text(
        encoding="utf-8"
    )
    assert "_wait_for_helper_marker" in update_source
    assert "helper did not confirm startup" in update_source


def test_close_event_stops_previews_workers_and_ffmpeg() -> None:
    source = inspect.getsource(MainWindow.closeEvent)
    assert "ClipPreviewDialog" in source
    assert "terminate_active_processes" in source
    assert "cleanup_download" in source
    assert "self._update_shutdown" in source

def test_gui_exposes_grouped_models_and_intentional_empty_states() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "_add_combo_header" in source
    assert '"Managed by Clipper"' in source
    assert '"Ollama"' in source
    assert '"Other Ollama models"' not in source
    assert "_custom_ollama_models" not in source
    assert "No highlights yet" in source
    assert "No clip selected" in source
    assert "partially ready" in source
    assert "Quick start" in source
    assert "Also lowers threads and proxy resolution." in source
    assert "Low or busy GPU memory may swap models even when off." in source
    assert "Connect local server" in source
    assert "Local server" in source
    assert "GPU helps decode/encode" not in source

def test_long_tooltips_are_wrapped() -> None:
    from clipper.desktop import _wrap_tooltip

    text = (
        "This is a deliberately long tooltip that would otherwise stretch "
        "across the entire desktop and look unpolished."
    )
    wrapped = _wrap_tooltip(text, width=42)
    assert max(len(line) for line in wrapped.splitlines()) <= 42

def test_desktop_exposes_library_presets_evidence_and_queue() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "ClipLibrary" in source
    assert "ScanWorkflow" in source
    assert "Why this clip?" in source
    assert "Watch folders and scan queue" in source
    assert "ROLE_CLIP_ID" in source
    assert "record_exports" in source
    assert "reframe_mode" in source
    assert "export_preset" in source
    assert "Only when idle" in source


def test_empty_scan_warnings_are_rendered_in_the_tree() -> None:
    source = inspect.getsource(MainWindow._append_analysis)
    assert "analysis.warnings" in source
    assert 'QColor("#d8a23f")' in source
    assert "addTopLevelItem" in source


def test_failed_files_show_the_full_reason() -> None:
    source = inspect.getsource(MainWindow._append_analysis)
    assert "ROLE_ERROR" in source
    assert "setToolTip(6, analysis.error)" in source

    preview = inspect.getsource(MainWindow._show_preview)
    assert "_show_failure" in preview

    failure = inspect.getsource(MainWindow._show_failure)
    assert "html.escape(message)" in failure
    assert "Scan failed for this file" in failure


def test_live_scan_rows_show_evidence_before_clip_ids_exist(qapp) -> None:
    """A row appended mid-scan must fill 'Why this clip?' right away.

    Clip ids are minted when the finished scan is saved to the Library, so a
    live row has no id while detection runs. The evidence tab looks up the
    selected clip through the row, not through that id, or every selection
    during a scan showed the empty placeholder.
    """

    import shutil

    import clipper.desktop as desktop
    from clipper.models import ClipWindow, FileAnalysis, MediaInfo

    window = desktop.MainWindow(diagnostic=True)
    folder = window._diagnostic_dir
    try:
        clip = ClipWindow(
            start=10.0,
            end=25.0,
            peak=15.0,
            score=0.82,
            reason="AI round (HUD): VICTORY",
            evidence={
                "kind": "round",
                "model": "lfm3-omni",
                "confidence": 0.82,
                "director": "VICTORY banner is visible",
                "transcript": [
                    {"start": 12.0, "text": "no way", "tags": "LAUGH"},
                ],
                "hud": [{"time": 14.0, "text": "VICTORY"}],
            },
        )
        analysis = FileAnalysis(
            path="C:/footage/match.mp4",
            name="match.mp4",
            info=MediaInfo(path="C:/footage/match.mp4", duration=120.0),
            clips=[clip],
            previews=[""],
        )
        # The live path: no summary yet, ids not assigned yet.
        window._append_analysis(analysis)
        current = window.tree.currentItem()
        assert current is not None
        assert current.data(0, desktop.ROLE_CLIP_ID) == ""
        assert window.summary is None
        assert window._clip_for_item(current) is clip
        text = window.evidence.toPlainText()
        assert "Select a clip to see the transcript" not in text
        assert "AI round (HUD): VICTORY" in text
        assert "VICTORY banner is visible" in text
        assert "no way" in text
        # No id yet, so a note could not be saved: the fields stay closed.
        assert window.note_edit.isEnabled() is False
        assert window.tags_edit.isEnabled() is False
        # Selecting again keeps the panel populated.
        window.tree.setCurrentItem(current)
        assert "Select a clip" not in window.evidence.toPlainText()

        # The finished scan mints ids; the same row now saves notes.
        clip.id = "clip-1"
        window.summary = desktop.AnalysisSummary(
            files=[analysis], input_path="C:/footage", scan_id="scan-1"
        )
        window.library_scan_id = "scan-1"
        window._show_preview(current)
        assert window.note_edit.isEnabled() is True
        assert window.tags_edit.isEnabled() is True
        # A failure row and the empty state both close the fields again.
        window._show_failure("AI director failed")
        assert window.note_edit.isEnabled() is False
        window._show_evidence(None)
        assert window.note_edit.isEnabled() is False
        assert window.tags_edit.isEnabled() is False
    finally:
        window._diagnostic_dir = None
        window.close()
        window.deleteLater()
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)


def test_failed_scans_are_not_marked_as_seen() -> None:
    source = inspect.getsource(MainWindow._on_queue_done)
    assert "and not analysis.error" in source
    assert "if seen:" in source


def test_queue_job_fails_when_a_file_could_not_be_scanned() -> None:
    source = inspect.getsource(MainWindow._on_queue_done)
    assert "self.workflow.fail(job_id, reason)" in source
    assert "if failed:" in source


def test_status_reports_a_stopped_scan_instead_of_saving_clips() -> None:
    source = inspect.getsource(MainWindow._on_analyzed)
    assert "could not be scanned" in source
    assert "failed files are not marked as seen" in source


def test_instance_lock_waits_out_an_update_relaunch() -> None:
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    start = source.index("def _acquire_instance_lock")
    body = source[start : start + 1600]
    assert "deadline" in body
    assert "time.sleep" in body
    assert "setStaleLockTime(30_000)" in body


def test_ai_model_picker_only_lists_managed_and_local_server_models() -> None:
    source = inspect.getsource(MainWindow._populate_ai_model_combo)
    assert '"Ollama"' not in source
    assert "Connect local server" in source
    assert "SERVER_PREFIX" in source


def test_audio_review_respects_off_across_refresh_and_restart(qapp, monkeypatch) -> None:
    import clipper.desktop as desktop

    monkeypatch.setattr(desktop, "ollama_status", lambda **kwargs: {"ok": False})
    monkeypatch.setattr(desktop, "model_ready", lambda spec: True)
    monkeypatch.setattr(desktop, "runtime_ready", lambda: True)
    window = desktop.MainWindow(diagnostic=True)
    try:
        combo = window.ai_ears_combo
        model = desktop.LFM3_OMNI_2B.id
        assert window._current_ears_model() == model
        window._save_settings()
        combo.setCurrentIndex(combo.findData(""))
        assert not window._current_ears_model()
        # A refresh after another download must keep a change that hasn't
        # yet been written to settings, even when the stored model is ready.
        window._refresh_ai_models()
        assert not window._current_ears_model()
        assert not window._build_settings().ai_ears
        assert "off" in window.ai_state.toolTip()
        window._save_settings()
        assert window.qsettings.contains("ai_ears_model")
        combo.clear()
        window._populate_ears_combo()
        assert combo.currentText() == "Off"
        # Completing an explicit Audio ears installation can select it.
        window._populate_ears_combo(model)
        assert window._current_ears_model() == model
        window._populate_ears_combo("")
        assert combo.currentText() == "Off"
        # An unavailable saved model cannot silently switch providers.
        window.qsettings.setValue("ai_ears_model", "lfm3-omni")
        combo.clear()
        window._populate_ears_combo()
        assert combo.currentText() == "Off"
    finally:
        window.close()
        desktop._cleanup_diagnostic_dir(window)


def test_cancelling_first_server_connection_preserves_selection(qapp, monkeypatch) -> None:
    import clipper.desktop as desktop

    monkeypatch.setattr(desktop, "ollama_status", lambda **kwargs: {"ok": False})
    monkeypatch.setattr(desktop, "model_ready", lambda spec: True)
    monkeypatch.setattr(desktop, "runtime_ready", lambda: True)
    monkeypatch.setattr(desktop.QInputDialog, "getText", lambda *a, **kw: ("", False))
    window = desktop.MainWindow(diagnostic=True)
    try:
        picker = window.ai_model
        initial = window._current_ai_model()
        assert initial
        picker.setCurrentIndex(picker.findData(desktop.CONNECT_SERVER))
        assert window._current_ai_model() == initial
        assert window._vision_ready()
        window._select_ai_model("gemma4-12b")
        picker.setCurrentIndex(picker.findData(desktop.CONNECT_SERVER))
        assert window._current_ai_model() == "gemma4-12b"
        assert "Gemma" in picker.toolTip()
        window._save_settings()
        assert window.qsettings.value("ai_model") == "gemma4-12b"
    finally:
        window.close()
        desktop._cleanup_diagnostic_dir(window)


def test_managed_setup_shows_progress_and_honors_cancel(qapp, monkeypatch) -> None:
    import clipper.desktop as desktop

    installed = {"minicpm-o-4.5"}
    prompts = []
    warnings = []

    def agree(parent, title, message, **kwargs):
        prompts.append((title, message, kwargs["detail"]))
        return True

    class Transfer(desktop.LlamaInstallWorker):
        """Run the real UI slots with controlled, network-free transfers."""

        def start(self):
            self.progress.emit(502_000_000, 1_099_630_080)

        def isRunning(self):
            return True

    monkeypatch.setattr(desktop, "ollama_status", lambda **kwargs: {"ok": False})
    monkeypatch.setattr(desktop, "model_ready", lambda spec: spec.id in installed)
    monkeypatch.setattr(desktop, "runtime_ready", lambda: True)
    monkeypatch.setattr(desktop, "LlamaInstallWorker", Transfer)
    monkeypatch.setattr(desktop, "ask_confirm", agree)
    monkeypatch.setattr(desktop, "show_message", lambda *a, **kw: warnings.append(a[2]))
    window = desktop.MainWindow(diagnostic=True)
    try:
        assert window._current_ai_model() == "minicpm-o-4.5"
        assert window.ai_setup.isHidden()
        assert window.analyze_btn.isEnabled()
        window.install_ears_btn.click()
        worker = window.llama_install_worker
        assert worker and worker.for_ears
        assert window._busy()
        assert "2.05 GB" in prompts[0][1] and "commercial" in prompts[0][1]
        assert desktop.LFM3_OMNI_2B.license_url in prompts[0][2]
        assert window.ai_setup.isVisibleTo(window)
        assert window.ai_setup_progress.isVisibleTo(window)
        assert window.cancel_ai_btn.isVisibleTo(window)
        assert window.ai_state.text() == "setting up"
        assert "45%" in window.ai_setup_status.text()
        assert not window.analyze_btn.isEnabled()
        assert not window.ai_model.isEnabled()
        assert not window.ai_ears_combo.isEnabled()
        assert not window.install_ears_btn.isEnabled()
        window._install_ears()
        assert window.llama_install_worker is worker
        window.cancel_ai_btn.click()
        assert worker.cancelled
        assert not window.cancel_ai_btn.isEnabled()
        worker.progress.emit(55, 100)
        worker.status.emit("Late update")
        assert "Cancelling" in window.ai_setup_status.text()
        worker.done.emit(False, "Model download cancelled.")
        assert not warnings and not window._busy()
        assert not window._current_ears_model()
        assert window.analyze_btn.isEnabled()
        assert window.ai_setup.isHidden()
        assert "cancelled" in window.status.text()
        window.install_ears_btn.click()
        assert len(prompts) == 1
        installed.add(desktop.LFM3_OMNI_2B.id)
        window.llama_install_worker.done.emit(True, "Ready.")
        assert window._build_settings().ai_ears
        assert window._current_ears_model() == desktop.LFM3_OMNI_2B.id
        assert window._current_ai_model() == "minicpm-o-4.5"
        assert not window._busy()
        # Another installed tier cannot hide the selected tier's setup.
        window.ai_model.setCurrentIndex(window.ai_model.findData("gemma4-12b"))
        assert window.ai_setup.isVisibleTo(window)
        assert not window.analyze_btn.isEnabled()
        window.download_model_btn.click()
        assert window.llama_install_worker.spec.id == "gemma4-12b"
        assert window.ai_setup_progress.isVisibleTo(window)
        window.llama_install_worker.done.emit(False, "Check the connection.")
        assert warnings == ["Check the connection."]
        assert window.ai_setup_status.text() == warnings[0]
        assert window.download_model_btn.isEnabled()
        assert window.cancel_ai_btn.isHidden()
        assert window.ai_setup_progress.isHidden()
    finally:
        window.llama_install_worker = None
        window.close()
        desktop._cleanup_diagnostic_dir(window)


def test_vision_setup_completes_on_the_ui_thread_with_audio_off(qapp, monkeypatch) -> None:
    import clipper.desktop as desktop

    installed = set()
    prompts = []
    monkeypatch.setattr(desktop, "ollama_status", lambda **kwargs: {"ok": False})
    monkeypatch.setattr(desktop, "runtime_ready", lambda: "runtime" in installed)
    monkeypatch.setattr(desktop, "model_ready", lambda spec: spec.id in installed)
    monkeypatch.setattr(desktop, "install_runtime", lambda **kw: installed.add("runtime"))
    monkeypatch.setattr(desktop, "install_model", lambda spec, **kw: installed.add(spec.id))
    monkeypatch.setattr(
        desktop, "ask_confirm", lambda *a, **kw: prompts.append(a[2]) or True
    )
    window = desktop.MainWindow(diagnostic=True)
    try:
        window.ai_model.setCurrentIndex(window.ai_model.findData(desktop.LFM3_OMNI_2B.id))
        assert window.ai_ears_combo.currentText() == "Off"
        window.download_model_btn.click()
        assert "749 MB" in prompts[0]
        worker = window.llama_install_worker
        assert worker and worker.wait(5000)
        qapp.processEvents()
        assert window.llama_install_worker is None
        assert installed == {"runtime", desktop.LFM3_OMNI_2B.id}
        assert window.analyze_btn.isEnabled()
        assert not window._build_settings().ai_ears
        assert window.ai_setup.isHidden()
    finally:
        window.close()
        desktop._cleanup_diagnostic_dir(window)


def test_startup_resume_verifies_but_never_auto_installs() -> None:
    source = inspect.getsource(MainWindow._resume_pending_update)
    # The GUI never reads or hashes the record; it only starts the worker.
    assert "load_pending_update" not in source
    assert "_start_pending_verification(user_initiated=False)" in source
    assert "auto=True" not in source
    worker = inspect.getsource(PendingVerifyWorker)
    assert "load_pending_update(require_verification=False)" in worker
    assert "verify_pending_update" in worker
    # A verification result is only ever a prompt; the worker never installs.
    assert "launch_installer" not in worker
    assert "_install_update" not in worker


def test_gui_install_always_requires_an_explicit_click() -> None:
    install = inspect.getsource(MainWindow._install_update)
    # No ``auto`` parameter and no automatic branch: every install is a click.
    assert "auto" not in install.split(":")[0]
    assert "automatic=False" in install
    assert "automatic=bool(" not in install
    source = Path(inspect.getsourcefile(MainWindow)).read_text(encoding="utf-8")
    assert "_can_auto_install" not in source
    assert "_update_auto_launch" not in source
    # Startup resume asks for a silent pass, never an install.
    assert "_start_pending_verification(user_initiated=False)" in source


def test_mid_session_download_still_requires_a_click() -> None:
    source = inspect.getsource(MainWindow._download_ready)
    assert '"Restart and install"' in source
    # download_installer already registers freshness; a second new_download=True
    # here would reset the retry budget twice.
    assert "save_pending_update(release, path, verified=True)" in source
    assert "new_download=True" not in source
    assert "_install_update(" not in source
    later = inspect.getsource(MainWindow._update_later)
    assert "save_pending_update" not in later
    assert "update_bar.hide()" in later


def test_open_workflow_passes_the_scan_workflow_and_releases_dialog() -> None:
    source = inspect.getsource(MainWindow.open_workflow)
    assert "WorkflowDialog(self, self.workflow)" in source
    assert "self._workflow_dialog = dialog" in source
    assert "finally:" in source
    assert "self._workflow_dialog = None" in source
    assert "dialog.timer.stop()" in source


def test_queue_completion_requires_a_durable_library_save() -> None:
    source = inspect.getsource(MainWindow._on_queue_done)
    save_failure = source.index("Library save failed")
    finish = source.index("self.workflow.finish(")
    # The Done transition must sit in the durable (save succeeded) branch.
    assert save_failure < finish
    assert source.index("if error:") < finish
    assert "self.workflow.fail(job_id, message)" in source
    # mark_seen only runs when the save is durable.
    assert source.index("mark_seen") > source.index("if error:")
    assert "finally:" in source
    assert "self._queue_job_id = None" in source


def test_queue_completion_marks_seen_only_after_a_successful_save() -> None:
    from types import SimpleNamespace

    from clipper.desktop import MainWindow as Window

    order: list[str] = []

    class Library:
        def save(self, summary):
            order.append("save")
            raise OSError("disk full")

    class Workflow:
        last: list[tuple[str, str]] = []

        def fail(self, job_id, message):
            order.append("fail")
            self.last.append(("fail", message))

        def finish(self, job_id, *, scan_id, clips):
            order.append("finish")

        def mark_seen(self, paths):
            order.append("mark_seen")
            return 0

        def job(self, job_id):
            return SimpleNamespace(name="recording")

    fake = SimpleNamespace(
        library=Library(),
        workflow=Workflow(),
        _queue_job_id="job",
        queue_worker=None,
        summary=None,
        progress=SimpleNamespace(setValue=lambda value: None),
        status=SimpleNamespace(setText=lambda value: None),
        _set_running=lambda running: None,
        _update_queue_button=lambda: None,
        _load_library_scan=lambda scan_id, announce=True: None,
    )
    summary = SimpleNamespace(
        files=[
            SimpleNamespace(path="C:/clip.mp4", error=None),
        ],
        total_clips=2,
        scan_id="scan_1",
    )
    Window._on_queue_done(fake, "job", summary)
    assert "save" in order
    assert "fail" in order
    assert "mark_seen" not in order
    assert "finish" not in order
    assert fake._queue_job_id is None


def test_queue_completion_finishes_and_marks_seen_after_a_durable_save() -> None:
    from types import SimpleNamespace

    from clipper.desktop import MainWindow as Window

    calls: list[str] = []

    class Library:
        def save(self, summary):
            calls.append("save")

    class Workflow:
        def fail(self, job_id, message):
            calls.append("fail")

        def finish(self, job_id, *, scan_id, clips):
            calls.append(f"finish:{scan_id}:{clips}")

        def mark_seen(self, paths):
            calls.append("mark_seen")
            return len(list(paths))

        def job(self, job_id):
            return SimpleNamespace(name="recording")

    fake = SimpleNamespace(
        library=Library(),
        workflow=Workflow(),
        _queue_job_id="job",
        queue_worker=None,
        summary=None,
        progress=SimpleNamespace(setValue=lambda value: None),
        status=SimpleNamespace(setText=lambda value: None),
        _set_running=lambda running: None,
        _update_queue_button=lambda: None,
        _load_library_scan=lambda scan_id, announce=True: calls.append("load"),
    )
    summary = SimpleNamespace(
        files=[SimpleNamespace(path="C:/clip.mp4", error=None)],
        total_clips=2,
        scan_id="scan_1",
    )
    Window._on_queue_done(fake, "job", summary)
    assert calls[0] == "save"
    assert "mark_seen" in calls
    assert "finish:scan_1:2" in calls
    assert "fail" not in calls


def test_queue_completion_keeps_a_scan_error_and_releases_ui() -> None:
    from types import SimpleNamespace

    from clipper.desktop import MainWindow as Window

    calls: list[str] = []
    states: list[bool] = []

    class Library:
        def save(self, summary):
            calls.append("save")

    class Workflow:
        def fail(self, job_id, message):
            calls.append(f"fail:{message}")

        def finish(self, job_id, *, scan_id, clips):
            calls.append("finish")

        def mark_seen(self, paths):
            calls.append("mark_seen")

        def job(self, job_id):
            return SimpleNamespace(name="recording")

    fake = SimpleNamespace(
        library=Library(),
        workflow=Workflow(),
        _queue_job_id="job",
        queue_worker=object(),
        summary=None,
        progress=SimpleNamespace(setValue=lambda value: None),
        status=SimpleNamespace(setText=lambda value: None),
        _set_running=lambda running: states.append(running),
        _update_queue_button=lambda: None,
        _load_library_scan=lambda scan_id, announce=True: None,
    )
    summary = SimpleNamespace(
        files=[SimpleNamespace(path="C:/clip.mp4", error="GPU out of memory")],
        total_clips=0,
        scan_id="scan_1",
    )
    Window._on_queue_done(fake, "job", summary)
    assert any(item.startswith("fail:GPU out of memory") for item in calls)
    assert "finish" not in calls
    assert "mark_seen" not in calls
    assert states == [False]
    assert fake.queue_worker is None
    assert fake._queue_job_id is None


def test_quit_prompt_precedes_teardown() -> None:
    source = inspect.getsource(MainWindow.closeEvent)
    prompt = source.index("ask_confirm(")
    assert prompt < source.index("self._save_clip_meta()")
    assert prompt < source.index("self.preview_player.release_media()")
    assert prompt < source.index("self.cancel_current()")
    assert prompt < source.index("terminate_active_processes()")
    assert prompt < source.index("self.workflow_timer.stop()")
    assert prompt < source.index("self._save_settings()")
    assert "event.ignore()" in source


def test_diagnostics_use_isolated_state_and_skip_installers() -> None:
    source = inspect.getsource(MainWindow.__init__)
    assert "diagnostic" in source
    assert "auto_save=False" in source
    assert "if not self._diagnostic:" in source
    assert "_diagnostic_dir / \"workflow.json\"" in source
    assert "Clipper-diagnostic" not in source
    main_source = inspect.getsource(
        __import__("clipper.desktop", fromlist=["main"]).main
    )
    assert "diagnostic=not interactive" in main_source
    assert "_cleanup_diagnostic_dir" in main_source


def test_smoke_test_leaves_real_state_untouched(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    real_library = tmp_path / "library"
    real_library.mkdir()
    sentinel = real_library / "library.json"
    sentinel.write_text('{"schema": 1, "scans": []}', encoding="utf-8")
    workflow = tmp_path / "workflow.json"
    workflow.write_text('{"schema": 1, "jobs": []}', encoding="utf-8")
    before = (sentinel.read_text(encoding="utf-8"), workflow.read_text(encoding="utf-8"))

    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["CLIPPER_LIBRARY_DIR"] = str(real_library)
    env["CLIPPER_WORKFLOW_PATH"] = str(workflow)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    completed = subprocess.run(
        [sys.executable, "-m", "clipper.desktop", "--smoke-test"],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    after = (sentinel.read_text(encoding="utf-8"), workflow.read_text(encoding="utf-8"))
    assert after == before
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "library",
        "workflow.json",
    ]


def test_demo_shot_analyzes_and_saves_a_screenshot() -> None:
    source = inspect.getsource(MainWindow._on_analyzed)
    assert "self._capture_screenshot" in source
    main_source = inspect.getsource(
        __import__("clipper.desktop", fromlist=["main"]).main
    )
    assert "--demo-shot requires --input" in main_source
    assert "window._screenshot_path = Path(args.demo_shot)" in main_source
    assert "QTimer.singleShot(250, window.analyze)" in main_source


def test_llama_install_progress_carries_64_bit_byte_counts() -> None:
    from clipper.desktop import LlamaInstallWorker

    source = inspect.getsource(LlamaInstallWorker)
    assert 'progress = Signal("qlonglong", "qlonglong")' in source
    assert "Signal(int, int)" not in source


def test_large_install_progress_does_not_overflow() -> None:
    from types import SimpleNamespace

    from clipper.desktop import MainWindow as Window

    seen: list[int] = []
    text: list[str] = []
    fake = SimpleNamespace(
        ai_setup_progress=SimpleNamespace(
            setRange=lambda low, high: None,
            setValue=lambda value: seen.append(value),
        ),
        ai_setup_status=SimpleNamespace(setText=lambda value: text.append(value)),
    )
    # 7.4 GB of an 8 GB download is past the signed 32-bit MB*100 limit.
    Window._llama_install_progress(fake, 7_400_000_000, 8_000_000_000)
    assert seen and 0 <= seen[-1] <= 1000
    assert "92%" in text[-1]


def test_game_guard_releases_the_active_backend() -> None:
    import clipper.desktop as desktop
    from clipper.detect import ai as ai_module

    calls: list[tuple[str, object]] = []
    active: set[str] = set()

    desktop.stop_runtime = lambda: calls.append(("stop_runtime", None))
    desktop.unload_model = lambda model, timeout=0: calls.append(("unload", model))
    ai_module.runtime_active = lambda model: model in active

    spec = desktop.MODELS[0]
    # A bundled GGUF the llama.cpp runtime is holding is stopped there.
    active.add(spec.id)
    desktop._release_ai_backend(spec.id)
    assert calls == [("stop_runtime", None)]

    # A bundled model that is not resident costs no backend action.
    calls.clear()
    active.clear()
    desktop._release_ai_backend(spec.id)
    assert calls == []

    # An external OpenAI-compatible server is owned by its user.
    desktop._release_ai_backend("server:local-model")
    assert calls == []

    # An Ollama model is unloaded by exact name.
    desktop._ollama_loaded_models = lambda timeout=2.0: ["some-ollama-model"]
    desktop._release_ai_backend("some-ollama-model")
    assert calls == [("unload", "some-ollama-model")]


def test_game_guard_stops_owned_runtime_regardless_of_selection() -> None:
    import clipper.desktop as desktop
    from clipper.detect import ai as ai_module

    calls: list[tuple[str, object]] = []
    active: set[str] = set()

    desktop.stop_runtime = lambda: calls.append(("stop_runtime", None))
    desktop.unload_model = lambda model, timeout=0: calls.append(("unload", model))
    ai_module.runtime_active = lambda model: model in active

    # The user switched the picker to an Ollama model, but the bundled server
    # started for a previous scan (or the audio ears model) is still resident.
    bundled = next(spec for spec in desktop.MODELS if spec.engine == "llamacpp")
    active.add(bundled.id)
    desktop._release_ai_backend("llama3.2-vision:latest")
    assert calls == [("stop_runtime", None)]
    assert not any(kind == "unload" for kind, _ in calls)


def test_game_guard_never_evicts_unrelated_ollama_models() -> None:
    import clipper.desktop as desktop
    from clipper.detect import ai as ai_module

    calls: list[tuple[str, object]] = []
    ai_module.runtime_active = lambda model: False
    desktop.stop_runtime = lambda: calls.append(("stop_runtime", None))
    desktop.unload_model = lambda model, timeout=0: calls.append(("unload", model))
    # Another app keeps two unrelated models warm on the same daemon.
    desktop._ollama_loaded_models = lambda timeout=2.0: [
        "llama3.2-vision:latest",
        "someone-elses-model:7b",
    ]

    desktop._release_ai_backend("qwen2.5vl:7b")
    assert calls == []

    desktop._release_ai_backend("llama3.2-vision:latest")
    assert calls == [("unload", "llama3.2-vision:latest")]


def test_game_guard_unload_uses_the_real_backend() -> None:
    source = inspect.getsource(MainWindow._poll_game)
    assert "_release_ai_backend" in source
    assert "not self._busy()" in source
    assert "unload_model(" not in source


def test_thumbnails_follow_the_positional_preview_contract() -> None:
    from clipper.models import ClipWindow, FileAnalysis, MediaInfo
    from clipper.desktop import _preview_for_clip

    source = inspect.getsource(MainWindow._append_analysis)
    assert "_preview_for_clip" in source
    assert "analysis.previews[index]" not in source

    analysis = FileAnalysis(
        path="C:/footage/rec.mp4",
        name="rec.mp4",
        info=MediaInfo(path="C:/footage/rec.mp4", duration=60.0),
        clips=[
            ClipWindow(start=1.0, end=2.0, peak=1.5, score=0.1),
            ClipWindow(start=5.0, end=6.0, peak=5.5, score=0.2),
            ClipWindow(start=9.0, end=10.0, peak=9.5, score=0.3),
        ],
        previews=["", "", ""],
    )
    assert _preview_for_clip(analysis, 1) == ""


def test_legacy_thumbnail_lists_do_not_shift() -> None:
    import tempfile

    from clipper.models import ClipWindow, FileAnalysis, MediaInfo
    from clipper.desktop import _preview_for_clip, _preview_source_tag

    with tempfile.TemporaryDirectory() as raw:
        folder = Path(raw)
        source_tag = _preview_source_tag("C:/footage/rec.mp4")
        first = folder / f"rec_{source_tag}_clip01_aaaa.jpg"
        third = folder / f"rec_{source_tag}_clip03_cccc.jpg"
        for item in (first, third):
            item.write_bytes(b"jpeg")
        analysis = FileAnalysis(
            path="C:/footage/rec.mp4",
            name="rec.mp4",
            info=MediaInfo(path="C:/footage/rec.mp4", duration=60.0),
            clips=[
                ClipWindow(start=1.0, end=2.0, peak=1.5, score=0.1),
                ClipWindow(start=5.0, end=6.0, peak=5.5, score=0.2),
                ClipWindow(start=9.0, end=10.0, peak=9.5, score=0.3),
            ],
            # Legacy list: the failed middle slot was omitted entirely.
            previews=[str(first), str(third)],
        )
        assert _preview_for_clip(analysis, 0) == str(first)
        assert _preview_for_clip(analysis, 1) == ""
        assert _preview_for_clip(analysis, 2) == str(third)


def test_thumbnails_from_another_source_are_rejected() -> None:
    import tempfile

    from clipper.models import ClipWindow, FileAnalysis, MediaInfo
    from clipper.desktop import _preview_for_clip

    with tempfile.TemporaryDirectory() as raw:
        folder = Path(raw)
        foreign = folder / "rec_deadbeef00_clip01_aaaa.jpg"
        foreign.write_bytes(b"jpeg")
        analysis = FileAnalysis(
            path="C:/footage/rec.mp4",
            name="rec.mp4",
            info=MediaInfo(path="C:/footage/rec.mp4", duration=60.0),
            clips=[ClipWindow(start=1.0, end=2.0, peak=1.5, score=0.1)],
            previews=[str(foreign)],
        )
        assert _preview_for_clip(analysis, 0) == ""


# --------------------------------------------------------------- updater flow
def _release(version: str = "9.9.9") -> ReleaseInfo:
    return ReleaseInfo(
        version=version,
        tag=f"v{version}",
        name=f"Clipper {version}",
        notes="",
        page_url="https://github.com/hatermedia/clipper/releases",
        published_at="",
        installer_name=f"ClipperSetup-{version}.exe",
        installer_url="https://github.com/hatermedia/clipper/releases/x64.exe",
    )


def _legacy_release(version: str = "9.9.9") -> ReleaseInfo:
    """Stale metadata a pre-migration cache record might still hold."""

    return ReleaseInfo(
        version=version,
        tag=f"v{version}",
        name=f"Clipper {version}",
        notes="",
        page_url="https://github.com/hatermedia/clipper/releases",
        published_at="",
        installer_name=f"clipper-legacy-{version}.exe",
        installer_url="https://github.com/hatermedia/clipper/releases/legacy.exe",
    )


def _status(release, installer, *, automatic, reason="", manual=True):
    from clipper.update import PendingUpdateStatus

    return PendingUpdateStatus(
        release=release,
        installer=Path(installer),
        auto_attempts=0 if automatic else 1,
        automatic_allowed=automatic,
        manual_allowed=manual,
        reason=reason,
    )


def _fake_window(monkeypatch, *, installed: bool, busy: bool = False):
    from types import SimpleNamespace

    import clipper.desktop as desktop

    calls: list[tuple] = []
    state: dict = {"label": "", "action": "", "tooltip": ""}
    tokens: dict = {"digest": "a" * 64}

    monkeypatch.setattr(desktop, "is_installed_build", lambda: installed)
    monkeypatch.setattr(
        desktop,
        "open_release_page",
        lambda release=None: calls.append(
            ("open_release", getattr(release, "version", None))
        ),
    )
    monkeypatch.setattr(
        desktop,
        "launch_installer",
        lambda installer, **kwargs: (
            calls.append(("launch", str(installer), kwargs))
            or Path(installer).with_name("install.ps1")
        ),
    )
    monkeypatch.setattr(
        desktop,
        "verified_installer_digest",
        lambda installer: tokens.get("digest") or None,
    )
    monkeypatch.setattr(
        desktop,
        "ask_confirm",
        lambda *args, **kwargs: (
            calls.append(("confirm", str(args[1] if len(args) > 1 else ""))) or False
        ),
    )

    fake = SimpleNamespace(
        _diagnostic=False,
        _update_shutdown=False,
        _update_intent="",
        _view_release_only=False,
        _manual_update_check=False,
        _closing=False,
        _update_generation=0,
        _update_pending_token=0,
        _update_reason="",
        update_digest="",
        update_release=None,
        update_installer=None,
        queue_worker=None,
        pending_verify_worker=None,
        update_check_worker=None,
        update_download_worker=None,
        status=SimpleNamespace(setText=lambda value: calls.append(("status", value))),
        update_label=SimpleNamespace(
            setText=lambda value: state.__setitem__("label", value)
        ),
        update_action=SimpleNamespace(
            setText=lambda value: state.__setitem__("action", value),
            setEnabled=lambda value: calls.append(("enabled", value)),
            setToolTip=lambda value: state.__setitem__("tooltip", value),
        ),
        update_bar=SimpleNamespace(
            show=lambda: calls.append(("show_bar", None)),
            hide=lambda: calls.append(("hide_bar", None)),
        ),
        _busy=lambda: busy,
        close=lambda: calls.append(("close", None)),
    )
    # Bind only the window methods under test; they run unmodified.
    for name in (
        "_show_pending_source_notice",
        "_show_pending_manual",
        "_show_pending_unconfirmed",
        "_install_update",
        "_update_is_stale",
        "_update_generation_guard",
        "_pending_verified",
        "_resume_pending_update",
    ):
        setattr(fake, name, getattr(MainWindow, name).__get__(fake))
    return fake, calls, state, tokens


def _run_worker(worker) -> list[dict]:
    """Run the real worker and collect the payload it emits."""

    payloads: list[dict] = []
    worker.finished_with.connect(payloads.append)
    worker.run()
    assert payloads, "worker emitted no payload"
    return payloads


def _deliver(fake, payloads) -> None:
    """Deliver payloads through the same generation/token binding as signals."""

    for payload in payloads:
        MainWindow._pending_verified(
            fake, payload, payload.get("generation"), payload.get("token")
        )


def _pending_worker(monkeypatch, **kwargs):
    import clipper.desktop as desktop

    return desktop.PendingVerifyWorker(generation=0, token=0)


def test_install_update_binds_the_release_and_never_auto_installs(
    qapp, monkeypatch, tmp_path: Path
) -> None:
    import clipper.desktop as desktop

    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    release = _release()
    installer = tmp_path / release.installer_name
    fake.update_release = release
    fake.update_installer = installer
    fake.update_digest = "a" * 64
    assert desktop.QApplication.instance() is qapp
    MainWindow._install_update(fake)
    launches = [item for item in calls if item[0] == "launch"]
    assert len(launches) == 1
    assert launches[0][2]["release"] is release
    assert launches[0][2]["automatic"] is False
    assert fake._update_shutdown is True


def test_install_update_has_no_automatic_variant() -> None:
    signature = inspect.signature(MainWindow._install_update)
    assert "auto" not in signature.parameters
    source = inspect.getsource(MainWindow._install_update)
    assert ".isActiveWindow(" not in source
    assert "automatic=False" in source


def test_install_update_asks_setup_for_visible_progress(
    qapp, monkeypatch, tmp_path: Path
) -> None:
    import clipper.desktop as desktop

    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    release = _release()
    installer = tmp_path / release.installer_name
    fake.update_release = release
    fake.update_installer = installer
    fake.update_digest = "a" * 64
    assert desktop.QApplication.instance() is qapp

    MainWindow._install_update(fake)

    launches = [item for item in calls if item[0] == "launch"]
    assert len(launches) == 1
    # The attended handoff asks Setup to show its own window; trust and consent
    # arguments are unchanged.
    assert launches[0][2]["progress"] is True
    assert launches[0][2]["automatic"] is False
    assert launches[0][2]["release"] is release
    # Visible status stays on the established surface until the app closes.
    assert "Installing Clipper" in state["label"]
    assert any(
        item[0] == "status" and "Setup continues in its own window" in item[1]
        for item in calls
    )
    # The target version is never promised before Setup succeeds.
    assert not any(
        item[0] == "status" and release.version in item[1] for item in calls
    )
    assert ("enabled", False) in calls
    assert fake._update_shutdown is True


def test_install_update_does_not_promise_setup_progress_to_old_installers(
    qapp, monkeypatch, tmp_path: Path
) -> None:
    import clipper.desktop as desktop

    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    release = _release("0.9.10")
    installer = tmp_path / release.installer_name
    fake.update_release = release
    fake.update_installer = installer
    fake.update_digest = "a" * 64
    assert desktop.QApplication.instance() is qapp

    MainWindow._install_update(fake)

    statuses = [item[1] for item in calls if item[0] == "status"]
    assert statuses
    assert not any("own window" in text for text in statuses)
    assert any("Clipper closes while Setup installs" in text for text in statuses)


def test_failed_install_puts_the_reason_and_path_on_the_bar(monkeypatch) -> None:
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    reason = (
        "Setup could not use C:\\Programs\\ClipperLauncher: it is not a Clipper "
        "launcher folder. Nothing was written to that folder. Rename it as a "
        "backup, then retry."
    )

    MainWindow._show_pending_manual(fake, _release(), reason)

    # Primary reason and exact path are on the main bar, not only in a tooltip.
    assert "did not install" in state["label"]
    assert "C:\\Programs\\ClipperLauncher" in state["label"]
    assert "backup" in state["label"]
    assert state["action"] == "Restart and install"
    assert reason in state["tooltip"]
    assert ("status", f"Update: {reason}") in calls



def test_worker_reads_local_record_and_emits_canonical_trusted_tuple(
    monkeypatch, tmp_path: Path
) -> None:
    import clipper.desktop as desktop

    legacy = _legacy_release()
    trusted = _release()
    supplied = tmp_path / "legacy" / "clipper-legacy-9.9.9.exe"
    canonical = tmp_path / "cache" / trusted.installer_name
    reads: list[bool] = []
    verifies: list[tuple] = []

    def fake_load(**kwargs):
        reads.append(kwargs.get("require_verification"))
        return legacy, supplied

    def fake_verify(pending):
        verifies.append(pending)
        return trusted, canonical

    monkeypatch.setattr(desktop, "load_pending_update", fake_load)
    monkeypatch.setattr(desktop, "verify_pending_update", fake_verify)
    monkeypatch.setattr(desktop, "is_installed_build", lambda: True)
    monkeypatch.setattr(
        desktop,
        "pending_update_status",
        lambda release, installer: _status(release, installer, automatic=True),
    )
    # The digest is read from the in-process registry for the canonical path.
    monkeypatch.setattr(desktop, "verified_installer_digest", lambda path: "a" * 64)

    payload = _run_worker(desktop.PendingVerifyWorker(generation=4, token=9))[0]
    assert reads == [False]  # one local read, offline
    assert verifies == [(legacy, supplied)]
    assert payload["kind"] == "verified"
    assert (payload["generation"], payload["token"]) == (4, 9)
    # Canonical trusted metadata/path, never the stale supplied ones.
    assert payload["release"] is trusted
    assert payload["installer"] == canonical
    assert payload["digest"] == "a" * 64
    assert "automatic_allowed" not in payload


def test_worker_reports_the_verified_digest_and_a_manual_path(
    monkeypatch, tmp_path: Path
) -> None:
    import clipper.desktop as desktop

    release = _release()
    installer = tmp_path / release.installer_name
    monkeypatch.setattr(
        desktop, "load_pending_update", lambda **kwargs: (release, installer)
    )
    monkeypatch.setattr(
        desktop, "verify_pending_update", lambda pending: (release, installer)
    )
    monkeypatch.setattr(desktop, "is_installed_build", lambda: True)
    reason = "A previous install attempt failed."
    monkeypatch.setattr(
        desktop,
        "pending_update_status",
        lambda release, installer: _status(
            release, installer, automatic=False, reason=reason
        ),
    )
    monkeypatch.setattr(desktop, "verified_installer_digest", lambda path: "b" * 64)

    payload = _run_worker(desktop.PendingVerifyWorker(generation=1, token=1))[0]
    # Not "manual"/"definitive": success that only offers a click.
    assert payload["kind"] == "verified"
    assert payload["manual_allowed"] is True
    assert payload["reason"] == reason
    assert payload["digest"] == "b" * 64


def test_worker_fails_closed_when_no_digest_is_registered(
    monkeypatch, tmp_path: Path
) -> None:
    """No in-process trust record means no launchable prompt, not a fake one."""

    import clipper.desktop as desktop

    release = _release()
    installer = tmp_path / release.installer_name
    monkeypatch.setattr(
        desktop, "load_pending_update", lambda **kwargs: (release, installer)
    )
    monkeypatch.setattr(
        desktop, "verify_pending_update", lambda pending: (release, installer)
    )
    monkeypatch.setattr(desktop, "is_installed_build", lambda: True)
    monkeypatch.setattr(
        desktop,
        "pending_update_status",
        lambda release, installer: _status(release, installer, automatic=True),
    )
    # Nothing was registered for these bytes: the digest read returns None.
    monkeypatch.setattr(desktop, "verified_installer_digest", lambda path: None)

    payload = _run_worker(desktop.PendingVerifyWorker(generation=1, token=1))[0]
    assert payload["kind"] == "definitive"
    assert payload["installer"] is None
    assert payload["digest"] == ""
    assert "could not be confirmed" in payload["message"]


def test_worker_no_record_is_harmless(monkeypatch) -> None:
    import clipper.desktop as desktop

    monkeypatch.setattr(desktop, "load_pending_update", lambda **kwargs: None)
    payload = _run_worker(desktop.PendingVerifyWorker(generation=2, token=3))[0]
    assert payload["kind"] == "none"
    assert payload["release"] is None


def test_worker_portable_never_verifies_online(monkeypatch) -> None:
    import clipper.desktop as desktop

    release = _release()
    calls: list[str] = []
    monkeypatch.setattr(
        desktop, "load_pending_update", lambda **kwargs: (release, Path("x.exe"))
    )
    monkeypatch.setattr(desktop, "is_installed_build", lambda: False)

    def forbid(*args, **kwargs):
        calls.append("verify")
        raise AssertionError("portable copies must not verify online")

    monkeypatch.setattr(desktop, "verify_pending_update", forbid)
    payload = _run_worker(desktop.PendingVerifyWorker(generation=1, token=1))[0]
    assert payload["kind"] == "portable"
    assert payload["release"] is release
    assert calls == []


def test_worker_maps_transient_and_definitive_errors(monkeypatch) -> None:
    import clipper.desktop as desktop
    from clipper.update import UpdateError, UpdateNotVerified

    release = _release()
    monkeypatch.setattr(
        desktop, "load_pending_update", lambda **kwargs: (release, Path("x.exe"))
    )
    monkeypatch.setattr(desktop, "is_installed_build", lambda: True)

    def transient(pending):
        raise UpdateNotVerified("offline")

    monkeypatch.setattr(desktop, "verify_pending_update", transient)
    payload = _run_worker(desktop.PendingVerifyWorker(generation=1, token=1))[0]
    assert payload["kind"] == "transient"
    assert "offline" in payload["message"]

    def definitive(pending):
        raise UpdateError("checksum mismatch")

    monkeypatch.setattr(desktop, "verify_pending_update", definitive)
    payload = _run_worker(desktop.PendingVerifyWorker(generation=1, token=1))[0]
    assert payload["kind"] == "definitive"
    assert "checksum" in payload["message"]


def _wire_startup(monkeypatch, tmp_path: Path, *, installed: bool, busy: bool,
                  reason: str = "", digest: str = "c" * 64, manual: bool = True):
    """Patch updater I/O and run the real worker, then route its payload."""

    import clipper.desktop as desktop

    release = _release()
    canonical = tmp_path / release.installer_name
    monkeypatch.setattr(
        desktop, "load_pending_update", lambda **kwargs: (release, canonical)
    )
    monkeypatch.setattr(
        desktop, "verify_pending_update", lambda pending: (release, canonical)
    )
    monkeypatch.setattr(desktop, "is_installed_build", lambda: installed)
    monkeypatch.setattr(
        desktop,
        "pending_update_status",
        lambda release, installer: _status(
            release, installer, automatic=False, reason=reason, manual=manual
        ),
    )
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=installed, busy=busy)
    tokens["digest"] = digest
    calls.clear()
    payloads = _run_worker(desktop.PendingVerifyWorker(generation=0, token=0))
    _deliver(fake, payloads)
    return fake, calls, state, release, canonical


def test_startup_worker_verifies_but_only_offers_the_install(
    monkeypatch, tmp_path: Path
) -> None:
    """A resumed update is verified and offered, never installed on launch."""

    fake, calls, state, release, canonical = _wire_startup(
        monkeypatch, tmp_path, installed=True, busy=False
    )
    assert not any(item[0] == "launch" for item in calls)
    assert fake.update_installer == canonical
    assert fake._update_shutdown is False
    assert "Restart and install" in state["action"]
    clicks = dict(token=0)
    # The explicit click is the only thing that starts the installer, and it is
    # always a manual handoff.
    fake._update_intent = "install"
    MainWindow._update_action_clicked(fake)
    launches = [item for item in calls if item[0] == "launch"]
    assert len(launches) == 1
    assert launches[0][1] == str(canonical)
    assert launches[0][2]["automatic"] is False
    assert launches[0][2]["release"] is release
    assert fake._update_shutdown is True
    del clicks


def test_startup_worker_offers_manual_install_when_busy(
    monkeypatch, tmp_path: Path
) -> None:
    fake, calls, state, release, canonical = _wire_startup(
        monkeypatch, tmp_path, installed=True, busy=True
    )
    assert not any(item[0] == "launch" for item in calls)
    assert "Restart and install" in state["action"]
    assert fake._update_shutdown is False


def test_verified_update_with_no_manual_path_offers_the_release_page(
    monkeypatch, tmp_path: Path
) -> None:
    fake, calls, state, release, canonical = _wire_startup(
        monkeypatch,
        tmp_path,
        installed=True,
        busy=False,
        manual=False,
    )
    assert not any(item[0] == "launch" for item in calls)
    assert "View release" in state["action"]
    assert fake.update_installer is None


def test_verified_update_with_a_failed_attempt_keeps_its_reason(
    monkeypatch, tmp_path: Path
) -> None:
    reason = "A previous install attempt failed."
    fake, calls, state, release, canonical = _wire_startup(
        monkeypatch,
        tmp_path,
        installed=True,
        busy=False,
        reason=reason,
    )
    assert not any(item[0] == "launch" for item in calls)
    assert "Restart and install" in state["action"]
    assert reason in state["tooltip"]
    assert ("status", f"Update: {reason}") in calls
    assert fake._update_reason == reason


def test_transient_failure_keeps_record_but_never_arms_launch(
    monkeypatch, tmp_path: Path
) -> None:
    import clipper.desktop as desktop
    from clipper.update import UpdateNotVerified

    release = _release()
    installer = tmp_path / release.installer_name
    monkeypatch.setattr(
        desktop, "load_pending_update", lambda **kwargs: (release, installer)
    )
    monkeypatch.setattr(desktop, "is_installed_build", lambda: True)

    def offline(pending):
        raise UpdateNotVerified("network unreachable")

    monkeypatch.setattr(desktop, "verify_pending_update", offline)

    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    payloads = _run_worker(desktop.PendingVerifyWorker(generation=0, token=0))
    _deliver(fake, payloads)

    assert fake.update_installer is None  # never a launchable unverified path
    assert fake.update_digest == ""
    assert fake._update_intent == "reverify"
    assert "Retry verification" in state["action"]
    assert "network unreachable" in state["tooltip"]
    assert not any(item[0] == "launch" for item in calls)
    MainWindow._install_update(fake)
    assert not any(item[0] == "launch" for item in calls)


def test_definitive_failure_hides_the_untrusted_path(
    monkeypatch, tmp_path: Path
) -> None:
    import clipper.desktop as desktop
    from clipper.update import UpdateError

    release = _release()
    installer = tmp_path / release.installer_name
    monkeypatch.setattr(
        desktop, "load_pending_update", lambda **kwargs: (release, installer)
    )
    monkeypatch.setattr(desktop, "is_installed_build", lambda: True)

    def mismatch(pending):
        raise UpdateError("cached installer no longer matches the published SHA-256")

    monkeypatch.setattr(desktop, "verify_pending_update", mismatch)

    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    payloads = _run_worker(desktop.PendingVerifyWorker(generation=0, token=0))
    _deliver(fake, payloads)

    assert fake.update_installer is None
    assert fake.update_digest == ""
    assert "Download update" in state["action"]
    MainWindow._install_update(fake)
    assert not any(item[0] == "launch" for item in calls)


def test_portable_worker_result_offers_view_release_only(
    monkeypatch, tmp_path: Path
) -> None:
    fake, calls, state, release, canonical = _wire_startup(
        monkeypatch, tmp_path, installed=False, busy=False
    )
    assert fake.update_installer is None
    assert fake._view_release_only is True
    assert "View release" in state["action"]
    assert not any(item[0] in {"launch", "confirm"} for item in calls)


def test_no_record_leaves_the_window_untouched(monkeypatch) -> None:
    import clipper.desktop as desktop

    monkeypatch.setattr(desktop, "load_pending_update", lambda **kwargs: None)
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    payloads = _run_worker(desktop.PendingVerifyWorker(generation=0, token=0))
    _deliver(fake, payloads)

    assert fake.update_release is None
    assert ("hide_bar", None) in calls
    assert not any(item[0] in {"launch", "open_release"} for item in calls)


def test_stale_worker_payload_is_ignored(monkeypatch, tmp_path: Path) -> None:
    release = _release()
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    fake._update_pending_token = 7
    fake._update_generation = 5
    payload = {
        "kind": "verified",
        "generation": 5,
        "token": 3,  # an older pass
        "release": release,
        "installer": tmp_path / release.installer_name,
        "digest": "f" * 64,
        "manual_allowed": True,
        "reason": "",
        "message": "",
    }
    MainWindow._pending_verified(fake, payload, 5, 3)
    assert fake.update_installer is None
    assert calls == []


def test_worker_finished_clears_only_the_current_worker(monkeypatch) -> None:
    from types import SimpleNamespace

    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    current = SimpleNamespace(deleteLater=lambda: calls.append(("deleted", None)))
    stale = SimpleNamespace(deleteLater=lambda: calls.append(("stale_deleted", None)))
    fake.pending_verify_worker = current
    # A finished signal from an already-replaced worker must not clear the new one.
    MainWindow._pending_worker_finished(fake, stale)
    assert fake.pending_verify_worker is current
    assert ("stale_deleted", None) in calls
    MainWindow._pending_worker_finished(fake, current)
    assert ("deleted", None) in calls
    assert fake.pending_verify_worker is None


def test_startup_resume_does_not_read_or_hash_on_the_gui(monkeypatch) -> None:
    import clipper.desktop as desktop

    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    reads: list[str] = []
    monkeypatch.setattr(
        desktop,
        "load_pending_update",
        lambda **kwargs: reads.append("gui-read") or None,
    )
    started: list[bool] = []
    fake._start_pending_verification = (
        lambda *, user_initiated: started.append(user_initiated)
    )
    MainWindow._resume_pending_update(fake)
    # A silent startup pass: progress is not painted, and nothing installs.
    assert started == [False]
    assert reads == []  # the worker owns the single local read


def test_retry_button_starts_a_user_verification_pass(monkeypatch) -> None:
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    fake._update_intent = "reverify"
    started: list[bool] = []
    fake._start_pending_verification = (
        lambda *, user_initiated: started.append(user_initiated)
    )
    MainWindow._update_action_clicked(fake)
    # A user click paints progress.
    assert started == [True]

# ------------------------------------------------------------------ export
def test_export_worker_surfaces_cancelled_result_with_finished_clips(
    monkeypatch,
) -> None:
    from types import SimpleNamespace as NS

    import clipper.desktop as desktop
    from clipper.pipeline import ExportCancelled, ExportItem, ExportResult

    summary = NS(files=[], setting_summary={}, created_at="")
    result = ExportResult(
        outputs=[Path("C:/out/a.mp4")],
        clips_total=3,
        items=[
            ExportItem(
                source="a", clip_id="1", start=0, end=1, path="C:/out/a.mp4"
            )
        ],
        cancelled=True,
    )
    captured: list[tuple] = []

    def fake_export(*args, **kwargs):
        assert callable(kwargs["cancel"])
        raise ExportCancelled("Export cancelled", result)

    monkeypatch.setattr(desktop, "export_analysis", fake_export)

    worker = desktop.ExportWorker(summary, "C:/out", 4)
    worker.done.connect(lambda value: captured.append(("done", value)))
    worker.failed.connect(lambda value: captured.append(("failed", value)))
    worker.run()
    assert captured and captured[0][0] == "done"
    assert captured[0][1] is result
    assert captured[0][1].cancelled is True
    assert captured[0][1].outputs


def test_export_cancel_callback_is_thread_safe_flag() -> None:
    from types import SimpleNamespace as NS

    from clipper.desktop import ExportWorker

    worker = ExportWorker(NS(files=[], setting_summary={}, created_at=""), "C:/out", 4)
    assert worker._cancelled() is False
    worker.cancel()
    assert worker._cancelled() is True


def test_cancelled_export_reports_finished_clips_and_keeps_history(
    monkeypatch,
) -> None:
    from types import SimpleNamespace as NS

    from clipper.pipeline import ExportItem, ExportResult

    recorded: list[list] = []
    exported: list[str] = []
    values: list[int] = []

    fake = NS(
        _set_running=lambda running: None,
        progress=NS(setValue=lambda value: values.append(value)),
        output_edit=NS(text=lambda: "C:/out"),
        library_scan_id="scan_1",
        library=NS(
            record_exports=lambda scan_id, items: recorded.append(list(items))
        ),
        _clip_for_id=lambda clip_id: None,
        _clip_for_item=lambda item: None,
        export_status=NS(setText=lambda value: exported.append(value)),
        open_folder=NS(setEnabled=lambda value: None),
        tree=NS(currentItem=lambda: None),
        _show_evidence=lambda clip: None,
        last_output_dir=None,
    )
    result = ExportResult(
        outputs=[Path("C:/out/a.mp4")],
        clips_total=3,
        items=[
            ExportItem(
                source="a", clip_id="1", start=0, end=1, path="C:/out/a.mp4"
            )
        ],
        cancelled=True,
    )
    MainWindow._on_exported(fake, result)
    assert recorded and len(recorded[0]) == 1  # successes still recorded
    assert values and values[-1] < 100  # a real completed portion, not a full bar
    assert "cancelled after 1 clip" in exported[-1].lower()
    assert fake.last_output_dir == str(Path("C:/out").resolve())


def test_manual_install_while_busy_prompts_and_declining_is_safe(monkeypatch) -> None:
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True, busy=True)
    calls.clear()
    release = _release()
    fake.update_release = release
    fake.update_installer = Path("C:/cache/ClipperSetup-9.9.9.exe")
    fake.update_digest = "f" * 64
    # The confirm stub returns False, so the update must stay pending.
    MainWindow._install_update(fake)
    confirms = [item for item in calls if item[0] == "confirm"]
    assert confirms, "a running job must be confirmed before restarting"
    assert not any(item[0] == "launch" for item in calls)
    assert fake._update_shutdown is False
    assert fake.update_installer is not None
    assert "Restart and install" in state["action"]


def test_declining_the_busy_confirm_keeps_the_install_pending(monkeypatch) -> None:
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True, busy=True)
    calls.clear()
    release = _release()
    fake.update_release = release
    fake.update_installer = Path("C:/cache/ClipperSetup-9.9.9.exe")
    fake.update_digest = "a" * 64
    MainWindow._install_update(fake)
    assert not any(item[0] == "launch" for item in calls)
    assert not any(item[0] == "close" for item in calls)
    assert fake._update_shutdown is False


def _compact_fake(monkeypatch, *, staged: bool = True):
    """A fake window wired for the compact Restart-and-install handoff."""

    from types import SimpleNamespace

    import clipper.desktop as desktop

    fake, calls, state, _tokens = _fake_window(monkeypatch, installed=True)
    spawned: list[list[str]] = []

    handoff = {
        "runner": "C:/Programs/ClipperLauncher/ClipperLauncher.exe",
        "config": "C:/Programs/ClipperLauncher/launcher.json",
        "wait_pid": 4242,
    }
    monkeypatch.setattr(
        desktop.compact_offer,
        "hand_off_to_runner",
        lambda *args, **kwargs: handoff,
    )
    monkeypatch.setattr(
        desktop.compact_offer.update,
        "_default_state_root",
        lambda: Path("C:/ClipperData"),
    )
    monkeypatch.setattr(
        desktop.compact_offer.update,
        "_local_install_root",
        lambda: Path("C:/Programs/Clipper"),
    )
    monkeypatch.setattr(
        desktop,
        "subprocess",
        SimpleNamespace(
            Popen=lambda cmd, **kwargs: (
                spawned.append(list(cmd)) or SimpleNamespace(pid=1)
            )
        ),
    )
    monkeypatch.setattr(desktop, "os", SimpleNamespace(getpid=lambda: 4242))
    fake._compact_staged = (
        {"version": "9.9.9", "complete": True, "verified_files": 3}
        if staged
        else {}
    )
    fake._compact_failed = lambda message, generation: calls.append(
        ("compact_failed", message)
    )
    setattr(fake, "_install_compact", MainWindow._install_compact.__get__(fake))
    return fake, calls, state, spawned


def test_compact_install_hands_off_with_relaunch_so_the_app_reopens(monkeypatch) -> None:
    """The runner must be told to restart; otherwise the app closes and stays closed."""

    fake, calls, state, spawned = _compact_fake(monkeypatch)
    MainWindow._install_compact(fake, _release())
    assert len(spawned) == 1, "the runner must be started exactly once"
    command = spawned[0]
    assert command[0].endswith("ClipperLauncher.exe")
    assert "apply" in command
    assert "--wait-pid" in command and "4242" in command
    assert "--relaunch" in command, "the handoff must ask the runner to restart the app"
    assert fake._update_shutdown is True
    # The window is only closed on a timer so the label can paint first.
    assert any(item[0] == "enabled" and item[1] is False for item in calls)


def test_compact_install_without_a_staged_tree_never_starts_the_runner(monkeypatch) -> None:
    fake, calls, state, spawned = _compact_fake(monkeypatch, staged=False)
    MainWindow._install_compact(fake, _release())
    assert spawned == []
    assert any(item[0] == "compact_failed" for item in calls)


def test_compact_install_negotiates_flags_and_spawns_outside_the_install(
    monkeypatch,
) -> None:
    """A new launcher gets the attempt id and progress flag, hidden, safe cwd.

    The working directory must be the launcher folder, never the install root the
    runner has to rename while this process exits.
    """

    from types import SimpleNamespace

    import clipper.desktop as desktop

    fake, calls, state, _spawned = _compact_fake(monkeypatch)
    fake._compact_staged = {
        "version": "9.9.9",
        "complete": True,
        "verified_files": 3,
        "envelope_digest": "a" * 64,
        "launcher_capabilities": ["attempt_id", "progress"],
    }
    fixed = "12345678-1234-4234-8234-123456789abc"
    spawned: list[tuple] = []
    recorded: list[dict] = []

    class _Subprocess:
        CREATE_NO_WINDOW = 0x08000000

        @staticmethod
        def Popen(command, **kwargs):
            spawned.append((list(command), dict(kwargs)))
            return SimpleNamespace(pid=1)

    monkeypatch.setattr(desktop, "subprocess", _Subprocess)
    monkeypatch.setattr(desktop.compact_offer, "new_attempt_id", lambda: fixed)
    monkeypatch.setattr(
        desktop.compact_offer,
        "record_fallback_attempt",
        lambda **kwargs: recorded.append(kwargs) or Path("C:/ClipperData/fallback/x.json"),
    )
    monkeypatch.setattr(
        desktop.compact_offer, "discard_fallback_attempt", lambda *a, **k: None
    )

    MainWindow._install_compact(fake, _release())

    assert len(spawned) == 1
    command, kwargs = spawned[0]
    assert recorded and recorded[0]["attempt_id"] == fixed
    assert recorded[0]["envelope_digest"] == "a" * 64
    assert command[command.index("--attempt-id") + 1] == fixed
    assert "--progress" in command
    assert Path(kwargs["cwd"]) == Path("C:/Programs/ClipperLauncher")
    assert kwargs["creationflags"] == 0x08000000


def test_compact_install_without_capabilities_keeps_the_old_handoff(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    import clipper.desktop as desktop

    fake, calls, state, _spawned = _compact_fake(monkeypatch)
    fake._compact_staged = {
        "version": "9.9.9",
        "complete": True,
        "verified_files": 3,
        "envelope_digest": "a" * 64,
    }
    spawned: list[tuple] = []

    class _Subprocess:
        CREATE_NO_WINDOW = 0x08000000

        @staticmethod
        def Popen(command, **kwargs):
            spawned.append((list(command), dict(kwargs)))
            return SimpleNamespace(pid=1)

    monkeypatch.setattr(desktop, "subprocess", _Subprocess)
    monkeypatch.setattr(
        desktop.compact_offer,
        "record_fallback_attempt",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("no attempt may be recorded for an old launcher")
        ),
    )

    MainWindow._install_compact(fake, _release())

    command, kwargs = spawned[0]
    assert "--attempt-id" not in command
    assert "--progress" not in command
    assert "--relaunch" in command
    assert Path(kwargs["cwd"]) == Path("C:/Programs/ClipperLauncher")
    assert kwargs["creationflags"] == 0x08000000


def test_pending_verify_worker_never_launches_after_shutdown(monkeypatch) -> None:
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    fake._update_shutdown = True
    fake.update_release = _release()
    payload = {
        "kind": "verified",
        "generation": 0,
        "token": 0,
        "release": _release(),
        "installer": Path("C:/cache/ClipperSetup-9.9.9.exe"),
        "digest": "a" * 64,
        "manual_allowed": True,
        "reason": "",
        "message": "",
    }
    MainWindow._pending_verified(fake, payload, 0, 0)
    assert calls == []


def test_update_download_ready_ignores_a_superseded_generation(monkeypatch) -> None:
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    fake._update_generation = 5
    fake.update_release = _release()
    MainWindow._download_ready(
        fake, "C:/cache/ClipperSetup-9.9.9.exe", "a" * 64, 4
    )
    assert fake.update_installer is None
    assert state["action"] == ""


def test_backend_release_stands_down_when_a_scan_started_meanwhile(monkeypatch) -> None:
    import clipper.desktop as desktop
    from clipper.detect import ai as ai_module

    calls: list[tuple[str, object]] = []
    ai_module.runtime_active = lambda model: True
    desktop.stop_runtime = lambda: calls.append(("stop_runtime", None))
    desktop.unload_model = lambda model, timeout=0: calls.append(("unload", model))

    dispatched = {"stopped": False}

    def still_idle() -> bool:
        # The scan began between the game signal and the destructive step.
        return False

    desktop._release_ai_backend(desktop.MODELS[0].id, still_idle)
    assert calls == []
    assert dispatched["stopped"] is False


def test_backend_release_runs_when_still_idle(monkeypatch) -> None:
    import clipper.desktop as desktop
    from clipper.detect import ai as ai_module

    calls: list[tuple[str, object]] = []
    ai_module.runtime_active = lambda model: True
    desktop.stop_runtime = lambda: calls.append(("stop_runtime", None))
    desktop.unload_model = lambda model, timeout=0: calls.append(("unload", model))
    desktop._release_ai_backend(desktop.MODELS[0].id, lambda: True)
    assert calls == [("stop_runtime", None)]


def test_queued_verify_signal_cannot_act_while_closing(monkeypatch) -> None:
    fake, calls, state, tokens = _fake_window(monkeypatch, installed=True)
    calls.clear()
    fake._closing = True
    fake.update_release = _release()
    fake.update_installer = Path("C:/cache/ClipperSetup-9.9.9.exe")
    fake.update_digest = "a" * 64
    payload = {
        "kind": "verified",
        "generation": 0,
        "token": 0,
        "release": _release(),
        "installer": fake.update_installer,
        "digest": "a" * 64,
        "manual_allowed": True,
        "reason": "",
        "message": "",
    }
    MainWindow._pending_verified(fake, payload, 0, 0)
    assert calls == []
    assert fake._update_shutdown is False

def test_worker_thread_runs_off_the_gui_thread(monkeypatch, tmp_path: Path, qapp) -> None:
    """Start the real QThread; the local read must not happen on the GUI thread."""

    import threading

    import clipper.desktop as desktop

    release = _release()
    canonical = tmp_path / release.installer_name
    main_thread = threading.current_thread()
    seen: list[threading.Thread] = []

    def fake_load(**kwargs):
        seen.append(threading.current_thread())
        return release, canonical

    monkeypatch.setattr(desktop, "load_pending_update", fake_load)
    monkeypatch.setattr(
        desktop, "verify_pending_update", lambda pending: (release, canonical)
    )
    monkeypatch.setattr(desktop, "is_installed_build", lambda: True)
    monkeypatch.setattr(
        desktop,
        "pending_update_status",
        lambda release, installer: _status(release, installer, automatic=True),
    )
    monkeypatch.setattr(desktop, "verified_installer_digest", lambda path: "a" * 64)

    payloads: list[dict] = []
    worker = desktop.PendingVerifyWorker(generation=0, token=0)
    worker.finished_with.connect(payloads.append)
    worker.start()
    assert worker.wait(5000), "worker did not finish"
    qapp.processEvents()
    worker.deleteLater()

    assert payloads, "no payload emitted from the real thread"
    assert seen and seen[0] is not main_thread
    assert payloads[0]["kind"] == "verified"
