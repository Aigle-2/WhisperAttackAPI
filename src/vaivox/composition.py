"""Composition root: wire the driven adapters into the application use cases.

This is the one place that knows every concrete adapter. It depends on
infrastructure, application, and domain alike (it sits outside the layered contract),
keeping the inner layers free of wiring concerns.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from threading import Event, Lock, Thread

from vaivox.application.interpret_command import InterpretCommand
from vaivox.application.learn_from_outcome import ApplyPolicy, LearnFromOutcome
from vaivox.application.ports import (
    AudioRecorder,
    MissionVocabularySnapshot,
    SpeechToText,
    SpeechToTextError,
    StatusLevel,
    StatusReporter,
    TelemetrySink,
)
from vaivox.application.queries import (
    ComputeMetrics,
    ComputeNearMissReport,
    DescribeStatus,
    DescribeVocabulary,
    DryRunReconcile,
    ListRecentReconciliations,
)
from vaivox.application.record_command import (
    SimulateUtterance,
    StartRecording,
    StopAndReconcile,
)
from vaivox.application.refresh_vocabulary import (
    RefreshMissionVocabulary,
    RefreshVocabulary,
    ReloadVocabulary,
)
from vaivox.application.shutdown import Shutdown
from vaivox.application.translate_commands import TranslateCommands
from vaivox.application.utterance_activity import UtteranceActivity
from vaivox.application.vocabulary_commands import AddWordMapping, ForgetWordMapping
from vaivox.domain.commands.aircraft_commands import (
    AircraftCommands,
    AircraftPhraseSnapper,
    KnownCommand,
)
from vaivox.domain.commands.dynamic_patterns import is_in_aircraft_scope
from vaivox.domain.commands.interpretation import (
    DEFAULT_MAX_CANDIDATES,
    StaticCommand,
    add_translations,
)
from vaivox.domain.commands.model import CommandSurface, MissionMenuEntry, VoiceAttackCommand
from vaivox.domain.commands.resolver import CommandSurfaceResolver
from vaivox.domain.reconciliation.snapper import (
    DEFAULT_HIGH,
    DEFAULT_LOW,
    DEFAULT_MARGIN,
    PhraseSnapper,
)
from vaivox.infrastructure.api.introspection import IntrospectionServer
from vaivox.infrastructure.audio.recorder import SoundDeviceRecorder
from vaivox.infrastructure.config.settings import VaivoxConfiguration
from vaivox.infrastructure.dcs.hook_installer import (
    DcsHookInstaller,
    discover_dcs_install_dir,
    discover_panel_path,
)
from vaivox.infrastructure.dcs.menu_listener import MissionMenuListener, menu_file_path
from vaivox.infrastructure.inbound.control_server import ControlSocketServer
from vaivox.infrastructure.kneeboard.sink import KneeboardSink
from vaivox.infrastructure.llm.factory import build_model_source
from vaivox.infrastructure.llm.language_settings import active_languages
from vaivox.infrastructure.reload.matching import MatchingGeneration, ReloadableMatching
from vaivox.infrastructure.stt.factory import create_stt_backend
from vaivox.infrastructure.stt.keyterms import SttKeyterms
from vaivox.infrastructure.system_clock import SystemClock
from vaivox.infrastructure.telemetry.jsonl_reader import JsonlTelemetryReader
from vaivox.infrastructure.telemetry.jsonl_sink import JsonlTelemetrySink
from vaivox.infrastructure.telemetry.null_sink import NullTelemetrySink
from vaivox.infrastructure.vocabulary.command_catalog import (
    CommandCatalogEntry,
    load_command_catalog,
)
from vaivox.infrastructure.vocabulary.command_translations import JsonCommandTranslationStore
from vaivox.infrastructure.vocabulary.jsonl_repository import JsonlVocabularyRepository
from vaivox.infrastructure.vocabulary.legacy_files import load_legacy_vocabulary
from vaivox.infrastructure.vocabulary.migration import migrate_legacy_vocabulary
from vaivox.infrastructure.vocabulary.mission_f10 import (
    DEFAULT_MAX_MISSION_F10_PHRASES,
    VaicomF10MissionVocabulary,
)
from vaivox.infrastructure.vocabulary.phrase_index import load_phrase_index
from vaivox.infrastructure.vocabulary.reconciliation_vocabulary import (
    RepositoryReconciliationVocabulary,
)
from vaivox.infrastructure.vocabulary.vaicom_action_aliases import VaicomActionAliasCatalog
from vaivox.infrastructure.vocabulary.vaicom_generator import VaicomVocabularyGenerator
from vaivox.infrastructure.voiceattack.dispatcher import TypedCommandDispatcher
from vaivox.infrastructure.voiceattack.dynamic_patterns import (
    LiveAircraftPhraseSnapper,
    VoiceAttackDynamicCommandMatcher,
)
from vaivox.infrastructure.voiceattack.sink import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    VoiceAttackCommandSink,
)
from vaivox.infrastructure.voiceattack.vaicom_f10_sink import UdpVaicomF10ActionSink

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class WiredApp:
    """The wired application surface the entry point drives.

    Attributes:
        control_server: The inbound control socket server, ready to ``run()``.
        phrase_snapper: The idle-hot-reloadable matching pair — phrase snapper + command
            surface resolver, swapped as one generation (ADR-0009). Held so a later
            trigger (background generation, the reload API action, a settings save via
            ``rebuild_current()``) can swap in a regenerated index without a restart.
        refresh_vocabulary: The VAICOM vocabulary refresh use case (ADR-0005). The entry
            point runs it on a background thread at startup; a UI action can run it with
            ``force=True``. It hot-applies the regenerated phrase index via
            ``phrase_snapper`` on success.
        refresh_mission_vocabulary: The current-mission F10 overlay refresh use case. It
            polls VAICOM's live log, keeps the phrases out of permanent vocabulary, and
            hot-applies the overlay through ``phrase_snapper``.
        reconciliation_vocabulary: Projection of structured vocabulary used by the runtime
            reconciliation pipeline.
        stt_keyterms: Provider keyterm builder used by STT adapters and startup diagnostics.
        add_word_mapping: Use case backing the UI "Add mapping" action.
        get_core_phrases: Live permanent command phrases (the merged snap index minus the
            mission overlay) — the "Core" tab of the UI commands browser.
        get_mission_phrases: Live mission-scoped F10 command phrases — the "F10" tab of the
            UI commands browser.
        translate_commands: The one-time translation of the command list (ADR-0014). A
            no-op unless other languages are selected.
        api_server: The introspection API server, or ``None`` when disabled.
        menu_listener: The live F10 menu UDP listener (ADR-0012), or ``None`` when the live
            menu is disabled. The entry point starts it on a daemon thread.
        hook_installer: The DCS panel hook self-healer (ADR-0012), or ``None`` when no DCS
            install is configured/found. The entry point monitors it on a daemon thread.
    """

    control_server: ControlSocketServer
    phrase_snapper: ReloadableMatching
    refresh_vocabulary: RefreshVocabulary
    refresh_mission_vocabulary: RefreshMissionVocabulary
    reconciliation_vocabulary: RepositoryReconciliationVocabulary
    stt_keyterms: SttKeyterms
    add_word_mapping: AddWordMapping
    get_core_phrases: Callable[[], tuple[str, ...]]
    get_core_command_entries: Callable[[], tuple[CommandCatalogEntry, ...]]
    get_mission_phrases: Callable[[], tuple[str, ...]]
    get_mission_display_phrases: Callable[[], tuple[str, ...]]
    get_current_aircraft: Callable[[], str | None]
    translate_commands: TranslateCommands
    api_server: IntrospectionServer | None = None
    menu_listener: MissionMenuListener | None = None
    hook_installer: DcsHookInstaller | None = None


def build(
    config: VaivoxConfiguration,
    reporter: StatusReporter,
    exit_event: Event,
    request_shutdown: Callable[[], None],
    host: str | None = None,
    port: int | None = None,
) -> WiredApp:
    """Construct the adapters, use cases, and control server.

    Args:
        config: The effective application configuration.
        reporter: The user-facing status reporter (the UI writer in production).
        exit_event: Signalled to stop the control loop.
        request_shutdown: Callback that tears the application down.
        host: Optional control-socket bind address override.
        port: Optional control-socket bind port override.

    Returns:
        The wired application surface.
    """
    control_host = host or config.get_control_host()
    control_port = port or config.get_control_port()
    recorder = SoundDeviceRecorder()
    clock = SystemClock()
    # The structured-vocabulary store is on the reconciliation and routing path. Shipped
    # defaults are read from the app directory; user additions, usage sidecars, and legacy
    # upgrade imports are written to the per-user data directory.
    vocabulary_repository = JsonlVocabularyRepository(
        config.app_data_location,
        default_source_dir=config.app_location,
    )
    legacy_word_mappings, legacy_fuzzy_words = load_legacy_vocabulary(
        [config.app_location, config.app_data_location]
    )
    migrate_legacy_vocabulary(
        legacy_word_mappings,
        legacy_fuzzy_words,
        vocabulary_repository,
        clock.now(),
    )
    reconciliation_vocabulary = RepositoryReconciliationVocabulary(vocabulary_repository)
    mission_phrase_lock = Lock()
    mission_phrases: tuple[str, ...] = ()
    mission_display_phrases: tuple[str, ...] = ()
    mission_surfaces: tuple[CommandSurface, ...] = ()

    def get_mission_phrases() -> tuple[str, ...]:
        with mission_phrase_lock:
            return mission_phrases

    def get_mission_surfaces() -> tuple[CommandSurface, ...]:
        with mission_phrase_lock:
            return mission_surfaces

    def get_mission_display_phrases() -> tuple[str, ...]:
        with mission_phrase_lock:
            return mission_display_phrases

    def get_mission_keyterms() -> list[str]:
        return _mission_keyterms_from_phrases(get_mission_phrases())

    # Build the authoritative live-index provider before the dispatcher. Both vocabulary
    # overlay and send-time dispatch consult the same current-session map (ADR-0012).
    menu_listener: MissionMenuListener | None = None
    hook_installer: DcsHookInstaller | None = None
    live_index: Callable[[], Mapping[str, int]] | None = None
    live_entries: Callable[[], Sequence[MissionMenuEntry]] | None = None
    # Late-bound so the listener (built before the mission-refresh use case exists) can
    # trigger an immediate overlay refresh on every live-map change AND invalidation.
    # Without it, a TTL expiry / listener failure would leave stale available=True F10
    # surfaces shadowing same-name static commands until the next poll tick (up to
    # mission_f10_poll_interval_seconds).
    mission_refresh_holder: list[Callable[[], object]] = []
    if config.get_bool_setting("vaicom_f10_live_menu", True):
        menu_port = config.get_vaicom_f10_menu_port()
        menu_listener = MissionMenuListener(
            port=menu_port,
            persist_path=menu_file_path(config.app_data_location),
            on_update=build_menu_refresh_trigger(
                reporter,
                lambda: mission_refresh_holder[0] if mission_refresh_holder else None,
            ),
            on_error=lambda message: reporter.report(message, StatusLevel.WARNING),
        )
        live_index = menu_listener.get_menu
        live_entries = menu_listener.get_entries
        install_dir = (
            config.get_setting("dcs_install_dir", "").strip() or discover_dcs_install_dir()
        )
        panel_path = discover_panel_path(install_dir)
        if panel_path is not None:
            hook_installer = DcsHookInstaller(panel_path, menu_port)

    stt_keyterms = SttKeyterms(config, reconciliation_vocabulary, get_mission_keyterms)
    speech_to_text = create_stt_backend(config, stt_keyterms)
    command_sink = VoiceAttackCommandSink(
        config.get_voiceattack_host(),
        config.get_voiceattack_port(),
        reporter,
        await_result=config.get_bool_setting("voiceattack_await_result", True),
        read_timeout=resolve_voiceattack_read_timeout(config, reporter),
    )
    vaicom_f10_sink = UdpVaicomF10ActionSink(
        config.get_vaicom_f10_host(),
        config.get_vaicom_f10_port(),
        reporter,
        live_index=live_index,
        live_entries=live_entries,
    )

    def get_current_aircraft() -> str | None:
        if menu_listener is None:
            return None
        return menu_listener.get_health().current_aircraft

    command_dispatcher = TypedCommandDispatcher(command_sink, vaicom_f10_sink)
    kneeboard_sink = KneeboardSink(config.get_text_line_length, reporter)
    telemetry = build_telemetry_sink(config)
    # The ADR-0009 idle gate: a hot vocabulary swap is deferred while recording OR while
    # an utterance is being transcribed/reconciled/routed (the recorder flag alone clears
    # too early — StopAndReconcile stops the recorder before the matching state is read).
    activity = UtteranceActivity()
    matching = build_matching(config, recorder, activity, reporter, get_current_aircraft)
    # Eager idle checkpoint (ADR-0009): the routing path only reads matching state while
    # the gate is closed, so a swap staged mid-utterance would otherwise stay pending
    # until an unrelated idle-time read (Commands window, API). Applying at the all-clear
    # moment makes "applies right after the utterance completes" actually true.
    activity.on_all_clear = matching.checkpoint
    add_word_mapping = AddWordMapping(vocabulary_repository, clock)
    # The vocabulary learning loop (ADR-0006): on a confirmed not-matched / snap-abstained
    # VoiceAttack dispatch, derive a learned mapping proposal. Reuses the same repository +
    # clock wired for governance/usage stamping. Propose-only by default (human-in-the-loop);
    # ``vocab_auto_learn`` opts into writing LEARNED entries.
    learn_from_outcome = LearnFromOutcome(
        vocabulary_repository,
        clock,
        policy=ApplyPolicy.AUTO_APPLY
        if config.get_bool_setting("vocab_auto_learn", False)
        else ApplyPolicy.PROPOSE_ONLY,
    )

    # The language-model fallback (ADR-0013). It reads the generated catalog, not the live
    # matching pair: mission F10 items are not VoiceAttack commands and are never offered.
    get_language_model = build_model_source(config)
    translations = JsonCommandTranslationStore(config.app_data_location)

    def get_static_commands() -> list[StaticCommand]:
        languages = active_languages(config)
        commands = _static_commands(load_command_catalog(config.app_data_location, ()))
        if not languages:
            return commands
        return add_translations(
            commands, languages, [translations.load(language.code) for language in languages]
        )

    def get_commands_to_translate() -> list[StaticCommand]:
        # Commands of one aircraft wait until it is flown, so nobody pays to translate the
        # aircraft they do not own. Without the live menu, the aircraft is never known.
        aircraft = get_current_aircraft()
        aircraft_will_be_known = config.get_bool_setting(
            "vaicom_f10_live_menu", True
        ) and config.get_bool_setting("mission_f10_poll_enabled", True)
        return [
            command
            for command in get_static_commands()
            if not command.aircraft
            or not aircraft_will_be_known
            or (aircraft is not None and is_in_aircraft_scope(command.aircraft, aircraft))
        ]

    translate_commands = TranslateCommands(
        get_language_model,
        translations,
        get_commands_to_translate,
        lambda: active_languages(config),
        reporter,
    )
    interpret_command = InterpretCommand(
        get_language_model,
        get_static_commands,
        get_current_aircraft,
        clock,
        reporter,
        lambda: config.get_int_setting(
            "llm_max_candidates", DEFAULT_MAX_CANDIDATES, min_value=5, max_value=200
        ),
        lambda: active_languages(config),
    )

    start_recording = StartRecording(recorder, reporter)
    stop_and_reconcile = StopAndReconcile(
        recorder,
        speech_to_text,
        command_dispatcher,
        kneeboard_sink,
        reconciliation_vocabulary,
        reporter,
        clock,
        telemetry,
        matching,
        matching,
        vocabulary_repository,
        learn_from_outcome,
        activity,
        interpret_command,
        _run_in_background,
    )
    shutdown = Shutdown(
        request_shutdown,
        reporter,
        # Flush an in-flight recording BEFORE the UI teardown: the stop-and-reconcile
        # path reports through Tk widgets, so flushing after the window is destroyed
        # would lose the last command in an exception cascade.
        is_recording=lambda: recorder.is_recording,
        flush_recording=stop_and_reconcile.execute,
    )

    def on_startup() -> bool:
        return load_speech_to_text(speech_to_text, config.get_stt_backend(), reporter)

    control_server = ControlSocketServer(
        on_start=start_recording.execute,
        on_stop=stop_and_reconcile.execute,
        on_shutdown=shutdown.execute,
        is_recording=lambda: recorder.is_recording,
        exit_event=exit_event,
        reporter=reporter,
        on_startup=on_startup,
        host=control_host,
        port=control_port,
    )

    generator = VaicomVocabularyGenerator(config.app_data_location)

    apply_phrase_index_lock = Lock()

    def apply_phrase_index() -> int:
        # Serialized: reachable concurrently from the startup refresh thread, the UI
        # Refresh button, the mission-poll thread, and the API action handlers. The pair
        # itself swaps atomically inside ``matching.reload``; this outer lock additionally
        # covers the disk reads + merge, so a slow applier that read older files can never
        # stage its stale generation over a newer one (latest-staged wins in the swap).
        with apply_phrase_index_lock:
            base_phrases = load_phrase_index(config.app_data_location)
            phrases = _merge_phrase_indexes(base_phrases, get_mission_phrases())
            matching.reload(
                phrases,
                _merge_command_surfaces(
                    _voiceattack_surfaces(
                        load_command_catalog(config.app_data_location, base_phrases)
                    ),
                    get_mission_surfaces(),
                ),
            )
            return len(phrases)

    def apply_mission_phrase_index(snapshot: MissionVocabularySnapshot) -> int:
        nonlocal mission_display_phrases, mission_phrases, mission_surfaces
        with mission_phrase_lock:
            mission_phrases = snapshot.phrases
            mission_surfaces = snapshot.surfaces
            mission_display_phrases = snapshot.display_phrases or snapshot.phrases
        return apply_phrase_index()

    def get_core_phrases() -> tuple[str, ...]:
        # The snapper's live index is the permanent vocabulary merged with the mission
        # overlay; subtract the overlay so the "Core" tab shows only permanent commands.
        mission_keys = {phrase.strip().lower() for phrase in get_mission_phrases()}
        return tuple(
            phrase for phrase in matching.phrase_index if phrase.strip().lower() not in mission_keys
        )

    def get_core_command_entries() -> tuple[CommandCatalogEntry, ...]:
        return _core_command_entries(
            load_command_catalog(config.app_data_location, get_core_phrases()),
            get_mission_phrases(),
        )

    refresh_vocabulary = RefreshVocabulary(generator, reporter, apply_phrase_index)
    mission_log_path = config.get_setting("mission_f10_log_path", "").strip() or None
    mission_max_phrases = config.get_int_setting(
        "mission_f10_max_phrases",
        DEFAULT_MAX_MISSION_F10_PHRASES,
        min_value=1,
        max_value=5000,
    )
    refresh_mission_vocabulary = RefreshMissionVocabulary(
        VaicomF10MissionVocabulary(
            mission_log_path,
            max_phrases=mission_max_phrases,
            live_index=live_index,
            live_entries=live_entries,
            action_aliases=VaicomActionAliasCatalog().load,
        ),
        reporter,
        apply_mission_phrase_index,
        verbose=lambda: config.get_bool_setting("mission_f10_verbose_logging", False),
    )
    # Arm the listener's refresh trigger now that the use case exists (see the holder
    # comment above). The refresh path is serialized by ``apply_phrase_index_lock``.
    mission_refresh_holder.append(refresh_mission_vocabulary.execute)

    api_server: IntrospectionServer | None = None
    if config.get_bool_setting("api_enabled", False):
        telemetry_reader = JsonlTelemetryReader(config.app_data_location)
        api_server = IntrospectionServer(
            DescribeStatus(recorder, config),
            DryRunReconcile(reconciliation_vocabulary, matching),
            ListRecentReconciliations(telemetry_reader),
            ComputeMetrics(telemetry_reader),
            DescribeVocabulary(vocabulary_repository),
            ComputeNearMissReport(telemetry_reader),
            refresh_vocabulary,
            ReloadVocabulary(apply_phrase_index, reporter),
            SimulateUtterance(
                reconciliation_vocabulary,
                matching,
                matching,
                command_dispatcher,
                kneeboard_sink,
                telemetry,
                reporter,
                vocabulary_repository,
                clock,
                learn_from_outcome,
                activity,
                interpret_command,
            ),
            ForgetWordMapping(vocabulary_repository),
            host=config.get_api_host(),
            port=config.get_api_port(),
            token=config.get_setting("api_token", ""),
            actions_enabled=config.get_bool_setting("api_actions_enabled", False),
            max_post_bytes=config.get_api_max_post_bytes(),
        )

    return WiredApp(
        control_server=control_server,
        phrase_snapper=matching,
        refresh_vocabulary=refresh_vocabulary,
        refresh_mission_vocabulary=refresh_mission_vocabulary,
        reconciliation_vocabulary=reconciliation_vocabulary,
        stt_keyterms=stt_keyterms,
        add_word_mapping=add_word_mapping,
        get_core_phrases=get_core_phrases,
        get_core_command_entries=get_core_command_entries,
        get_mission_phrases=get_mission_phrases,
        get_mission_display_phrases=get_mission_display_phrases,
        get_current_aircraft=get_current_aircraft,
        translate_commands=translate_commands,
        api_server=api_server,
        menu_listener=menu_listener,
        hook_installer=hook_installer,
    )


def build_menu_refresh_trigger(
    reporter: StatusReporter,
    get_mission_refresh: Callable[[], Callable[[], object] | None],
) -> Callable[[int], None]:
    """Build the menu listener ``on_update`` callback: report, then refresh the overlay.

    The listener emits ``on_update`` with the dispatchable count on every settled commit
    **and on every invalidation** (TTL expiry, overflow marker, receive-loop death — all
    emit ``on_update(0)``). Each event schedules one
    :class:`~vaivox.application.refresh_vocabulary.RefreshMissionVocabulary` pass on a
    daemon thread so the command-surface catalog tracks the live map immediately: after
    an invalidation, a stale ``available=True`` F10 surface would otherwise keep
    outranking a same-name static VoiceAttack command (ADR-0012 score-100 exact live F10)
    until the next mission poll tick — up to ``mission_f10_poll_interval_seconds``.

    The refresh never runs inline on the listener's receive loop, and any exception is
    swallowed (logged) so a refresh fault cannot kill the trigger path. Serialization of
    the actual apply is provided by the composition's ``apply_phrase_index_lock``.

    Args:
        reporter: The user-facing status reporter.
        get_mission_refresh: Late-bound accessor for the mission-refresh callable
            (``None`` until the use case is constructed; events before that only report).

    Returns:
        The ``on_update`` callback to wire into :class:`MissionMenuListener`.
    """

    def on_update(count: int) -> None:
        reporter.report(f"F10 live menu active: {count} dispatchable commands", StatusLevel.DETAIL)
        refresh = get_mission_refresh()
        if refresh is None:
            return

        def run() -> None:
            try:
                refresh()
            except Exception:
                _LOGGER.exception("Live-menu-triggered mission vocabulary refresh failed.")

        Thread(target=run, name="vaivox-mission-overlay-refresh", daemon=True).start()

    return on_update


def _merge_phrase_indexes(base: Sequence[str], mission: Sequence[str]) -> list[str]:
    """Merge permanent and mission-scoped phrase indexes without duplicating phrases."""
    merged: list[str] = []
    seen: set[str] = set()
    for phrase in (*base, *mission):
        normalized = phrase.strip()
        if not normalized:
            continue
        key = normalized.lower()
        if key in seen:
            continue
        seen.add(key)
        merged.append(normalized)
    return merged


def _voiceattack_surfaces(entries: Sequence[CommandCatalogEntry]) -> list[CommandSurface]:
    """Build static VoiceAttack command surfaces from the permanent phrase index."""
    surfaces: list[CommandSurface] = []
    seen: set[str] = set()
    for entry in entries:
        if not _is_voiceattack_dispatchable(entry):
            continue
        label = entry.phrase.strip()
        if not label:
            continue
        key = label.lower()
        if key in seen:
            continue
        seen.add(key)
        surfaces.append(
            CommandSurface(
                id=f"voiceattack:{_surface_key(label)}",
                label=label,
                aliases=(),
                source="voiceattack",
                scope=",".join(entry.aircraft) if entry.aircraft else "global",
                dispatch_target=VoiceAttackCommand(label),
            )
        )
    return surfaces


def _run_in_background(step: Callable[[], None]) -> None:
    """Run ``step`` on a daemon thread, logging a failure instead of losing it."""

    def run() -> None:
        try:
            step()
        except Exception:
            _LOGGER.exception("A background utterance step failed.")

    Thread(target=run, name="vaivox-llm-fallback", daemon=True).start()


def _static_commands(entries: Sequence[CommandCatalogEntry]) -> list[StaticCommand]:
    """Return the catalog as candidates for the language-model fallback."""
    return [StaticCommand(entry.phrase, entry.aircraft) for entry in entries]


def _core_command_entries(
    entries: Sequence[CommandCatalogEntry],
    mission_phrases: Sequence[str],
) -> tuple[CommandCatalogEntry, ...]:
    """Return permanent speakable command entries, excluding the live mission overlay."""
    mission_keys = {phrase.strip().casefold() for phrase in mission_phrases}
    return tuple(entry for entry in entries if entry.phrase.strip().casefold() not in mission_keys)


def _is_voiceattack_dispatchable(entry: CommandCatalogEntry) -> bool:
    """Return whether an entry came from an executable VoiceAttack profile command."""
    return not entry.sources or any(source.casefold().endswith(".vap") for source in entry.sources)


def _merge_command_surfaces(
    base: Sequence[CommandSurface],
    mission: Sequence[CommandSurface],
) -> list[CommandSurface]:
    """Merge permanent and mission command surfaces without duplicating ids."""
    merged: list[CommandSurface] = []
    seen: set[str] = set()
    for surface in (*base, *mission):
        if surface.id in seen:
            continue
        seen.add(surface.id)
        merged.append(surface)
    return merged


def _surface_key(value: str) -> str:
    key = "".join(character if character.isalnum() else "-" for character in value.casefold())
    return "-".join(part for part in key.split("-") if part) or "unnamed"


def _mission_keyterms_from_phrases(phrases: Sequence[str]) -> list[str]:
    """Build STT keyterms from mission F10 phrases, including raw names without Action."""
    keyterms: list[str] = []
    for phrase in phrases:
        normalized = phrase.strip()
        if not normalized:
            continue
        keyterms.append(normalized)
        if normalized.lower().startswith("action "):
            keyterms.append(normalized[7:].strip())
    return keyterms


def build_telemetry_sink(config: VaivoxConfiguration) -> TelemetrySink:
    """Select the telemetry sink from configuration (ADR-0006).

    Telemetry is on by default: ADR-0006 step 1 records every reconciliation outcome,
    and the log is a local append-only file in the per-user VAIVOX data directory under
    %LOCALAPPDATA% (no network, no PII beyond transcribed text). The ``telemetry_enabled``
    setting lets a user opt out, in which case the no-op sink preserves legacy behaviour.

    Args:
        config: The effective application configuration.

    Returns:
        A :class:`~vaivox.infrastructure.telemetry.jsonl_sink.JsonlTelemetrySink` writing
        into the per-user data directory when telemetry is enabled, otherwise a
        :class:`~vaivox.infrastructure.telemetry.null_sink.NullTelemetrySink`.
    """
    if config.get_bool_setting("telemetry_enabled", True):
        return JsonlTelemetrySink(config.app_data_location)
    return NullTelemetrySink()


def resolve_voiceattack_read_timeout(
    config: VaivoxConfiguration,
    reporter: StatusReporter | None = None,
) -> float:
    """Resolve ``voiceattack_read_timeout`` with a validity guard (ADR-0006).

    The reply-read deadline in :class:`~vaivox.infrastructure.voiceattack.sink.\
VoiceAttackCommandSink` is derived from this value (``read_timeout * 3`` overall), so a
    non-positive or non-finite setting would make the deadline expire before the first
    ``recv`` — every plugin reply would silently degrade to an *unknown* match, defeating
    the return channel without any visible symptom. Like
    :func:`resolve_snap_thresholds`, an invalid value therefore reverts **loudly** to the
    default instead of being wired through. The setting is read once at build time (the
    sink is not rebuilt on a settings hot-reload), so this guard covers the only path.

    Args:
        config: The effective application configuration.
        reporter: Optional status reporter to surface the warning to the operator; the
            warning is always logged.

    Returns:
        The configured timeout (seconds) when it is finite and strictly positive,
        otherwise the sink default.
    """
    value = config.get_float_setting("voiceattack_read_timeout", DEFAULT_READ_TIMEOUT_SECONDS)
    if not math.isfinite(value) or value <= 0.0:
        message = (
            f"Invalid voiceattack_read_timeout ({value}): must be a finite number > 0, or "
            f"every VoiceAttack reply would silently read as an unknown match. Using the "
            f"default ({DEFAULT_READ_TIMEOUT_SECONDS}s)."
        )
        _LOGGER.warning(message)
        if reporter is not None:
            reporter.report(message, StatusLevel.WARNING)
        return DEFAULT_READ_TIMEOUT_SECONDS
    return value


def resolve_snap_thresholds(
    config: VaivoxConfiguration,
    reporter: StatusReporter | None = None,
) -> tuple[float, float, float]:
    """Resolve the three snap-band thresholds with a cross-field validity guard.

    ``snap_high`` / ``snap_low`` / ``snap_margin`` are each range-validated by
    :meth:`~vaivox.infrastructure.config.settings.VaivoxConfiguration.get_float_setting`,
    but an *inverted* band (``snap_low >= snap_high``) would silently erase the abstain
    band — killing near-miss capture and the ADR-0006 learning signal. When the
    combination is invalid, the **whole band set** falls back to the eval-calibrated
    defaults (mixing one custom field with defaults could itself be inconsistent) and a
    warning names the offending values.

    Args:
        config: The effective application configuration.
        reporter: Optional status reporter to surface the warning to the operator; the
            warning is always logged.

    Returns:
        The ``(high, low, margin)`` thresholds — the configured values when consistent,
        otherwise the defaults for all three.
    """
    high = config.get_float_setting("snap_high", DEFAULT_HIGH, min_value=0.0, max_value=100.0)
    low = config.get_float_setting("snap_low", DEFAULT_LOW, min_value=0.0, max_value=100.0)
    margin = config.get_float_setting("snap_margin", DEFAULT_MARGIN, min_value=0.0, max_value=100.0)
    if low >= high:
        message = (
            f"Invalid snap thresholds: snap_low ({low}) >= snap_high ({high}) would disable "
            f"the abstain band. Using defaults for the whole band set "
            f"(snap_high={DEFAULT_HIGH}, snap_low={DEFAULT_LOW}, snap_margin={DEFAULT_MARGIN})."
        )
        _LOGGER.warning(message)
        if reporter is not None:
            reporter.report(message, StatusLevel.WARNING)
        return DEFAULT_HIGH, DEFAULT_LOW, DEFAULT_MARGIN
    return high, low, margin


def build_matching(
    config: VaivoxConfiguration,
    recorder: AudioRecorder,
    activity: UtteranceActivity,
    reporter: StatusReporter,
    get_current_aircraft: Callable[[], str | None] = lambda: None,
) -> ReloadableMatching:
    """Build the idle-hot-reloadable matching pair from the generated index (ADR-0009/0011/0012).

    The phrase index and command catalog are read once here for the initial generation.
    Neither is shipped (ADR-0005): until the generator writes them into the per-user data
    directory the loaders return empty, which makes the snapper a no-op (every command is
    sent raw) and the resolver surface-less, so behaviour parity is preserved on a fresh
    install.

    The pair is held in a :class:`~vaivox.infrastructure.reload.matching.ReloadableMatching`
    so a regenerated vocabulary swaps in **as one generation** at idle without a restart
    (ADR-0009). The idle gate covers the whole utterance — not recording *and* no utterance
    being transcribed/reconciled/routed (``activity``) — so matching state never changes
    between the resolve and snap of one utterance. The reload is dormant until a trigger
    calls ``reload(...)`` (background generation / the reload API action); in this session
    it behaves exactly like the frozen pair it wraps.

    Args:
        config: The effective application configuration (for the data-dir location).
        recorder: The audio recorder, read for the idle gate.
        activity: The utterance-in-flight tracker shared with the routing use cases.
        reporter: The status reporter, signalled when a generation actually swaps in and
            when an invalid snap band reverts to defaults (loud on every rebuild).
        get_current_aircraft: Live current-aircraft lookup for pattern scoping (ADR-0012).

    Returns:
        A :class:`~vaivox.infrastructure.reload.matching.ReloadableMatching` over the
        generated phrase index + command catalog, with the snap thresholds resolved from
        settings.
    """
    phrases = load_phrase_index(config.app_data_location)
    entries = load_command_catalog(config.app_data_location, phrases)
    if phrases:
        _LOGGER.info("Loaded %d phrase-index entries for the snapper.", len(phrases))
    else:
        _LOGGER.debug("No phrase index present; the snapper is a no-op.")

    # The three conservative snap thresholds (ADR-0011) are overridable in settings.cfg —
    # tune against the eval / telemetry without a code change. Defaults are the
    # eval-calibrated constants. The same builder seeds the initial generation and every
    # hot-reload/rebuild, resolving the thresholds ONCE per generation so the snapper and
    # the resolver can never be calibrated differently (and an inverted band warns loudly
    # on every rebuild, not just the snapper path).
    def build(index: Sequence[str], surfaces: Sequence[CommandSurface]) -> MatchingGeneration:
        high, low, margin = resolve_snap_thresholds(config, reporter)
        aircraft_commands = AircraftCommands(
            KnownCommand(entry.phrase, entry.aircraft)
            for entry in load_command_catalog(config.app_data_location)
        )
        return MatchingGeneration(
            snapper=LiveAircraftPhraseSnapper(
                AircraftPhraseSnapper(
                    PhraseSnapper(index, high=high, low=low, margin=margin),
                    aircraft_commands,
                    high=high,
                    low=low,
                    margin=margin,
                ),
                get_current_aircraft,
            ),
            resolver=VoiceAttackDynamicCommandMatcher(
                CommandSurfaceResolver(
                    surfaces,
                    high=high,
                    low=low,
                    margin=margin,
                    intent_matching=config.get_bool_setting(
                        "mission_intent_matching_enabled", True
                    ),
                    aircraft_commands=aircraft_commands,
                ),
                get_current_aircraft,
            ),
        )

    def announce_reload(count: int) -> None:
        _LOGGER.info("Phrase index hot-reloaded: %d phrases.", count)
        reporter.report(f"Vocabulary refreshed: {count} phrases", StatusLevel.SUCCESS)

    return ReloadableMatching(
        phrases,
        _voiceattack_surfaces(entries),
        build=build,
        is_idle=lambda: not (recorder.is_recording or activity.active),
        on_reload=announce_reload,
    )


def load_speech_to_text(
    speech_to_text: SpeechToText, backend_name: str, reporter: StatusReporter
) -> bool:
    """Load the STT backend, reporting progress and failures (parity with legacy).

    Args:
        speech_to_text: The STT adapter to load.
        backend_name: The configured backend name (for the status messages).
        reporter: The user-facing status reporter.

    Returns:
        ``True`` if the backend loaded; ``False`` (with an error reported) otherwise.
    """
    _LOGGER.info("Loading STT backend '%s' ...", backend_name)
    reporter.report(f"Loading STT backend ({backend_name}) ...")
    try:
        speech_to_text.load()
    except SpeechToTextError as error:
        _LOGGER.error("Failed to load STT backend: %s", error)
        reporter.report(f"Failed to load STT backend: {error}", StatusLevel.ERROR)
        return False
    except Exception as error:
        _LOGGER.exception("Unexpected failure while loading STT backend.")
        reporter.report(f"Failed to load STT backend: {error}", StatusLevel.ERROR)
        return False
    _LOGGER.info("Successfully loaded STT backend '%s'", backend_name)
    reporter.report(f"Successfully loaded STT backend ({backend_name})", StatusLevel.SUCCESS)
    return True
