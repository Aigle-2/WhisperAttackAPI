"""Measure how well a language model maps real utterances to commands (ADR-0013).

Uses the AI fallback settings of your VAIVOX install, whether or not the feature is on, and
the small public case list of ``tests/eval``. Nothing is dispatched. Each case is one billed
request to your provider.

    uv run python tools/evaluate_language_model.py
    uv run python tools/evaluate_language_model.py --provider mistral --model <name> --limit 12
    uv run python tools/evaluate_language_model.py --language fr
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "eval" / "fixtures"


class _Clock:
    def now(self):
        return datetime.now()


class _Memory:
    """Translations of this run only: your own files are not touched."""

    def __init__(self):
        self.known = {}

    def load(self, code):
        return dict(self.known)

    def add(self, code, translations):
        self.known.update(translations)


class _Quiet:
    def report(self, message, level=None):
        pass


def main(argv=None) -> int:
    sys.path.insert(0, str(ROOT / "src"))

    from vaivox.application.interpret_command import InterpretCommand
    from vaivox.application.ports import LanguageModelError
    from vaivox.application.translate_commands import TranslateCommands
    from vaivox.domain.commands.interpretation import StaticCommand, add_translations
    from vaivox.domain.commands.languages import LANGUAGES
    from vaivox.infrastructure.config.identity import VAIVOX
    from vaivox.infrastructure.config.settings import VaivoxConfiguration
    from vaivox.infrastructure.llm.factory import create_model, read_model_settings

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider")
    parser.add_argument("--model")
    parser.add_argument("--base-url")
    parser.add_argument("--key-env", help="name of the environment variable holding the key")
    parser.add_argument("--effort")
    parser.add_argument("--language", choices=["fr"], help="speak this language instead")
    parser.add_argument("--limit", type=int, help="only the first N cases")
    args = parser.parse_args(argv)

    data_dir = os.path.join(os.getenv("LOCALAPPDATA") or "", VAIVOX.data_dir_name)
    settings = read_model_settings(VaivoxConfiguration(str(ROOT), data_dir))
    if args.provider and args.provider != settings.provider:
        # The saved model, address and key belong to the other provider.
        settings = replace(settings, model="", base_url="", api_key_env="", effort="")
    overrides = {
        "provider": args.provider,
        "model": args.model,
        "base_url": args.base_url,
        "api_key_env": args.key_env,
        "effort": args.effort,
    }
    settings = replace(settings, **{key: value for key, value in overrides.items() if value})
    try:
        model = create_model(settings)
    except LanguageModelError as error:
        print(f"Cannot use these settings: {error}")
        return 2

    commands = [
        StaticCommand(line)
        for line in (FIXTURES / "interpretation_commands.txt").read_text("utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    languages = (LANGUAGES[args.language],) if args.language else ()
    if languages:
        store = _Memory()
        TranslateCommands(
            lambda: model, store, lambda: commands, lambda: languages, _Quiet()
        ).execute()
        commands = add_translations(commands, languages, [store.known])
        print(f"{len(store.known)} commands translated")
    suffix = f"_{args.language}" if args.language else ""
    lines = (FIXTURES / f"interpretation_cases{suffix}.jsonl").read_text("utf-8").splitlines()
    cases = [json.loads(line) for line in lines][: args.limit]
    interpreter = InterpretCommand(
        lambda: model, lambda: commands, lambda: None, _Clock(), _Quiet(), get_languages=lambda: languages
    )

    counts = {"right": 0, "wrong": 0, "missed": 0, "error": 0}
    durations = []
    for case in cases:
        result = interpreter.execute(case["raw_stt"])
        command = result.command if result else None
        if result:
            durations.append(result.summary.duration_ms)
        if result and result.summary.decision == "error":
            verdict = "error"
        elif command in (case["expected"] or [None]) or command in case.get("tolerated", []):
            verdict = "right"
        else:
            verdict = "missed" if command is None else "wrong"
        counts[verdict] += 1
        detail = f"  ({result.summary.error})" if verdict == "error" else ""
        print(f"{verdict:6}  {case['raw_stt']!r} -> {command}{detail}")

    durations.sort()
    median = durations[len(durations) // 2] if durations else 0
    slowest = durations[-1] if durations else 0
    print(
        f"\n{model.name}: {counts['right']}/{len(cases)} right, {counts['wrong']} wrong commands, "
        f"{counts['missed']} missed, {counts['error']} errors; "
        f"median {median} ms, slowest {slowest} ms"
    )
    return 1 if counts["wrong"] or counts["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
