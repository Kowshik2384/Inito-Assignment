"""Evidence that the grouping generalises and that no input can crash the program.

Metamorphic tests: transform the labelled sample in ways the brief says real
reports vary (line numbers, names, message values, wrapping, a different app),
re-run the full pipeline, and require exactly the same scores. Fuzz tests:
feed damaged files and require a clean result whose counts add up.
"""

import os
import random
import re
import unittest
import uuid

from crashcat.engine import Engine
from crashcat.evaluation import score
from crashcat.parser import Report, parse_file
from tests.helpers import TempDir

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "labelled-sample.txt")


def read_fixture():
    with open(FIXTURE, encoding="utf-8") as handle:
        return handle.read()


def split_blocks(text):
    return [b for b in re.split(r"(?m)^(?==== report)", text) if b.strip()]


def map_traces(text, transform):
    """Apply transform(trace_text, rng) to the trace part (after the first blank line) of every report."""
    rng = random.Random(7)
    out = []
    for block in split_blocks(text):
        head, sep, trace = block.partition("\n\n")
        out.append(head + sep + transform(trace, rng))
    return "".join(b if b.endswith("\n\n") else b + "\n" for b in out)


def scores_of(text):
    tmp = TempDir()
    try:
        path = tmp.write("labelled.txt", text)
        reports = [r for r in parse_file(path) if isinstance(r, Report)]
        engine = Engine(tmp.db)
        engine.ingest(path)
        issue_of = engine.store.issue_of_reports(r.report_id for r in reports)
        engine.close()
    finally:
        tmp.cleanup()
    result = score([issue_of[r.report_id] for r in reports], [r.extra_fields["issue_id"] for r in reports])
    return (round(result.pair_precision, 6), round(result.pair_recall, 6), result.clusters)


def shift_line_numbers(trace, rng):
    return re.sub(r":(\d+)\)", lambda m: f":{int(m.group(1)) + rng.randint(1, 40)})", trace)


def rename_namespace(new):
    return lambda trace, rng: trace.replace("com.driftwood.journal", new)


def rename_app_classes(trace, rng):
    """Consistently rename every app class (as a refactoring across the whole app would)."""
    return re.sub(r"(com\.driftwood\.journal\.(?:\w+\.)*)([A-Z]\w*)", lambda m: m.group(1) + "Renamed" + m.group(2)[::-1], trace)


def change_message_values(trace, rng):
    first, newline, rest = trace.partition("\n")
    first = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", lambda m: str(uuid.UUID(int=rng.getrandbits(128))), first)
    first = re.sub(r"\d+", lambda m: str(rng.randint(0, 10 ** len(m.group(0)))), first)
    return first + newline + rest


def wrap_in_execution_exception(trace, rng):
    return ("java.util.concurrent.ExecutionException: wrapped\n"
            "\tat java.util.concurrent.FutureTask.report(FutureTask.java:122)\n"
            "\tat java.util.concurrent.FutureTask.get(FutureTask.java:191)\n"
            "Caused by: " + trace)


class MetamorphicTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read_fixture()
        cls.baseline = scores_of(cls.text)

    def test_baseline(self):
        precision, recall, clusters = self.baseline
        self.assertGreaterEqual(precision, 0.99)
        self.assertGreaterEqual(recall, 0.97)

    def check(self, transform):
        self.assertEqual(scores_of(map_traces(self.text, transform)), self.baseline)

    def test_line_numbers_change(self):
        self.check(shift_line_numbers)

    def test_unseen_app_namespaces(self):
        for namespace in ("org.example.notes", "io.acme.diary", "app"):
            with self.subTest(namespace=namespace):
                self.check(rename_namespace(namespace))

    def test_app_classes_renamed(self):
        self.check(rename_app_classes)

    def test_message_values_change(self):
        self.check(change_message_values)

    def test_errors_wrapped_in_another_exception(self):
        self.check(wrap_in_execution_exception)


class FuzzTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.engine = Engine(self.tmp.db)
        self.rng = random.Random(1234)
        with open(FIXTURE, "rb") as handle:
            self.data = handle.read()

    def tearDown(self):
        self.engine.close()
        self.tmp.cleanup()

    def ingest_bytes(self, name, data):
        path = os.path.join(self.tmp.path, name)
        with open(path, "wb") as handle:
            handle.write(data)
        result = self.engine.ingest(path)
        self.assertEqual(result.added + result.duplicates + result.invalid, result.blocks)
        return result

    def test_random_truncation(self):
        for i in range(10):
            self.ingest_bytes(f"cut{i}.txt", self.data[: self.rng.randrange(len(self.data))])

    def test_random_byte_damage(self):
        for i in range(10):
            data = bytearray(self.data)
            for _ in range(200):
                data[self.rng.randrange(len(data))] = self.rng.randrange(256)
            self.ingest_bytes(f"damaged{i}.txt", bytes(data))

    def test_hostile_content(self):
        cases = {
            "binary.txt": bytes(self.rng.randrange(256) for _ in range(50_000)),
            "empty.txt": b"",
            "headers-only.txt": b"=== report r_1 ===\n" * 1000,
            "giant-line.txt": b"=== report r_x ===\ntime: 2026-11-02T00:00:00Z\nrelease: 1\ndevice: d\ncrashed: yes\n\n"
                              + b"E: " + b"x" * 5_000_000 + b"\n\tat a.B.c(B.kt:1)\n",
            "crlf-bom.txt": b"\xef\xbb\xbf" + self.data[:20_000].replace(b"\n", b"\r\n"),
            "nul.txt": self.data[:20_000].replace(b"\n", b"\n\x00"),
            "utf16.txt": self.data[:5_000].decode("utf-8").encode("utf-16"),
        }
        for name, data in cases.items():
            with self.subTest(name=name):
                self.ingest_bytes(name, data)

    def test_crlf_file_parses_like_lf(self):
        lf = self.ingest_bytes("lf.txt", self.data)
        crlf = Engine(os.path.join(self.tmp.path, "other.sqlite"))
        try:
            path = os.path.join(self.tmp.path, "crlf.txt")
            with open(path, "wb") as handle:
                handle.write(self.data.replace(b"\n", b"\r\n"))
            result = crlf.ingest(path)
        finally:
            crlf.close()
        self.assertEqual((result.added, result.duplicates, result.invalid), (lf.added, lf.duplicates, lf.invalid))


if __name__ == "__main__":
    unittest.main()
