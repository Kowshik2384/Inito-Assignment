"""Find the existing issue that a never-seen signature key belongs to, if any.

A new key usually means new code, but it can also be an old bug whose code was
renamed or reworked in a new release. Such a key is attached to an existing
issue only when the evidence is strong, because a wrong merge hides a bug
while a wrong split only costs one extra row in the list.

Hard requirement - **disjoint releases**: the candidate issue has never been
seen in any release the new key has been seen in. A rename replaces the old
code, so the old and new variants never come from the same build; variants
that coexist in one build are different code paths, however similar they look.

Then one of two rules must hold against one of the issue's keys:

* **same-type rename**: same root exception type, at least one identical
  method-level app frame, and message wording at least half the same
  (word Jaccard >= 0.5). Example: DraftStore.autosave -> DraftRepository.persistDraft,
  same "Draft <id> already committed" from the same caller.
* **type change**: a different exception type thrown through an identical
  sequence of app frames (the top three, at least two). Example: a Kotlin `!!`
  (NullPointerException) replaced by requireNotNull (IllegalArgumentException)
  in the same method, without fixing the cause.

If two issues match about equally well the key is ambiguous and becomes a new
issue rather than guessing.
"""

from __future__ import annotations

from dataclasses import dataclass

from crashcat.signature import FRAME_WINDOW

MIN_WORD_SIMILARITY = 0.5
TYPE_CHANGE_FRAMES = 3
AMBIGUITY_MARGIN = 0.25


@dataclass(frozen=True)
class Evidence:
    """What is known about one signature key: from a stored key or from this file's reports."""

    key: str
    root_type: str
    frames: tuple[str, ...]
    words: frozenset[str]
    has_app: bool


@dataclass(frozen=True)
class Match:
    issue_id: int
    rule: str
    score: float
    via_key: str


def word_similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def _rule(new: Evidence, known: Evidence) -> tuple[str, float] | None:
    if not (new.has_app and known.has_app):
        return None  # library-only stacks carry no code identity to follow across releases
    if new.root_type == known.root_type:
        shared = set(new.frames) & set(known.frames)
        similarity = word_similarity(new.words, known.words)
        if shared and similarity >= MIN_WORD_SIMILARITY:
            return "same-type-rename", 1.0 + similarity + len(shared) / FRAME_WINDOW
        return None
    head = TYPE_CHANGE_FRAMES
    if min(len(new.frames), len(known.frames)) >= 2 and new.frames[:head] == known.frames[:head]:
        return "type-change", 1.0 + min(len(new.frames), head) / FRAME_WINDOW
    return None


def find_match(
    new: Evidence,
    new_releases: set[str],
    known_keys: list[tuple[int, Evidence]],
    issue_releases: dict[int, set[str]],
) -> Match | None:
    """Return the issue the new key should join, or None to create a new issue."""
    best_per_issue: dict[int, Match] = {}
    for issue_id, known in known_keys:
        if issue_releases.get(issue_id, set()) & new_releases:
            continue
        found = _rule(new, known)
        if found is None:
            continue
        rule, value = found
        current = best_per_issue.get(issue_id)
        if current is None or value > current.score:
            best_per_issue[issue_id] = Match(issue_id=issue_id, rule=rule, score=value, via_key=known.key)
    if not best_per_issue:
        return None
    ranked = sorted(best_per_issue.values(), key=lambda m: (-m.score, m.issue_id))
    if len(ranked) > 1 and ranked[0].score - ranked[1].score < AMBIGUITY_MARGIN:
        return None
    return ranked[0]
