"""Read-side views of issues: statistics, status, ranking, history, reports.

All statistics are cumulative over every processed file, except the
"current" ones, which describe the latest file. Reports without a user ID count
toward report totals only.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from crashcat.lifecycle import status_of
from crashcat.ranking import impact, rank_key
from crashcat.store import Store


def display_id(issue_id: int) -> str:
    return f"ISSUE-{issue_id:04d}"


def parse_issue_id(text: str) -> int | None:
    """Accept 'ISSUE-0007', 'issue-7' or '7'."""
    match = re.fullmatch(r"\s*(?:issue-?)?0*(\d+)\s*", text, flags=re.IGNORECASE)
    return int(match.group(1)) if match else None


def release_sort_key(release: str) -> tuple:
    """Natural order: 4.10.0 after 4.9.0; non-numeric parts compare as text."""
    return tuple((0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.split(r"(\d+)", release) if part)


@dataclass
class IssueView:
    id: int
    title: str
    status: str
    reports: int
    users: int
    first_seen: str
    last_seen: str
    releases: list[str]
    file_seqs: set[int]
    current_reports: int = 0
    current_users: int = 0
    current_fatal_users: int = 0
    current_caught_only_users: int = 0
    previous_users: int = 0
    crashed_reports: int = 0
    aliases: list[tuple[str, str]] = field(default_factory=list)  # (signature key, how it joined)

    @property
    def display_id(self) -> str:
        return display_id(self.id)

    @property
    def impact(self) -> float:
        return impact(self.current_fatal_users, self.current_caught_only_users)

    @property
    def last_file_seq(self) -> int:
        return max(self.file_seqs) if self.file_seqs else 0

    @property
    def user_change(self) -> int:
        return self.current_users - self.previous_users

    def as_dict(self) -> dict:
        return {
            "id": self.display_id,
            "title": self.title,
            "status": self.status,
            "impact": self.impact,
            "reports": self.reports,
            "users": self.users,
            "current_reports": self.current_reports,
            "current_users": self.current_users,
            "current_fatal_users": self.current_fatal_users,
            "current_caught_only_users": self.current_caught_only_users,
            "user_change": self.user_change,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "releases": self.releases,
            "files": sorted(self.file_seqs),
        }


def load_issues(store: Store, latest: int | None = None) -> list[IssueView]:
    """All issues known after file `latest` (default: the last processed file), most important first."""
    if latest is None:
        latest = store.latest_file_seq()
    conn = store.conn
    views: dict[int, IssueView] = {}
    titles = {issue_id: title for issue_id, title, _, _ in store.issues()}
    totals = conn.execute(
        "SELECT issue_id, COUNT(*), COUNT(DISTINCT user), MIN(time), MAX(time), SUM(crashed) "
        "FROM reports WHERE file_seq <= ? GROUP BY issue_id", (latest,)
    )
    for issue_id, reports, users, first, last, crashed in totals:
        views[issue_id] = IssueView(issue_id, titles[issue_id], "", reports, users, first, last, [], set(),
                                    crashed_reports=crashed)
    for issue_id, seq in conn.execute(
        "SELECT DISTINCT issue_id, file_seq FROM reports WHERE file_seq <= ?", (latest,)
    ):
        views[issue_id].file_seqs.add(seq)
    releases: dict[int, set[str]] = defaultdict(set)
    for issue_id, release in conn.execute("SELECT DISTINCT issue_id, release FROM reports WHERE file_seq <= ?", (latest,)):
        releases[issue_id].add(release)
    for issue_id, view in views.items():
        view.releases = sorted(releases[issue_id], key=release_sort_key)
        view.status = status_of(view.file_seqs, latest)

    for issue_id, reports, users in conn.execute(
        "SELECT issue_id, COUNT(*), COUNT(DISTINCT user) FROM reports WHERE file_seq = ? GROUP BY issue_id", (latest,)
    ):
        views[issue_id].current_reports = reports
        views[issue_id].current_users = users
    for issue_id, users in conn.execute(
        "SELECT issue_id, COUNT(DISTINCT user) FROM reports WHERE file_seq = ? GROUP BY issue_id", (latest - 1,)
    ):
        if issue_id in views:
            views[issue_id].previous_users = users
    # A user counts as hit by a crash if any of their reports for the issue in this file crashed.
    for issue_id, fatal, caught_only in conn.execute(
        "SELECT issue_id, SUM(fatal), SUM(1 - fatal) FROM ("
        "  SELECT issue_id, user, MAX(crashed) AS fatal FROM reports"
        "  WHERE file_seq = ? AND user IS NOT NULL GROUP BY issue_id, user"
        ") GROUP BY issue_id", (latest,)
    ):
        views[issue_id].current_fatal_users = fatal
        views[issue_id].current_caught_only_users = caught_only

    for record in store.keys():
        if record.issue_id in views and record.created_seq <= latest:
            views[record.issue_id].aliases.append((record.key, record.matched_by))
    return sorted(views.values(), key=rank_key)


def find_issue(store: Store, issue_id: int) -> IssueView | None:
    for view in load_issues(store):
        if view.id == issue_id:
            return view
    return None


@dataclass
class HistoryRow:
    seq: int
    name: str
    reports: int
    users: int
    status: str | None


def issue_history(store: Store, issue_id: int) -> list[HistoryRow]:
    """Reports, users and status of the issue after each processed file."""
    per_file = {
        seq: (reports, users)
        for seq, reports, users in store.conn.execute(
            "SELECT file_seq, COUNT(*), COUNT(DISTINCT user) FROM reports WHERE issue_id = ? GROUP BY file_seq",
            (issue_id,),
        )
    }
    rows = []
    for record in store.files():
        reports, users = per_file.get(record.seq, (0, 0))
        rows.append(HistoryRow(record.seq, record.name, reports, users, status_of(set(per_file), record.seq)))
    return rows


def example_trace(store: Store, issue_id: int) -> tuple[str, str] | None:
    """(report id, trace) of the issue's most recent report."""
    row = store.conn.execute(
        "SELECT report_id, trace FROM reports WHERE issue_id = ? ORDER BY time DESC, report_id DESC LIMIT 1",
        (issue_id,),
    ).fetchone()
    return (row[0], row[1]) if row else None


@dataclass
class ReportRow:
    report_id: str
    time: str
    release: str
    user: str | None
    device: str
    crashed: bool
    file_seq: int


def issue_reports(store: Store, issue_id: int, limit: int | None = None, offset: int = 0) -> tuple[int, list[ReportRow]]:
    """(total count, one page of reports) for an issue, oldest first."""
    total = store.conn.execute("SELECT COUNT(*) FROM reports WHERE issue_id = ?", (issue_id,)).fetchone()[0]
    rows = store.conn.execute(
        "SELECT report_id, time, release, user, device, crashed, file_seq FROM reports "
        "WHERE issue_id = ? ORDER BY time, report_id LIMIT ? OFFSET ?",
        (issue_id, -1 if limit is None else limit, offset),
    ).fetchall()
    return total, [ReportRow(r[0], r[1], r[2], r[3], r[4], bool(r[5]), r[6]) for r in rows]


def get_report(store: Store, report_id: str) -> ReportRow | None:
    row = store.conn.execute(
        "SELECT report_id, time, release, user, device, crashed, file_seq FROM reports WHERE report_id = ?",
        (report_id,),
    ).fetchone()
    return ReportRow(row[0], row[1], row[2], row[3], row[4], bool(row[5]), row[6]) if row else None
