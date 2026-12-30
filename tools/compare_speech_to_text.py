"""Compare ElevenLabs Scribe versions on your own voice (ADR-0014).

Shows sentences to read aloud and records the ones that have no recording yet, then sends every
recording to each model with your VAIVOX settings and keyterms, as if the other language were
selected. Recordings stay in %LOCALAPPDATA%\\VAIVOX\\speech_samples and go to ElevenLabs only.
Each recording is one billed request per model.

    uv run --extra app python tools/compare_speech_to_text.py
    uv run --extra app python tools/compare_speech_to_text.py --redo 3 5
    uv run python tools/compare_speech_to_text.py --samples <folder>
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "eval" / "fixtures"
MODELS = ["scribe_v2", "scribe_v3"]
# $0.25 per hour with keyterms, and more than 100 keyterms are billed as at least 20 seconds
# (elevenlabs.io, 2026-12-30).
SHORT_REQUEST_DOLLARS = 0.25 / 3600 * 20


def record_missing(sentences, folder, redo) -> None:
    missing = [
        (number, sentence, folder / f"{number:02}.wav")
        for number, sentence in enumerate(sentences, 1)
        if number in redo or not (folder / f"{number:02}.wav").exists()
    ]
    if not missing:
        return
    import sounddevice

    from vaivox.infrastructure.audio.recorder import SoundDeviceRecorder

    print(f"Microphone (Windows default input): {sounddevice.query_devices(kind='input')['name']}")
    for number, sentence, path in missing:
        input(f'\n{number}/{len(sentences)}  "{sentence}"\n  Enter to start...')
        recorder = SoundDeviceRecorder(str(path))
        try:
            recorder.start()
            input("  Speak, then Enter to stop...")
        except BaseException:
            recorder.stop()
            path.unlink(missing_ok=True)  # cut short
            raise
        recorder.stop()


def words(text, languages):
    """Reduce ``text`` to comparable words: case, punctuation and number spelling aside."""
    from vaivox.domain.commands.languages import LANGUAGES, normalize_utterance

    english = dict(zip("zero one two three four five six seven eight nine".split(), "0123456789"))
    text = re.sub(r"[^\w\s]", " ", text.casefold().replace("x-ray", "xray"))
    text = normalize_utterance(text, [LANGUAGES[code] for code in languages])
    split = " ".join(english.get(word, word) for word in text.split())
    # "3 1" and "31" are the same thing said.
    return re.sub(r"(?<=\d)(?=\d)", " ", split).split()


def main(argv=None) -> int:
    sys.path.insert(0, str(ROOT / "src"))
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    from rapidfuzz.distance import Levenshtein

    from vaivox.application.ports import SpeechToTextError
    from vaivox.infrastructure.config.identity import VAIVOX
    from vaivox.infrastructure.config.settings import VaivoxConfiguration
    from vaivox.infrastructure.stt.elevenlabs import ElevenLabsBackend
    from vaivox.infrastructure.stt.keyterms import SttKeyterms
    from vaivox.infrastructure.vocabulary.jsonl_repository import JsonlVocabularyRepository
    from vaivox.infrastructure.vocabulary.reconciliation_vocabulary import (
        RepositoryReconciliationVocabulary,
    )

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", default=MODELS)
    parser.add_argument("--language", default="fr", choices=["fr"])
    parser.add_argument("--samples", type=Path, help="folder of 01.wav, 02.wav, ...")
    parser.add_argument("--redo", type=int, nargs="+", default=[], help="sentences to record again")
    args = parser.parse_args(argv)

    data_dir = os.path.join(os.getenv("LOCALAPPDATA") or "", VAIVOX.data_dir_name)
    config = VaivoxConfiguration(str(ROOT), data_dir)
    # In memory only: your settings file is not touched.
    config.config.update(
        llm_enabled="true", llm_translation_enabled="true", llm_languages=args.language
    )
    vocabulary = RepositoryReconciliationVocabulary(
        JsonlVocabularyRepository(data_dir, default_source_dir=str(ROOT))
    )
    backends = []
    try:
        for model in args.models:
            backend = ElevenLabsBackend(config, SttKeyterms(config, vocabulary))
            backend.model = model
            backend.load()
            backends.append(backend)
    except SpeechToTextError as error:
        print(error)
        return 2

    lines = (FIXTURES / f"speech_sentences_{args.language}.txt").read_text("utf-8").splitlines()
    sentences = [line for line in lines if line and not line.startswith("#")]
    folder = args.samples or Path(data_dir) / "speech_samples" / args.language
    if args.samples is None:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            record_missing(sentences, folder, args.redo)
        except (KeyboardInterrupt, EOFError):
            print("\nStopped. The recordings already made are kept.")
            return 1
        except Exception as error:
            print(f"\nCannot record: {error}\nCheck the default microphone in Windows.")
            return 2

    clips = [
        (sentence, folder / f"{number:02}.wav")
        for number, sentence in enumerate(sentences, 1)
        if (folder / f"{number:02}.wav").exists()
    ]
    if not clips:
        print(f"No recording in {folder}")
        return 2
    requests = len(clips) * len(backends)
    print(f"\n{requests} requests, about ${requests * SHORT_REQUEST_DOLLARS:.2f} in total.")

    exact = dict.fromkeys(args.models, 0)
    errors = dict.fromkeys(args.models, 0)
    durations = {model: [] for model in args.models}
    spoken = 0
    failed = False
    for index, (sentence, path) in enumerate(clips):
        reference = words(sentence, [args.language])
        spoken += len(reference)
        print(f"\n{sentence}")
        # Take turns going first, so a slow first connection does not favor one model.
        order = backends if index % 2 == 0 else backends[::-1]
        for backend in order:
            started = time.monotonic()
            try:
                text = backend.transcribe(str(path)).text.strip()
            except SpeechToTextError as error:
                print(f"  {backend.model}: {error}")
                failed = True
                errors[backend.model] += len(reference)
                continue
            durations[backend.model].append(time.monotonic() - started)
            distance = Levenshtein.distance(reference, words(text, [args.language]))
            errors[backend.model] += distance
            exact[backend.model] += distance == 0
            print(f"  {backend.model}: {'ok   ' if distance == 0 else 'WRONG'} {text}")

    print()
    for model in args.models:
        times = sorted(durations[model]) or [0.0]
        print(
            f"{model}: {exact[model]}/{len(clips)} sentences exact, "
            f"{errors[model]} of {spoken} words wrong, "
            f"median {times[len(times) // 2]:.1f} s, slowest {times[-1]:.1f} s"
        )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
