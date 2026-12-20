import contextlib
import io
import json
import unittest

from crashcat.cli import main
from crashcat.engine import Engine
from crashcat.issues import load_issues
from tests.helpers import NAN, TIMEOUT, TempDir, report_text


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", self.tmp.db, *args])
        return code, out.getvalue(), err.getvalue()


class CliTest(CliTestCase):
    def test_full_session(self):
        w1 = self.tmp.write("w1.txt", report_text("r_1", *NAN) + report_text("r_1", *NAN) + "=== report ===\n\n")
        w2 = self.tmp.write("w2.txt", report_text("r_2", *NAN, user="u_2") + report_text("r_3", *TIMEOUT))

        code, out, _ = self.run_cli("ingest", w1, w2)
        self.assertEqual(code, 0)
        self.assertIn("=== File #1: w1.txt ===", out)
        self.assertRegex(out, r"added to issues\s+1")
        self.assertRegex(out, r"duplicates\s+1")
        self.assertRegex(out, r"invalid\s+1")
        self.assertIn("Issues after file #2 (w2.txt)", out)
        self.assertIn("ISSUE-0001", out)
        self.assertIn("ISSUE-0002", out)

        code, out, _ = self.run_cli("issues", "--json")
        payload = json.loads(out)
        self.assertEqual(payload["after_file"], {"seq": 2, "name": "w2.txt"})
        by_id = {i["id"]: i for i in payload["issues"]}
        self.assertEqual(by_id["ISSUE-0001"]["status"], "ongoing")
        self.assertEqual(by_id["ISSUE-0002"]["status"], "new")
        self.assertEqual((by_id["ISSUE-0001"]["reports"], by_id["ISSUE-0001"]["users"]), (2, 2))

        code, out, _ = self.run_cli("show", "ISSUE-0001")
        self.assertEqual(code, 0)
        for expected in ("IllegalArgumentException in MoodChart.drawAverage", "status         ongoing",
                         "first report", "last report", "releases       4.1.0", "Example stack trace",
                         "com.example.insights.MoodChart.drawAverage", "reports ISSUE-0001"):
            self.assertIn(expected, out)

        code, out, _ = self.run_cli("reports", "1")
        self.assertIn("r_1", out)
        self.assertIn("r_2", out)
        self.assertIn("Reports 1-2 of 2", out)

        code, out, _ = self.run_cli("issues", "--status", "new")
        self.assertIn("ISSUE-0002", out)
        self.assertNotIn("ISSUE-0001", out)

        code, out, _ = self.run_cli("issues", "--status", "back")
        self.assertIn("No issues with status 'back' after file #2", out)

        code, out, _ = self.run_cli("files")
        self.assertIn("w1.txt", out)
        self.assertIn("w2.txt", out)

        code, out, _ = self.run_cli("reset")
        self.assertIn("State cleared", out)
        code, out, _ = self.run_cli("issues")
        self.assertIn("No files processed yet.", out)

    def test_missing_file_processes_nothing(self):
        w1 = self.tmp.write("w1.txt", report_text("r_1", *NAN))
        code, _, err = self.run_cli("ingest", w1, self.tmp.path + "/missing.txt")
        self.assertEqual(code, 2)
        self.assertIn("no such file", err)
        _, out, _ = self.run_cli("files")
        self.assertIn("No files processed yet.", out)

    def test_unknown_issue(self):
        code, _, err = self.run_cli("show", "ISSUE-0042")
        self.assertEqual(code, 2)
        self.assertIn("no issue", err)


class RankingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.engine = Engine(self.tmp.db)

    def tearDown(self):
        self.engine.close()
        self.tmp.cleanup()

    def test_people_not_reports_decide(self):
        loop = [report_text(f"loop_{i}", *NAN, user="u_loop") for i in range(50)]   # 1 user, 50 reports
        many = [report_text(f"many_{i}", *TIMEOUT, user=f"u_{i}") for i in range(5)]  # 5 users
        self.engine.ingest(self.tmp.write("w1.txt", "".join(loop + many)))
        ranked = load_issues(self.engine.store)
        self.assertIn("SocketTimeoutException", ranked[0].title)

    def test_a_crash_outweighs_a_caught_error_for_the_same_people(self):
        caught = [report_text(f"c_{i}", *TIMEOUT, user=f"u_{i}", crashed="no") for i in range(4)]
        fatal = [report_text(f"f_{i}", *NAN, user=f"v_{i}", crashed="yes") for i in range(3)]
        self.engine.ingest(self.tmp.write("w1.txt", "".join(caught + fatal)))
        ranked = load_issues(self.engine.store)
        self.assertEqual([v.impact for v in ranked], [3, 2])  # 3 crashed users beat 4 caught-only (= 2)

    def test_quiet_issues_come_last(self):
        self.engine.ingest(self.tmp.write("w1.txt", "".join(report_text(f"a_{i}", *NAN, user=f"u_{i}") for i in range(9))))
        self.engine.ingest(self.tmp.write("w2.txt", report_text("b_1", *TIMEOUT, user="u_x")))
        ranked = load_issues(self.engine.store)
        self.assertEqual([v.status for v in ranked], ["new", "quiet"])

    def test_anonymous_reports_count_as_reports_only(self):
        self.engine.ingest(self.tmp.write("w1.txt", "".join(report_text(f"a_{i}", *NAN, user=None) for i in range(3))))
        [view] = load_issues(self.engine.store)
        self.assertEqual((view.reports, view.users, view.impact), (3, 0, 0))


if __name__ == "__main__":
    unittest.main()
