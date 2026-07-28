"""Pure command-surface value objects.

VAIVOX recognizes spoken text, but it should not treat the recognized string as the
execution contract. A spoken surface resolves to a typed dispatch target: a static
VoiceAttack command, a live VAICOM F10 action, or another typed target added later.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class DispatchTargetKind(StrEnum):
    """The concrete dispatch mechanism a resolved surface targets."""

    VOICEATTACK = "voiceattack"
    VAICOM_F10_ACTION = "vaicom_f10_action"


class CommandIntent(StrEnum):
    """Mission-agnostic meaning assigned to a live radio-menu action."""

    CLEARANCE_ROUTE = "clearance_route"
    SQUAWK = "squawk"
    ENGINE_START = "engine_start"
    TAXI_RUNWAY = "taxi_runway"
    TAXI_PARKING = "taxi_parking"
    HOLD_SHORT = "hold_short"
    TAKEOFF = "takeoff"
    RUNWAY_CROSSING = "runway_crossing"
    CLIMB = "climb"
    CHECK_IN = "check_in"
    CHECK_OUT = "check_out"
    REPORT_POSITION = "report_position"
    VECTOR = "vector"
    APPROACH_RECOVERY = "approach_recovery"
    PATTERN_ENTRY = "pattern_entry"
    LANDING_OPTION = "landing_option"
    TRAFFIC_VISUAL = "traffic_visual"
    RUNWAY_VISUAL = "runway_visual"
    NO_JOY = "no_joy"
    MISSED_APPROACH = "missed_approach"
    REPEAT = "repeat"
    IFR_STATUS = "ifr_status"
    RTB = "rtb"
    RANGE_ENTRY = "range_entry"
    RANGE_EXIT = "range_exit"
    WINDS = "winds"
    FLASH = "flash"


class RadioAgency(StrEnum):
    """Controller context extracted from speech and the live F10 menu path."""

    CLEARANCE = "clearance"
    GROUND = "ground"
    TOWER = "tower"
    DEPARTURE = "departure"
    APPROACH = "approach"
    GCA = "gca"
    RANGE = "range"
    NATCF_SALLY = "natcf_sally"
    NATCF_LEE = "natcf_lee"


@dataclass(frozen=True)
class CommandSemantics:
    """Intent and controller context attached to a command surface."""

    intent: CommandIntent
    agency: RadioAgency | None = None


@dataclass(frozen=True)
class VoiceAttackCommand:
    """A static VoiceAttack command dispatched by exact command name."""

    command_name: str

    @property
    def target_kind(self) -> DispatchTargetKind:
        """The target kind used in telemetry and dispatch routing."""
        return DispatchTargetKind.VOICEATTACK


@dataclass(frozen=True)
class VaicomF10Action:
    """A live VAICOM-imported DCS F10 mission action.

    Attributes:
        identifier: VAICOM's internal F10 identifier, e.g. ``"Action FLEX NORTH"``.
        label: Human-facing menu label, e.g. ``"FLEX NORTH"``.
        command_id: VAICOM's generated command id from the log, when present.
        action_index: DCS/VAICOM action index from the imported menu item, when present.
        menu_path: Authoritative submenu path reported by the live DCS panel hook.
            ``None`` means the path is **unknown** (a legacy/log-derived surface with no
            live-map information), so send-time resolution may match by label alone. An
            empty tuple is a real path: the item sits directly under the F10 root and
            must match a root-level live entry exactly — it is never an "any path"
            wildcard.
    """

    identifier: str
    label: str
    command_id: int | None = None
    action_index: int | None = None
    menu_path: tuple[str, ...] | None = None

    @property
    def target_kind(self) -> DispatchTargetKind:
        """The target kind used in telemetry and dispatch routing."""
        return DispatchTargetKind.VAICOM_F10_ACTION


type DispatchTarget = VoiceAttackCommand | VaicomF10Action


@dataclass(frozen=True)
class MissionMenuEntry:
    """One path-aware action from the settled live DCS F10 menu."""

    label: str
    action_index: int
    path: tuple[str, ...] = ()


@dataclass(frozen=True)
class CommandSurface:
    """One speakable surface bound to a typed dispatch target.

    Attributes:
        id: Stable id within the current command catalog.
        label: Canonical human-readable command label.
        aliases: Additional phrases that should resolve to the same target.
        source: Where the surface came from (``"voiceattack"`` / ``"mission_f10"``).
        scope: Surface lifetime/scope (``"global"`` / mission title / server scope).
        dispatch_target: The typed target the dispatcher will execute when resolved.
    """

    id: str
    label: str
    aliases: tuple[str, ...]
    source: str
    scope: str
    dispatch_target: DispatchTarget
    semantic_aliases: tuple[str, ...] = ()
    semantics: CommandSemantics | None = None
    spoken_templates: tuple[str, ...] = ()
    available: bool = True
    unavailable_reason: str | None = None

    def all_phrases(self) -> tuple[str, ...]:
        """Return the label plus aliases, de-duplicated in order."""
        phrases: list[str] = []
        seen: set[str] = set()
        for phrase in (self.label, *self.aliases, *self.semantic_aliases):
            normalized = " ".join(phrase.split()).casefold()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            phrases.append(phrase)
        return tuple(phrases)

    def embedded_phrases(self) -> tuple[str, ...]:
        """Return phrases trusted inside longer utterances.

        Diagnostic aliases such as VAICOM's internal ``Action ...`` identifier are
        deliberately excluded.
        """
        phrases: list[str] = []
        seen: set[str] = set()
        for phrase in (self.label, *self.semantic_aliases):
            normalized = " ".join(phrase.split()).casefold()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            phrases.append(phrase)
        return tuple(phrases)


class CommandResolutionDecision(StrEnum):
    """How a reconciled utterance related to the command-surface catalog."""

    RESOLVED = "resolved"
    ABSTAINED = "abstained"
    REJECTED = "rejected"
    RAW = "raw"


@dataclass(frozen=True)
class CommandResolution:
    """Result of resolving an utterance against command surfaces."""

    decision: CommandResolutionDecision
    surface: CommandSurface | None = None
    matched_alias: str | None = None
    score: float = 0.0
    reason_code: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class DispatchOutcome:
    """Typed dispatch result recorded after a target is handed to an adapter."""

    target_kind: str
    accepted: bool
    resolved_target: str | None = None
    detail: str | None = None
