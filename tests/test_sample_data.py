"""Regression test on the four supplied weekly files (skipped when they are not present).

Set CRASHCAT_DATA to the folder holding reports-week1.txt ... reports-week4.txt, or
keep the dataset at sample-data/crash-report-categoriser/data/.
"""

import os
import time
import unittest

from crashcat.engine import Engine
from crashcat.issues import load_issues
from tests.helpers import TempDir

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("CRASHCAT_DATA", os.path.join(ROOT, "sample-data", "crash-report-categoriser", "data"))
WEEKS = [os.path.join(DATA, f"reports-week{n}.txt") for n in range(1, 5)]


@unittest.skipUnless(all(os.path.isfile(p) for p in WEEKS), "weekly sample files not found")
class SampleDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TempDir()
        engine = Engine(cls.tmp.db)
        start = time.perf_counter()
        cls.results, cls.snapshots = [], []
        for path in WEEKS:
            cls.results.append(engine.ingest(path))
            cls.snapshots.append({v.title: v for v in load_issues(engine.store)})
        cls.seconds = time.perf_counter() - start
        cls.final = load_issues(engine.store)
        engine.close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def issue(self, week, fragment):
        [view] = [v for title, v in self.snapshots[week - 1].items() if fragment in title]
        return view

    def timeline(self, fragment):
        return [self.issue(w, fragment).status if any(fragment in t for t in self.snapshots[w - 1]) else None
                for w in range(1, 5)]

    def test_file_summaries(self):
        self.assertEqual(
            [(r.added, r.duplicates, r.invalid) for r in self.results],
            [(5525, 54, 19), (6275, 71, 19), (6272, 52, 19), (6338, 76, 19)],
        )
        self.assertEqual([r.blocks for r in self.results], [5598, 6365, 6343, 6433])

    def test_issue_count_and_merges(self):
        self.assertEqual(len(self.final), 42)
        merged = sorted(rule for r in self.results for _, _, rule in r.matched)
        self.assertEqual(merged, ["same-type-rename", "type-change"])

    def test_status_timelines(self):
        self.assertEqual(self.timeline("ThemeManager.apply"), ["new", "quiet", "back", "ongoing"])
        self.assertEqual(self.timeline("ExifReader.readOrientation"), ["new", "ongoing", "ongoing", "ongoing"])
        # DraftStore was renamed DraftRepository in 4.3.0: the issue lives on with the same ID.
        self.assertEqual(self.timeline("DraftStore.autosave"), ["new", "ongoing", "ongoing", "ongoing"])
        self.assertEqual(len({self.issue(w, "DraftStore.autosave").id for w in range(1, 5)}), 1)
        self.assertEqual(self.timeline("Typography.load"), ["new", "ongoing", "ongoing", "quiet"])
        self.assertEqual(self.timeline("PdfExporter.loadFonts"), [None, None, "new", "ongoing"])

    def test_crash_loop_is_not_ranked_near_the_top(self):
        titles = [v.title for v in self.final]
        widget = next(i for i, t in enumerate(titles) if "MoodWidgetRenderer" in t)
        self.assertGreater(widget, 20)
        self.assertIn("FeedAdapter", titles[0])

    def test_quiet_issues_are_listed_last(self):
        statuses = [v.status for v in self.final]
        first_quiet = statuses.index("quiet")
        self.assertTrue(all(s == "quiet" for s in statuses[first_quiet:]))

    def test_speed(self):
        self.assertLess(self.seconds, 30)


if __name__ == "__main__":
    unittest.main()
