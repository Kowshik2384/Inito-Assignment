"""Command-line interface.

    python -m crashcat ingest reports-week1.txt reports-week2.txt   # files are processed in this order
    python -m crashcat issues [--status new] [--limit 20] [--json]
    python -m crashcat show ISSUE-0001
    python -m crashcat reports ISSUE-0001 [--limit 50] [--offset 0] [--all]
    python -m crashcat files
    python -m crashcat reset
    python -m crashcat serve [--port 8000]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from crashcat import render
from crashcat.engine import Engine, reset_state
from crashcat.issues import (
    example_trace,
    find_issue,
    get_report,
    issue_history,
    issue_reports,
    load_issues,
    parse_issue_id,
)

DEFAULT_DB = "crashcat-state.sqlite"
STATUSES = ("new", "ongoing", "back", "quiet")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crashcat",
        description="Group crash reports into issues and track them across weekly files.",
    )
    parser.add_argument("--db", default=os.environ.get("CRASHCAT_DB", DEFAULT_DB),
                        help="state file (default: %(default)s; env CRASHCAT_DB)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    ingest = sub.add_parser("ingest", help="process weekly files, in the order given")
    ingest.add_argument("files", nargs="+")
    ingest.add_argument("--limit", type=int, default=None, help="show only the top N issues after each file")
    ingest.add_argument("--quiet-list", action="store_true", help="print the file summaries only")

    issues = sub.add_parser("issues", help="list issues, most important first")
    issues.add_argument("--status", choices=STATUSES)
    issues.add_argument("--limit", type=int, default=None)
    issues.add_argument("--json", action="store_true", help="machine-readable output")

    show = sub.add_parser("show", help="details of one issue, with an example stack trace")
    show.add_argument("issue_id")

    reports = sub.add_parser("reports", help="list the reports of one issue")
    reports.add_argument("issue_id")
    reports.add_argument("--limit", type=int, default=50)
    reports.add_argument("--offset", type=int, default=0)
    reports.add_argument("--all", action="store_true", help="list every report")

    sub.add_parser("files", help="list processed files and their summaries")
    sub.add_parser("reset", help="forget every processed file and issue")

    serve = sub.add_parser("serve", help="browse issues in a local web page")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    return parser


def _out(text: str = "") -> None:
    print(text)


def cmd_ingest(engine: Engine, args) -> int:
    missing = [path for path in args.files if not os.path.isfile(path)]
    if missing:
        for path in missing:
            print(f"error: no such file: {path}", file=sys.stderr)
        print("Nothing was processed.", file=sys.stderr)
        return 2
    for path in args.files:
        result = engine.ingest(path)
        _out(render.file_summary(result))
        _out()
        if not args.quiet_list:
            _out(render.issue_table(load_issues(engine.store), engine.store.files()[-1], args.limit))
            _out()
    return 0


def cmd_issues(engine: Engine, args) -> int:
    views = load_issues(engine.store)
    if args.status:
        views = [v for v in views if v.status == args.status]
    files = engine.store.files()
    if args.json:
        payload = {
            "after_file": None if not files else {"seq": files[-1].seq, "name": files[-1].name},
            "issues": [v.as_dict() for v in (views if args.limit is None else views[: args.limit])],
        }
        _out(json.dumps(payload, indent=2))
        return 0
    if files and args.status and not views:
        _out(f"No issues with status '{args.status}' after file #{files[-1].seq} ({files[-1].name}).")
        return 0
    _out(render.issue_table(views, files[-1] if files else None, args.limit))
    return 0


def _lookup(engine: Engine, text: str):
    issue_id = parse_issue_id(text)
    view = find_issue(engine.store, issue_id) if issue_id is not None else None
    if view is None:
        print(f"error: no issue {text!r} (see 'crashcat issues')", file=sys.stderr)
    return view


def cmd_show(engine: Engine, args) -> int:
    view = _lookup(engine, args.issue_id)
    if view is None:
        return 2
    example = example_trace(engine.store, view.id)
    meta = get_report(engine.store, example[0]) if example else None
    _out(render.issue_details(view, issue_history(engine.store, view.id), example, meta, engine.store.files()[-1]))
    return 0


def cmd_reports(engine: Engine, args) -> int:
    view = _lookup(engine, args.issue_id)
    if view is None:
        return 2
    limit = None if args.all else max(1, args.limit)
    offset = max(0, args.offset)
    total, rows = issue_reports(engine.store, view.id, limit=limit, offset=offset)
    _out(render.report_list(view, total, rows, offset))
    return 0


def cmd_files(engine: Engine, args) -> int:
    _out(render.file_list(engine.store.files()))
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # never crash on a console that cannot show a character
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)

    if args.command == "reset":
        existed = reset_state(args.db)
        _out(f"State cleared ({args.db} deleted)." if existed else f"Nothing to clear ({args.db} does not exist).")
        return 0
    if args.command == "serve":
        from crashcat.web import serve

        return serve(args.db, args.host, args.port)

    engine = Engine(args.db)
    try:
        handler = {"ingest": cmd_ingest, "issues": cmd_issues, "show": cmd_show,
                   "reports": cmd_reports, "files": cmd_files}[args.command]
        return handler(engine, args)
    finally:
        engine.close()
