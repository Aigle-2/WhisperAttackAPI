"""Unit tests for the self-healing DCS panel hook installer (ADR-0012)."""

from __future__ import annotations

import re
from pathlib import Path
from threading import Event

import pytest

from vaivox.infrastructure.dcs import hook_installer
from vaivox.infrastructure.dcs.hook_installer import (
    DcsHookInstaller,
    _steam_dcs_roots_from_vdf,
    discover_panel_path,
    is_dcs_running,
    render_hook,
)

_STOCK = "-- stock panel\nfunction clearOtherMenu() end\nfunction addOtherCommand(n, a, p) end\n"


def _panel(tmp_path: Path, content: str = _STOCK) -> Path:
    path = tmp_path / "RadioCommandDialogsPanel.lua"
    path.write_text(content, encoding="utf-8")
    return path


def test_render_hook_includes_port_type_and_markers() -> None:
    lua = render_hook(33493)
    assert "VAIVOX_F10_HOOK v12" in lua
    assert "BEGIN" in lua and "END" in lua
    assert "33493" in lua
    assert "vaivox.f10menu" in lua
    assert "protocol = 2" in lua
    assert "session = session" in lua
    assert "revision = revision" in lua
    assert "aircraft = aircraft" in lua
    assert "entries = entries" in lua
    assert "path = append_path(path, nil)" in lua
    assert "getPlayerUnitType" in lua
    assert "LoGetSelfData" in lua


def test_render_hook_salts_the_session_id_against_table_address_reuse() -> None:
    """Bug E3: a bare table address can repeat across DCS restarts (heap layout reuse).

    A reused session id would restart the hook's revision below the listener's floor and
    keep the previous process's ActionIndex map dispatchable. The v10 hook therefore salts
    the id with ``os.time`` (pcall-guarded — the sanitized GUI environment may withhold it)
    plus a second, later table address so restarts never share a session id.
    """
    lua = render_hook(33493)

    assert "local session = base.tostring({})" in lua
    assert "if base.os and base.os.time then return base.os.time() end" in lua
    assert 'session = session .. "-" .. base.tostring(salt)' in lua
    assert 'session = session .. "-" .. base.tostring({})' in lua
    # The time read is pcall-guarded so a sanitized environment degrades, never errors.
    assert "local ok_salt, salt = base.pcall(function()" in lua


def test_render_hook_republishes_an_unchanged_revision_as_a_heartbeat() -> None:
    lua = render_hook(33493)

    assert "local heartbeat_seconds = 5" in lua
    assert "if advance_revision ~= false then revision = revision + 1 end" in lua
    assert 'publish("heartbeat", false)' in lua


def test_render_hook_uses_the_dcs_base_namespace_for_standard_functions() -> None:
    """Regression for the live DCS error: bare ``pcall`` is nil after ``module(...)``."""
    lua = render_hook(33493)

    assert "base.pcall" in lua
    assert "base.type" in lua
    assert re.search(r"(?<![\w.])pcall\(", lua) is None
    assert re.search(r"(?<![\w.])type\(", lua) is None


def test_render_hook_scans_the_same_menu_tree_vaicom_exports() -> None:
    lua = render_hook(33493)

    assert "data and data.menuOther" in lua
    assert "command.actionIndex" in lua
    assert "scan_node(item.submenu" in lua
    assert "base.vaicom.init.start = function" in lua
    assert "Gui.AddUpdateCallback(poll_menu)" in lua


def test_render_hook_sends_an_overflow_marker_instead_of_an_oversized_snapshot() -> None:
    """An oversized payload must never be sent truncated; the marker fails loud (Task 10)."""
    lua = render_hook(33493)

    assert "local max_datagram_bytes = 65000" in lua
    assert "#payload > max_datagram_bytes" in lua
    assert 'kind = "overflow"' in lua
    assert "payload_bytes = #payload" in lua
    assert "entry_count = #entries" in lua
    # The heartbeat path re-enters publish(), so an oversized settled menu keeps
    # re-sending the marker while the DCS log report is deduplicated per revision.
    assert "if revision ~= last_overflow_report then" in lua


def test_render_hook_retries_the_scanner_install_and_fails_loud_without_vaicom() -> None:
    """BUG-6: a missing ``vaicom.init.start`` at load must not kill the link silently.

    The v11 hook re-checks for VAICOM's seam on the GUI frame callback for a bounded
    window (clock-based with a frame-budget fallback) and, if it never appears, sends a
    distinct ``scanner_unavailable`` marker so the VAIVOX listener warns loudly.
    """
    lua = render_hook(33493)

    assert "local scanner_wait_seconds = 60" in lua
    assert "local function try_install_scanner()" in lua
    assert "if not try_install_scanner() then" in lua
    assert "Gui.AddUpdateCallback(scanner_watch)" in lua
    assert "Gui.RemoveUpdateCallback(scanner_watch)" in lua
    assert "local scanner_frames_left = scanner_wait_seconds * 60" in lua
    assert 'kind = "scanner_unavailable"' in lua
    assert "send_scanner_unavailable()" in lua
    # The retry path is pcall-guarded so a fault degrades instead of erroring the GUI.
    assert "scanner_watch = function()" in lua


def test_render_hook_does_not_replace_callbacks_dcs_may_have_cached() -> None:
    lua = render_hook(33493)

    assert "clearOtherMenu = function" not in lua
    assert "addOtherCommand = function" not in lua


def test_install_then_idempotent_no_churn(tmp_path: Path) -> None:
    panel = _panel(tmp_path)
    installer = DcsHookInstaller(panel, 33493)

    assert installer.ensure_installed() == "installed"
    after_first = panel.read_text(encoding="utf-8")
    assert installer.ensure_installed() == "already current"
    assert panel.read_text(encoding="utf-8") == after_first  # second run does not rewrite
    assert "-- stock panel" in after_first  # stock content preserved


def test_monitor_reinstalls_hook_removed_by_a_late_vaicom_rewrite(tmp_path: Path) -> None:
    """Real regression: VAICOM rewrote the panel seconds after VAIVOX startup."""
    panel = _panel(tmp_path)
    installer = DcsHookInstaller(panel, 33493)
    stop = Event()
    results: list[str] = []
    vaicom_rewrite = _STOCK + "\n-- VAICOM PRO server-side script\nbase.vaicom = {}\n"

    def on_result(result: str) -> None:
        results.append(result)
        if len(results) == 1:
            # Simulate VAICOM regenerating the panel after VAIVOX's initial install.
            panel.write_text(vaicom_rewrite, encoding="utf-8")
        else:
            stop.set()

    installer.monitor(stop, on_result, interval_seconds=0.001)

    text = panel.read_text(encoding="utf-8")
    assert results == ["installed", "installed"]
    assert "-- VAICOM PRO server-side script" in text
    assert text.count("VAIVOX_F10_HOOK") == 2
    assert text.rfind("VAIVOX_F10_HOOK") > text.rfind("base.vaicom")


def test_non_utf8_panel_is_never_rewritten(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A mod/localized panel with non-UTF-8 bytes fails loud instead of being destroyed."""
    panel = tmp_path / "RadioCommandDialogsPanel.lua"
    corrupted = _STOCK.encode("utf-8") + b"-- accent\xe9 latin-1 comment\n"
    panel.write_bytes(corrupted)

    with caplog.at_level("ERROR"):
        result = DcsHookInstaller(panel, 33493).ensure_installed()

    assert result.startswith("error:")
    assert "not valid UTF-8" in result
    assert panel.read_bytes() == corrupted  # byte-for-byte untouched
    assert not (tmp_path / "RadioCommandDialogsPanel.lua.vaivox-backup").exists()
    assert any("not valid UTF-8" in record.message for record in caplog.records)


def test_first_rewrite_creates_a_backup_of_the_pristine_panel(tmp_path: Path) -> None:
    panel = _panel(tmp_path)
    backup = tmp_path / "RadioCommandDialogsPanel.lua.vaivox-backup"

    assert DcsHookInstaller(panel, 33493).ensure_installed() == "installed"

    assert backup.read_text(encoding="utf-8") == _STOCK  # pristine pre-hook content


def test_backup_is_not_overwritten_by_a_later_rewrite(tmp_path: Path) -> None:
    """A version/port bump rewrites the panel but keeps the original one-shot backup."""
    panel = _panel(tmp_path)
    backup = tmp_path / "RadioCommandDialogsPanel.lua.vaivox-backup"
    DcsHookInstaller(panel, 33493).ensure_installed()
    assert backup.read_text(encoding="utf-8") == _STOCK

    assert DcsHookInstaller(panel, 40000).ensure_installed() == "updated"

    assert backup.read_text(encoding="utf-8") == _STOCK  # still the pristine original


def test_backup_write_failure_aborts_the_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No restorable backup means no rewrite — the panel is left byte-for-byte intact."""
    panel = _panel(tmp_path)
    original = panel.read_bytes()
    real_write_bytes = Path.write_bytes

    def _fail_backup_write(self: Path, data: bytes) -> int:
        if self.name.endswith(".vaivox-backup"):
            raise OSError("disk full")
        return real_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", _fail_backup_write)

    result = DcsHookInstaller(panel, 33493).ensure_installed()

    assert result.startswith("error: backup failed")
    assert panel.read_bytes() == original


def test_already_current_makes_no_backup(tmp_path: Path) -> None:
    """The idempotent no-op path never rewrites and never (re)creates a backup."""
    panel = _panel(tmp_path)
    backup = tmp_path / "RadioCommandDialogsPanel.lua.vaivox-backup"
    installer = DcsHookInstaller(panel, 33493)
    installer.ensure_installed()
    backup.unlink()  # simulate a startup where the backup is gone but the hook is current

    assert installer.ensure_installed() == "already current"

    assert not backup.exists()  # no redundant backup churn on every startup


def test_panel_not_found(tmp_path: Path) -> None:
    assert DcsHookInstaller(tmp_path / "missing.lua", 33493).ensure_installed() == "panel not found"


def test_replaces_an_older_version_block(tmp_path: Path) -> None:
    older = _STOCK + "\n-- VAIVOX_F10_HOOK v0 BEGIN\nstale junk\n-- VAIVOX_F10_HOOK v0 END\n"
    panel = _panel(tmp_path, older)

    assert DcsHookInstaller(panel, 33493).ensure_installed() == "updated"

    text = panel.read_text(encoding="utf-8")
    assert "v0 BEGIN" not in text
    assert text.count("VAIVOX_F10_HOOK") == 2  # exactly one block (BEGIN + END markers)


def test_changing_port_reinstalls(tmp_path: Path) -> None:
    panel = _panel(tmp_path)
    DcsHookInstaller(panel, 33493).ensure_installed()

    assert DcsHookInstaller(panel, 40000).ensure_installed() == "updated"
    text = panel.read_text(encoding="utf-8")
    assert "40000" in text
    assert "33493" not in text


def test_discover_panel_path(tmp_path: Path) -> None:
    assert discover_panel_path(None) is None
    assert discover_panel_path(str(tmp_path)) is None  # no panel under this root

    panel = tmp_path / "Scripts" / "UI" / "RadioCommandDialogPanel" / "RadioCommandDialogsPanel.lua"
    panel.parent.mkdir(parents=True)
    panel.write_text("x", encoding="utf-8")
    assert discover_panel_path(str(tmp_path)) == panel


def test_steam_dcs_roots_prioritizes_the_library_owning_dcs() -> None:
    # Two libraries, both with a DCSWorld folder; only F: owns the DCS app id (223750), so
    # it must be tried first even though C: appears earlier in the file.
    vdf = (
        '"libraryfolders"\n{\n'
        '  "0"\n  {\n    "path"  "C:\\\\Jeux"\n'
        '    "apps"\n    {\n      "730"  "1"\n    }\n  }\n'
        '  "1"\n  {\n    "path"  "F:\\\\SteamLibrary"\n'
        '    "apps"\n    {\n      "223750"  "999"\n    }\n  }\n'
        "}\n"
    )

    roots = _steam_dcs_roots_from_vdf(vdf)

    assert roots[0] == str(Path("F:\\SteamLibrary") / "steamapps" / "common" / "DCSWorld")
    assert str(Path("C:\\Jeux") / "steamapps" / "common" / "DCSWorld") in roots


def test_is_dcs_running(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Result:
        def __init__(self, stdout: str) -> None:
            self.stdout = stdout

    monkeypatch.setattr(
        hook_installer.subprocess,
        "run",
        lambda *a, **k: _Result("DCS.exe   1234 Console   1   2,000 K\n"),
    )
    assert is_dcs_running() is True

    monkeypatch.setattr(
        hook_installer.subprocess,
        "run",
        lambda *a, **k: _Result("INFO: No tasks are running.\n"),
    )
    assert is_dcs_running() is False

    def _boom(*a: object, **k: object) -> object:
        raise OSError("tasklist missing")

    monkeypatch.setattr(hook_installer.subprocess, "run", _boom)
    assert is_dcs_running() is False
