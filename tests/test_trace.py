import unittest

from crashcat.frames import Frame, parse_frame
from crashcat.normalize import (
    display_message,
    is_app_frame,
    matching_template,
    normalize_frame,
    template_words,
)
from crashcat.trace import parse_trace, split_exception_line


def lines(text):
    return [line for line in text.strip("\n").split("\n") if line.strip()]


WRAPPED = lines("""
java.lang.RuntimeException: Sync failed for 30 entries
\tat com.example.sync.SyncWorker.doWork(SyncWorker.kt:44)
\tat kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:102)
Caused by: java.io.IOException: unexpected end of stream on https://api.example.com/v2/entries?n=30
\tat okhttp3.internal.http1.Http1ExchangeCodec.readResponseHeaders(Http1ExchangeCodec.kt:210)
\tat com.example.sync.SyncApi.pushEntries(SyncApi.kt:63)
\t... 8 more
Caused by: java.net.SocketTimeoutException: timeout
\tat okio.SocketAsyncTimeout.newTimeoutException(JvmOkio.kt:147)
\t... 20 more
""")

SUPPRESSED = lines("""
java.util.zip.ZipException: invalid entry compressed size (expected 42085 but got 41721 bytes)
\tat java.util.zip.ZipInputStream.readEnd(ZipInputStream.java:409)
\tat com.example.backup.BackupImporter.readEntry(BackupImporter.kt:81)
\tSuppressed: java.io.IOException: write failed: ENOSPC (No space left on device)
\t\tat libcore.io.IoBridge.write(IoBridge.java:651)
\t\tCaused by: android.system.ErrnoException: write failed: ENOSPC
\t\t\tat libcore.io.Linux.writeBytes(Native Method)
\t\t... 7 more
\tat com.example.backup.ImportActivity.onCreate(ImportActivity.kt:20)
""")


class ParseFrameTest(unittest.TestCase):
    def test_jvm_frames(self):
        self.assertEqual(
            parse_frame("\tat com.example.MoodChart.drawAverage(MoodChart.kt:102)"),
            Frame("com.example.MoodChart", "com.example.MoodChart", "drawAverage"),
        )
        self.assertEqual(parse_frame("\tat java.io.FileInputStream.<init>(FileInputStream.java:146)").method, "<init>")
        self.assertEqual(parse_frame("\tat java.lang.reflect.Method.invoke(Native Method)").method, "invoke")

    def test_other_dialects(self):
        self.assertEqual(parse_frame("    at render (src/app/view.js:10:5)").method, "render")
        self.assertEqual(parse_frame("    at Object.handler (/srv/app/routes.js:3:9)").cls, "Object")
        self.assertEqual(parse_frame('  File "app/models.py", line 12, in save'), Frame("app/models.py", "app/models", "save"))
        self.assertEqual(parse_frame("3   MyApp   0x0000000100a1b2c3 -[FeedController reload:] + 52").cls, "FeedController")
        self.assertEqual(parse_frame("#0      FeedView.build (package:myapp/feed.dart:12:5)").method, "build")
        self.assertEqual(parse_frame("render@https://cdn.example.com/app.js:10:5").method, "render")

    def test_non_frames(self):
        for line in ("java.lang.NullPointerException", "Caused by: x", "\t... 7 more", '{"error":"internal"}', ""):
            with self.subTest(line=line):
                self.assertIsNone(parse_frame(line))


class ParseTraceTest(unittest.TestCase):
    def test_caused_by_chain_outermost_first_and_root_is_innermost(self):
        trace = parse_trace(WRAPPED)
        self.assertEqual(
            [s.type for s in trace.chain],
            ["java.lang.RuntimeException", "java.io.IOException", "java.net.SocketTimeoutException"],
        )
        self.assertEqual(trace.root.type, "java.net.SocketTimeoutException")
        self.assertEqual(trace.root.message, "timeout")
        self.assertEqual(len(trace.chain[1].frames), 2)  # '... 8 more' is not a frame

    def test_suppressed_blocks_are_excluded(self):
        trace = parse_trace(SUPPRESSED)
        self.assertEqual([s.type for s in trace.chain], ["java.util.zip.ZipException"])
        self.assertEqual(
            [f.method for f in trace.root.frames],
            ["readEnd", "readEntry", "onCreate"],
        )

    def test_multiline_message(self):
        trace = parse_trace([
            "com.example.net.ApiException: HTTP 500 for GET https://api.example.com/v2/entries",
            '{"error":"internal","request_id":"0be0dc85"}',
            "\tat com.example.net.ApiClient.check(ApiClient.kt:71)",
        ])
        self.assertEqual(trace.root.message, "HTTP 500 for GET https://api.example.com/v2/entries")
        self.assertEqual(trace.root.extra_message_lines, ['{"error":"internal","request_id":"0be0dc85"}'])
        self.assertEqual(len(trace.root.frames), 1)

    def test_exception_without_message_and_thread_prefix(self):
        self.assertEqual(split_exception_line("java.lang.NullPointerException"), ("java.lang.NullPointerException", ""))
        self.assertEqual(
            split_exception_line('Exception in thread "main" java.lang.IllegalStateException: boom'),
            ("java.lang.IllegalStateException", "boom"),
        )

    def test_python_traceback_root_is_first_printed(self):
        trace = parse_trace(lines("""
Traceback (most recent call last):
  File "app/db.py", line 10, in connect
    sock.connect()
ConnectionRefusedError: [Errno 111] Connection refused

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "app/views.py", line 5, in index
    db.connect()
  File "app/db.py", line 12, in connect
    raise DatabaseError("down") from exc
app.db.DatabaseError: down
"""))
        self.assertEqual([s.type for s in trace.chain], ["app.db.DatabaseError", "ConnectionRefusedError"])
        self.assertEqual([f.method for f in trace.top.frames], ["connect", "index"])  # innermost first

    def test_garbage_never_raises(self):
        for garbage in ([], ["\x00\x01"], ["Caused by:"], ["\tat"], ["Suppressed:"] * 3):
            with self.subTest(garbage=garbage):
                self.assertTrue(parse_trace(garbage).chain)


class NormalizeTest(unittest.TestCase):
    def test_lambda_and_synthetic_names(self):
        frame = normalize_frame(Frame("a", "com.example.EditorViewModel$onTextChanged$1", "invokeSuspend"))
        self.assertEqual(frame.cls, "com.example.EditorViewModel$onTextChanged$N")
        self.assertEqual(normalize_frame(Frame("a", "com.example.Foo", "lambda$onCreate$0")).method, "onCreate")
        self.assertEqual(normalize_frame(Frame("a", "com.example.Foo", "load$default")).method, "load")
        self.assertEqual(normalize_frame(Frame("a", "com.example.Foo$$ExternalSyntheticLambda0", "run")).cls, "com.example.Foo")

    def test_app_detection_does_not_depend_on_app_name(self):
        for ns in ("com.driftwood.journal.Feed", "org.example.notes.Feed", "app.Feed", "io.acme.Feed",
                   "com.acme.nativebridge.Bridge", "src/internal/feed"):
            with self.subTest(ns=ns):
                self.assertTrue(is_app_frame(Frame(ns, ns, "m")))
        for ns in ("java.lang.String", "androidx.recyclerview.widget.RecyclerView", "kotlinx.coroutines.Job",
                   "com.squareup.moshi.JsonAdapter", "okhttp3.Call", "node_modules/react/index.js",
                   "/usr/lib/python3.11/site-packages/requests/api.py", "UIKitCore", "native"):
            with self.subTest(ns=ns):
                self.assertFalse(is_app_frame(Frame(ns, ns, "m")))

    def test_display_message_keeps_codes_and_hides_ids(self):
        self.assertEqual(
            display_message("HTTP 401 for GET https://api.example.com/v2/me?token=abc"),
            "HTTP 401 for GET https://api.example.com/v2/me?...",
        )
        self.assertEqual(display_message("Draft 09a9025e-6c10-2eb0-8758-9da865c6beb5 already committed"),
                         "Draft <id> already committed")
        self.assertEqual(display_message("database is locked (code 5 SQLITE_BUSY)"), "database is locked (code 5 SQLITE_BUSY)")
        self.assertEqual(display_message("Failed to allocate a 41551771 byte allocation"), "Failed to allocate a <n> byte allocation")

    def test_matching_template_masks_dynamic_values(self):
        self.assertEqual(
            matching_template("Text '2026-11-15T13:03:20' could not be parsed at index 19"),
            "Text <s> could not be parsed at index <n>",
        )
        self.assertEqual(
            template_words("Draft 09a9025e-6c10-2eb0-8758-9da865c6beb5 already committed"),
            frozenset({"draft", "already", "committed"}),
        )


if __name__ == "__main__":
    unittest.main()
