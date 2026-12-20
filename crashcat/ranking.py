"""Importance: how many people an issue is hurting right now.

"Right now" is the latest processed file. "People" is distinct user IDs, not
reports: one user stuck in a crash loop can send hundreds of reports (in the
sample data, one issue has 886 reports in a week from 2 users). A user hit by a
crash counts fully; a user who only hit a caught error (the app kept running)
counts half, since they were hurt less. Reports without a user ID cannot be
attributed to a person and only break ties.

Quiet issues (nothing in the latest file) hurt nobody right now, so they come
after every active issue, most recently active first.
"""

from __future__ import annotations

CAUGHT_WEIGHT = 0.5


def impact(fatal_users: int, caught_only_users: int) -> float:
    return fatal_users + CAUGHT_WEIGHT * caught_only_users


def rank_key(issue) -> tuple:
    """Sort key for an IssueView: active issues by impact, then quiet ones by recency."""
    if issue.current_reports:
        return (0, -issue.impact, -issue.current_reports, -issue.users, issue.id)
    return (1, -issue.last_file_seq, -issue.users, -issue.reports, issue.id)
