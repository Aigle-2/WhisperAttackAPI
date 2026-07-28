"""Unit tests for the commands-window pure helpers (sort + filter) and poll resilience.

The Tk widgets in :mod:`vaivox.infrastructure.ui.commands_window` need a display, but the
list-building logic is pure and is what matters: alphabetical ordering, de-duplication, and
the live search filter. These pin that logic without a UI. The ``_poll`` loop is likewise
driven display-free on a bare instance with fake tabs/window, pinning that a failing tab
refresh never kills the reschedule and that a destroyed window stops the poll cleanly.
"""

from __future__ import annotations

from tkinter import TclError

from vaivox.infrastructure.ui.commands_window import (
    VaivoxCommands,
    aircraft_scope_options,
    display_command_entry,
    filter_command_entries,
    filter_commands,
    sort_command_entries,
    sort_commands,
)
from vaivox.infrastructure.vocabulary.command_catalog import CommandCatalogEntry


def test_sort_commands_orders_case_insensitively_ascending():
    commands = ["Wheel chocks", "action RTB", "Bingo fuel", "Action CHECK IN"]

    # Case-insensitive: "action check in" < "action rtb" < "bingo fuel" < "wheel chocks".
    assert sort_commands(commands) == [
        "Action CHECK IN",
        "action RTB",
        "Bingo fuel",
        "Wheel chocks",
    ]


def test_sort_commands_dedupes_case_insensitively_keeping_first_casing():
    commands = ["Action CHECK IN", "action check in", "RTB", "rtb"]

    assert sort_commands(commands) == ["Action CHECK IN", "RTB"]


def test_sort_commands_dedupes_by_casefold_not_lower():
    # "ß".lower() == "ß" but "ß".casefold() == "ss": with a lower()-keyed dedup these
    # were kept as two phrases while sort_command_entries merged them by casefold,
    # emitting the merged entry twice. The keys must agree (casefold).
    assert sort_commands(["Straße", "STRASSE"]) == ["Straße"]


def test_sort_commands_drops_blank_and_whitespace_entries():
    commands = ["  ", "", "  Push Pontiac  ", "Abort"]

    assert sort_commands(commands) == ["Abort", "Push Pontiac"]


def test_filter_commands_blank_query_returns_everything():
    commands = ["Abort", "Bingo fuel", "Check in"]

    assert filter_commands(commands, "") == commands
    assert filter_commands(commands, "   ") == commands


def test_filter_commands_matches_substring_case_insensitively_in_order():
    commands = ["Action CHECK IN", "Bingo fuel", "Check fire", "Wheel chocks"]

    assert filter_commands(commands, "check") == ["Action CHECK IN", "Check fire"]
    assert filter_commands(commands, "FUEL") == ["Bingo fuel"]


def test_filter_commands_no_match_returns_empty():
    assert filter_commands(["Abort", "RTB"], "zzz") == []


def test_sort_command_entries_emits_a_casefold_equal_pair_exactly_once():
    # BUG regression: sort_commands deduped by lower() while the merge keyed on
    # casefold(); for "ß"/"SS" pairs the merged entry was emitted twice.
    entries = [
        CommandCatalogEntry("Straße", aircraft=("F-4E",)),
        CommandCatalogEntry("STRASSE", groups=("Ground Crew",)),
    ]

    sorted_entries = sort_command_entries(entries)

    assert [entry.phrase for entry in sorted_entries] == ["Straße"]
    merged = sorted_entries[0]
    assert merged.aircraft == ("F-4E",)
    assert merged.groups == ("Ground Crew",)


def test_sort_command_entries_keeps_metadata_while_deduping():
    entries = [
        CommandCatalogEntry("Ground Power Connect", aircraft=("F-4E",)),
        CommandCatalogEntry("ground power connect", groups=("F-4E AI WSO | Ground Crew",)),
        "Abort",
    ]

    sorted_entries = sort_command_entries(entries)

    assert [entry.phrase for entry in sorted_entries] == ["Abort", "Ground Power Connect"]
    scoped = sorted_entries[1]
    assert scoped.aircraft == ("F-4E",)
    assert scoped.groups == ("F-4E AI WSO | Ground Crew",)


def test_filter_command_entries_can_show_only_current_aircraft_scope():
    entries = [
        CommandCatalogEntry("External Power Off", groups=("AI Comms | Crew",)),
        CommandCatalogEntry(
            "Ground Power Connect",
            groups=("F-4E AI WSO | Ground Crew",),
            aircraft=("F-4E",),
        ),
        CommandCatalogEntry(
            "Ground Power Disconnect",
            groups=("F-4E AI WSO | Ground Crew",),
            aircraft=("F-4E",),
        ),
        CommandCatalogEntry("Ground Power On", groups=("AI Comms | Crew",)),
        CommandCatalogEntry("Radar Scan High", aircraft=("F-14",)),
    ]

    filtered = filter_command_entries(
        entries,
        "power",
        current_aircraft="F-4E-45MC",
        include_current=True,
        include_general=False,
        include_other=False,
        scope_filter_enabled=True,
    )

    assert [entry.phrase for entry in filtered] == [
        "Ground Power Connect",
        "Ground Power Disconnect",
    ]


def test_filter_command_entries_can_include_general_commands():
    entries = [
        CommandCatalogEntry("Ground Power Connect", aircraft=("F-4E",)),
        CommandCatalogEntry("Ground Power On"),
    ]

    filtered = filter_command_entries(
        entries,
        "power",
        current_aircraft="F-4E-45MC",
        include_current=True,
        include_general=True,
        include_other=False,
        scope_filter_enabled=True,
    )

    assert [entry.phrase for entry in filtered] == ["Ground Power Connect", "Ground Power On"]


def test_aircraft_scope_options_are_dynamic_with_current_aircraft_first():
    entries = [
        CommandCatalogEntry("Apache command", aircraft=("AH-64D",)),
        CommandCatalogEntry("Phantom command", aircraft=("F-4E",)),
        CommandCatalogEntry("Hind command", aircraft=("MI-24P",)),
    ]

    options = aircraft_scope_options(entries, current_aircraft="MI-24P")

    assert options == ("MI-24P", "AH-64D", "F-4E")


def test_filter_command_entries_can_include_specific_other_aircraft_scope():
    entries = [
        CommandCatalogEntry("Ground Power Connect", aircraft=("F-4E",)),
        CommandCatalogEntry("George Target List", aircraft=("AH-64D",)),
        CommandCatalogEntry("Petrovich Search", aircraft=("MI-24P",)),
        CommandCatalogEntry("Ground Power On"),
    ]

    filtered = filter_command_entries(
        entries,
        "",
        current_aircraft="F-4E-45MC",
        include_current=False,
        include_general=False,
        include_other=False,
        included_aircraft=("AH-64D",),
        scope_filter_enabled=True,
    )

    assert [entry.phrase for entry in filtered] == ["George Target List"]


def test_filter_command_entries_can_show_only_profile_commands():
    entries = [
        CommandCatalogEntry(
            "[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] "
            "[zero;0;1] [0..9] [0..9] [X-ray; Yankee]",
            aircraft=("F-4E",),
            sources=("VAICOM F-4E WSO.vap",),
        ),
        CommandCatalogEntry(
            "TACAN Air refuel",
            aircraft=("F-4E",),
            sources=("keywords.txt", "keywords.html"),
        ),
    ]

    filtered = filter_command_entries(
        entries,
        "taca",
        include_profile=True,
        include_keywords=False,
        source_filter_enabled=True,
    )

    assert [display_command_entry(entry) for entry in filtered] == [
        "Set/Select TACAN channel <000-199> X-ray/Yankee"
    ]


def test_filter_command_entries_can_show_only_keyword_actions():
    entries = [
        CommandCatalogEntry(
            "[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] "
            "[zero;0;1] [0..9] [0..9] [X-ray; Yankee]",
            aircraft=("F-4E",),
            sources=("VAICOM F-4E WSO.vap",),
        ),
        CommandCatalogEntry(
            "TACAN Air refuel",
            aircraft=("F-4E",),
            sources=("keywords.txt", "keywords.html"),
        ),
    ]

    filtered = filter_command_entries(
        entries,
        "taca",
        include_profile=False,
        include_keywords=True,
        source_filter_enabled=True,
    )

    assert [entry.phrase for entry in filtered] == ["TACAN Air refuel"]


def test_filter_command_entries_keeps_dual_source_commands_in_either_source_mode():
    entry = CommandCatalogEntry(
        "Ground Power On",
        sources=("VAICOM PRO for DCS World.vap", "keywords.html"),
    )

    assert filter_command_entries(
        [entry],
        "power",
        include_profile=True,
        include_keywords=False,
        source_filter_enabled=True,
    ) == [entry]
    assert filter_command_entries(
        [entry],
        "power",
        include_profile=False,
        include_keywords=True,
        source_filter_enabled=True,
    ) == [entry]


def test_display_command_entry_humanizes_dynamic_voiceattack_pattern():
    entry = CommandCatalogEntry(
        "[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] "
        "[zero;0;1] [0..9] [0..9] [X-ray; Yankee]",
        aircraft=("F-4E",),
        sources=("VAICOM F-4E WSO.vap",),
    )

    assert display_command_entry(entry) == "Set/Select TACAN channel <000-199> X-ray/Yankee"


def test_filter_command_entries_matches_dynamic_pattern_examples():
    entry = CommandCatalogEntry(
        "[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] "
        "[zero;0;1] [0..9] [0..9] [X-ray; Yankee]",
        aircraft=("F-4E",),
        sources=("VAICOM F-4E WSO.vap",),
    )

    assert filter_command_entries([entry], "tacan 96") == [entry]
    assert filter_command_entries([entry], "000-199") == [entry]


# -- poll resilience (no display: bare instance + fake tabs/window) ---------------------


class _FakeTab:
    """A tab whose refresh raises the queued errors first, then succeeds."""

    def __init__(self, errors=()):
        self._errors = list(errors)
        self.refreshes = 0

    def refresh(self):
        if self._errors:
            raise self._errors.pop(0)
        self.refreshes += 1


class _FakeWindow:
    """Records ``after`` reschedules; existence is togglable to simulate teardown."""

    def __init__(self, exists=True):
        self.exists = exists
        self.after_calls = []

    def winfo_exists(self):
        if isinstance(self.exists, BaseException):
            raise self.exists
        return self.exists

    def after(self, interval, callback):
        self.after_calls.append((interval, callback))
        return f"after#{len(self.after_calls)}"


def _bare_commands_window(tabs, window) -> VaivoxCommands:
    """Build a poll-testable instance without running the Tk-heavy constructor."""
    instance = VaivoxCommands.__new__(VaivoxCommands)
    instance._tabs = tabs
    instance._window = window
    instance._after_id = None
    return instance


def test_poll_survives_a_tab_refresh_error_and_keeps_polling():
    """One raising tab must not abort the reschedule or starve the other tabs."""
    flaky = _FakeTab(errors=[ValueError("source exploded")])
    healthy = _FakeTab()
    window = _FakeWindow()
    commands = _bare_commands_window([flaky, healthy], window)

    commands._poll()

    # The healthy tab still refreshed and the poll rescheduled despite the error.
    assert healthy.refreshes == 1
    assert len(window.after_calls) == 1
    assert commands._after_id == "after#1"

    commands._poll()

    # The flaky tab recovers on the next tick; polling is still alive.
    assert flaky.refreshes == 1
    assert healthy.refreshes == 2
    assert len(window.after_calls) == 2


def test_poll_survives_a_tcl_error_from_a_tab():
    torn_down = _FakeTab(errors=[TclError("invalid command name")])
    healthy = _FakeTab()
    window = _FakeWindow()
    commands = _bare_commands_window([torn_down, healthy], window)

    commands._poll()

    assert healthy.refreshes == 1
    assert len(window.after_calls) == 1


def test_poll_stops_cleanly_when_window_no_longer_exists():
    window = _FakeWindow(exists=False)
    commands = _bare_commands_window([_FakeTab()], window)

    commands._poll()

    assert window.after_calls == []
    assert commands._after_id is None


def test_poll_stops_cleanly_when_existence_check_raises_tcl_error():
    """A destroyed interpreter (TclError from winfo_exists) ends the poll, no raise."""
    window = _FakeWindow(exists=TclError("application has been destroyed"))
    commands = _bare_commands_window([_FakeTab()], window)

    commands._poll()

    assert window.after_calls == []
    assert commands._after_id is None
