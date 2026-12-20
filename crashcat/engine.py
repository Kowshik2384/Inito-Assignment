"""Ingest one weekly file: validate, de-duplicate, group, match, and store - atomically."""

from __future__ import annotations

import datetime as dt
import hashlib
import os
from collections import Counter
from dataclasses import dataclass, field

from crashcat.matcher import Evidence, find_match
from crashcat.parser import InvalidReport, Report, parse_file
from crashcat.signature import Signature, signature_of
from crashcat.store import FileRecord, KeyRecord, Store

# Warn when this share of a file is invalid for one reason: probably a format we do not read.
FORMAT_WARNING_SHARE = 0.2


@dataclass
class IngestResult:
    seq: int
    name: str
    blocks: int
    added: int
    duplicates: int
    invalid: int
    invalid_reasons: Counter
    new_issue_ids: list[int]
    matched: list[tuple[str, int, str]] = field(default_factory=list)  # (key, issue_id, rule)
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Group:
    signature: Signature
    reports: list[Report]

    @property
    def releases(self) -> set[str]:
        return {r.release for r in self.reports}

    @property
    def order(self) -> tuple[str, str]:
        return (min(r.time for r in self.reports), self.signature.key)


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _evidence(signature: Signature) -> Evidence:
    return Evidence(signature.key, signature.root_type, signature.frames, signature.words, signature.has_app_frames)


def _evidence_of_record(record: KeyRecord) -> Evidence:
    return Evidence(record.key, record.root_type, record.frames, record.words, record.has_app)


class Engine:
    def __init__(self, db_path: str):
        self.store = Store(db_path)

    def close(self) -> None:
        self.store.close()

    def ingest(self, path: str) -> IngestResult:
        """Process one file. On any error nothing is stored and the file does not count."""
        if not os.path.isfile(path):
            raise FileNotFoundError(f"no such file: {path}")
        sha = file_sha256(path)
        warnings: list[str] = []
        earlier = self.store.file_with_hash(sha)
        if earlier is not None:
            warnings.append(
                f"this file has the same content as file #{earlier.seq} ({earlier.name}); "
                "its reports will all count as duplicates"
            )

        valid, invalid_reasons, blocks = self._read(path)
        known = self.store.existing_report_ids(r.report_id for r in valid)
        seen: set[str] = set()
        fresh: list[Report] = []
        duplicates = 0
        for report in valid:
            if report.report_id in known or report.report_id in seen:
                duplicates += 1
            else:
                seen.add(report.report_id)
                fresh.append(report)
        invalid = sum(invalid_reasons.values())
        for reason, count in invalid_reasons.items():
            if blocks and count / blocks >= FORMAT_WARNING_SHARE:
                warnings.append(f"{count} of {blocks} reports are invalid ({reason}); is the file in the expected format?")

        self.store.begin()
        try:
            seq = self.store.next_file_seq()
            self.store.add_file(FileRecord(
                seq=seq, name=os.path.basename(path), sha256=sha,
                imported_at=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                blocks=blocks, added=len(fresh), duplicates=duplicates, invalid=invalid,
                invalid_reasons=dict(invalid_reasons), new_issues=0,
            ))
            new_issue_ids, matched = self._group_and_store(fresh, seq)
            self.store.set_new_issues(seq, len(new_issue_ids))
            self.store.commit()
        except BaseException:
            self.store.rollback()
            raise
        return IngestResult(seq, os.path.basename(path), blocks, len(fresh), duplicates, invalid,
                            invalid_reasons, new_issue_ids, matched, warnings)

    @staticmethod
    def _read(path: str) -> tuple[list[Report], Counter, int]:
        valid: list[Report] = []
        reasons: Counter = Counter()
        blocks = 0
        for item in parse_file(path):
            blocks += 1
            if isinstance(item, InvalidReport):
                reasons[item.reasons[0]] += 1  # count each invalid report once, by its first problem
            else:
                valid.append(item)
        return valid, reasons, blocks

    def _group_and_store(self, reports: list[Report], seq: int) -> tuple[list[int], list[tuple[str, int, str]]]:
        groups: dict[str, _Group] = {}
        signatures: dict[tuple[str, ...], Signature] = {}
        for report in reports:
            cache_key = tuple(report.trace_lines)
            signature = signatures.get(cache_key)
            if signature is None:
                signature = signatures[cache_key] = signature_of(report.trace_lines)
            group = groups.get(signature.key)
            if group is None:
                groups[signature.key] = _Group(signature, [report])
            else:
                group.reports.append(report)

        records = self.store.keys()
        issue_of_key = {r.key: r.issue_id for r in records}
        known_keys = [(r.issue_id, _evidence_of_record(r)) for r in records]
        issue_releases = self.store.issue_releases()
        new_issue_ids: list[int] = []
        matched: list[tuple[str, int, str]] = []
        rows: list[tuple] = []

        # Oldest variant first, ties broken by key: the result does not depend on report order.
        for group in sorted(groups.values(), key=lambda g: g.order):
            key = group.signature.key
            issue_id = issue_of_key.get(key)
            if issue_id is None:
                # Describe the key by its earliest report, not by whichever was read first.
                representative = min(group.reports, key=lambda r: (r.time, r.report_id))
                signature = signatures[tuple(representative.trace_lines)]
                evidence = _evidence(signature)
                match = find_match(evidence, group.releases, known_keys, issue_releases)
                if match is not None:
                    issue_id, rule = match.issue_id, match.rule
                    matched.append((key, issue_id, rule))
                else:
                    issue_id = self.store.create_issue(signature.title(), signature.root_type, seq)
                    rule = "new"
                    new_issue_ids.append(issue_id)
                self.store.add_key(KeyRecord(key, issue_id, signature.root_type, signature.frames,
                                             signature.words, signature.has_app_frames, seq, rule))
                issue_of_key[key] = issue_id
                known_keys.append((issue_id, evidence))
            issue_releases.setdefault(issue_id, set()).update(group.releases)
            for r in group.reports:
                rows.append((r.report_id, issue_id, seq, r.time, r.release, r.user, r.device,
                             int(r.crashed), key, r.trace))
        self.store.add_reports(rows)
        return new_issue_ids, matched


def reset_state(db_path: str) -> bool:
    """Forget every processed file by deleting the state database. Returns whether it existed."""
    existed = False
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = db_path + suffix
        if os.path.exists(candidate):
            os.remove(candidate)
            existed = existed or suffix == ""
    return existed
