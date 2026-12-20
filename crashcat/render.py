"""Plain-text rendering for the terminal (ASCII only, so any console can show it)."""

from __future__ import annotations

import shutil

from crashcat.engine import IngestResult
from crashcat.issues import HistoryRow, IssueView, ReportRow, display_id
from crashcat.normalize import short_class, short_type
from crashcat.ranking import CAUGHT_WEIGHT
from crashcat.store import FileRecord


def _width() -> int:
    return max(100, shutil.get_terminal_size((160, 40)).columns)


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(0, width - 3)] + "..."


def _when(timestamp: str) -> str:
    """'2026-11-02T09:23:00Z' -> '2026-11-02 09:23'."""
    return timestamp.replace("T", " ")[:16] if timestamp else ""


def _releases(releases: list[str]) -> str:
    return ", ".join(releases) if len(releases) <= 4 else f"{releases[0]} .. {releases[-1]} ({len(releases)})"


def _table(headers: list[str], rows: list[list[str]], right: set[int], last_flexible: bool = True) -> list[str]:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    if last_flexible:
        used = sum(widths[:-1]) + 2 * (len(widths) - 1)
        widths[-1] = max(20, min(widths[-1], _width() - used))

    def line(cells: list[str]) -> str:
        out = []
        for i, cell in enumerate(cells):
            cell = _cut(cell, widths[i])
            out.append(cell.rjust(widths[i]) if i in right else cell.ljust(widths[i]))
        return "  ".join(out).rstrip()

    return [line(headers), line(["-" * w for w in widths])] + [line(r) for r in rows]


def describe_key(key: str) -> str:
    """'java.lang.X|com.a.Foo>com.a.Bar' -> 'X @ Foo > Bar'."""
    exc, _, classes = key.partition("|")
    names = [short_class(c) for c in classes.split(">")] if classes and not classes.startswith("~") else []
    return short_type(exc) + (" @ " + " > ".join(names) if names else "")


def file_summary(result: IngestResult) -> str:
    lines = [f"=== File #{result.seq}: {result.name} ==="]
    lines.append(f"  reports in file   {result.blocks:6d}")
    lines.append(f"  added to issues   {result.added:6d}")
    lines.append(f"  duplicates        {result.duplicates:6d}")
    reasons = ", ".join(f"{reason} {count}" for reason, count in result.invalid_reasons.most_common())
    lines.append(f"  invalid           {result.invalid:6d}" + (f"   ({reasons})" if reasons else ""))
    lines.append(f"  new issues        {len(result.new_issue_ids):6d}")
    for key, issue_id, rule in result.matched:
        how = "renamed code" if rule == "same-type-rename" else "exception type changed"
        lines.append(f"  code change       {display_id(issue_id)} now also covers {describe_key(key)} ({how})")
    for warning in result.warnings:
        lines.append(f"  WARNING: {warning}")
    return "\n".join(lines)


def issue_table(issues: list[IssueView], latest: FileRecord | None, limit: int | None = None) -> str:
    if latest is None:
        return "No files processed yet."
    if not issues:
        return f"No issues after file #{latest.seq} ({latest.name})."
    shown = issues if limit is None else issues[:limit]
    header = (
        f"Issues after file #{latest.seq} ({latest.name}), most important first.\n"
        f"Impact = people hit in this file: users with a crash count 1, users with only a caught error "
        f"count {CAUGHT_WEIGHT:g}. Totals are cumulative over all files."
    )
    rows = []
    for rank, v in enumerate(shown, start=1):
        change = f"{v.user_change:+d}" if v.current_reports and v.previous_users else ""
        rows.append([
            str(rank), v.display_id, v.status, f"{v.impact:g}", str(v.current_users), change,
            str(v.current_reports), str(v.users), str(v.reports), _when(v.first_seen), _when(v.last_seen),
            _releases(v.releases),
        ])
    table = _table(
        ["#", "ID", "STATUS", "IMPACT", "USERS NOW", "CHG", "REPORTS NOW", "USERS", "REPORTS",
         "FIRST SEEN", "LAST SEEN", "RELEASES"],
        rows, right={0, 3, 4, 5, 6, 7, 8}, last_flexible=False,
    )
    indent = " " * (len(str(len(shown))) + 2)
    body = table[:2]
    for line, view in zip(table[2:], shown):
        body.append(line)
        body.append(_cut(indent + view.title, _width()))
    table = body
    footer = []
    if limit is not None and len(issues) > limit:
        footer.append(f"... {len(issues) - limit} more (use 'issues' to list all)")
    footer.append("Details: crashcat show <ID>    All reports: crashcat reports <ID>")
    return "\n".join([header, ""] + table + [""] + footer)


def issue_details(view: IssueView, history: list[HistoryRow], example: tuple[str, str] | None,
                  example_meta: ReportRow | None, latest: FileRecord) -> str:
    lines = [f"{view.display_id}  {view.title}", ""]
    lines.append(f"  status         {view.status} (after file #{latest.seq}, {latest.name})")
    lines.append(f"  impact now     {view.impact:g}  ({view.current_fatal_users} users crashed, "
                 f"{view.current_caught_only_users} only hit a caught error)")
    lines.append(f"  reports        {view.reports} total, {view.current_reports} in the latest file"
                 f"  ({view.crashed_reports} crashed the app, {view.reports - view.crashed_reports} caught)")
    lines.append(f"  users          {view.users} total, {view.current_users} in the latest file"
                 "  (reports without a user ID count as reports only)")
    lines.append(f"  first report   {_when(view.first_seen)} UTC")
    lines.append(f"  last report    {_when(view.last_seen)} UTC")
    lines.append(f"  releases       {', '.join(view.releases)}")
    if len(view.aliases) > 1:
        lines.append("  code variants  (grouped under this issue)")
        for key, how in view.aliases:
            lines.append(f"                 - {describe_key(key)}  [{how}]")
    lines += ["", "  History"]
    lines += ["    " + row for row in _table(
        ["FILE", "NAME", "REPORTS", "USERS", "STATUS AFTER FILE"],
        [[f"#{h.seq}", h.name, str(h.reports), str(h.users), h.status or "-"] for h in history],
        right={2, 3}, last_flexible=False,
    )]
    if example is not None:
        report_id, trace = example
        lines += ["", f"  Example stack trace (most recent report {report_id}"
                      + (f", release {example_meta.release}, {example_meta.device}" if example_meta else "") + ")"]
        lines += ["    " + line.replace("\t", "    ") for line in trace.split("\n")]
    lines += ["", f"  All {view.reports} reports: crashcat reports {view.display_id}"]
    return "\n".join(lines)


def report_list(view: IssueView, total: int, rows: list[ReportRow], offset: int) -> str:
    lines = [f"{view.display_id}  {view.title}", f"Reports {offset + 1}-{offset + len(rows)} of {total} (oldest first)", ""]
    lines += _table(
        ["REPORT", "TIME (UTC)", "RELEASE", "USER", "CRASHED", "FILE", "DEVICE"],
        [[r.report_id, _when(r.time), r.release, r.user or "-", "yes" if r.crashed else "no", f"#{r.file_seq}", r.device]
         for r in rows],
        right=set(),
    )
    if offset + len(rows) < total:
        lines += ["", f"More: crashcat reports {view.display_id} --offset {offset + len(rows)}   (or --all)"]
    return "\n".join(lines)


def file_list(files: list[FileRecord]) -> str:
    if not files:
        return "No files processed yet."
    return "\n".join(_table(
        ["FILE", "NAME", "IMPORTED (UTC)", "REPORTS", "ADDED", "DUPLICATES", "INVALID", "NEW ISSUES"],
        [[f"#{f.seq}", f.name, _when(f.imported_at), str(f.blocks), str(f.added), str(f.duplicates),
          str(f.invalid), str(f.new_issues)] for f in files],
        right={3, 4, 5, 6, 7}, last_flexible=False,
    ))
