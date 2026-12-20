"""Measure grouping quality against a labelled file (reports with an `issue_id:` field).

    python tools/evaluate.py tests/fixtures/labelled-sample.txt
    python tools/evaluate.py tests/fixtures/labelled-sample.txt --sweep

By default the file is ingested through the real pipeline into a throw-away
database, so the numbers include cross-release matching. --keys-only scores the
raw signature keys instead, and --sweep repeats that for several frame windows.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crashcat import signature as signature_module  # noqa: E402
from crashcat.evaluation import score  # noqa: E402
from crashcat.parser import Report, parse_file  # noqa: E402


def labelled_reports(path: str) -> list[Report]:
    return [r for r in parse_file(path) if isinstance(r, Report) and r.extra_fields.get("issue_id")]


def key_assignments(reports: list[Report]) -> list[str]:
    return [signature_module.signature_of(r.trace_lines).key for r in reports]


def engine_assignments(path: str, reports: list[Report]) -> list[str]:
    from crashcat.engine import Engine

    with tempfile.TemporaryDirectory() as tmp:
        engine = Engine(os.path.join(tmp, "eval.sqlite"))
        try:
            engine.ingest(path)
            issue_of = engine.store.issue_of_reports([r.report_id for r in reports])
        finally:
            engine.close()
    return [issue_of[r.report_id] for r in reports]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("labelled_file")
    parser.add_argument("--keys-only", action="store_true", help="score signature keys, not the full pipeline")
    parser.add_argument("--sweep", action="store_true", help="score keys for several frame windows")
    parser.add_argument("--details", action="store_true", help="list split and merged labels")
    args = parser.parse_args(argv)

    reports = labelled_reports(args.labelled_file)
    labels = [r.extra_fields["issue_id"] for r in reports]
    print(f"{len(reports)} labelled reports, {len(set(labels))} issues")

    if args.sweep:
        default = signature_module.FRAME_WINDOW
        for window in (1, 2, 3, 4, 5, 6, 7, 8, 10, 15):
            signature_module.FRAME_WINDOW = window
            print(f"window={window:2d}  {score(key_assignments(reports), labels).summary()}")
        signature_module.FRAME_WINDOW = default
        return 0

    predicted = key_assignments(reports) if args.keys_only else engine_assignments(args.labelled_file, reports)
    result = score(predicted, labels)
    print(result.summary())
    if args.details or result.splits or result.merges:
        for label, sizes in result.splits.items():
            print(f"  split  {label}: {sizes}")
        for labels_together in result.merges:
            print(f"  merged {', '.join(labels_together)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
