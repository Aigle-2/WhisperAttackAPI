"""Unit tests for the entry-point bootstrap ordering (single-instance vs logging)."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import vaivox.main as main_module


class FakePidFileError(Exception):
    pass


def _fake_pid_module(events, *, acquire_raises=False):
    class FakePidFile:
        def __init__(self, _lock_file):
            pass

        def __enter__(self):
            if acquire_raises:
                raise FakePidFileError("already running")
            events.append("pidfile-acquired")
            return self

        def __exit__(self, *_exc):
            return False

    return SimpleNamespace(PidFile=FakePidFile, PidFileError=FakePidFileError)


def _patch_common(monkeypatch, tmp_path, events, pid_module):
    monkeypatch.setitem(sys.modules, "pid", pid_module)
    monkeypatch.setattr(main_module, "_resolve_app_path", lambda: str(tmp_path))
    monkeypatch.setattr(main_module, "_resolve_app_data_dir", lambda _name: str(tmp_path))
    monkeypatch.setattr(
        main_module,
        "_start_logging",
        lambda *_args, **_kwargs: events.append("logging-started"),
    )

    class FakeApp:
        def __init__(self, _app_path, _app_data_dir):
            events.append("app-built")

        def run(self):
            events.append("app-ran")

    import vaivox.infrastructure.ui.app as app_module

    monkeypatch.setattr(app_module, "VaivoxApp", FakeApp)
    monkeypatch.setattr(
        app_module,
        "show_error_dialog",
        lambda message: events.append(f"error-dialog: {message}"),
    )


def test_logging_starts_only_after_the_pidfile_lock_is_held(monkeypatch, tmp_path):
    # BUG regression: logging (filemode="w") used to truncate the LIVE instance's log
    # BEFORE the single-instance check, so a double-launch wiped the log and exited.
    events = []
    _patch_common(monkeypatch, tmp_path, events, _fake_pid_module(events))

    main_module.main()

    assert events == ["pidfile-acquired", "logging-started", "app-built", "app-ran"]


def test_second_instance_never_touches_logging(monkeypatch, tmp_path):
    events = []
    _patch_common(monkeypatch, tmp_path, events, _fake_pid_module(events, acquire_raises=True))

    main_module.main()

    assert "logging-started" not in events
    assert any(event.startswith("error-dialog:") for event in events)
