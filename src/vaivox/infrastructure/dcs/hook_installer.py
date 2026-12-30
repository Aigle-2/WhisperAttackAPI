"""Install and self-heal the VAIVOX F10 hook in the DCS radio command panel (ADR-0012).

The executable ``ActionIndex`` lives only in the DCS command-dialog panel, so VAIVOX injects
a small Lua block at the end of
``<DCS>/Scripts/UI/RadioCommandDialogPanel/RadioCommandDialogsPanel.lua``. The block scans
the panel's lexical ``data.menuOther`` tree (the same source VAICOM exports as ``menuaux``)
on a throttled GUI callback and broadcasts current labels, submenu paths, and action indices
to VAIVOX's listener (:mod:`~vaivox.infrastructure.dcs.menu_listener`).

DCS overwrites this stock panel on a game update, and VAICOM can rewrite it after VAIVOX has
already started, so the block is **marker-guarded and continuously self-healed**:
:meth:`ensure_installed` is idempotent (no write when already current), while
:meth:`DcsHookInstaller.monitor` catches late rewrites and appends the current block again.
The user installs nothing manually after first setup.
"""

from __future__ import annotations

import logging
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from threading import Event

from vaivox.infrastructure.dcs.menu_listener import DEFAULT_MENU_PORT

_LOGGER = logging.getLogger(__name__)

#: Bump when the Lua changes so :meth:`ensure_installed` replaces an older deployed block.
#: (``ensure_installed`` also compares the full rendered content, so any Lua change
#: redeploys even without a bump — the version documents the wire behavior in the panel.)
#: v12 reads the flown aircraft from ``DCS.getPlayerUnitType``, as VAICOM does:
#: ``LoGetSelfData`` alone returned nothing in a live mission.
#: v11 retries the VAICOM scanner install on the GUI frame callback for a bounded window
#: when ``vaicom.init.start`` is absent at load (VAICOM absent/reordered/renamed), and
#: sends a distinct ``scanner_unavailable`` marker when it never appears — so a dead
#: menu link is loud in VAIVOX instead of diagnosable only via the status file.
#: v10 salts the session id (table address + ``os.time`` when reachable + a second, later
#: table address) so a DCS restart can never reuse the previous process's session id — a
#: bare-address collision would restart ``revision`` below the listener's floor and leave
#: the stale ActionIndex map dispatchable.
#: v9 sends a small "overflow" marker instead of a snapshot that exceeds one UDP datagram,
#: so an oversized mission menu fails loud in VAIVOX instead of silently never arriving.
#: v8 adds the current aircraft/module name to the live snapshot for UI filtering.
#: v7 periodically re-sends the settled snapshot at the same menu revision so a VAIVOX
#: process restarted after DCS can establish a fresh live handshake. v6 introduced the scan
#: of the authoritative ``data.menuOther`` tree that VAICOM itself exports.
_HOOK_VERSION = "v12"

#: Suffix of the one-shot backup written next to the panel before the first rewrite.
#: Never overwritten once present, so it preserves the pristine pre-hook panel for a
#: manual restore even across later hook version bumps.
_BACKUP_SUFFIX = ".vaivox-backup"

#: Maximum wait for a newly started VAIVOX listener to receive the current DCS snapshot.
_HEARTBEAT_SECONDS = 5

#: How long the hook keeps re-checking for VAICOM's ``vaicom.init.start`` seam on the GUI
#: frame callback before giving up and sending the ``scanner_unavailable`` marker. A frame
#: budget (``* 60`` frames/second) bounds the wait even when no monotonic clock is
#: reachable in the sanitized GUI environment.
_SCANNER_WAIT_SECONDS = 60

#: Largest snapshot payload the hook sends in one UDP datagram. The IPv4 UDP maximum is
#: 65,507 bytes; a margin keeps the check conservative. Larger payloads would be dropped
#: by ``sock:send`` silently, so the hook sends the overflow marker instead (never a
#: truncated snapshot).
_MAX_DATAGRAM_BYTES = 65000

#: How often the monitor checks that VAICOM/DCS has not rewritten the panel after VAIVOX
#: started. VAICOM may refresh the file several seconds after its own startup, so a one-shot
#: startup repair is not sufficient.
DEFAULT_HOOK_MONITOR_INTERVAL_SECONDS = 2.0

#: Matches any deployed VAIVOX block (any version) plus the blank lines before it, so a stale
#: or older-version block is removed cleanly before the current one is appended.
_BLOCK_RE = re.compile(
    r"\n*-- VAIVOX_F10_HOOK v\d+ BEGIN\b.*?-- VAIVOX_F10_HOOK v\d+ END[^\n]*\n?",
    re.DOTALL,
)

_HOOK_TEMPLATE = """-- VAIVOX_F10_HOOK {version} BEGIN  (auto-managed by VAIVOX; do not edit)
-- Publishes the live F10 menu to VAIVOX via UDP. The file mirror is diagnostic only;
-- runtime dispatch remains fail-closed until this process sends a live snapshot. ADR-0012.
local function _vaivox_write(name, content)
  if not (base and base.io and base.lfs and base.lfs.writedir) then return end
  base.pcall(function()
    local f = base.io.open(base.lfs.writedir() .. "Logs/" .. name, "w")
    if f then f:write(content); f:close() end
  end)
end

local function _vaivox_report(message, is_error)
  local rendered = "VAIVOX F10 hook: " .. base.tostring(message)
  _vaivox_write("vaivox_hook_status.txt", rendered)
  base.pcall(function()
    if base.env then
      if is_error and base.env.error then
        base.env.error(rendered)
      elseif base.env.info then
        base.env.info(rendered)
      end
    end
  end)
end

_vaivox_report("loading {version}", false)
local _vaivox_ok, _vaivox_err = base.pcall(function()
  local ok_j, JSON = base.pcall(base.require, "JSON")
  if not (ok_j and JSON) then _vaivox_report("JSON module unavailable", true); return end
  local ok_s, socket = base.pcall(base.require, "socket")
  local sock = nil
  if ok_s and socket then
    local ok_udp, candidate = base.pcall(function() return socket.udp() end)
    if ok_udp then sock = candidate end
    if sock then
      local ok_peer = base.pcall(function() sock:setpeername("127.0.0.1", {port}) end)
      if not ok_peer then sock = nil end
    end
  end

  -- A bare table address can repeat across DCS restarts (heap layout reuse), which would
  -- collide with the listener's session/revision floor and keep the PREVIOUS process's
  -- ActionIndex map dispatchable. Salt it with wall-clock time (guarded: the sanitized
  -- GUI environment may withhold os.time) plus a second, later table address.
  local session = base.tostring({{}})
  local ok_salt, salt = base.pcall(function()
    if base.os and base.os.time then return base.os.time() end
    return nil
  end)
  if ok_salt and salt ~= nil then
    session = session .. "-" .. base.tostring(salt)
  end
  session = session .. "-" .. base.tostring({{}})
  local revision = 0
  local entries = {{}}
  local aircraft = nil
  local heartbeat_seconds = {heartbeat_seconds}
  local scanner_wait_seconds = {scanner_wait_seconds}

  local function monotonic_now()
    if base.os and base.os.clock then
      return base.os.clock()
    elseif base.Export and base.Export.LoGetModelTime then
      return base.Export.LoGetModelTime()
    end
    return nil
  end

  local function append_path(path, name)
    local copied = {{}}
    for index, value in base.ipairs(path) do copied[index] = base.tostring(value) end
    if base.type(name) == "string" then base.table.insert(copied, name) end
    return copied
  end

  local function current_aircraft()
    if base.DCS and base.DCS.getPlayerUnitType then
      local ok_type, unit_type = base.pcall(base.DCS.getPlayerUnitType)
      if ok_type and base.type(unit_type) == "string" and unit_type ~= "" then
        return unit_type
      end
    end
    if base.Export and base.Export.LoGetSelfData then
      local ok_self, self_data = base.pcall(base.Export.LoGetSelfData)
      if ok_self and base.type(self_data) == "table" then
        for _, key in base.ipairs({{"Name", "name", "TypeName", "typeName"}}) do
          local value = self_data[key]
          if base.type(value) == "string" and value ~= "" then return value end
        end
      end
    end
    return nil
  end

  local max_datagram_bytes = {max_datagram_bytes}
  local last_publish = nil
  local last_overflow_report = nil
  local function publish(phase, advance_revision)
    if advance_revision ~= false then revision = revision + 1 end
    local ok_payload, payload = base.pcall(function()
      return JSON:encode({{
        type = "vaivox.f10menu",
        protocol = 2,
        session = session,
        revision = revision,
        phase = phase,
        aircraft = aircraft,
        entries = entries,
      }})
    end)
    if not ok_payload then
      _vaivox_report("JSON encode failed: " .. base.tostring(payload), true)
      return
    end
    if #payload > max_datagram_bytes then
      -- Never send a truncated snapshot: a small overflow marker lets VAIVOX fail loud
      -- ("mission menu too large") instead of waiting forever for a handshake.
      local ok_marker, marker = base.pcall(function()
        return JSON:encode({{
          type = "vaivox.f10menu",
          protocol = 2,
          kind = "overflow",
          session = session,
          revision = revision,
          payload_bytes = #payload,
          entry_count = #entries,
        }})
      end)
      if ok_marker and sock then base.pcall(function() sock:send(marker) end) end
      if revision ~= last_overflow_report then
        last_overflow_report = revision
        _vaivox_report(
          "snapshot exceeds one UDP datagram: " .. base.tostring(#payload) ..
          " bytes / " .. base.tostring(#entries) .. " entries revision=" ..
          base.tostring(revision), true)
      end
      _vaivox_write("vaivox_f10_menu.json", payload)
      last_publish = monotonic_now()
      return
    end
    if sock then base.pcall(function() sock:send(payload) end) end
    _vaivox_write("vaivox_f10_menu.json", payload)
    last_publish = monotonic_now()
  end

  local function scan_node(node, path, found)
    if base.type(node) ~= "table" then return end
    if base.type(node.items) == "table" then
      for _, item in base.ipairs(node.items) do
        if base.type(item) == "table" then
          local name = item.name
          local command = item.command
          if base.type(name) == "string" and base.type(command) == "table" and
             base.type(command.actionIndex) == "number" then
            base.table.insert(found, {{
              label = name,
              action_index = command.actionIndex,
              path = append_path(path, nil),
            }})
          end
          if base.type(item.submenu) == "table" then
            scan_node(item.submenu, append_path(path, name), found)
          end
        end
      end
    end
    if base.type(node.submenu) == "table" then
      scan_node(node.submenu, path, found)
    end
  end

  local last_fingerprint = nil
  local last_poll = nil
  local last_scan_error = nil
  local function scan_or_heartbeat(now)
    local found = {{}}
    local observed_aircraft = current_aircraft()
    scan_node(data and data.menuOther, {{}}, found)
    local ok_fingerprint, fingerprint = base.pcall(function()
      return JSON:encode({{entries = found, aircraft = observed_aircraft}})
    end)
    if not ok_fingerprint then base.error(fingerprint) end
    if fingerprint ~= last_fingerprint then
      last_fingerprint = fingerprint
      entries = found
      aircraft = observed_aircraft
      publish("scan")
      _vaivox_report(
        "snapshot revision=" .. base.tostring(revision) ..
        " entries=" .. base.tostring(#entries) ..
        " aircraft=" .. base.tostring(aircraft) .. " session=" .. session,
        false
      )
    elseif now ~= nil and
           (last_publish == nil or now < last_publish or
            now - last_publish >= heartbeat_seconds) then
      -- A heartbeat keeps the same revision because the menu did not mutate. Existing
      -- listeners ignore the duplicate revision; a listener started after DCS accepts it.
      publish("heartbeat", false)
    end
  end

  local function poll_menu()
    local ok_scan, scan_error = base.pcall(function()
      local now = monotonic_now()
      if now ~= nil and last_poll ~= nil and now >= last_poll and now - last_poll < 0.5 then
        return
      end
      last_poll = now
      scan_or_heartbeat(now)
    end)
    if not ok_scan then
      local rendered = base.tostring(scan_error)
      if rendered ~= last_scan_error then
        last_scan_error = rendered
        _vaivox_report("scan failed: " .. rendered, true)
      end
    end
  end

  local function install_poll()
    base.pcall(function() Gui.RemoveUpdateCallback(poll_menu) end)
    local ok_add, add_error = base.pcall(function() Gui.AddUpdateCallback(poll_menu) end)
    if not ok_add then
      _vaivox_report("scanner registration failed: " .. base.tostring(add_error), true)
      return
    end
    poll_menu()
  end

  local scanner_installed = false
  local function try_install_scanner()
    local init = base.vaicom and base.vaicom.init
    local original_start = init and init.start
    if not original_start then return false end
    local original_stop = init and init.stop
    base.vaicom.init.start = function(self, ...)
      local result = original_start(self, ...)
      install_poll()
      return result
    end
    if original_stop then
      base.vaicom.init.stop = function(self, ...)
        base.pcall(function() Gui.RemoveUpdateCallback(poll_menu) end)
        return original_stop(self, ...)
      end
    end
    scanner_installed = true
    return true
  end

  local function send_scanner_unavailable()
    -- A distinct marker so the VAIVOX listener can warn "scanner inactive" loudly
    -- instead of a silent dead link for the whole DCS run.
    local ok_marker, marker = base.pcall(function()
      return JSON:encode({{
        type = "vaivox.f10menu",
        protocol = 2,
        kind = "scanner_unavailable",
        session = session,
      }})
    end)
    if ok_marker and sock then base.pcall(function() sock:send(marker) end) end
    _vaivox_report(
      "scanner_unavailable: vaicom.init.start not found within " ..
      base.tostring(scanner_wait_seconds) .. "s", true)
  end

  -- Bounded retry: VAICOM may (re)create base.vaicom.init after this block loads
  -- (load-order differences, VAICOM updates). Re-check on the same GUI frame callback
  -- poll_menu uses; give up after scanner_wait_seconds (frame budget when no clock).
  local scanner_deadline = nil
  local scanner_frames_left = scanner_wait_seconds * 60
  local scanner_watch = nil
  scanner_watch = function()
    base.pcall(function()
      if scanner_installed then
        Gui.RemoveUpdateCallback(scanner_watch)
        return
      end
      if try_install_scanner() then
        Gui.RemoveUpdateCallback(scanner_watch)
        _vaivox_report("scanner installed after retry {version}", false)
        return
      end
      local now = monotonic_now()
      if scanner_deadline == nil and now ~= nil then
        scanner_deadline = now + scanner_wait_seconds
      end
      scanner_frames_left = scanner_frames_left - 1
      local timed_out = scanner_frames_left <= 0 or
        (scanner_deadline ~= nil and now ~= nil and now >= scanner_deadline)
      if timed_out then
        Gui.RemoveUpdateCallback(scanner_watch)
        send_scanner_unavailable()
      end
    end)
  end

  if not try_install_scanner() then
    local ok_watch = base.pcall(function() Gui.AddUpdateCallback(scanner_watch) end)
    if not ok_watch then
      send_scanner_unavailable()
    end
  end

  _vaivox_report(
    "loaded {version} scanner=" .. base.tostring(scanner_installed) ..
    " sock=" .. base.tostring(sock ~= nil) .. " session=" .. session,
    false
  )
  publish("loaded")
end)
if not _vaivox_ok then _vaivox_report("ERROR " .. base.tostring(_vaivox_err), true) end
-- VAIVOX_F10_HOOK {version} END"""


def render_hook(port: int = DEFAULT_MENU_PORT, version: str = _HOOK_VERSION) -> str:
    """Render the Lua hook block for ``port`` (the VAIVOX menu-listener UDP port)."""
    return _HOOK_TEMPLATE.format(
        version=version,
        port=port,
        heartbeat_seconds=_HEARTBEAT_SECONDS,
        scanner_wait_seconds=_SCANNER_WAIT_SECONDS,
        max_datagram_bytes=_MAX_DATAGRAM_BYTES,
    )


class DcsHookInstaller:
    """Ensure the current VAIVOX F10 hook is present in the DCS radio command panel."""

    def __init__(self, panel_path: Path, port: int = DEFAULT_MENU_PORT) -> None:
        """Wire the panel path and the UDP port the hook should broadcast to.

        Args:
            panel_path: Path to ``RadioCommandDialogsPanel.lua`` in the DCS install.
            port: The VAIVOX menu-listener port the rendered hook sends to.
        """
        self._panel_path = panel_path
        self._port = port

    def ensure_installed(self) -> str:
        """Idempotently (re)install the current hook block; return a status reason.

        The panel is decoded **strictly**: any non-UTF-8 byte (a mod, a localized edit)
        makes the self-heal fail loud without rewriting, instead of silently destroying
        the un-decodable bytes. Before the first effective rewrite a one-shot backup of
        the original panel is written next to it (``*.vaivox-backup``, never overwritten
        once present) so a manual restore is always possible.

        Returns:
            ``"already current"`` (no change), ``"installed"`` (added fresh),
            ``"updated"`` (replaced an older/edited block), ``"panel not found"``, or
            ``"error: ..."`` — all non-raising so a startup caller degrades cleanly.
        """
        if not self._panel_path.is_file():
            return "panel not found"
        try:
            raw = self._panel_path.read_bytes()
        except OSError as error:
            return f"error: {error}"
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError as error:
            # Rewriting would destroy the bytes we cannot decode; fail loud and leave the
            # panel (and any previously deployed hook block) exactly as it is.
            _LOGGER.error(
                "DCS panel %s is not valid UTF-8 (%s); refusing to rewrite it — the F10 "
                "hook was NOT (re)installed. Fix or restore the panel file manually.",
                self._panel_path,
                error,
            )
            return f"error: panel is not valid UTF-8 ({error}); not rewritten"
        # Mirror the universal-newline translation ``read_text`` used to apply, so a panel
        # ``write_text`` rewrote with OS line endings still compares "already current".
        original = decoded.replace("\r\n", "\n").replace("\r", "\n")

        had_block = "VAIVOX_F10_HOOK" in original
        base_content = _BLOCK_RE.sub("", original).rstrip("\n")
        desired = f"{base_content}\n\n{render_hook(self._port)}\n"
        if desired == original:
            return "already current"
        backup_error = self._ensure_backup(raw)
        if backup_error is not None:
            return backup_error
        try:
            self._panel_path.write_text(desired, encoding="utf-8")
        except OSError as error:
            return f"error: {error}"
        return "updated" if had_block else "installed"

    def monitor(
        self,
        stop_event: Event,
        on_result: Callable[[str], None],
        interval_seconds: float = DEFAULT_HOOK_MONITOR_INTERVAL_SECONDS,
    ) -> None:
        """Continuously self-heal rewrites that happen after VAIVOX startup.

        VAICOM can regenerate ``RadioCommandDialogsPanel.lua`` when DCS starts, several
        seconds after VAIVOX's initial repair. That late rewrite removes the hook and leaves
        the runtime listener with an empty, non-heartbeating snapshot. Polling is deliberately
        dependency-free and cheap; :meth:`ensure_installed` remains idempotent and performs no
        write while the deployed block is current.

        The callback receives the initial result, every effective reinstall, and other result
        transitions. Consecutive identical errors are suppressed, while repeated
        ``"installed"``/``"updated"`` results are always reported because each represents a
        distinct external rewrite.

        Args:
            stop_event: Application shutdown event; waiting on it makes the loop interruptible.
            on_result: Callback used by the UI to report installs, errors, and restart warnings.
            interval_seconds: Delay between checks. Values below zero are treated as zero.
        """
        previous: str | None = None
        first = True
        interval = max(0.0, interval_seconds)
        while not stop_event.is_set():
            try:
                result = self.ensure_installed()
            except Exception as error:  # pragma: no cover - defensive adapter boundary
                _LOGGER.exception("Unexpected DCS F10 hook monitor failure.")
                result = f"error: {error}"
            if first or result in ("installed", "updated") or result != previous:
                on_result(result)
            first = False
            previous = result
            if stop_event.wait(interval):
                break

    def _ensure_backup(self, original_bytes: bytes) -> str | None:
        """Write the one-shot pre-rewrite backup; return an error reason or ``None``.

        The backup is only created when absent — the first one preserves the pristine
        pre-hook panel and later rewrites (version bumps, port changes) never touch it.
        A backup failure aborts the rewrite (the caller returns the reason) because
        rewriting without a restorable original defeats the backup's purpose.

        Args:
            original_bytes: The exact current panel bytes to preserve.

        Returns:
            ``None`` when the backup exists or was written, else an ``"error: ..."``
            status string for :meth:`ensure_installed` to return.
        """
        backup_path = self._panel_path.with_name(self._panel_path.name + _BACKUP_SUFFIX)
        if backup_path.exists():
            return None
        try:
            backup_path.write_bytes(original_bytes)
        except OSError as error:
            _LOGGER.error(
                "Could not write the panel backup %s (%s); the panel was NOT rewritten.",
                backup_path,
                error,
            )
            return f"error: backup failed ({error}); panel not rewritten"
        return None


def discover_panel_path(dcs_install_dir: str | None) -> Path | None:
    """Resolve the radio command panel path under a DCS install root.

    Args:
        dcs_install_dir: The DCS World install root (e.g. the Steam ``DCSWorld`` folder), or
            ``None``.

    Returns:
        The panel path when it exists under ``dcs_install_dir``, else ``None``.
    """
    if not dcs_install_dir:
        return None
    panel = (
        Path(dcs_install_dir)
        / "Scripts"
        / "UI"
        / "RadioCommandDialogPanel"
        / "RadioCommandDialogsPanel.lua"
    )
    return panel if panel.is_file() else None


def discover_dcs_install_dir() -> str | None:
    """Best-effort discovery of the DCS World base install dir (ADR-0012).

    The radio panel is a core engine file loaded from the base install — Saved Games does
    not override it — so the hook must target the install dir. Discovery mirrors VAICOM's
    ``WinReg``: the Eagle Dynamics per-version registry key, then Steam library folders.
    Returns the first candidate whose panel file exists, or ``None`` (caller falls back to
    the ``dcs_install_dir`` setting).
    """
    for root in (*_ed_registry_roots(), *_steam_dcs_roots()):
        if discover_panel_path(root) is not None:
            return root
    return None


def _ed_registry_roots() -> list[str]:
    """Read DCS install paths from the Eagle Dynamics ``HKCU`` keys (Windows only)."""
    try:
        import winreg
    except ImportError:
        return []
    roots: list[str] = []
    for variant in ("DCS World", "DCS World OpenBeta", "DCS World Server"):
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, rf"SOFTWARE\Eagle Dynamics\{variant}"
            ) as key:
                value, _kind = winreg.QueryValueEx(key, "Path")
        except OSError:
            continue
        if isinstance(value, str) and value:
            roots.append(value)
    return roots


def _steam_dcs_roots() -> list[str]:
    """Resolve candidate ``…/steamapps/common/DCSWorld`` dirs from Steam (Windows only)."""
    try:
        import winreg
    except ImportError:
        return []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Valve\Steam") as key:
            steam_path, _kind = winreg.QueryValueEx(key, "SteamPath")
    except OSError:
        return []
    if not isinstance(steam_path, str) or not steam_path:
        return []
    vdf = Path(steam_path) / "steamapps" / "libraryfolders.vdf"
    try:
        text = vdf.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    return _steam_dcs_roots_from_vdf(text)


#: Steam app id for DCS World (Steam edition); identifies the owning library folder.
_DCS_STEAM_APPID = "223750"


def _steam_dcs_roots_from_vdf(vdf_text: str) -> list[str]:
    """Return candidate ``…/steamapps/common/DCSWorld`` dirs from a ``libraryfolders.vdf``.

    A user may have several Steam libraries (and stale ``DCSWorld`` folders from moves), so
    the library whose ``apps`` block owns the DCS app id is yielded **first** — that is the
    install Steam actually launches. Remaining libraries follow only as a fallback.
    """
    matches = list(re.finditer(r'"path"\s+"([^"]+)"', vdf_text))
    owning: list[str] = []
    others: list[str] = []
    for index, match in enumerate(matches):
        path = match.group(1).replace("\\\\", "\\")
        block_end = matches[index + 1].start() if index + 1 < len(matches) else len(vdf_text)
        bucket = owning if _DCS_STEAM_APPID in vdf_text[match.end() : block_end] else others
        bucket.append(path)
    return [str(Path(p) / "steamapps" / "common" / "DCSWorld") for p in (*owning, *others)]


def is_dcs_running() -> bool:
    """Return whether a ``DCS.exe`` process is currently running (Windows; best effort).

    Used to decide whether a freshly (re)installed hook needs the user to **restart DCS
    now**: DCS loads the radio panel once at startup, so a running DCS holds the pre-hook
    panel — and dispatching against its stale menu can fire the wrong F10 action (ADR-0012).
    """
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq DCS.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "DCS.exe" in completed.stdout
