import unittest

from crashcat.parser import InvalidReport, Report, parse_lines, parse_time

TRACE = [
    "java.lang.IllegalArgumentException: Cannot round NaN value.",
    "\tat com.example.MoodChart.drawAverage(MoodChart.kt:102)",
    "\tat android.os.Looper.loop(Looper.java:289)",
]


def report(rid="r_1", header=None, fields=None, trace=None):
    """Build the text lines of one report; fields=None means a complete valid header."""
    if fields is None:
        fields = {
            "time": "2026-11-02T09:23:00Z",
            "release": "4.1.0",
            "user": "u_1",
            "device": "Pixel 8 (Android 15)",
            "crashed": "yes",
        }
    lines = [header if header is not None else f"=== report {rid} ==="]
    lines += [f"{k}: {v}" for k, v in fields.items()]
    lines.append("")
    lines += TRACE if trace is None else trace
    lines.append("")
    return lines


def parse(lines):
    return list(parse_lines(lines))


def without(key):
    fields = {
        "time": "2026-11-02T09:23:00Z",
        "release": "4.1.0",
        "user": "u_1",
        "device": "Pixel 8",
        "crashed": "no",
    }
    del fields[key]
    return fields


class ValidReportTest(unittest.TestCase):
    def test_complete_report_is_parsed(self):
        [r] = parse(report())
        self.assertIsInstance(r, Report)
        self.assertEqual(r.report_id, "r_1")
        self.assertEqual(r.time, "2026-11-02T09:23:00Z")
        self.assertEqual(r.release, "4.1.0")
        self.assertEqual(r.user, "u_1")
        self.assertTrue(r.crashed)
        self.assertEqual(r.trace_lines, TRACE)

    def test_user_is_optional_and_empty_user_is_anonymous(self):
        [a, b] = parse(report("r_1", fields=without("user")) + report("r_2", fields={**without("user"), "user": ""}))
        self.assertIsInstance(a, Report)
        self.assertIsNone(a.user)
        self.assertIsNone(b.user)

    def test_crashed_no_means_caught(self):
        [r] = parse(report(fields=without("user")))
        self.assertFalse(r.crashed)

    def test_crashed_is_case_insensitive(self):
        [r] = parse(report(fields={**without("crashed"), "crashed": "YES"}))
        self.assertTrue(r.crashed)

    def test_unknown_header_fields_are_ignored(self):
        [r] = parse(report(fields={**without("user"), "issue_id": "issue-08"}))
        self.assertIsInstance(r, Report)

    def test_header_keys_are_case_insensitive(self):
        [r] = parse(report(fields={"Time": "2026-11-02T09:23:00Z", "RELEASE": "4.1.0", "Device": "x", "Crashed": "no"}))
        self.assertIsInstance(r, Report)

    def test_text_before_first_header_is_ignored(self):
        self.assertEqual(len(parse(["garbage", "more garbage"] + report())), 1)

    def test_crlf_and_trailing_whitespace_in_header(self):
        [r] = parse(["=== report r_9 ===  "] + report()[1:])
        self.assertEqual(r.report_id, "r_9")


class InvalidReportTest(unittest.TestCase):
    def assertInvalid(self, lines, reason):
        results = parse(lines)
        self.assertEqual(len(results), 1, results)
        self.assertIsInstance(results[0], InvalidReport)
        self.assertIn(reason, results[0].reasons)

    def test_each_required_field_is_required(self):
        for key in ("time", "release", "device", "crashed"):
            with self.subTest(key=key):
                self.assertInvalid(report(fields=without(key)), f"missing-{key}")

    def test_empty_required_value_counts_as_missing(self):
        self.assertInvalid(report(fields={**without("release"), "release": ""}), "missing-release")

    def test_missing_and_blank_report_id(self):
        self.assertInvalid(report(header="=== report ==="), "missing-id")
        self.assertInvalid(report(header="=== report  ==="), "missing-id")

    def test_unparseable_times(self):
        for value in ("yesterday", "2026-13-45T99:00:00Z", "2026-11-02T", "2026-11-0", "99", "2026-11-02"):
            with self.subTest(value=value):
                self.assertInvalid(report(fields={**without("time"), "time": value}), "bad-time")

    def test_crashed_must_be_yes_or_no(self):
        for value in ("maybe", "true", "1"):
            with self.subTest(value=value):
                self.assertInvalid(report(fields={**without("crashed"), "crashed": value}), "bad-crashed")

    def test_missing_trace(self):
        self.assertInvalid(report(trace=[]), "missing-trace")

    def test_single_line_body_is_not_a_stack_trace(self):
        self.assertInvalid(report(trace=["<html><body><h1>502 Bad Gateway</h1></body></html>"]), "not-a-stack-trace")
        self.assertInvalid(report(trace=["java.io.IOException: closed"]), "not-a-stack-trace")

    def test_truncated_header_line(self):
        lines = ["=== report r_1 ===", "time: 2026-11-06T17:48:15Z", "release: 4.1.0", "user: u_1", "de", ""]
        self.assertInvalid(lines, "missing-device")

    def test_report_truncated_at_end_of_file(self):
        lines = report("r_1") + ["=== report r_2 ===", "time: 2026-11-02T09:23:00Z", "release: 4.1"]
        first, second = parse(lines)
        self.assertIsInstance(first, Report)
        self.assertIsInstance(second, InvalidReport)


class BlockSplittingTest(unittest.TestCase):
    def test_malformed_header_is_not_absorbed_into_previous_report(self):
        for header in ("=== report ===", "== report r_2 ==", "=== report r_2", "=== REPORT r_2 ==="):
            with self.subTest(header=header):
                first, second = parse(report("r_1") + report(header=header))
                self.assertIsInstance(first, Report)
                self.assertEqual(first.trace_lines, TRACE)
                if header == "=== REPORT r_2 ===":
                    self.assertIsInstance(second, Report)
                else:
                    self.assertIsInstance(second, InvalidReport)

    def test_headerless_report_starts_a_new_invalid_block(self):
        lines = report("r_1") + report("r_x")[1:]  # second report lost its header line
        first, second = parse(lines)
        self.assertIsInstance(first, Report)
        self.assertEqual(first.trace_lines, TRACE)
        self.assertIsInstance(second, InvalidReport)
        self.assertIn("bad-header", second.reasons)

    def test_multiline_message_stays_in_trace(self):
        trace = [
            "com.example.ApiException: HTTP 500 for GET https://api.example.com/v2/entries",
            '{"error":"internal","request_id":"abc"}',
            "\tat com.example.ApiClient.check(ApiClient.kt:71)",
        ]
        [r] = parse(report(trace=trace))
        self.assertEqual(r.trace_lines, trace)

    def test_unfamiliar_multiline_trace_is_accepted(self):
        trace = ["SomethingWentWrong in module X", "  frame one", "  frame two"]
        [r] = parse(report(trace=trace))
        self.assertIsInstance(r, Report)

    def test_other_dialect_frames_count_as_stack_trace(self):
        for trace in (
            ["TypeError: x is undefined", "    at render (src/app/view.js:10:5)"],
            ["Traceback (most recent call last):", '  File "app/models.py", line 12, in save'],
        ):
            with self.subTest(trace=trace[1]):
                [r] = parse(report(trace=trace))
                self.assertIsInstance(r, Report)


class ParseTimeTest(unittest.TestCase):
    def test_variants_are_normalised_to_utc(self):
        self.assertEqual(parse_time("2026-11-02T09:23:00Z"), "2026-11-02T09:23:00Z")
        self.assertEqual(parse_time("2026-11-02T09:23:00.123Z"), "2026-11-02T09:23:00Z")
        self.assertEqual(parse_time("2026-11-02 09:23:00"), "2026-11-02T09:23:00Z")
        self.assertEqual(parse_time("2026-11-02T11:23:00+02:00"), "2026-11-02T09:23:00Z")


if __name__ == "__main__":
    unittest.main()
