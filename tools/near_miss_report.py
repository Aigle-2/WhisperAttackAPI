r"""Offline CLI: print the near-miss review report from the telemetry log (ADR-0006 §3).

Reads ``%LOCALAPPDATA%\VAIVOX\telemetry.jsonl`` (or ``--data-dir``) and aggregates the
recent window into the review queue: utterances that keep abstaining or coming back
not-matched from VoiceAttack, with the candidate phrases the snapper almost chose. The
app need not be running — this is the human review surface of the propose-only learning
loop (add a mapping via the UI when a row is a real vocabulary gap).

    python tools/near_miss_report.py [--window 1000] [--data-dir PATH]
"""

import argparse
import os
import sys
from pathlib import Path


def _ensure_src_on_path() -> None:
    src = Path(__file__).resolve().parents[1] / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))


def main() -> None:
    _ensure_src_on_path()

    from vaivox.application.queries import ComputeNearMissReport
    from vaivox.infrastructure.config.identity import VAIVOX
    from vaivox.infrastructure.telemetry.jsonl_reader import JsonlTelemetryReader

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window", type=int, default=1000, help="recent events to scan")
    parser.add_argument("--data-dir", default=None, help="override the VAIVOX data directory")
    args = parser.parse_args()

    if args.data_dir:
        data_dir = args.data_dir
    else:
        local_appdata = os.getenv("LOCALAPPDATA") or os.path.expanduser("~")
        data_dir = os.path.join(local_appdata, VAIVOX.data_dir_name)

    report = ComputeNearMissReport(JsonlTelemetryReader(data_dir)).execute(args.window)

    print(f"Scanned {report.scanned} events ({report.review_worthy} review-worthy).")
    if not report.entries:
        print("No near-misses to review.")
        return
    print()
    for entry in report.entries:
        flags = []
        if entry.abstained:
            flags.append(f"abstained x{entry.abstained}")
        if entry.not_matched:
            flags.append(f"not matched x{entry.not_matched}")
        if entry.later_matched:
            flags.append("later matched (likely transient)")
        print(f"{entry.occurrences:>3}x  '{entry.utterance}'  [{', '.join(flags)}]")
        print(f"      last heard as: '{entry.last_raw_text}'")
        for candidate in entry.candidates:
            print(
                f"      candidate: '{candidate.phrase}' "
                f"(score {candidate.best_score}, seen {candidate.count}x)"
            )
        print()


if __name__ == "__main__":
    main()
