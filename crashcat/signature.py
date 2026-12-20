"""The grouping signature of a report.

Two reports belong to the same issue when they fail with the same root-cause
exception type and pass through the same *classes* of app code, in the same
order, near the top of the stack:

    key = root exception type + ordered unique classes of the first 6 app frames

Classes rather than methods, because one bug often fails in different methods
of the same class (an OutOfMemoryError allocates in readAll(), decode() or
scale(); a locked database is hit from insert() or update(); a method gets
extracted from another). Six frames rather than one or two, because different
bugs often share the top of the stack and differ only in the caller (the same
lateinit getter used from two fragments, one API helper failing for two
endpoints). See DESIGN.md for the measurements behind both choices.

Line numbers, messages and library frames are deliberately not part of the key:
they change between releases and between reports of the same bug.
"""

from __future__ import annotations

from dataclasses import dataclass

from crashcat.frames import Frame
from crashcat.normalize import (
    display_message,
    is_app_frame,
    normalize_frame,
    short_class,
    short_type,
    template_words,
)
from crashcat.trace import Trace, parse_trace

FRAME_WINDOW = 6       # app frames considered from the top of the root cause
FALLBACK_FRAMES = 3    # library frames used when a trace has no app frames at all


@dataclass(frozen=True)
class Signature:
    key: str
    root_type: str
    classes: tuple[str, ...]
    frames: tuple[str, ...]          # method-level symbols of the window, top first
    message: str                     # root-cause message, lightly masked for display
    words: frozenset[str]            # stable words of the root-cause message
    top_frame: str | None            # 'Class.method' of the first frame of the window
    has_app_frames: bool

    def title(self, width: int = 70) -> str:
        where = f" in {self.top_frame}" if self.top_frame else ""
        text = f"{short_type(self.root_type)}{where}"
        if self.message:
            message = self.message if len(self.message) <= width else self.message[: width - 3] + "..."
            text += f": {message}"
        return text


def _window(trace: Trace) -> tuple[list[Frame], bool]:
    """App frames of the innermost exception that has any; else the top library frames."""
    for segment in reversed(trace.chain):
        app = [normalize_frame(f) for f in segment.frames if is_app_frame(f)]
        if app:
            return app[:FRAME_WINDOW], True
    for segment in reversed(trace.chain):
        if segment.frames:
            return [normalize_frame(f) for f in segment.frames[:FALLBACK_FRAMES]], False
    return [], False


def _ordered_unique(items) -> tuple[str, ...]:
    seen: list[str] = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return tuple(seen)


def signature_of(trace_lines: list[str]) -> Signature:
    trace = parse_trace(trace_lines)
    root = trace.root
    frames, has_app = _window(trace)
    classes = _ordered_unique(f.cls for f in frames)
    words = template_words(root.message)
    if classes:
        key = f"{root.type}|{'>'.join(classes)}"
    else:  # a trace without any parseable frame: fall back to the message wording
        key = f"{root.type}|~{' '.join(sorted(words))}"
    top = frames[0] if frames else None
    return Signature(
        key=key,
        root_type=root.type,
        classes=classes,
        frames=tuple(f.symbol for f in frames),
        message=display_message(root.message),
        words=words,
        top_frame=f"{short_class(top.cls)}.{top.method}" if top else None,
        has_app_frames=has_app,
    )
