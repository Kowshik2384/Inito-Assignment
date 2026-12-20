# Design

To reproduce the grouping figures, run `python tools/evaluate.py tests/fixtures/labelled-sample.txt --compare` (or `--sweep`). Each behaviour below is pinned by a test in `tests/`.

## 1. Same issue

**Chosen.** Two reports belong together when they share a key:

> **root-cause exception type + ordered unique app classes in the first 6 app frames**

- **Root cause** is the innermost `Caused by:`, so wrappers don't decide the group. `Suppressed:` blocks are ignored.
- **App frames** are those outside a list of platform and library namespaces (`java.`, `android.`, `kotlinx.`, `okhttp3.`, …). The list never names the app, so any package layout works. A trace without app frames uses its top library frames.
- **Excluded from the key:** line numbers, lambda numbering, messages and library frames. All of them change between builds or between reports of one bug.

**Evidence** (labelled sample: 500 reports, 37 issues):

| Strategy | Pair P | Pair R | B³ R | Clusters | Failure |
|---|---|---|---|---|---|
| Exact normalised trace | 1.000 | 0.692 | 0.687 | 85 | library and depth noise splits |
| Root + top 1 app method | 0.940 | 0.872 | 0.916 | 37 | merges bugs sharing a helper (09/10, 20/34, 17/35) |
| Root + top 4–6 app methods | 1.000 | 0.863 | 0.903 | 43 | splits OOM (`readAll`/`decode`/`scale`) and DB-lock (`insert`/`update`) |
| Root + message template | 0.951 | 0.953 | 0.916 | 65 | message values split one bug; one message merges two bugs |
| Classes(6) + message | 1.000 | 0.935 | 0.892 | 70 | message values still split |
| **Classes, first 6 frames** | **1.000** | **0.982** | **0.976** | **39** | splits only 14 (by caller) and 37 |

- **Classes, not methods:** one bug often fails in several methods of one class.
- **Six frames:** distinct bugs often share the top of the stack and differ only by caller (one `lateinit` getter used from two fragments; one API helper failing for two endpoints). Windows of 1–4 merge them. Windows of 5–15 score identically, and 6 is mid-plateau.
- **Rejected: messages in the key.** They made every variant worse. Messages only feed titles and §3.
- **Rejected: fuzzy merging to fix 14 and 37.** Their variants coexist in the same releases, like the pairs that must stay apart. A threshold merging 14 also merges 20/34, which share more classes. Under ambiguity we split: a false split costs a row, a false merge hides a bug.
- **Generalisation:** scores stay *identical* after shifting line numbers, moving the app to `org.example.notes`/`io.acme.diary`/`app`, renaming every app class, randomising message values, and wrapping every error (`tests/test_robustness.py`).
- **Unobserved risk:** two bugs in different methods of one large class, with the same exception and callers, would merge.

## 2. Importance

**Chosen.** Rank by **people hit in the latest file**:
- a user with a crash counts 1; a user who only hit a caught error counts ½
- ties go to the latest file's reports, then cumulative users
- quiet issues come last, most recent first

**Rejected:**
- **Report count.** A widget crash-loop sends 886 reports in week 4 from **2 users**. It's #2 by reports and #37 of 42 by people.
- **Cumulative totals.** They aren't "right now": a fixed bug would stay on top.
- **Crashes strictly before caught errors.** That puts a 4-user crash above a 240-user silent failure.

**Evidence and caveats:**
- **The ½ weight is a judgement:** caught errors hurt, but the app keeps running. Week 4's top 3 are identical for weights 0, ½ and 1.
- **Anonymous reports** count as reports only, per the brief, which undercounts people.

## 3. Identity across releases

1. **Small refactors keep the key.** Line numbers are dropped, lambdas normalised and the key is class-level, so an extracted method (`bindAuthor` above `bindEntry`) keeps it.
2. **A new key goes through a matcher**, once per key. Hard rule: **the candidate issue was never seen in a release the new key appears in.** A rename replaces the old code, so both variants never ship in one build; variants that do coexist are different code. Then one of two rules must hold against one of the issue's keys:
   - **Rename:** same exception, at least one identical app frame, message words at least 50% shared. Example: `DraftStore.autosave` → `DraftRepository.persistDraft`, same `Draft <id> already committed`, same caller.
   - **Type change:** identical top-3 app frames (at least 2), different exception. Example: `SyncWorker.mergeRemote` threw an NPE (`!!`) up to 4.2.0, then `IllegalArgumentException: Required value was null.` (`requireNotNull`).
   - **Ambiguity:** two near-equal candidates mean a new issue.
3. **A match stores the key as an alias** for exact lookup. Issues are never merged or split afterwards, so an ID always means the same thing.

**Evidence:**
- Over 4 weeks: exactly those two merges, giving 42 issues.
- `Font resource ID … could not be retrieved` in `Typography` (4.2–4.3) and later in `PdfExporter` (4.4) has the same exception, message and adjacent releases but no shared code. It is correctly kept apart.
- `tests/test_matcher.py` repeats every case on a synthetic app.

**IDs:**
- Sequential (`ISSUE-0001`), assigned in a deterministic order (groups by earliest report, then key).
- Readable, unique and reproducible after a reset; shuffled input gives identical IDs (tested).
- Hash IDs were rejected: unreadable, and no more stable, since the founding key depends on which variant comes first.

**Status** is derived from the files an issue appears in, never stored.
- It follows file order, not releases.
- ExifReader misses release 4.2.0 but is in every file, so it is `ongoing`.
- ThemeManager misses file 2, so it goes `new → quiet → back → ongoing`.

## 4. Scale at 1000×

`tools/bench.py` (5× week 1): about 8,300 reports/s; peak memory **3.1× the file**; state DB 1.4× the input.

1. **Memory breaks first.** Files are streamed but held until grouped, so a 13 GB week needs ~40 GB. Fix: group in chunks, keeping per-key aggregates and one trace per key.
2. **CPU** is next: about 11–15 minutes per week on one core. Parsing is per report and parallelises; grouping is a cheap reduce over keys.
3. **Storage and SQLite's single writer.** All raw traces come to ~17 GB/week. Fix: keep samples only, batch inserts, or use Postgres or ClickHouse.
4. **Duplicate checks and distinct users** need a Bloom-filter or key-value front, and pre-aggregates or HyperLogLog.

Matching scales with *new keys*, not reports, so it isn't a bottleneck.
