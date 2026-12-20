"""Builders for small synthetic report files used across tests."""

import os
import tempfile


def report_text(rid, exc, frames, time="2026-11-02T09:00:00Z", release="4.1.0", user="u_1",
                device="Pixel 8 (Android 15)", crashed="yes"):
    lines = [f"=== report {rid} ===", f"time: {time}", f"release: {release}"]
    if user is not None:
        lines.append(f"user: {user}")
    lines += [f"device: {device}", f"crashed: {crashed}", "", exc]
    lines += [f"\tat {frame}" for frame in frames]
    return "\n".join(lines) + "\n\n"


NAN = ("java.lang.IllegalArgumentException: Cannot round NaN value.",
       ["kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)",
        "com.example.insights.MoodChart.drawAverage(MoodChart.kt:102)",
        "com.example.insights.MoodChart.onDraw(MoodChart.kt:61)",
        "android.os.Looper.loop(Looper.java:289)"])
TIMEOUT = ("java.net.SocketTimeoutException: timeout",
           ["com.example.sync.SyncClient.push(SyncClient.kt:88)",
            "com.example.sync.SyncWorker.doWork(SyncWorker.kt:40)",
            "kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:102)"])


class TempDir:
    """A temporary directory with helpers to write files and get a state-db path."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = self._tmp.name

    def write(self, name, text):
        full = os.path.join(self.path, name)
        with open(full, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return full

    @property
    def db(self):
        return os.path.join(self.path, "state.sqlite")

    def cleanup(self):
        self._tmp.cleanup()
