"""Cross-release identity on a synthetic app that shares nothing with the sample app."""

import os
import random
import re
import unittest

from crashcat.engine import Engine
from crashcat.issues import load_issues
from crashcat.matcher import Evidence, find_match
from tests.helpers import TempDir, report_text

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "labelled-sample.txt")

PAID = "java.lang.IllegalStateException: Order 3f2a9c1e-1111-2222-3333-444455556666 already paid"
PAID2 = "java.lang.IllegalStateException: Order 9b8e7d6c-1111-2222-3333-444455556666 already paid"
STORE_V1 = ["org.acme.shop.cart.CartStore.commit(CartStore.kt:40)",
            "org.acme.shop.cart.CheckoutViewModel$pay$1.invokeSuspend(CheckoutViewModel.kt:77)",
            "kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:102)"]
STORE_V2 = ["org.acme.shop.cart.CartRepository.persist(CartRepository.kt:52)",
            "org.acme.shop.cart.CheckoutViewModel$pay$2.invokeSuspend(CheckoutViewModel.kt:80)",
            "kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:110)"]
MERGE = ["org.acme.shop.sync.Syncer.merge(Syncer.kt:120)", "org.acme.shop.sync.Syncer.run(Syncer.kt:30)",
         "kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:102)"]


class EngineCase(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.engine = Engine(self.tmp.db)
        self.week = 0

    def tearDown(self):
        self.engine.close()
        self.tmp.cleanup()

    def ingest(self, *reports):
        self.week += 1
        return self.engine.ingest(self.tmp.write(f"w{self.week}.txt", "".join(reports)))

    def issue_count(self):
        return len(load_issues(self.engine.store))


def r(rid, exc, frames, release, day=2):
    return report_text(rid, exc, frames, release=release, time=f"2026-11-{day:02d}T10:00:00Z", user=f"u_{rid}")


class RenameAcrossReleasesTest(EngineCase):
    def test_renamed_class_and_method_in_new_release_keeps_the_issue(self):
        self.ingest(r("a1", PAID, STORE_V1, "1.0"), r("a2", PAID2, STORE_V1, "1.0"))
        result = self.ingest(r("b1", PAID2, STORE_V2, "1.1", day=9))
        self.assertEqual(result.new_issue_ids, [])
        self.assertEqual([rule for _, _, rule in result.matched], ["same-type-rename"])
        [view] = load_issues(self.engine.store)
        self.assertEqual((view.id, view.status, view.reports), (1, "ongoing", 3))

    def test_successive_renames_keep_one_id(self):
        v3 = [f.replace("CartRepository.persist", "OrderRepository.save") for f in STORE_V2]
        self.ingest(r("a1", PAID, STORE_V1, "1.0"))
        self.ingest(r("b1", PAID, STORE_V2, "1.1", day=9))
        self.ingest(r("c1", PAID, v3, "1.2", day=16))
        self.assertEqual([v.id for v in load_issues(self.engine.store)], [1])

    def test_rename_inside_one_file_spanning_two_releases(self):
        self.ingest(r("a1", PAID, STORE_V1, "1.0"), r("b1", PAID, STORE_V2, "1.1", day=5))
        self.assertEqual(self.issue_count(), 1)

    def test_exception_type_change_through_identical_frames(self):
        self.ingest(r("a1", "java.lang.NullPointerException", MERGE, "1.0"))
        result = self.ingest(r("b1", "java.lang.IllegalArgumentException: Required value was null.", MERGE, "1.1", day=9))
        self.assertEqual([rule for _, _, rule in result.matched], ["type-change"])
        self.assertEqual(self.issue_count(), 1)


class NoFalseMergeTest(EngineCase):
    def test_variants_seen_in_the_same_release_are_different_code(self):
        self.ingest(r("a1", PAID, STORE_V1, "1.0"), r("b1", PAID, STORE_V2, "1.0"))
        self.assertEqual(self.issue_count(), 2)

    def test_coexistence_is_checked_against_every_release_seen(self):
        self.ingest(r("a1", PAID, STORE_V1, "1.0"), r("a2", PAID, STORE_V1, "1.1", day=9))
        self.ingest(r("b1", PAID, STORE_V2, "1.1", day=10))  # old variant also seen in 1.1
        self.assertEqual(self.issue_count(), 2)

    def test_same_message_in_unrelated_code_is_a_different_bug(self):
        font = "android.content.res.Resources$NotFoundException: Font resource ID #0x7f090003 could not be retrieved."
        self.ingest(r("a1", font, ["org.acme.shop.ui.Typography.load(Typography.kt:36)",
                                   "org.acme.shop.MainActivity.onCreate(MainActivity.kt:51)"], "1.0"))
        self.ingest(r("b1", font, ["org.acme.shop.export.PdfExporter.loadFonts(PdfExporter.kt:20)",
                                   "org.acme.shop.export.ExportViewModel$run$1.invokeSuspend(ExportViewModel.kt:9)"], "1.1", day=9))
        self.assertEqual(self.issue_count(), 2)

    def test_different_message_is_not_a_rename(self):
        self.ingest(r("a1", PAID, STORE_V1, "1.0"))
        self.ingest(r("b1", "java.lang.IllegalStateException: Cart is locked by another device", STORE_V2, "1.1", day=9))
        self.assertEqual(self.issue_count(), 2)

    def test_type_change_needs_at_least_two_identical_frames(self):
        one = ["org.acme.shop.MainActivity.onCreate(MainActivity.kt:10)", "android.app.Activity.performCreate(Activity.java:1)"]
        self.ingest(r("a1", "java.lang.NullPointerException", one, "1.0"))
        self.ingest(r("b1", "java.lang.IllegalStateException: not ready", one, "1.1", day=9))
        self.assertEqual(self.issue_count(), 2)

    def test_library_only_stacks_are_never_matched_across_releases(self):
        frames = ["androidx.recyclerview.widget.RecyclerView$Recycler.validateViewHolder(RecyclerView.java:6156)"]
        other = ["androidx.recyclerview.widget.GapWorker.prefetch(GapWorker.java:10)"]
        self.ingest(r("a1", "java.lang.IndexOutOfBoundsException: Inconsistency detected", frames, "1.0"))
        self.ingest(r("b1", "java.lang.IndexOutOfBoundsException: Inconsistency detected", other, "1.1", day=9))
        self.assertEqual(self.issue_count(), 2)


class AmbiguityTest(unittest.TestCase):
    def test_two_equally_good_candidates_create_a_new_issue(self):
        new = Evidence("k", "E", ("a.B.m", "a.C.n"), frozenset({"boom"}), True)
        known = [(1, Evidence("k1", "E", ("a.B.m",), frozenset({"boom"}), True)),
                 (2, Evidence("k2", "E", ("a.C.n",), frozenset({"boom"}), True))]
        self.assertIsNone(find_match(new, {"2.0"}, known, {1: {"1.0"}, 2: {"1.0"}}))

    def test_clear_winner_is_chosen(self):
        new = Evidence("k", "E", ("a.B.m", "a.C.n"), frozenset({"boom"}), True)
        known = [(1, Evidence("k1", "E", ("a.B.m", "a.C.n"), frozenset({"boom"}), True)),
                 (2, Evidence("k2", "E", ("a.C.n",), frozenset({"other", "words"}), True))]
        match = find_match(new, {"2.0"}, known, {1: {"1.0"}, 2: {"1.0"}})
        self.assertEqual((match.issue_id, match.rule), (1, "same-type-rename"))


def blocks_of(path):
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    return [b for b in re.split(r"(?m)^(?==== report)", text) if b.strip()]


class DeterminismTest(unittest.TestCase):
    def test_shuffled_report_order_gives_identical_issues(self):
        blocks = blocks_of(FIXTURE)
        results = []
        for seed in (None, 1, 2):
            order = list(blocks)
            if seed is not None:
                random.Random(seed).shuffle(order)
            tmp = TempDir()
            try:
                engine = Engine(tmp.db)
                engine.ingest(tmp.write("w1.txt", "".join(b if b.endswith("\n\n") else b + "\n" for b in order)))
                rows = engine.store.conn.execute(
                    "SELECT r.report_id, i.id, i.title FROM reports r JOIN issues i ON i.id = r.issue_id ORDER BY 1"
                ).fetchall()
                engine.close()
            finally:
                tmp.cleanup()
            results.append(rows)
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])


if __name__ == "__main__":
    unittest.main()
