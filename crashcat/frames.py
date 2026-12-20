"""Recognise and parse a single stack-frame line in several trace dialects.

Java/Kotlin is the primary format (the supplied dataset). The other dialects are
best-effort so that reports from apps written in other languages are still
accepted as having a stack trace and can be grouped by their frames.

Every parsed frame is reduced to three strings:

* ``namespace`` - what decides whether the frame belongs to a library
  (package-qualified class for JVM/.NET, file path for JS/Python/Dart,
  binary image for Apple traces);
* ``cls`` - the unit of code the frame lives in (class, or file/module);
* ``method`` - the function or method name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Frame:
    namespace: str
    cls: str
    method: str

    @property
    def symbol(self) -> str:
        return f"{self.cls}.{self.method}"


# at com.example.Foo.bar(Foo.kt:12)   /   at Ns.Class.Method(Type arg) in C:\x.cs:line 12
_JVM = re.compile(r"^\s*at\s+([\w$.<>\[\]`-]+?)\.([\w$<>`\[\]-]+)\((.*)\)(?:\s+in\s+.*)?\s*$")
# at fn (file.js:10:5)   /   at file.js:10:5   /   at async fn (file.js:1:2)
_JS_NAMED = re.compile(r"^\s*at\s+(?:async\s+)?(.+?)\s+\((.+?)(?::\d+){1,2}\)\s*$")
_JS_ANON = re.compile(r"^\s*at\s+(?:async\s+)?((?:[a-zA-Z]+:)?/?[^\s()]+?)(?::\d+){1,2}\s*$")
# fn@file.js:10:5 (Firefox / Safari)
_JS_AT = re.compile(r"^\s*([^\s@]*)@(.+?)(?::\d+){1,2}\s*$")
# File "app/models.py", line 12, in save
_PY = re.compile(r'^\s*File\s+"(.+?)",\s+line\s+\d+,\s+in\s+(\S+)\s*$')
# 3   MyApp   0x0000000100a1b2c3 -[Foo bar:] + 52     /   MyApp 0x... $s5MyApp3FooC3baryyF + 20
_APPLE = re.compile(r"^\s*\d+\s+(\S+)\s+0x[0-9a-fA-F]+\s+(.+?)(?:\s+\+\s+\d+)?\s*$")
# #0      Foo.bar (package:app/foo.dart:12:5)
_DART = re.compile(r"^\s*#\d+\s+(.+?)\s+\((.+?)(?::\d+){0,2}\)\s*$")
_OBJC = re.compile(r"^[-+]\[(\S+)\s+([^\]]+)\]$")


def _split_dotted(name: str) -> tuple[str, str]:
    if "." in name:
        cls, method = name.rsplit(".", 1)
        return cls, method
    return "", name


def parse_frame(line: str) -> Frame | None:
    """Parse one line as a stack frame, or return None if it is not one."""
    m = _JVM.match(line)
    if m:
        cls, method = m.group(1), m.group(2)
        return Frame(namespace=cls, cls=cls, method=method)
    m = _JS_NAMED.match(line)
    if m:
        cls, method = _split_dotted(m.group(1))
        path = m.group(2)
        return Frame(namespace=path, cls=cls or _module_of(path), method=method)
    m = _PY.match(line)
    if m:
        path = m.group(1)
        return Frame(namespace=path, cls=_module_of(path), method=m.group(2))
    m = _APPLE.match(line)
    if m:
        image, symbol = m.group(1), m.group(2).strip()
        objc = _OBJC.match(symbol)
        if objc:
            return Frame(namespace=image, cls=objc.group(1), method=objc.group(2))
        cls, method = _split_dotted(symbol)
        return Frame(namespace=image, cls=cls or image, method=method)
    m = _DART.match(line)
    if m:
        cls, method = _split_dotted(m.group(1))
        path = m.group(2)
        return Frame(namespace=path, cls=cls or _module_of(path), method=method)
    m = _JS_ANON.match(line)
    if m:
        path = m.group(1)
        return Frame(namespace=path, cls=_module_of(path), method="<anonymous>")
    m = _JS_AT.match(line)
    if m and ("/" in m.group(2) or "." in m.group(2)):
        path = m.group(2)
        return Frame(namespace=path, cls=_module_of(path), method=m.group(1) or "<anonymous>")
    return None


def is_frame(line: str) -> bool:
    return parse_frame(line) is not None


def _module_of(path: str) -> str:
    """'src/app/models.py' -> 'src/app/models' (file path without extension)."""
    path = path.replace("\\", "/")
    if "?" in path:
        path = path.split("?", 1)[0]
    stem, dot, ext = path.rpartition(".")
    if dot and "/" not in ext and len(ext) <= 5:
        return stem
    return path
