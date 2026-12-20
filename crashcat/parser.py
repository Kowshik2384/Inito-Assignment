"""Streaming parser for weekly report files.

A file is a sequence of blocks, each starting with a report header line::

    === report r_166d8905 ===
    time: 2026-11-02T09:23:00Z
    release: 4.1.0
    user: u_93961
    device: Pixel 8 (Android 15)
    crashed: yes

    java.lang.IllegalArgumentException: Cannot round NaN value.
        at ...

The parser never raises on bad input. Every block becomes either a
:class:`Report` (valid) or an :class:`InvalidReport` carrying the reasons it was
rejected. Duplicate detection is not done here: it needs the state of earlier
files and lives in :mod:`crashcat.ingest`.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Iterable, Iterator

from crashcat.frames import is_frame

REQUIRED_FIELDS = ("time", "release", "device", "crashed")
KNOWN_FIELDS = REQUIRED_FIELDS + ("user",)

# Any line that looks like an attempt at a report header starts a new block, so
# a malformed header can never be swallowed by the previous report.
_HEADER_LIKE = re.compile(r"^\s*=+\s*report\b", re.IGNORECASE)
_HEADER_STRICT = re.compile(r"^\s*===\s*report\b[ \t]*(.*?)[ \t]*===\s*$", re.IGNORECASE)
_FIELD = re.compile(r"^\s*([A-Za-z][\w-]*)\s*:\s?(.*)$")
_KNOWN_FIELD = re.compile(r"^\s*(time|release|device|crashed|user)\s*:", re.IGNORECASE)
_TIME = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?\s*(Z|[+-]\d{2}:?\d{2}|UTC)?$",
    re.IGNORECASE,
)


@dataclass
class Report:
    report_id: str
    time: str  # normalised to UTC, 'YYYY-MM-DDTHH:MM:SSZ'
    release: str
    device: str
    crashed: bool
    user: str | None
    trace_lines: list[str]
    extra_fields: dict[str, str] = field(default_factory=dict)  # header fields outside the spec

    @property
    def trace(self) -> str:
        return "\n".join(self.trace_lines)


@dataclass
class InvalidReport:
    report_id: str | None
    reasons: list[str]
    line_no: int


@dataclass
class _RawBlock:
    report_id: str | None
    header_ok: bool
    line_no: int
    lines: list[str] = field(default_factory=list)


def read_lines(path: str) -> Iterator[str]:
    """Yield the lines of a file without line terminators, tolerating any encoding damage."""
    with open(path, "r", encoding="utf-8", errors="replace", newline=None) as handle:
        first = True
        for line in handle:
            if first:
                line = line.lstrip("\ufeff")
                first = False
            yield line.rstrip("\r\n").replace("\x00", "")


def iter_blocks(lines: Iterable[str]) -> Iterator[_RawBlock]:
    """Split a stream of lines into raw report blocks.

    Besides header lines, a run of two or more known header fields (``time:``,
    ``release:``...) appearing after a block's header section is treated as the
    start of a new, headerless block: a report whose header line was lost must
    not be glued onto the previous report's stack trace.
    """
    block: _RawBlock | None = None
    in_header = False
    pending: tuple[int, str] | None = None  # a known-field line seen in a body

    for line_no, line in enumerate(lines, start=1):
        if _HEADER_LIKE.match(line):
            if pending is not None and block is not None:
                block.lines.append(pending[1])
                pending = None
            if block is not None:
                yield block
            strict = _HEADER_STRICT.match(line)
            report_id = strict.group(1).strip() if strict else None
            block = _RawBlock(report_id=report_id or None, header_ok=bool(strict), line_no=line_no)
            in_header = True
            continue
        if block is None:
            continue  # text before the first header is not a report
        if in_header:
            if line.strip() == "" or not _FIELD.match(line):
                in_header = False
            block.lines.append(line)
            continue
        if pending is not None:
            if _KNOWN_FIELD.match(line):
                yield block
                block = _RawBlock(report_id=None, header_ok=False, line_no=pending[0])
                block.lines.extend([pending[1], line])
                in_header = True
                pending = None
                continue
            block.lines.append(pending[1])
            pending = None
        if _KNOWN_FIELD.match(line):
            pending = (line_no, line)
            continue
        block.lines.append(line)

    if block is not None:
        if pending is not None:
            block.lines.append(pending[1])
        yield block


def parse_time(value: str) -> str | None:
    """Return the timestamp normalised to UTC ('...Z'), or None if it is not a real ISO-8601 time."""
    value = value.strip()
    if not _TIME.match(value):
        return None
    text = re.sub(r"\s*UTC$", "Z", value, flags=re.IGNORECASE).replace(" ", "T", 1)
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def has_stack_trace(body: list[str]) -> bool:
    """A stack trace is at least one recognisable frame, or at least two non-blank lines.

    A single line (an HTML error page, a bare message) is not a stack trace; a
    multi-line trace in a dialect we do not know is still accepted.
    """
    if any(is_frame(line) for line in body):
        return True
    return len(body) >= 2


def parse_block(block: _RawBlock) -> Report | InvalidReport:
    fields: dict[str, str] = {}
    index = 0
    lines = block.lines
    while index < len(lines) and lines[index].strip() == "":
        index += 1
    while index < len(lines) and lines[index].strip() != "":
        match = _FIELD.match(lines[index])
        if not match:
            break
        key = match.group(1).lower()
        fields.setdefault(key, match.group(2).strip())
        index += 1
    body = [line for line in lines[index:] if line.strip() != ""]

    reasons: list[str] = []
    if not block.header_ok:
        reasons.append("bad-header")
    elif not block.report_id:
        reasons.append("missing-id")
    for name in REQUIRED_FIELDS:
        if not fields.get(name):
            reasons.append(f"missing-{name}")
    time = None
    if fields.get("time"):
        time = parse_time(fields["time"])
        if time is None:
            reasons.append("bad-time")
    crashed_raw = fields.get("crashed", "").lower()
    if crashed_raw and crashed_raw not in ("yes", "no"):
        reasons.append("bad-crashed")
    if not body:
        reasons.append("missing-trace")
    elif not has_stack_trace(body):
        reasons.append("not-a-stack-trace")

    if reasons:
        return InvalidReport(report_id=block.report_id, reasons=reasons, line_no=block.line_no)
    return Report(
        report_id=block.report_id,
        time=time,
        release=fields["release"],
        device=fields["device"],
        crashed=crashed_raw == "yes",
        user=fields.get("user") or None,
        trace_lines=body,
        extra_fields={k: v for k, v in fields.items() if k not in KNOWN_FIELDS},
    )


def parse_lines(lines: Iterable[str]) -> Iterator[Report | InvalidReport]:
    for block in iter_blocks(lines):
        yield parse_block(block)


def parse_file(path: str) -> Iterator[Report | InvalidReport]:
    return parse_lines(read_lines(path))
