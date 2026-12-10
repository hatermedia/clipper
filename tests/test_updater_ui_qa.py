"""QA-only terminal / fallback regression checks.

These run on the hosted Windows runner against the installed candidate. They
never create a window; the live window and UIA checks are separate artifacts.
"""

from __future__ import annotations

import contextlib
import io
import json

import pytest

from clipper import launcher_entry
from clipper import updater_ui as ui


@pytest.mark.parametrize(
    ("outcome", "headline", "status_fragment", "buttons"),
    [
        (ui.OUTCOME_SUCCESS, "Clipper is up to date", "Starting Clipper", ()),
        (
            ui.OUTCOME_UNCHANGED,
            "Couldn't install the update",
            "Nothing was changed.",
            ("Open Clipper", "Close"),
        ),
        (
            ui.OUTCOME_UNRESOLVED,
            "The update needs repair",
            "repair",
            ("Close",),
        ),
    ],
)
def test_terminal_state_contract(
    outcome: str, headline: str, status_fragment: str, buttons: tuple[str, ...]
) -> None:
    state = ui.ViewState(outcome=outcome, buttons=buttons)
    assert ui.headline_text(state) == headline
    assert status_fragment.lower() in ui.status_text(state).lower()
    assert not state.busy


def test_rolled_back_is_a_restore_not_a_noop() -> None:
    # The swap happened and the signed base is live again. That is not the same
    # claim as "nothing was changed", which belongs to the unchanged outcome.
    state = ui.ViewState(
        outcome=ui.OUTCOME_ROLLED_BACK, buttons=("Open Clipper", "Close")
    )
    headline = ui.headline_text(state)
    status = ui.status_text(state)
    restored = getattr(ui, "RESTORED", "Your previous version was restored.")
    assert headline == restored
    assert status
    assert "Nothing was changed" not in status


def test_a_failure_never_claims_measured_progress() -> None:
    for outcome in (
        ui.OUTCOME_UNCHANGED,
        ui.OUTCOME_ROLLED_BACK,
        ui.OUTCOME_UNRESOLVED,
    ):
        state = ui.ViewState(outcome=outcome, done=42, total=100)
        assert "%" not in ui.status_text(state)


def test_layout_button_ids_match_the_native_control_ids() -> None:
    # _create_controls() creates ID_PRIMARY/ID_SECONDARY children and
    # _on_command() dispatches on those IDs. If layout() emits indices 0/1
    # instead, _sync_buttons() hides both actions and _on_drawitem() loses the
    # label/primary styling. This is the cheap regression for that class of bug;
    # the live UIA probe independently checks the real child windows.
    state = ui.ViewState(
        outcome=ui.OUTCOME_UNCHANGED, buttons=("Open Clipper", "Close")
    )
    frame = ui.layout(state)
    assert [ident for _rect, _label, ident in frame.buttons] == [
        ui.ID_PRIMARY,
        ui.ID_SECONDARY,
    ]
    assert ui._is_primary(ui.ID_PRIMARY, frame) is True
    assert ui._is_primary(ui.ID_SECONDARY, frame) is False


def test_only_unresolved_is_the_repair_state() -> None:
    assert ui.OUTCOME_UNRESOLVED not in ui.SAFE_FAILURES
    assert ui.OUTCOME_UNCHANGED in ui.SAFE_FAILURES
    assert ui.OUTCOME_ROLLED_BACK in ui.SAFE_FAILURES


def test_safe_relaunch_copy_is_honest() -> None:
    unchanged = ui.ViewState(outcome=ui.OUTCOME_UNCHANGED, relaunching=True)
    assert "opening again" in ui.status_text(unchanged)
    assert "Nothing was changed." in ui.status_text(unchanged)

    rolled_back = ui.ViewState(outcome=ui.OUTCOME_ROLLED_BACK, relaunching=True)
    assert "opening again" in ui.status_text(rolled_back)
    assert "Nothing was changed" not in ui.status_text(rolled_back)


def test_unknown_error_state_falls_back_to_unresolved() -> None:
    class Boom(RuntimeError):
        pass

    error = Boom("boom")
    error.install_state = "unchanged"
    assert ui.CardWindow._error_state(error) == ui.OUTCOME_UNCHANGED

    error.install_state = "rolled_back"
    assert ui.CardWindow._error_state(error) == ui.OUTCOME_ROLLED_BACK

    error.install_state = "not-a-real-state"
    assert ui.CardWindow._error_state(error) == ui.OUTCOME_UNRESOLVED


def test_reason_text_never_leaks_a_path() -> None:
    class Boom(RuntimeError):
        pass

    error = Boom(r"C:\Users\someone\Clipper\install could not be moved")
    assert "C:" not in ui.detail_for(error)


def test_no_window_fallback_runs_headless(monkeypatch) -> None:
    monkeypatch.setattr(ui.CardWindow, "create", lambda self: False)
    seen = []

    def work(progress):
        seen.append(progress)
        return {"applied": True}

    assert ui.run_apply_session(work, version="9.9.9") == {"applied": True}
    assert seen == [None]


def test_capability_contract_is_exact_and_side_effect_free() -> None:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = launcher_entry.main(["--json", "capabilities"])
    assert code == 0
    assert json.loads(output.getvalue()) == {
        "schema": 1,
        "capabilities": ["attempt-id", "progress"],
    }
