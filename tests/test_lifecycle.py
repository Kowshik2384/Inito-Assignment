import unittest
from unittest import mock

from crashcat.engine import Engine, reset_state
from crashcat.issues import issue_history, issue_reports, load_issues
from crashcat.lifecycle import status_of
from tests.helpers import NAN, TIMEOUT, TempDir, report_text


class StatusOfTest(unittest.TestCase):
    def test_definitions(self):
        self.assertEqual(status_of({3}, 3), "new")
        self.assertEqual(status_of({2, 3}, 3), "ongoing")
        self.assertEqual(status_of({1, 3}, 3), "back")
        self.assertEqual(status_of({1, 2}, 3), "quiet")
        self.assertIsNone(status_of({4}, 3))


class EngineTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.engine = Engine(self.tmp.db)

    def tearDown(self):
        self.engine.close()
        self.tmp.cleanup()

    def ingest(self, name, *reports):
        return self.engine.ingest(self.tmp.write(name, "".join(reports)))

    def statuses(self):
        return {v.id: v.status for v in load_issues(self.engine.store)}


class ReadmeExampleTest(EngineTestCase):
    """The four-week example from the assignment brief, status table reproduced exactly."""

    def test_status_table(self):
        a = lambda rid: report_text(rid, NAN[0], NAN[1])
        b = lambda rid: report_text(rid, TIMEOUT[0], TIMEOUT[1])
        self.ingest("week1.txt", a("r_01"))
        after1 = self.statuses()
        self.ingest("week2.txt", a("r_02"), b("r_03"))
        after2 = self.statuses()
        self.ingest("week3.txt", b("r_04"))
        after3 = self.statuses()
        self.ingest("week4.txt", a("r_05"))
        after4 = self.statuses()

        issue_a, issue_b = 1, 2
        self.assertEqual(after1, {issue_a: "new"})
        self.assertEqual(after2, {issue_a: "ongoing", issue_b: "new"})
        self.assertEqual(after3, {issue_a: "quiet", issue_b: "ongoing"})
        self.assertEqual(after4, {issue_a: "back", issue_b: "quiet"})

        history = [row.status for row in issue_history(self.engine.store, issue_a)]
        self.assertEqual(history, ["new", "ongoing", "quiet", "back"])


class CountsAndDuplicatesTest(EngineTestCase):
    def test_duplicates_within_and_across_files(self):
        r1 = report_text("r_1", *NAN)
        result = self.ingest("w1.txt", r1, r1, report_text("r_2", *NAN))
        self.assertEqual((result.added, result.duplicates, result.invalid), (2, 1, 0))
        result = self.ingest("w2.txt", r1, report_text("r_3", *NAN))
        self.assertEqual((result.added, result.duplicates, result.invalid), (1, 1, 0))

    def test_truncated_copy_does_not_make_the_full_copy_a_duplicate(self):
        truncated = "=== report r_1 ===\ntime: 2026-11-02T09:00:00Z\nrelease: 4.1.0\ndevic\n\n"
        full = report_text("r_1", *NAN)
        result = self.ingest("w1.txt", truncated, full, truncated)  # pattern I, V, I
        self.assertEqual((result.added, result.duplicates, result.invalid), (1, 0, 2))

    def test_invalid_and_duplicate_reports_join_no_issue(self):
        self.ingest("w1.txt", report_text("r_1", *NAN), report_text("", *TIMEOUT), report_text("r_1", *TIMEOUT))
        views = load_issues(self.engine.store)
        self.assertEqual([(v.reports, v.title.split()[0]) for v in views], [(1, "IllegalArgumentException")])

    def test_counts_add_up_to_blocks(self):
        result = self.ingest("w1.txt", report_text("r_1", *NAN), report_text("r_1", *NAN), "=== report ===\n\n")
        self.assertEqual(result.added + result.duplicates + result.invalid, result.blocks)

    def test_users_cumulative_and_anonymous_only_count_as_reports(self):
        self.ingest("w1.txt", report_text("r_1", *NAN, user="u_1"), report_text("r_2", *NAN, user=None))
        self.ingest("w2.txt", report_text("r_3", *NAN, user="u_1", time="2026-11-09T10:00:00Z", release="4.2.0"),
                    report_text("r_4", *NAN, user="u_2", time="2026-11-10T10:00:00Z", release="4.2.0"))
        [view] = load_issues(self.engine.store)
        self.assertEqual((view.reports, view.users), (4, 2))
        self.assertEqual((view.first_seen, view.last_seen), ("2026-11-02T09:00:00Z", "2026-11-10T10:00:00Z"))
        self.assertEqual(view.releases, ["4.1.0", "4.2.0"])
        self.assertEqual((view.current_reports, view.current_users, view.previous_users), (2, 2, 1))

    def test_all_reports_of_an_issue_are_listed(self):
        self.ingest("w1.txt", *(report_text(f"r_{i}", *NAN, user=f"u_{i}") for i in range(5)))
        total, page = issue_reports(self.engine.store, 1, limit=2, offset=1)
        self.assertEqual(total, 5)
        self.assertEqual([r.report_id for r in page], ["r_1", "r_2"])


class FileEdgeCasesTest(EngineTestCase):
    def test_empty_and_duplicate_only_files_count_as_files(self):
        self.ingest("w1.txt", report_text("r_1", *NAN))
        self.ingest("w2.txt", "")
        self.assertEqual(self.statuses(), {1: "quiet"})
        self.ingest("w3.txt", report_text("r_1", *NAN))
        self.assertEqual(self.statuses(), {1: "quiet"})
        self.ingest("w4.txt", report_text("r_2", *NAN))
        self.assertEqual(self.statuses(), {1: "back"})

    def test_reimporting_identical_content_warns_and_counts_duplicates(self):
        path = self.tmp.write("w1.txt", report_text("r_1", *NAN))
        self.engine.ingest(path)
        result = self.engine.ingest(path)
        self.assertEqual((result.added, result.duplicates), (0, 1))
        self.assertTrue(any("same content as file #1" in w for w in result.warnings))

    def test_missing_file_changes_nothing(self):
        with self.assertRaises(FileNotFoundError):
            self.engine.ingest(self.tmp.path + "/nope.txt")
        self.assertEqual(self.engine.store.latest_file_seq(), 0)

    def test_failed_ingest_rolls_back(self):
        self.ingest("w1.txt", report_text("r_1", *NAN))
        with mock.patch.object(self.engine.store, "add_reports", side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                self.ingest("w2.txt", report_text("r_2", *TIMEOUT))
        self.assertEqual(self.engine.store.latest_file_seq(), 1)
        self.assertEqual(len(self.engine.store.issues()), 1)
        result = self.ingest("w2.txt", report_text("r_2", *TIMEOUT))  # the same file works afterwards
        self.assertEqual((result.seq, result.added), (2, 1))


class PersistenceTest(unittest.TestCase):
    def test_state_survives_restart_and_reset_clears_it(self):
        tmp = TempDir()
        try:
            engine = Engine(tmp.db)
            engine.ingest(tmp.write("w1.txt", report_text("r_1", *NAN)))
            before = [(v.id, v.title, v.status) for v in load_issues(engine.store)]
            engine.close()

            engine = Engine(tmp.db)  # a new process would do exactly this
            self.assertEqual([(v.id, v.title, v.status) for v in load_issues(engine.store)], before)
            result = engine.ingest(tmp.write("w2.txt", report_text("r_1", *NAN)))
            self.assertEqual(result.duplicates, 1)  # remembered across the restart
            engine.close()

            self.assertTrue(reset_state(tmp.db))
            engine = Engine(tmp.db)
            self.assertEqual(load_issues(engine.store), [])
            self.assertEqual(engine.ingest(tmp.write("w3.txt", report_text("r_1", *NAN))).added, 1)
            engine.close()
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
