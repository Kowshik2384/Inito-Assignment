"""Issue status after each processed file.

Status depends only on which files an issue has reports in, compared with the
latest file (statuses follow file order, not report timestamps or releases):

* new     - reports in the latest file and no earlier file
* ongoing - reports in the latest file and the one before it
* back    - reports in the latest file and an earlier file, but not the one before it
* quiet   - reports in an earlier file but not the latest one
"""

from __future__ import annotations

NEW, ONGOING, BACK, QUIET = "new", "ongoing", "back", "quiet"


def status_of(file_seqs: set[int], latest: int) -> str | None:
    """Status of an issue with reports in `file_seqs`, after file number `latest`.

    Returns None when the issue has no report up to `latest` (it did not exist yet).
    """
    seen = {seq for seq in file_seqs if seq <= latest}
    if not seen:
        return None
    if latest not in seen:
        return QUIET
    earlier = seen - {latest}
    if not earlier:
        return NEW
    if latest - 1 in seen:
        return ONGOING
    return BACK
