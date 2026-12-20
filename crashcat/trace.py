"""Turn the lines of a stack trace into an exception chain.

A JVM trace is a main exception followed by ``Caused by:`` segments, each with
its own frames::

    java.lang.RuntimeException: Sync failed            <- outermost (wrapper)
        at ...
    Caused by: java.net.SocketTimeoutException: timeout <- innermost (root cause)
        at ...
        ... 12 more

``Suppressed:`` blocks (and anything nested under them) describe secondary
errors and are kept out of the chain. Python tracebacks print the chain the
other way round; they are re-ordered so that :attr:`Trace.chain` is always
outermost first and :attr:`Trace.root` is always the root cause.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from crashcat.frames import Frame, parse_frame

_MORE = re.compile(r"^\s*\.\.\.\s*\d+\s+(more|common frames omitted)\s*$")
_CAUSED_BY = re.compile(r"^\s*Caused by:\s*(.*)$")
_SUPPRESSED = re.compile(r"^\s*Suppressed:\s*(.*)$")
_THREAD_PREFIX = re.compile(r'^Exception in thread "[^"]*"\s+')
_TYPE = re.compile(r"^([A-Za-z_$][\w$.]*(?:\[[\w$.]+\])?)(?=:|\s|$)")
_PY_TRACEBACK = "Traceback (most recent call last):"
_PY_CHAIN_SEPARATORS = (
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
)


@dataclass
class Segment:
    """One exception in a chain: its type, message and frames."""

    type: str
    message: str  # first line of the message, without the type
    extra_message_lines: list[str] = field(default_factory=list)
    frames: list[Frame] = field(default_factory=list)


@dataclass
class Trace:
    chain: list[Segment]  # outermost first

    @property
    def root(self) -> Segment:
        return self.chain[-1]

    @property
    def top(self) -> Segment:
        return self.chain[0]


def split_exception_line(text: str) -> tuple[str, str]:
    """'java.io.IOException: closed' -> ('java.io.IOException', 'closed')."""
    text = _THREAD_PREFIX.sub("", text.strip())
    match = _TYPE.match(text)
    if not match:
        return "<unknown>", text
    exc_type = match.group(1)
    rest = text[match.end():]
    if rest.startswith(":"):
        rest = rest[1:]
    return exc_type, rest.strip()


def parse_trace(lines: list[str]) -> Trace:
    """Parse trace lines into a chain. Never raises; unknown lines are ignored."""
    if any(line.strip() == _PY_TRACEBACK for line in lines):
        chain = _parse_python(lines)
    else:
        chain = _parse_chained(lines)
    if not chain:
        chain = [Segment(type="<unknown>", message="")]
    return Trace(chain=chain)


def _parse_chained(lines: list[str]) -> list[Segment]:
    chain: list[Segment] = []
    current: Segment | None = None
    suppressed_indent: int | None = None  # inside a Suppressed: block indented this much

    for line in lines:
        indent = len(line) - len(line.lstrip())
        if suppressed_indent is not None and indent <= suppressed_indent and not _SUPPRESSED.match(line):
            suppressed_indent = None
        if _SUPPRESSED.match(line):
            suppressed_indent = indent if suppressed_indent is None else min(indent, suppressed_indent)
            continue
        if suppressed_indent is not None:
            continue
        if _MORE.match(line):
            continue
        frame = parse_frame(line)
        if frame is not None:
            if current is None:
                current = Segment(type="<unknown>", message="")
                chain.append(current)
            current.frames.append(frame)
            continue
        caused = _CAUSED_BY.match(line)
        if caused:
            exc_type, message = split_exception_line(caused.group(1))
            current = Segment(type=exc_type, message=message)
            chain.append(current)
            continue
        if current is None:
            exc_type, message = split_exception_line(line)
            current = Segment(type=exc_type, message=message)
            chain.append(current)
        elif not current.frames:
            current.extra_message_lines.append(line.strip())
        # Non-frame lines after frames (source snippets, noise) are ignored.
    return chain


def _parse_python(lines: list[str]) -> list[Segment]:
    """Python prints the root cause first and each exception line after its frames."""
    printed: list[Segment] = []
    frames: list[Frame] = []
    for line in lines:
        stripped = line.strip()
        if stripped == _PY_TRACEBACK or stripped in _PY_CHAIN_SEPARATORS:
            frames = []
            continue
        frame = parse_frame(line)
        if frame is not None:
            frames.append(frame)
            continue
        if line[:1].isspace() or not stripped:
            continue  # source line shown under a frame
        exc_type, message = split_exception_line(stripped)
        # Python lists frames outermost call first; store innermost first like the JVM.
        printed.append(Segment(type=exc_type, message=message, frames=list(reversed(frames))))
        frames = []
    return list(reversed(printed))  # outermost (last printed) first
