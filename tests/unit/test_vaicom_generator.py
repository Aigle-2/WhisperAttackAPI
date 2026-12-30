"""Tests for the VAICOM keyterm + phrase-index generator (ADR-0005 / ADR-0011).

Exercised with synthetic VAICOM-format fixtures so nothing VAICOM-derived is committed
and no real install is needed. End-to-end generation against a real install is the
maintainer's manual step (the parse/transform/discovery logic is what is tested here).
"""

from __future__ import annotations

import tempfile

import pytest

import vaivox.infrastructure.vocabulary.vaicom_generator_core as generator
from vaivox.infrastructure.vocabulary.command_catalog import CommandCatalogEntry
from vaivox.infrastructure.vocabulary.phrase_index import load_phrase_index
from vaivox.infrastructure.vocabulary.vaicom_generator_core import (
    discover_vaicom_root,
    generate_command_catalog,
    generate_keyterms,
    generate_phrase_index,
    write_phrase_index,
)


def _make_vaicom_root_at(root):
    (root / "Export").mkdir(parents=True)
    (root / "Profiles").mkdir()
    (root / "Export" / "keywords.txt").write_text(
        "[Texaco;Arco;Shell]\n[request rejoin;rejoin]\n", encoding="utf-8"
    )
    vap = (
        "<Command><CommandString>"
        "Texaco request rejoin;Texaco request fuel"
        "</CommandString></Command>"
    )
    (root / "Profiles" / "test.vap").write_text(vap, encoding="utf-8")
    return root


def _make_vaicom_root(tmp_path):
    return _make_vaicom_root_at(tmp_path / "VAICOMPRO")


def test_generate_keyterms_emits_single_words(tmp_path):
    root = _make_vaicom_root(tmp_path)

    keyterms = generate_keyterms(root, tmp_path / "saved")

    assert "Texaco" in keyterms
    assert all(" " not in term for term in keyterms)  # keyterms are single words


def test_generate_phrase_index_keeps_command_phrases_drops_single_words(tmp_path):
    root = _make_vaicom_root(tmp_path)

    index = generate_phrase_index(root, tmp_path / "saved")

    assert "Texaco request rejoin" in index
    assert "Texaco request fuel" in index
    assert "request rejoin" in index
    # Single-word entries are not phrases (they would over-trigger the snapper).
    assert "Texaco" not in index
    assert "rejoin" not in index
    assert index == sorted(index, key=str.lower)  # deterministic order


def test_the_phrase_index_is_not_capped_by_default(tmp_path):
    # BUG regression: an alphabetical 2,000-phrase cap dropped every command from about
    # "Radar" on, so VAIVOX could neither correct nor suggest them.
    root = _make_vaicom_root(tmp_path)
    phrases = [f"Waypoint call {number:04d}" for number in range(2500)]
    (root / "Export" / "keywords.txt").write_text(f"[{';'.join(phrases)}]\n", encoding="utf-8")

    index = generate_phrase_index(root, tmp_path / "saved")

    assert "Waypoint call 2499" in index
    assert len(generate_phrase_index(root, tmp_path / "saved", max_phrases=100)) == 100


def test_generate_phrase_index_keeps_balanced_parameter_slots(tmp_path):
    root = tmp_path / "VAICOMPRO"
    (root / "Export").mkdir(parents=True)
    (root / "Profiles").mkdir()
    (root / "Export" / "keywords.txt").write_text("", encoding="utf-8")
    vap = (
        "<Command><CommandString>"
        "[Radio] [Channel] [1..18];Radar Focus Target [1..20]"
        "</CommandString></Command>"
    )
    (root / "Profiles" / "test.vap").write_text(vap, encoding="utf-8")

    index = generate_phrase_index(root, tmp_path / "saved")

    # The parameter slots are kept and balanced (the old strip("[]") unbalanced them into
    # "Radio] [Channel] [1..18" / "Radar Focus Target [1..20").
    assert "Radar Focus Target [1..20]" in index
    assert "[Radio] [Channel] [1..18]" in index
    assert all(phrase.count("[") == phrase.count("]") for phrase in index)


def test_generate_phrase_index_does_not_fragment_bracketed_alternation(tmp_path):
    root = tmp_path / "VAICOMPRO"
    (root / "Export").mkdir(parents=True)
    (root / "Profiles").mkdir()
    (root / "Export" / "keywords.txt").write_text("", encoding="utf-8")
    vap = (
        "<Command><CommandString>"
        "Will Let You Know [Alpha;Bravo;Zulu] [0..1]"
        "</CommandString></Command>"
    )
    (root / "Profiles" / "test.vap").write_text(vap, encoding="utf-8")

    index = generate_phrase_index(root, tmp_path / "saved")

    # The "[Alpha;Bravo;Zulu]" alternation is one slot, not three ";"-split fragments, so the
    # phrase stays one balanced entry with no dangling-bracket garbage ("[Alpha", "Zulu]").
    assert "Will Let You Know [Alpha;Bravo;Zulu] [0..1]" in index
    assert all(phrase.count("[") == phrase.count("]") for phrase in index)
    assert not any(phrase.startswith("]") or phrase.endswith("[") for phrase in index)


def test_generate_phrase_index_keeps_long_dynamic_voiceattack_patterns(tmp_path):
    root = tmp_path / "VAICOMPRO"
    (root / "Export").mkdir(parents=True)
    (root / "Profiles").mkdir()
    (root / "Export" / "keywords.txt").write_text("", encoding="utf-8")
    pattern = (
        "[WSO; Wizzo; Boots;] [Set; Select] TACAN [channel] "
        "[zero;0;1] [0..9] [0..9] [X-ray; Yankee]"
    )
    (root / "Profiles" / "f4.vap").write_text(
        f"<Command><CommandString>{pattern}</CommandString><Category>F-4E WSO</Category></Command>",
        encoding="utf-8",
    )

    index = generate_phrase_index(root, tmp_path / "saved")
    catalog = generate_command_catalog(root, tmp_path / "saved")

    assert pattern in index
    assert {entry.phrase: entry for entry in catalog}[pattern].aircraft == ("F-4E",)


def test_generate_phrase_index_reads_keywords_html_when_txt_is_missing(tmp_path):
    root = tmp_path / "VAICOMPRO"
    (root / "Export").mkdir(parents=True)
    (root / "Profiles").mkdir()
    (root / "Export" / "keywords.html").write_text(
        """
        <table>
          <tr>
            <td class="action">WSO Ground Connect Air Left</td>
            <td class="group"><div>F-4E AI WSO | Ground Crew</div></td>
            <td class="aliases">
              <span class="alias-item">Ground Air Connect Left</span>
            </td>
          </tr>
        </table>
        """,
        encoding="utf-8",
    )

    index = generate_phrase_index(root, tmp_path / "saved")

    assert "Ground Air Connect Left" in index


def test_generate_command_catalog_tags_aircraft_specific_keywords_html_rows(tmp_path):
    root = tmp_path / "VAICOMPRO"
    (root / "Export").mkdir(parents=True)
    (root / "Profiles").mkdir()
    (root / "Export" / "keywords.html").write_text(
        """
        <table>
          <tr>
            <td class="action">WSO Ground Connect Power</td>
            <td class="group"><div>F-4E AI WSO | Ground Crew</div></td>
            <td class="aliases">
              <span class="alias-item">Ground Power Connect</span>
            </td>
          </tr>
          <tr>
            <td class="action">Ground Power On</td>
            <td class="group"><div>AI Comms | Crew</div></td>
            <td class="aliases">
              <span class="alias-item">Ground Power On</span>
            </td>
          </tr>
        </table>
        """,
        encoding="utf-8",
    )

    catalog = generate_command_catalog(root, tmp_path / "saved")
    by_phrase = {entry.phrase: entry for entry in catalog}

    assert by_phrase["Ground Power Connect"].aircraft == ("F-4E",)
    assert by_phrase["Ground Power Connect"].groups == ("F-4E AI WSO | Ground Crew",)
    assert by_phrase["Ground Power On"].aircraft == ()


def test_generate_command_catalog_tags_apache_and_hind_groups(tmp_path):
    root = tmp_path / "VAICOMPRO"
    (root / "Export").mkdir(parents=True)
    (root / "Profiles").mkdir()
    (root / "Export" / "keywords.html").write_text(
        """
        <table>
          <tr>
            <td class="action">George Target List</td>
            <td class="group"><div>AH-64D AI George</div></td>
            <td class="aliases">
              <span class="alias-item">George Target List</span>
            </td>
          </tr>
          <tr>
            <td class="action">Petrovich Search</td>
            <td class="group"><div>Mi-24P AI Petrovich</div></td>
            <td class="aliases">
              <span class="alias-item">Petrovich Search</span>
            </td>
          </tr>
        </table>
        """,
        encoding="utf-8",
    )

    catalog = generate_command_catalog(root, tmp_path / "saved")
    by_phrase = {entry.phrase: entry for entry in catalog}

    assert by_phrase["George Target List"].aircraft == ("AH-64D",)
    assert by_phrase["Petrovich Search"].aircraft == ("MI-24P",)


def test_clean_term_unwraps_a_single_bracket_group_but_not_a_multi_slot_phrase():
    assert generator.clean_term("[Channel]") == "Channel"
    assert generator.clean_term("[Radio] [Channel] [1..18]") == "[Radio] [Channel] [1..18]"
    assert generator.clean_term("Radar Focus Target [1..20]") == "Radar Focus Target [1..20]"


def test_phrase_index_round_trips_through_the_app_loader(tmp_path):
    root = _make_vaicom_root(tmp_path)
    data_dir = tmp_path / "data"
    index = generate_phrase_index(root, tmp_path / "saved")

    write_phrase_index(data_dir / "phrase_index.txt", index, root, tmp_path / "saved")

    # The app's loader reads exactly what the generator wrote (comments/blanks skipped).
    assert load_phrase_index(str(data_dir)) == index


# Each generator output writer, invoked with only a target path (sources are labels).
_OUTPUT_WRITERS = {
    "keyterms": lambda path, root, saved: generator.write_keyterms(path, ["Texaco"], root, saved),
    "phrase_index": lambda path, root, saved: generator.write_phrase_index(
        path, ["Texaco request rejoin"], root, saved
    ),
    "command_catalog": lambda path, root, saved: generator.write_command_catalog(
        path, [CommandCatalogEntry(phrase="Texaco request rejoin")], root, saved
    ),
}


def _install_exploding_temp_file(monkeypatch):
    """Make the atomic-write temp file fail partway through its first write."""
    real_factory = tempfile.NamedTemporaryFile

    def failing_factory(*args, **kwargs):
        handle = real_factory(*args, **kwargs)
        real_write = handle.write

        def exploding_write(data):
            real_write(data[: max(1, len(data) // 2)])  # leave a truncated temp file
            raise OSError("simulated disk full mid-write")

        handle.write = exploding_write
        return handle

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", failing_factory)


@pytest.mark.parametrize("write", list(_OUTPUT_WRITERS.values()), ids=list(_OUTPUT_WRITERS))
def test_failed_write_preserves_the_previous_intact_output(tmp_path, monkeypatch, write):
    # A crash mid-write must never leave a truncated file with a fresh mtime: is_stale
    # would treat it as up to date and regeneration would silently never happen.
    target = tmp_path / "output.txt"
    old_content = "# previous intact generated content\nTexaco\n"
    target.write_text(old_content, encoding="utf-8")
    _install_exploding_temp_file(monkeypatch)

    with pytest.raises(OSError, match="simulated disk full"):
        write(target, tmp_path / "VAICOMPRO", tmp_path / "saved")

    assert target.read_text(encoding="utf-8") == old_content


@pytest.mark.parametrize("write", list(_OUTPUT_WRITERS.values()), ids=list(_OUTPUT_WRITERS))
def test_failed_first_write_leaves_no_truncated_output(tmp_path, monkeypatch, write):
    target = tmp_path / "output.txt"
    _install_exploding_temp_file(monkeypatch)

    with pytest.raises(OSError, match="simulated disk full"):
        write(target, tmp_path / "VAICOMPRO", tmp_path / "saved")

    assert not target.exists()  # an orphaned .tmp may remain; the target must not


def test_successful_write_leaves_only_the_final_output(tmp_path):
    target = tmp_path / "phrase_index.txt"

    write_phrase_index(target, ["Texaco request rejoin"], tmp_path, tmp_path)

    assert target.read_text(encoding="utf-8").endswith("Texaco request rejoin\n")
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["phrase_index.txt"]


def test_discover_vaicom_root_via_env_override(tmp_path, monkeypatch):
    root = _make_vaicom_root(tmp_path)
    monkeypatch.setenv("VAICOMPRO_DIR", str(root))

    assert discover_vaicom_root() == root


def test_discover_vaicom_root_from_user_voiceattack2_apps(tmp_path, monkeypatch):
    appdata = tmp_path / "Roaming"
    root = _make_vaicom_root_at(appdata / "VoiceAttack2" / "Apps" / "VAICOMPRO")
    monkeypatch.delenv("VAICOMPRO_DIR", raising=False)
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(generator, "_program_files_roots", list)
    monkeypatch.setattr(generator, "_steam_common_roots", list)

    assert discover_vaicom_root() == root


def test_discover_vaicom_root_from_custom_steam_library(tmp_path, monkeypatch):
    steam_root = tmp_path / "Steam"
    library_root = tmp_path / "DCS STEAM"
    steamapps = steam_root / "steamapps"
    steamapps.mkdir(parents=True)
    escaped_library = str(library_root).replace("\\", "\\\\")
    (steamapps / "libraryfolders.vdf").write_text(
        f'"libraryfolders"\n{{\n  "1"\n  {{\n    "path" "{escaped_library}"\n  }}\n}}\n',
        encoding="utf-8",
    )
    root = _make_vaicom_root_at(
        library_root / "steamapps" / "common" / "VoiceAttack 2" / "Apps" / "VAICOMPRO"
    )
    monkeypatch.delenv("VAICOMPRO_DIR", raising=False)
    monkeypatch.setattr(generator, "_appdata_roots", list)
    monkeypatch.setattr(generator, "_program_files_roots", list)
    monkeypatch.setattr(generator, "_steam_roots", lambda: [steam_root])

    assert discover_vaicom_root() == root


def test_discover_vaicom_root_returns_none_when_absent(monkeypatch):
    monkeypatch.setattr(generator, "_discovery_candidates", list)

    assert discover_vaicom_root() is None


def test_generate_command_catalog_tags_the_other_names_of_george(tmp_path):
    """VAICOM lists "Gunner ..." and "Steve ..." without saying they are the AH-64D's."""
    root = tmp_path / "VAICOMPRO"
    (root / "Export").mkdir(parents=True)
    (root / "Profiles").mkdir()
    (root / "Export" / "keywords.html").write_text(
        '<table><tr><td class="action">George Cease Fire</td>'
        '<td class="group"><div>AH-64D AI CP/G | Weapons</div></td>'
        '<td class="aliases"><span class="alias-item">George Cease Fire</span></td></tr></table>',
        encoding="utf-8",
    )
    (root / "Export" / "keywords.txt").write_text(
        "[Gunner Cease Fire; Steve Cease Fire; Gunner Unknown Request; Request Rearming]",
        encoding="utf-8",
    )

    catalog = generate_command_catalog(root, tmp_path / "saved")

    assert {entry.phrase: entry.aircraft for entry in catalog} == {
        "George Cease Fire": ("AH-64D",),
        "Gunner Cease Fire": ("AH-64D",),
        "Steve Cease Fire": ("AH-64D",),
        "Gunner Unknown Request": (),
        "Request Rearming": (),
    }
