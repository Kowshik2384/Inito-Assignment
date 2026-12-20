import os
import unittest
from collections import defaultdict

from crashcat.evaluation import score
from crashcat.parser import Report, parse_file
from crashcat.signature import signature_of

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "labelled-sample.txt")


def labelled():
    return [r for r in parse_file(FIXTURE) if isinstance(r, Report)]


def keys_by_label(reports):
    keys = defaultdict(set)
    for r in reports:
        keys[r.extra_fields["issue_id"]].add(signature_of(r.trace_lines).key)
    return keys


class LabelledSampleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reports = labelled()
        cls.keys = keys_by_label(cls.reports)

    def test_accuracy_gate(self):
        result = score([signature_of(r.trace_lines).key for r in self.reports],
                       [r.extra_fields["issue_id"] for r in self.reports])
        self.assertEqual(len(self.reports), 500)
        self.assertGreaterEqual(result.pair_precision, 0.99, result.summary())
        self.assertGreaterEqual(result.pair_recall, 0.97, result.summary())

    def test_confusable_pairs_stay_apart(self):
        # Same exception, sharing the top of the stack, but different bugs.
        for a, b in [("issue-09", "issue-10"),   # same lateinit getter, different fragment
                     ("issue-20", "issue-34"),   # same API helper, different endpoint
                     ("issue-17", "issue-35"),   # same date parser, sync vs backup
                     ("issue-30", "issue-32")]:  # same scheduler method, different exception
            with self.subTest(pair=(a, b)):
                self.assertFalse(self.keys[a] & self.keys[b])

    def test_variants_of_one_bug_share_a_key(self):
        for label in ("issue-29",   # OOM allocating in different ImageLoader methods
                      "issue-13",   # line numbers change between 4.1.0 and 4.2.0
                      "issue-02",   # a different UUID in every message
                      "issue-31"):  # deep Caused-by chain
            with self.subTest(label=label):
                self.assertEqual(len(self.keys[label]), 1, self.keys[label])


def trace(*frames, exc="java.lang.IllegalStateException: boom"):
    return [exc] + [f"\tat {f}" for f in frames]


class SignatureTest(unittest.TestCase):
    def test_line_numbers_and_library_frames_do_not_matter(self):
        a = signature_of(trace("com.x.Foo.bar(Foo.kt:10)", "android.os.Looper.loop(Looper.java:289)"))
        b = signature_of(trace("com.x.Foo.bar(Foo.kt:99)", "android.os.Looper.loop(Looper.java:300)",
                               "android.app.ActivityThread.main(ActivityThread.java:8162)"))
        self.assertEqual(a.key, b.key)

    def test_message_values_do_not_matter(self):
        a = signature_of(trace("com.x.Foo.bar(Foo.kt:10)", exc="java.lang.IllegalStateException: id 1 failed"))
        b = signature_of(trace("com.x.Foo.bar(Foo.kt:10)", exc="java.lang.IllegalStateException: id 2 failed"))
        self.assertEqual(a.key, b.key)

    def test_root_cause_decides_and_wrappers_do_not(self):
        inner = ["Caused by: java.io.IOException: closed", "\tat com.x.Store.read(Store.kt:5)"]
        a = signature_of(trace("com.x.Ui.show(Ui.kt:1)", exc="java.lang.RuntimeException: wrapper A") + inner)
        b = signature_of(["java.io.IOException: closed", "\tat com.x.Store.read(Store.kt:5)"])
        self.assertEqual(a.root_type, "java.io.IOException")
        self.assertEqual(a.key, b.key)

    def test_root_cause_without_frames_uses_enclosing_app_frames(self):
        sig = signature_of(trace("com.x.Sync.run(Sync.kt:1)", exc="java.lang.RuntimeException: x")
                           + ["Caused by: java.net.SocketException: closed", "\t... 9 more"])
        self.assertEqual(sig.root_type, "java.net.SocketException")
        self.assertEqual(sig.classes, ("com.x.Sync",))

    def test_extract_method_keeps_the_key(self):
        before = signature_of(trace("com.x.FeedAdapter.bindEntry(FeedAdapter.kt:88)",
                                    "com.x.FeedAdapter.onBindViewHolder(FeedAdapter.kt:61)"))
        after = signature_of(trace("com.x.FeedAdapter.bindAuthor(FeedAdapter.kt:109)",
                                   "com.x.FeedAdapter.bindEntry(FeedAdapter.kt:93)",
                                   "com.x.FeedAdapter.onBindViewHolder(FeedAdapter.kt:66)"))
        self.assertEqual(before.key, after.key)

    def test_different_caller_makes_a_different_key(self):
        a = signature_of(trace("com.x.BaseFragment.getBinding(BaseFragment.kt:22)", "com.x.ProfileFragment.onDestroyView(P.kt:1)"))
        b = signature_of(trace("com.x.BaseFragment.getBinding(BaseFragment.kt:22)", "com.x.SearchFragment.onResume(S.kt:1)"))
        self.assertNotEqual(a.key, b.key)

    def test_library_only_trace_falls_back_to_library_frames(self):
        sig = signature_of(trace("androidx.recyclerview.widget.RecyclerView$Recycler.validate(R.java:1)",
                                 exc="java.lang.IndexOutOfBoundsException: Inconsistency detected"))
        self.assertFalse(sig.has_app_frames)
        self.assertEqual(sig.classes, ("androidx.recyclerview.widget.RecyclerView$Recycler",))

    def test_trace_without_frames_groups_by_message_words(self):
        a = signature_of(["Fatal: disk 3 full", "while writing cache"])
        b = signature_of(["Fatal: disk 9 full", "while writing index"])
        self.assertEqual(a.key, b.key)

    def test_title(self):
        sig = signature_of(trace("com.x.feed.FeedAdapter.bindEntry(FeedAdapter.kt:88)",
                                 exc="java.lang.NullPointerException: Author was null"))
        self.assertEqual(sig.title(), "NullPointerException in FeedAdapter.bindEntry: Author was null")


if __name__ == "__main__":
    unittest.main()
