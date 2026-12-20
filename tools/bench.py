"""Measure ingest throughput and peak memory on an enlarged copy of a weekly file.

    python tools/bench.py sample-data/crash-report-categoriser/data/reports-week1.txt --copies 5

The file is repeated --copies times with the report IDs made unique, so every
copy adds real reports. Peak memory is measured with tracemalloc (Python
allocations only), which slows the run, so it is a separate pass (--memory).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import time
import tracemalloc

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from crashcat.engine import Engine  # noqa: E402


def enlarged_copy(source: str, copies: int, target: str) -> int:
    with open(source, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    with open(target, "w", encoding="utf-8", newline="\n") as out:
        for n in range(copies):
            out.write(re.sub(r"(?m)^(=== report r_\w+)", lambda m: f"{m.group(1)}x{n}", text))
    return os.path.getsize(target)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("weekly_file")
    parser.add_argument("--copies", type=int, default=5)
    parser.add_argument("--memory", action="store_true", help="also measure peak Python memory (slower)")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory() as tmp:
        big = os.path.join(tmp, "big.txt")
        size = enlarged_copy(args.weekly_file, args.copies, big)
        engine = Engine(os.path.join(tmp, "bench.sqlite"))
        start = time.perf_counter()
        result = engine.ingest(big)
        seconds = time.perf_counter() - start
        engine.close()
        db_size = os.path.getsize(os.path.join(tmp, "bench.sqlite"))
        print(f"input      {size / 1e6:8.1f} MB, {result.blocks} reports ({args.copies} copies)")
        print(f"ingest     {seconds:8.2f} s  = {result.blocks / seconds:,.0f} reports/s, {size / 1e6 / seconds:.1f} MB/s")
        print(f"state db   {db_size / 1e6:8.1f} MB ({db_size / size:.2f}x the input)")
        factor = 1000 * os.path.getsize(args.weekly_file) / size
        print(f"1000x one weekly file: ~{seconds * factor / 60:,.0f} min single-threaded, "
              f"~{db_size * factor / 1e9:,.0f} GB of state")

        if args.memory:
            engine = Engine(os.path.join(tmp, "mem.sqlite"))
            tracemalloc.start()
            engine.ingest(big)
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            engine.close()
            print(f"peak mem   {peak / 1e6:8.1f} MB ({peak / size:.2f}x the input)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
