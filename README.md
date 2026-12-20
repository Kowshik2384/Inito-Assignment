# Crash Report Categoriser (`crashcat`)

`crashcat` reads weekly crash-report files and groups the reports into **issues** (one per underlying bug). It keeps issues across files with stable IDs and a status (`new`, `ongoing`, `back`, `quiet`), and lists them with the issues hurting the most people right now first.

It has a command-line interface and a small local web page. Both share one engine, and state is kept in a SQLite file, so it survives restarts. The brief is in [docs/ASSIGNMENT.md](docs/ASSIGNMENT.md), and the design decisions and their evidence are in [DESIGN.md](DESIGN.md).

## Install

You need **Python 3.11** (developed and tested on 3.11.9) and nothing else: there are no third-party packages and no build step.

```sh
git clone https://github.com/Kowshik2384/Inito-Assignment.git
cd Inito-Assignment
python --version            # 3.11 or newer
```

On macOS/Linux use `python3` wherever this README says `python`.

## Run on the weekly files, in order

Unzip the supplied `sample-data.zip` anywhere. The commands below assume its weekly files are in `sample-data/crash-report-categoriser/data/` inside the repository; otherwise, pass their real paths.

```sh
python -m crashcat reset
python -m crashcat ingest sample-data/crash-report-categoriser/data/reports-week1.txt
python -m crashcat ingest sample-data/crash-report-categoriser/data/reports-week2.txt
python -m crashcat ingest sample-data/crash-report-categoriser/data/reports-week3.txt
python -m crashcat ingest sample-data/crash-report-categoriser/data/reports-week4.txt
```

Each `ingest` can take several files, which are processed in the order given. After **each** file it prints:

1. **The file processing summary:** reports in the file, reports added to issues, duplicates, and invalid reports (with the reasons).
2. **The issue list, most important first.** For each issue it shows:
   - rank, ID and status
   - impact, and users and reports in this file, with the change in users since the previous file
   - cumulative users and reports
   - first and last report time (UTC)
   - releases
   - title, on the line below the numbers

`--limit 15` shows only the top 15 issues.

Then look at the results:

```sh
python -m crashcat issues                    # the ranked list again (--status back, --limit N, --json)
python -m crashcat show ISSUE-0006           # one issue: all statistics, status history, example stack trace
python -m crashcat reports ISSUE-0006        # all its reports (--limit 50 --offset 0, or --all)
python -m crashcat files                     # the processed files and their summaries
python -m crashcat reset                     # forget everything and start from scratch
```

Issue IDs can be typed as `ISSUE-0006`, `issue-6` or `6`.

State is stored in `crashcat-state.sqlite` in the current directory. Use `--db PATH` (before the command) or the `CRASHCAT_DB` environment variable to keep it elsewhere, for example one state file per dataset.

### Web page (optional)

```sh
python -m crashcat serve                     # then open http://127.0.0.1:8000  (Ctrl+C to stop)
```

The page shows the same ranked list with status filters and the latest file summary. You can ingest a file by path or by upload, reset the state, and click through to an issue's details, example trace and paginated reports. It uses the same state file as the CLI.

### Reading the output

| Column | Meaning |
|---|---|
| IMPACT | People hit **in the latest file**: users with a crash count 1, users with only caught errors count ½. This is the sort order. |
| USERS NOW / REPORTS NOW / CHG | In the latest file only; CHG is the change in users since the previous file. |
| USERS / REPORTS | Cumulative over all files. Reports without a user ID count toward REPORTS only. |
| FIRST SEEN / LAST SEEN | Earliest and latest report timestamps (UTC), cumulative. |
| STATUS | `new`: first seen in this file. `ongoing`: in this file and the previous one. `back`: in this file and an earlier one, but not the previous one. `quiet`: not in this file. |

## Tests and evaluation

```sh
python -m unittest discover -s tests -t .                                  # all tests (about 15 s)
python tools/evaluate.py tests/fixtures/labelled-sample.txt                # grouping accuracy on the labelled sample
python tools/evaluate.py tests/fixtures/labelled-sample.txt --compare      # alternative strategies, as in DESIGN.md
python tools/evaluate.py tests/fixtures/labelled-sample.txt --sweep        # frame-window sensitivity
python tools/bench.py sample-data/crash-report-categoriser/data/reports-week1.txt --copies 5 --memory
```

The tests cover:
- parsing and validation of every kind of damaged report found in the data
- the brief's four-week status example
- duplicates, including truncated copies and cross-file duplicates
- persistence, reset and transaction rollback
- the accuracy gate on the labelled sample (pairwise precision ≥ 0.99, recall ≥ 0.97; currently 1.000 / 0.982)
- identical scores after renaming the app, shifting line numbers, changing message values and wrapping errors
- cross-release renames on a synthetic app
- shuffled-input determinism, fuzzing, the CLI and the web page

`tests/test_sample_data.py` runs all four weekly files and checks their exact counts and status timelines. It is skipped if the files aren't at the path above; set `CRASHCAT_DATA` to their folder to run it.

Expected summaries for the supplied data (added / duplicates / invalid):

| Week | Added | Duplicates | Invalid |
|---|---|---|---|
| 1 | 5525 | 54 | 19 |
| 2 | 6275 | 71 | 19 |
| 3 | 6272 | 52 | 19 |
| 4 | 6338 | 76 | 19 |

That gives 42 issues after week 4.

## Assumptions

- **Valid report.** A `=== report <ID> ===` header with a non-empty ID, plus:
  - `time` that parses as an ISO-8601 date and time (with `Z`, an offset or none, which is read as UTC). `yesterday` or `2026-13-45T99:00:00Z` is invalid, because the issue's first and last timestamps need it.
  - non-empty `release` and `device`
  - `crashed` equal to `yes` or `no`, case-insensitive
  - a stack trace: at least one recognisable frame (Java/Kotlin, JS, Python, Apple, .NET, Dart), or at least two lines. A lone line such as an HTML error page is not a trace.

  `user` is optional; an empty value means anonymous.
- **Duplicates.** Only *valid* reports claim their ID. If a truncated (invalid) copy of a report comes before the full copy, the full copy is still added rather than counted as a duplicate. This reproduces the counts above.
- **Damaged headers.** Any line starting like a report header starts a new block, and a run of header fields in the middle of a trace starts a new (invalid) block. A damaged report is therefore never glued onto the previous one.
- **Status follows file order.** It depends on the order files are ingested in, not on report timestamps or releases.
  - Every ingested file counts, including an empty one or one with only duplicates; after it, every issue is `quiet`.
  - Re-ingesting a file with identical content is processed (all its reports are duplicates) and prints a warning.
  - A file that fails to load changes nothing.
- **Releases are labels.** They are only compared for equality, and sorted naturally for display.
- **Issue titles and IDs are fixed when an issue is created.** If an issue's code was later renamed, `show` lists the other code variants.
- **Unseen apps.** App frames are recognised by excluding well-known platform and library namespaces, never by the supplied app's name. Traces in other languages are parsed best-effort.

## Operating system

Developed and tested on **Windows 11 Home** (10.0.26300) with Python 3.11.9, using PowerShell and Git Bash. Only the standard library is used, and file paths and line endings (CRLF/LF, BOM) are handled portably, so it should run unchanged on macOS and Linux.

## How AI was used

The project was built with **Claude Code** (Anthropic's coding assistant), working in this repository under my direction:

- **Data analysis.** Throwaway scripts measured the dataset: messy-input patterns, duplicate patterns, cross-release renames and crash loops. They also compared candidate grouping strategies against the labelled sample before any production code was written.
- **Plan review.** The plan was then reviewed critically: a separate reviewer pass challenged each decision, and every claim was re-measured rather than accepted. For example, the class-level key was reproduced and adopted, and a wrong status claim and a header-parsing bug in the first plan were caught.
- **Implementation.** Claude wrote the implementation, tests and documentation in small, tested steps, which are the commits in this repository. I reviewed the plan, the decisions and the results at each step.

The numbers in DESIGN.md come from scripts that are in the repository (`tools/`), so they can be checked independently.

## Project layout

```
crashcat/
  parser.py      streaming report parser and validation
  frames.py      stack-frame parsing for several trace dialects
  trace.py       exception chains (Caused by, Suppressed, Python tracebacks)
  normalize.py   app/library frame detection, frame and message normalisation
  signature.py   the grouping key and issue titles
  matcher.py     cross-release matching of new keys to existing issues
  engine.py      transactional ingest of one file
  store.py       SQLite schema and queries
  lifecycle.py   issue status
  ranking.py     importance
  issues.py      issue statistics, history and report lists
  render.py      terminal output
  cli.py         command-line interface
  web.py         local web page
tools/           evaluate.py (accuracy), bench.py (throughput and memory)
tests/           unit, integration, metamorphic and fuzz tests; fixtures/labelled-sample.txt
docs/            the assignment brief
```
