"""Unit tests for VaivoxApp's close ordering guard and snap-score save validation.

The full app needs Tk/pystray; these tests drive the pure validation helper directly
and exercise ``save_settings`` / ``_close`` on a bare instance (``object.__new__``)
with fakes, so no display or UI stack is required.
"""

from __future__ import annotations

import threading
from threading import Event

import pytest

from vaivox.application.ports import StatusLevel
from vaivox.domain.reconciliation.snapper import DEFAULT_HIGH, DEFAULT_LOW
from vaivox.infrastructure.llm.factory import ModelSettings
from vaivox.infrastructure.llm.language_settings import LanguageSettings
from vaivox.infrastructure.ui.app import VaivoxApp, validate_snap_high


class FakeWriter:
    def __init__(self):
        self.lines = []

    def report(self, message, level=StatusLevel.INFO):
        self.lines.append((message, level))


class FakeConfigStore:
    def __init__(self):
        self.saved = []

    def set_custom_settings(self, settings):
        self.saved.append(dict(settings))


class FakeIcon:
    def __init__(self):
        self.visible = True
        self.stop_calls = 0

    def stop(self):
        self.stop_calls += 1


class FakeWindow:
    def __init__(self):
        self.destroy_calls = 0

    def destroy(self):
        self.destroy_calls += 1


def _bare_app() -> VaivoxApp:
    app = object.__new__(VaivoxApp)
    app.exit_event = Event()
    app._close_lock = threading.Lock()
    app._closed = False
    app.api_server = None
    app.menu_listener = None
    app.icon = FakeIcon()
    app.window = FakeWindow()
    return app


# -- snap-score save validation (BUG: guaranteed-revert values reported as saved) ----


def test_validate_snap_high_accepts_scores_in_the_usable_band():
    assert validate_snap_high(DEFAULT_HIGH) is None
    assert validate_snap_high(DEFAULT_LOW + 0.1) is None
    assert validate_snap_high(100.0) is None


def test_validate_snap_high_refuses_scores_resolve_snap_thresholds_would_revert():
    # Any value <= DEFAULT_LOW makes snap_low >= snap_high, which the composition
    # reverts wholesale — saving it while reporting success would be a lie.
    assert validate_snap_high(55.0) is not None
    assert validate_snap_high(DEFAULT_LOW) is not None
    assert validate_snap_high(0.0) is not None


def test_validate_snap_high_refuses_scores_above_100():
    assert validate_snap_high(100.1) is not None
    assert validate_snap_high(150.0) is not None


def test_save_settings_refuses_a_revert_guaranteed_score_without_persisting():
    app = _bare_app()
    app.writer = FakeWriter()
    app.config = FakeConfigStore()

    saved = VaivoxApp.save_settings(app, 55.0, False, ModelSettings(), LanguageSettings())

    assert saved is False
    assert app.config.saved == []  # nothing persisted, nothing to revert
    assert any(
        message.startswith("Settings not saved:") and level is StatusLevel.ERROR
        for message, level in app.writer.lines
    )


# -- idempotent close (BUG: shutdown escalation re-entered _close on a dead window) --


def test_close_is_idempotent_and_never_double_destroys_the_window():
    app = _bare_app()

    app._close()
    app._close()

    assert app.window.destroy_calls == 1
    assert app.icon.stop_calls == 1
    assert app.exit_event.is_set()


def test_close_reentry_after_a_partial_failure_does_not_retry_teardown():
    # A failing teardown still marks the app closed: the escalation path calling
    # _close again must return instead of re-destroying widgets.
    app = _bare_app()

    def failing_stop():
        app.icon.stop_calls += 1
        raise RuntimeError("tray already gone")

    app.icon.stop = failing_stop

    with pytest.raises(RuntimeError):
        app._close()

    app._close()  # re-entry must be a no-op

    assert app.icon.stop_calls == 1
    assert app.window.destroy_calls == 0  # first call died before destroy; no retry


def test_save_settings_persists_the_ai_fallback_choice():
    app = _bare_app()
    app.writer = FakeWriter()
    app.config = FakeConfigStore()
    app.phrase_snapper = type("Snapper", (), {"rebuild_current": lambda self: True})()
    app._set_status = lambda status: None
    translations = []
    app._start_translating_commands = lambda: translations.append(True)

    assert VaivoxApp.save_settings(
        app,
        88.0,
        False,
        ModelSettings(enabled=True, provider="mistral", model="some-model"),
        LanguageSettings(enabled=True, codes=("fr", "de")),
    )

    saved = app.config.saved[0]
    assert saved["llm_enabled"] == "true"
    assert saved["llm_provider"] == "mistral"
    assert saved["llm_model"] == "some-model"
    assert saved["llm_translation_enabled"] == "true"
    assert saved["llm_languages"] == "fr,de"
    assert translations == [True]
    assert "AI fallback on (mistral)" in app.writer.lines[-1][0]
