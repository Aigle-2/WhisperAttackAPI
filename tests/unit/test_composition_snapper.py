"""Tests for setting resolution (snapper, sink timeout) in the composition root."""

from __future__ import annotations

import pytest

from vaivox.application.utterance_activity import UtteranceActivity
from vaivox.composition import (
    _core_command_entries,
    _merge_phrase_indexes,
    _mission_keyterms_from_phrases,
    _voiceattack_surfaces,
    build_matching,
    resolve_snap_thresholds,
    resolve_voiceattack_read_timeout,
)
from vaivox.domain.commands.model import CommandSurface, VaicomF10Action, VoiceAttackCommand
from vaivox.domain.commands.radio_intents import classify_live_surface
from vaivox.domain.reconciliation.snapper import (
    DEFAULT_HIGH,
    DEFAULT_LOW,
    DEFAULT_MARGIN,
    SnapDecision,
)
from vaivox.infrastructure.config.settings import VaivoxConfiguration
from vaivox.infrastructure.ui.commands_window import (
    display_command_entry,
    filter_command_entries,
    sort_command_entries,
)
from vaivox.infrastructure.vocabulary.command_catalog import (
    COMMAND_CATALOG_FILE,
    CommandCatalogEntry,
)
from vaivox.infrastructure.vocabulary.phrase_index import PHRASE_INDEX_FILE
from vaivox.infrastructure.vocabulary.vaicom_generator_core import write_command_catalog


class FakeRecorder:
    @property
    def is_recording(self):
        return False


class FakeReporter:
    def __init__(self):
        self.lines = []

    def report(self, message, level=None):
        self.lines.append((message, level))


def test_snap_threshold_setting_can_be_changed_and_reapplied(tmp_path) -> None:
    app_dir = tmp_path / "app"
    data_dir = tmp_path / "data"
    app_dir.mkdir()
    data_dir.mkdir()
    (app_dir / "settings.cfg").write_text(
        "snap_high=90.0\nsnap_low=60.0\nsnap_margin=15.0\n",
        encoding="utf-8",
    )
    (data_dir / PHRASE_INDEX_FILE).write_text("Remove the Wheelchocks\n", encoding="utf-8")
    config = VaivoxConfiguration(str(app_dir), str(data_dir))
    snapper = build_matching(config, FakeRecorder(), UtteranceActivity(), FakeReporter())
    command = "Chief remove the wheel chocks"

    assert snapper.snap(command).decision is SnapDecision.ABSTAINED

    config.set_custom_settings({"snap_high": "88.0"})
    applied = snapper.rebuild_current()

    assert applied is True
    assert snapper.snap(command).decision is SnapDecision.SNAPPED


def _config_with_settings(tmp_path, settings_text: str) -> VaivoxConfiguration:
    app_dir = tmp_path / "app"
    data_dir = tmp_path / "data"
    app_dir.mkdir()
    data_dir.mkdir()
    (app_dir / "settings.cfg").write_text(settings_text, encoding="utf-8")
    return VaivoxConfiguration(str(app_dir), str(data_dir))


def test_resolve_snap_thresholds_uses_consistent_configured_values(tmp_path) -> None:
    config = _config_with_settings(tmp_path, "snap_high=85.0\nsnap_low=55.0\nsnap_margin=10.0\n")

    assert resolve_snap_thresholds(config) == (85.0, 55.0, 10.0)


def test_inverted_snap_band_falls_back_to_defaults_for_the_whole_set(tmp_path) -> None:
    # snap_low >= snap_high would erase the abstain band (no near-miss capture), so the
    # WHOLE band set reverts to the defaults — including the otherwise-valid margin.
    config = _config_with_settings(tmp_path, "snap_high=60.0\nsnap_low=90.0\nsnap_margin=5.0\n")
    reporter = FakeReporter()

    thresholds = resolve_snap_thresholds(config, reporter)

    assert thresholds == (DEFAULT_HIGH, DEFAULT_LOW, DEFAULT_MARGIN)
    assert len(reporter.lines) == 1
    message, _level = reporter.lines[0]
    assert "snap_low (90.0) >= snap_high (60.0)" in message


def test_equal_snap_bounds_also_fall_back_to_defaults(tmp_path) -> None:
    config = _config_with_settings(tmp_path, "snap_high=75.0\nsnap_low=75.0\n")

    assert resolve_snap_thresholds(config) == (DEFAULT_HIGH, DEFAULT_LOW, DEFAULT_MARGIN)


def test_inverted_snap_band_falls_back_on_hot_reload(tmp_path) -> None:
    # The guard lives in the shared builder, so a hot-reload with a freshly inverted
    # band also reverts to the defaults instead of silently disabling abstain.
    app_dir = tmp_path / "app"
    data_dir = tmp_path / "data"
    app_dir.mkdir()
    data_dir.mkdir()
    (app_dir / "settings.cfg").write_text("snap_high=88.0\n", encoding="utf-8")
    (data_dir / PHRASE_INDEX_FILE).write_text("Remove the Wheelchocks\n", encoding="utf-8")
    config = VaivoxConfiguration(str(app_dir), str(data_dir))
    reporter = FakeReporter()
    snapper = build_matching(config, FakeRecorder(), UtteranceActivity(), reporter)
    command = "Chief remove the wheel chocks"

    assert snapper.snap(command).decision is SnapDecision.SNAPPED

    config.set_custom_settings({"snap_low": "99.0"})
    applied = snapper.rebuild_current()

    assert applied is True
    # Defaults restored (high=90) -> the near-exact phrase abstains again, and the
    # abstain band is intact rather than erased by snap_low=99.
    assert snapper.snap(command).decision is SnapDecision.ABSTAINED
    assert any("snap_low" in message for message, _ in reporter.lines)


def test_resolve_voiceattack_read_timeout_keeps_a_valid_configured_value(tmp_path) -> None:
    config = _config_with_settings(tmp_path, "voiceattack_read_timeout=0.25\n")
    reporter = FakeReporter()

    assert resolve_voiceattack_read_timeout(config, reporter) == 0.25
    assert reporter.lines == []  # a valid value resolves silently


def test_resolve_voiceattack_read_timeout_defaults_when_unset(tmp_path) -> None:
    config = _config_with_settings(tmp_path, "")

    assert resolve_voiceattack_read_timeout(config) == 0.5


@pytest.mark.parametrize("bad_value", ["0", "-1.5"])
def test_resolve_voiceattack_read_timeout_reverts_invalid_values_with_a_warning(
    tmp_path, bad_value
) -> None:
    # A read_timeout <= 0 makes the reply deadline (read_timeout * 3) expire before the
    # first recv: every match would silently degrade to unknown-parity. Like
    # resolve_snap_thresholds, the invalid value reverts LOUDLY to the default.
    config = _config_with_settings(tmp_path, f"voiceattack_read_timeout={bad_value}\n")
    reporter = FakeReporter()

    assert resolve_voiceattack_read_timeout(config, reporter) == 0.5
    assert len(reporter.lines) == 1
    message, _level = reporter.lines[0]
    assert "voiceattack_read_timeout" in message


@pytest.mark.parametrize("bad_value", ["nan", "inf", "-inf"])
def test_resolve_voiceattack_read_timeout_reverts_non_finite_values(tmp_path, bad_value) -> None:
    # Non-finite values are now rejected upstream by get_float_setting (log warning +
    # per-key default), so the composition resolver receives the finite default and stays
    # quiet — the revert itself is what matters and is pinned at the settings layer.
    config = _config_with_settings(tmp_path, f"voiceattack_read_timeout={bad_value}\n")
    reporter = FakeReporter()

    assert resolve_voiceattack_read_timeout(config, reporter) == 0.5


def test_phrase_index_merge_keeps_permanent_and_mission_entries_distinct() -> None:
    assert _merge_phrase_indexes(
        ["Texaco request rejoin", "Action CHECK IN"],
        ["Action CHECK IN", "Action FENCE OUT"],
    ) == ["Texaco request rejoin", "Action CHECK IN", "Action FENCE OUT"]


def test_mission_intent_matching_kill_switch_is_wired_into_live_reloads(tmp_path) -> None:
    app_dir = tmp_path / "app"
    data_dir = tmp_path / "data"
    app_dir.mkdir()
    data_dir.mkdir()
    (app_dir / "settings.cfg").write_text(
        "mission_intent_matching_enabled=false\n",
        encoding="utf-8",
    )
    config = VaivoxConfiguration(str(app_dir), str(data_dir))
    resolver = build_matching(config, FakeRecorder(), UtteranceActivity(), FakeReporter())
    path = ("AI_ATC", "Departure")
    surface = CommandSurface(
        id="mission:check-in",
        label="Check in",
        aliases=("Action Check in",),
        source="mission_f10",
        scope="mission",
        dispatch_target=VaicomF10Action(
            "Action Check in", "Check in", action_index=2, menu_path=path
        ),
        semantics=classify_live_surface("Check in", path),
    )
    resolver.reload([], [surface])

    resolution = resolver.resolve("Departure Lion 5 airborne passing 2000")

    assert resolution.decision != "resolved"


def test_mission_keyterms_include_action_and_raw_menu_phrase() -> None:
    assert _mission_keyterms_from_phrases(["Action CHECK IN"]) == ["Action CHECK IN", "CHECK IN"]


def test_voiceattack_surfaces_ignore_keyword_only_aliases() -> None:
    surfaces = _voiceattack_surfaces(
        [
            CommandCatalogEntry("Tune TACAN", sources=("keywords.html",)),
            CommandCatalogEntry(
                "[Set; Select] TACAN [channel] [0..9]",
                aircraft=("F-4E",),
                sources=("VAICOM F-4E WSO.vap",),
            ),
        ]
    )

    assert [surface.label for surface in surfaces] == ["[Set; Select] TACAN [channel] [0..9]"]
    assert surfaces[0].scope == "F-4E"


def test_core_command_entries_keep_keyword_only_snap_phrases() -> None:
    entries = [
        CommandCatalogEntry(
            "Ground Power Connect",
            aircraft=("F-4E",),
            sources=("keywords.txt", "keywords.html"),
        ),
        CommandCatalogEntry(
            "Ground Power Disconnect",
            aircraft=("F-4E",),
            sources=("keywords.txt", "keywords.html"),
        ),
        CommandCatalogEntry("Action CHECK IN", sources=("VAICOM PRO for DCS World.vap",)),
    ]

    core_entries = _core_command_entries(entries, mission_phrases=("Action CHECK IN",))

    assert [entry.phrase for entry in core_entries] == [
        "Ground Power Connect",
        "Ground Power Disconnect",
    ]


def test_core_commands_window_data_keeps_f4_ground_power_without_tk() -> None:
    entries = [
        CommandCatalogEntry("External Power On"),
        CommandCatalogEntry("Ground Power Connect", aircraft=("F-4E",), sources=("keywords.html",)),
        CommandCatalogEntry(
            "Ground Power Disconnect",
            aircraft=("F-4E",),
            sources=("keywords.txt", "keywords.html"),
        ),
        CommandCatalogEntry("Ground Power On", sources=("VAICOM PRO for DCS World.vap",)),
        CommandCatalogEntry("Radar Scan High", aircraft=("F-14",), sources=("keywords.html",)),
    ]

    displayable = _core_command_entries(entries, mission_phrases=())
    visible = filter_command_entries(
        sort_command_entries(displayable),
        "power",
        current_aircraft="F-4E-45MC",
        include_current=True,
        include_general=False,
        include_other=False,
        scope_filter_enabled=True,
    )

    assert [display_command_entry(entry) for entry in visible] == [
        "Ground Power Connect",
        "Ground Power Disconnect",
    ]


def test_matching_follows_the_aircraft_being_flown(tmp_path) -> None:
    """ADR-0015: the catalog's aircraft tags reach both matchers, without a reload."""
    app_dir = tmp_path / "app"
    data_dir = tmp_path / "data"
    app_dir.mkdir()
    data_dir.mkdir()
    (app_dir / "settings.cfg").write_text("", encoding="utf-8")
    config = VaivoxConfiguration(str(app_dir), str(data_dir))
    entries = [
        CommandCatalogEntry("Place the Wheelchocks", sources=("VAICOM PRO for DCS World.vap",)),
        CommandCatalogEntry("Ground Chocks Place", aircraft=("F-4E",), sources=("keywords.txt",)),
    ]
    phrases = [entry.phrase for entry in entries]
    write_command_catalog(data_dir / COMMAND_CATALOG_FILE, entries, tmp_path, tmp_path)
    (data_dir / PHRASE_INDEX_FILE).write_text("\n".join(phrases), encoding="utf-8")
    aircraft: list[str | None] = [None]
    matching = build_matching(
        config, FakeRecorder(), UtteranceActivity(), FakeReporter(), lambda: aircraft[0]
    )

    def sent(text: str) -> tuple[str, str]:
        surface = matching.resolve(text).surface
        assert surface is not None
        assert isinstance(surface.dispatch_target, VoiceAttackCommand)
        return surface.dispatch_target.command_name, matching.snap(text).text

    assert sent("place the wheelchocks") == ("Place the Wheelchocks",) * 2
    aircraft[0] = "F-4E-45MC"
    assert sent("place the wheelchocks") == ("Ground Chocks Place",) * 2
    aircraft[0] = "F-16C_50"
    assert sent("place the wheelchocks") == ("Place the Wheelchocks",) * 2
    assert matching.phrase_index == tuple(phrases)
