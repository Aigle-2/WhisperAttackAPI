"""Unit tests for the RefreshVocabulary use case (ADR-0005 trigger logic + status).

The generator is faked, so these pin the orchestration only: the staleness/force gate, the
hot-apply of the phrase index on success, and the user-facing status — independent of any
real VAICOM install (the adapter's own discovery/staleness lives in its test).
"""

from __future__ import annotations

import pytest

from vaivox.application.ports import (
    MissionVocabularyDiagnostics,
    MissionVocabularySnapshot,
    StatusLevel,
    VocabularyGenerationResult,
)
from vaivox.application.refresh_vocabulary import (
    RefreshMissionVocabulary,
    RefreshVocabulary,
    ReloadVocabulary,
)
from vaivox.domain.commands.model import CommandSurface, VaicomF10Action


class FakeGenerator:
    def __init__(self, stale, result):
        self._stale = stale
        self._result = result
        self.generate_calls = 0

    def is_stale(self):
        return self._stale

    def generate(self):
        self.generate_calls += 1
        return self._result


class FakeReporter:
    def __init__(self):
        self.lines = []

    def report(self, message, level=StatusLevel.INFO):
        self.lines.append((message, level))

    def messages(self):
        return [message for message, _level in self.lines]


class FakeMissionSource:
    def __init__(self, snapshots):
        self._snapshots = list(snapshots)

    def load(self):
        if len(self._snapshots) == 1:
            return self._snapshots[0]
        return self._snapshots.pop(0)


def _make(stale, result):
    generator = FakeGenerator(stale, result)
    reporter = FakeReporter()
    applied: list[bool] = []
    use_case = RefreshVocabulary(generator, reporter, lambda: applied.append(True))
    return use_case, generator, reporter, applied


def test_skips_generation_when_up_to_date():
    use_case, generator, reporter, applied = _make(
        stale=False, result=VocabularyGenerationResult(generated=True, reason="unused")
    )

    result = use_case.execute()

    assert result.generated is False
    assert result.reason == "up to date"
    assert generator.generate_calls == 0  # never touched the generator
    assert applied == []
    assert reporter.messages() == []  # quiet on the common, already-fresh path


def test_generates_and_hot_applies_when_stale():
    gen_result = VocabularyGenerationResult(
        generated=True, reason="generated", keyterm_count=42, phrase_count=100, source="C:/VAICOM"
    )
    use_case, generator, reporter, applied = _make(stale=True, result=gen_result)

    result = use_case.execute()

    assert result is gen_result
    assert generator.generate_calls == 1
    assert applied == [True]  # the regenerated phrase index was hot-applied (ADR-0009)
    assert any(
        level is StatusLevel.SUCCESS and "100 phrases" in message and "42 keyterms" in message
        for message, level in reporter.lines
    )


def test_reports_and_does_not_apply_when_no_install_found():
    gen_result = VocabularyGenerationResult(generated=False, reason="no VAICOM install found")
    use_case, generator, reporter, applied = _make(stale=True, result=gen_result)

    result = use_case.execute()

    assert result.generated is False
    assert generator.generate_calls == 1
    assert applied == []  # nothing generated -> nothing to apply
    assert any("no VAICOM install found" in message for message in reporter.messages())


def test_force_bypasses_the_staleness_check():
    gen_result = VocabularyGenerationResult(generated=True, reason="generated", phrase_count=3)
    use_case, generator, _reporter, applied = _make(stale=False, result=gen_result)

    use_case.execute(force=True)  # not stale, but forced (the UI "Refresh" action)

    assert generator.generate_calls == 1
    assert applied == [True]


def test_reload_vocabulary_applies_from_disk_and_reports_count():
    reporter = FakeReporter()
    applied: list[bool] = []

    def apply() -> int:
        applied.append(True)
        return 42

    result = ReloadVocabulary(apply, reporter).execute()

    assert result.reloaded is True
    assert result.phrases == 42  # the live count is surfaced
    assert applied == [True]  # re-read + hot-applied (no generation)
    assert any("Reloading vocabulary" in message for message in reporter.messages())


def test_mission_vocabulary_applies_only_when_the_overlay_changes():
    reporter = FakeReporter()
    source = FakeMissionSource(
        [
            MissionVocabularySnapshot(("Action CHECK IN",), source="VAICOMPRO.log"),
            MissionVocabularySnapshot(("Action CHECK IN",), source="VAICOMPRO.log"),
            MissionVocabularySnapshot((), source="VAICOMPRO.log", reason="no F10 commands found"),
        ]
    )
    applied: list[tuple[str, ...]] = []

    def apply(snapshot):
        applied.append(snapshot.phrases)
        return 12 + len(snapshot.phrases)

    use_case = RefreshMissionVocabulary(source, reporter, apply)

    first = use_case.execute()
    second = use_case.execute()
    third = use_case.execute()

    assert first.changed is True
    assert first.mission_phrases == 1
    assert first.new_phrases == 1  # nothing was loaded before, so the lone phrase is new
    assert first.live_phrases == 13
    assert second.changed is False
    assert third.changed is True
    assert third.mission_phrases == 0
    assert third.new_phrases == 0
    assert applied == [("Action CHECK IN",), ()]
    assert any("Mission F10 vocabulary refreshed" in message for message in reporter.messages())
    assert any("Mission F10 vocabulary cleared" in message for message in reporter.messages())


def _f10_surface(label, menu_path, action_index):
    return CommandSurface(
        id=f"mission_f10:{label.lower().replace(' ', '-')}:{'-'.join(menu_path).lower()}",
        label=label,
        aliases=(f"Action {label}",),
        source="mission_f10",
        scope="mission",
        dispatch_target=VaicomF10Action(
            identifier=f"Action {label}",
            label=label,
            action_index=action_index,
            menu_path=menu_path,
        ),
    )


def test_mission_vocabulary_applies_when_menu_paths_change_but_labels_do_not():
    """A DCS menu rebuild with identical labels but new paths must re-apply (self-heal).

    The sink requires menu-path equality at send time, so keeping the old surfaces
    would reject every dispatch forever; the diff must key on surface identity.
    """
    reporter = FakeReporter()
    original = MissionVocabularySnapshot(
        ("FLEX NORTH",),
        surfaces=(_f10_surface("FLEX NORTH", ("F10 Other",), 0),),
        source="log",
    )
    rebuilt = MissionVocabularySnapshot(
        ("FLEX NORTH",),
        surfaces=(_f10_surface("FLEX NORTH", ("F10 Other", "Support"), 3),),
        source="log",
    )
    source = FakeMissionSource([original, rebuilt, rebuilt])
    applied: list[MissionVocabularySnapshot] = []

    def apply(snapshot):
        applied.append(snapshot)
        return len(snapshot.phrases)

    use_case = RefreshMissionVocabulary(source, reporter, apply)

    first = use_case.execute()
    second = use_case.execute()
    third = use_case.execute()

    assert first.changed is True
    assert second.changed is True  # same labels, rebuilt paths: must reach the resolver
    assert second.new_phrases == 0  # the count-only report still diffs on phrases
    assert third.changed is False  # a truly identical repoll stays quiet
    assert [snapshot.surfaces for snapshot in applied] == [original.surfaces, rebuilt.surfaces]
    target = applied[1].surfaces[0].dispatch_target
    assert isinstance(target, VaicomF10Action)
    assert target.menu_path == ("F10 Other", "Support")  # the resolver sees the new path
    assert target.action_index == 3


def test_mission_vocabulary_verbose_logging_reports_pull_detail():
    reporter = FakeReporter()
    snapshot = MissionVocabularySnapshot(
        ("Action CHECK IN", "Action FENCE OUT"),
        source="VAICOMPRO.log",
        diagnostics=MissionVocabularyDiagnostics(
            log_path="VAICOMPRO.log",
            file_bytes=1234,
            mission_markers=2,
            latest_mission="Foothold",
            scoped_matches=2,
            whole_log_matches=5,
            fallback_used=False,
            deduped_phrases=2,
        ),
    )
    source = FakeMissionSource([snapshot, snapshot])
    use_case = RefreshMissionVocabulary(
        source, reporter, lambda snapshot: len(snapshot.phrases), verbose=lambda: True
    )

    use_case.execute()  # first poll: full detail block (overlay changed () -> 2)
    messages = reporter.messages()
    assert any("Mission F10 pull:" in message for message in messages)
    assert any("VAICOMPRO.log" in message and "1234 bytes" in message for message in messages)
    assert any("current-mission=2" in message and "whole-log=5" in message for message in messages)
    assert any("Action CHECK IN" in message for message in messages)

    reporter.lines.clear()
    use_case.execute()  # unchanged poll: a single line, not the full block
    follow_up = reporter.messages()
    assert any("unchanged" in message for message in follow_up)
    assert not any("Mission F10 pull:" in message for message in follow_up)


def test_mission_vocabulary_verbose_logging_off_is_silent_about_pull_detail():
    reporter = FakeReporter()
    source = FakeMissionSource([MissionVocabularySnapshot(("Action CHECK IN",), source="log")])

    RefreshMissionVocabulary(source, reporter, lambda snapshot: len(snapshot.phrases)).execute()

    assert not any("Mission F10 pull:" in message for message in reporter.messages())


def test_mission_vocabulary_retries_the_apply_after_a_failed_pass():
    # The change signature must commit AFTER the apply: a transient apply failure would
    # otherwise mark the snapshot as seen and suppress re-application until the DCS menu
    # actually changes (self-heal dead for the rest of the mission).
    reporter = FakeReporter()
    snapshot = MissionVocabularySnapshot(("Action CHECK IN",), source="log")
    source = FakeMissionSource([snapshot, snapshot])
    attempts: list[tuple[str, ...]] = []

    def failing_then_ok(snap):
        attempts.append(snap.phrases)
        if len(attempts) == 1:
            raise RuntimeError("reload blew up")
        return len(snap.phrases)

    use_case = RefreshMissionVocabulary(source, reporter, failing_then_ok)

    with pytest.raises(RuntimeError):
        use_case.execute()  # the poll loop's catch-all handles it in production

    retried = use_case.execute()  # identical snapshot: must still be seen as changed

    assert attempts == [("Action CHECK IN",), ("Action CHECK IN",)]
    assert retried.changed is True


def test_generation_reports_error_and_no_success_when_the_apply_fails():
    gen_result = VocabularyGenerationResult(
        generated=True, reason="generated", keyterm_count=42, phrase_count=100, source="C:/VAICOM"
    )
    generator = FakeGenerator(stale=True, result=gen_result)
    reporter = FakeReporter()

    def failing_apply() -> int:
        raise RuntimeError("swap failed")

    result = RefreshVocabulary(generator, reporter, failing_apply).execute()

    assert result is gen_result  # the generation itself did happen
    assert not any(level is StatusLevel.SUCCESS for _message, level in reporter.lines)
    assert any(
        level is StatusLevel.ERROR and "not applied" in message for message, level in reporter.lines
    )


def test_mission_vocabulary_reports_only_the_newly_pulled_command_count():
    reporter = FakeReporter()
    source = FakeMissionSource(
        [
            MissionVocabularySnapshot(("Action CHECK IN", "Action FENCE IN"), source="log"),
            MissionVocabularySnapshot(
                ("Action CHECK IN", "Action FENCE IN", "Action RTB"), source="log"
            ),
        ]
    )

    use_case = RefreshMissionVocabulary(
        source, reporter, lambda snapshot: 100 + len(snapshot.phrases)
    )

    first = use_case.execute()
    second = use_case.execute()

    assert first.mission_phrases == 2
    assert first.new_phrases == 2  # both phrases are new on the first pull
    assert second.changed is True
    assert second.mission_phrases == 3
    assert second.new_phrases == 1  # only "Action RTB" was added since the previous poll
    assert any("2 commands pulled, 2 new" in message for message in reporter.messages())
    assert any("3 commands pulled, 1 new" in message for message in reporter.messages())
