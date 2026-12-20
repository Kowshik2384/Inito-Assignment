"""Normalisation of frames and messages, and app-vs-library frame detection.

Nothing here knows the name of any particular app. A frame is an *app* frame
unless it belongs to a well-known platform or library namespace; that keeps the
grouping independent of the app being analysed and of how many package
namespaces it uses.
"""

from __future__ import annotations

import re

from crashcat.frames import Frame

# Package-style prefixes (JVM, Kotlin, Android, .NET). Each ends with '.', and none is
# a bare top-level domain such as 'org.' or 'com.', which apps use too.
LIBRARY_PACKAGES = (
    "java.", "javax.", "jdk.", "sun.", "com.sun.", "kotlin.", "kotlinx.",
    "android.", "androidx.", "dalvik.", "libcore.", "com.android.", "org.apache.harmony.",
    "com.google.android.", "com.google.common.", "com.google.gson.", "com.google.firebase.",
    "com.google.protobuf.", "com.google.crypto.", "com.squareup.", "okhttp3.", "okio.",
    "retrofit2.", "io.reactivex.", "rx.", "org.json.", "org.apache.", "org.jetbrains.",
    "org.chromium.", "org.xmlpull.", "org.intellij.", "org.slf4j.", "org.reactivestreams.",
    "com.facebook.", "com.bumptech.glide.", "io.coil.", "coil.", "io.grpc.", "io.ktor.",
    "dagger.", "com.fasterxml.", "io.sentry.", "com.crashlytics.", "io.realm.",
    "net.sqlcipher.", "org.koin.", "timber.",
    "System.", "Microsoft.", "Mono.", "UnityEngine.", "Xamarin.",
)
# Path fragments and prefixes for file-based dialects (JavaScript, Python, Dart).
LIBRARY_PATH_PARTS = (
    "node_modules/", "webpack/", "site-packages/", "dist-packages/", "/lib/python",
    "package:flutter/", "package:flutter_test/",
)
LIBRARY_PATH_PREFIXES = ("internal/", "node:", "dart:", "<frozen", "<anonymous")
LIBRARY_PATH_EXACT = frozenset({"native", "<anonymous>", "<unknown>"})
# Binary images in Apple crash traces.
LIBRARY_IMAGES = frozenset({
    "UIKitCore", "UIKit", "CoreFoundation", "Foundation", "GraphicsServices", "QuartzCore",
    "CFNetwork", "libdyld.dylib", "dyld", "libsystem_kernel.dylib", "libsystem_c.dylib",
    "libsystem_pthread.dylib", "libobjc.A.dylib", "libdispatch.dylib", "libswiftCore.dylib",
    "SwiftUI", "CoreData", "WebKit", "JavaScriptCore", "AVFoundation",
})


def is_library_frame(frame: Frame) -> bool:
    namespace = frame.namespace
    if namespace in LIBRARY_IMAGES or namespace in LIBRARY_PATH_EXACT:
        return True
    if namespace.startswith(LIBRARY_PACKAGES):
        return True
    path = namespace.replace("\\", "/").lower()
    if "/" not in path and ":" not in path and not path.startswith("<"):
        return False  # a package-style name that is not a known library
    if path.startswith(LIBRARY_PATH_PREFIXES):
        return True
    return any(part in path for part in LIBRARY_PATH_PARTS)


def is_app_frame(frame: Frame) -> bool:
    return not is_library_frame(frame)


# --- frame normalisation ---------------------------------------------------------------

_ANON_INDEX = re.compile(r"\$\d+")                       # Foo$onClick$1 -> Foo$onClick$N
_KOTLIN_LAMBDA = re.compile(r"\$lambda[-$]?\d*")           # $lambda-1, $lambda$0
_R8_SYNTHETIC = re.compile(r"\$+(?:r8\$lambda|ExternalSynthetic)[\w$]*")
_JAVA_LAMBDA = re.compile(r"^lambda\$(.+?)\$\d+$")         # lambda$onCreate$0 -> onCreate
_ACCESS = re.compile(r"^access\$")
_DEFAULT = re.compile(r"\$default$")


def normalize_class(cls: str) -> str:
    cls = _R8_SYNTHETIC.sub("", cls)
    cls = _KOTLIN_LAMBDA.sub("$lambda", cls)
    return _ANON_INDEX.sub("$N", cls)


def normalize_method(method: str) -> str:
    java_lambda = _JAVA_LAMBDA.match(method)
    if java_lambda:
        method = java_lambda.group(1)
    method = _ACCESS.sub("", method)
    method = _DEFAULT.sub("", method)
    method = _KOTLIN_LAMBDA.sub("$lambda", method)
    return _ANON_INDEX.sub("$N", method)


def normalize_frame(frame: Frame) -> Frame:
    """Drop what changes between builds of the same code: lambda numbering, synthetic suffixes."""
    return Frame(namespace=frame.namespace, cls=normalize_class(frame.cls), method=normalize_method(frame.method))


# --- message normalisation -------------------------------------------------------------

_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_HEX = re.compile(r"\b0x[0-9a-fA-F]+\b|#0x[0-9a-fA-F]+|\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{8,}\b")
_URL = re.compile(r"\b(https?://[^\s?#'\"]+)(\?[^\s'\"]*)?")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_LONG_NUMBER = re.compile(r"(?<![\w.])\d{4,}(?![\w.])")
_NUMBER = re.compile(r"\d+")
_WORD = re.compile(r"[A-Za-z][A-Za-z_]+")
_PLACEHOLDER = re.compile(r"<(?:id|hex|s|n)>")


def display_message(message: str) -> str:
    """Light masking for titles: hide IDs and long numbers, keep codes such as 'HTTP 401'."""
    message = _UUID.sub("<id>", message)
    message = _HEX.sub("<hex>", message)
    message = _URL.sub(lambda m: m.group(1) + ("?..." if m.group(2) else ""), message)
    message = _LONG_NUMBER.sub("<n>", message)
    return message.strip()


def matching_template(message: str) -> str:
    """Heavy masking for comparing messages across releases: keep only the stable words."""
    message = _UUID.sub("<id>", message)
    message = _HEX.sub("<hex>", message)
    message = _URL.sub(lambda m: m.group(1), message)
    message = _QUOTED.sub("<s>", message)
    message = _NUMBER.sub("<n>", message)
    return message.strip()


def template_words(message: str) -> frozenset[str]:
    without_placeholders = _PLACEHOLDER.sub(" ", matching_template(message))
    return frozenset(word.lower() for word in _WORD.findall(without_placeholders))


def short_type(exc_type: str) -> str:
    """'java.lang.IllegalStateException' -> 'IllegalStateException'."""
    return exc_type.rsplit(".", 1)[-1]


def short_class(cls: str) -> str:
    """'com.example.feed.FeedAdapter' -> 'FeedAdapter'; 'src/app/view' -> 'view'."""
    return re.split(r"[./]", cls)[-1] if cls else cls
