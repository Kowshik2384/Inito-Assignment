# Screen-recording script (about 4 minutes)

The brief asks for a recording of at least two weekly files processed one after the other, showing the issues and their statuses after each file and the details of one issue. Issue IDs are deterministic, so the IDs below match what you will see after `reset`.

Run the commands from the repository root, with the weekly files in `sample-data/crash-report-categoriser/data/`. A terminal at least 140 columns wide fits a table row on one line.

```sh
D=sample-data/crash-report-categoriser/data          # PowerShell: $D = "sample-data/crash-report-categoriser/data"

python -m crashcat reset

# 1. First file: every issue is "new".
python -m crashcat ingest $D/reports-week1.txt --limit 15
#    Point out: the file summary (5525 added, 54 duplicates, 19 invalid, with reasons), ranking by
#    people hit in this file, and the cumulative totals, first/last seen and releases columns.

# 2. Second file: statuses change.
python -m crashcat ingest $D/reports-week2.txt --limit 15
#    Point out: "ongoing" vs "new", the CHG column, and the two "code change" lines in the summary:
#    ISSUE-0006 keeps its ID although DraftStore was renamed DraftRepository in 4.3.0.

python -m crashcat issues --status quiet
#    ISSUE-0021 (ThemeManager) had no reports in week 2.

# 3. Third file (optional, shows "back").
python -m crashcat ingest $D/reports-week3.txt --limit 10
python -m crashcat issues --status back
#    ISSUE-0021 is back.

# 4. One issue's details and all of its reports.
python -m crashcat show ISSUE-0006
#    Point out: status history per file, the two code variants, the example stack trace.
python -m crashcat reports ISSUE-0006 --limit 10

# 5. Crash loop example: many reports, few people.
python -m crashcat show ISSUE-0009
#    MoodWidgetRenderer: hundreds of reports from 2 users, so it ranks low.
```

Optionally, finish in the browser: run `python -m crashcat serve`, open http://127.0.0.1:8000, and click an issue, then "View all reports".
