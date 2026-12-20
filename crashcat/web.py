"""A small local web UI over the same engine and views as the CLI.

    python -m crashcat serve            # then open http://127.0.0.1:8000

Pages: the ranked issue list (with the latest file summary and forms to ingest
a file by path or upload, or to reset), one issue's details, and an issue's
reports. Server-rendered HTML, standard library only, single-threaded so the
SQLite state is never written concurrently.
"""

from __future__ import annotations

import email.parser
import email.policy
import html
import os
import re
import tempfile
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from crashcat.engine import Engine, IngestResult, reset_state
from crashcat.frames import parse_frame
from crashcat.issues import (
    IssueView,
    example_trace,
    find_issue,
    get_report,
    issue_history,
    issue_reports,
    load_issues,
    parse_issue_id,
)
from crashcat.normalize import is_app_frame, short_type
from crashcat.ranking import CAUGHT_WEIGHT
from crashcat.render import describe_key

PAGE_SIZE = 100
STATUSES = ("new", "ongoing", "back", "quiet")
RULE_NAMES = {"new": "first seen", "same-type-rename": "renamed code", "type-change": "exception type changed"}

_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--line:#e4e7ec;--text:#1d2433;--muted:#667085;--accent:#2f6fde;
--accent-soft:#e8f0fd;--new:#d92d20;--new-bg:#fee4e2;--ongoing:#b54708;--ongoing-bg:#fef0c7;
--back:#6941c6;--back-bg:#ebe9fe;--quiet:#475467;--quiet-bg:#eaecf0;--good:#067647;--bad:#b42318}
*{box-sizing:border-box}
body{margin:0;font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:var(--text);background:var(--bg)}
a{color:var(--accent);text-decoration:none} a:hover{text-decoration:underline}
header.top{background:#101828;color:#fff;padding:14px 28px;display:flex;align-items:center;gap:18px;flex-wrap:wrap}
header.top .brand{font-weight:700;font-size:18px;letter-spacing:.2px;color:#fff}
header.top .brand span{color:#7cb4ff}
header.top .files{display:flex;gap:6px;flex-wrap:wrap;align-items:center;color:#98a2b3;font-size:12px}
.chip{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;background:#eef1f5;color:#344054;white-space:nowrap}
header.top .chip{background:#1d2939;color:#d0d5dd}
header.top .chip.latest{background:#2f6fde;color:#fff}
main{max-width:1440px;margin:0 auto;padding:22px 28px 60px}
h1{font-size:22px;margin:0 0 4px;font-weight:650} h2{font-size:15px;margin:26px 0 10px;font-weight:650}
.sub{color:var(--muted);font-size:13px;margin:0 0 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;margin:0 0 16px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.toolbar{display:flex;gap:18px;align-items:center;flex-wrap:wrap}
.toolbar form{display:flex;gap:8px;align-items:center;margin:0}
.toolbar label{color:var(--muted);font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.4px}
input[type=text]{width:440px;max-width:60vw;padding:7px 10px;border:1px solid #d0d5dd;border-radius:7px;font:inherit}
input[type=file]{font-size:13px}
button{font:inherit;font-weight:600;padding:7px 14px;border-radius:7px;border:1px solid var(--accent);background:var(--accent);color:#fff;cursor:pointer}
button:hover{filter:brightness(1.07)}
button.ghost{background:#fff;color:var(--bad);border-color:#fda29b}
.spacer{flex:1}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.tile .k{color:var(--muted);font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.4px}
.tile .v{font-size:24px;font-weight:700;margin-top:2px}
.tile .d{color:var(--muted);font-size:12px;margin-top:2px}
a.tile{color:inherit;display:block} a.tile:hover{text-decoration:none;border-color:var(--accent)}
a.tile.on{border-color:var(--accent);box-shadow:0 0 0 2px var(--accent-soft)}
.flash{border-left:4px solid var(--accent)} .flash h3{margin:0 0 10px;font-size:15px}
.flash .tiles{grid-template-columns:repeat(auto-fit,minmax(130px,1fr))}
.note{margin:10px 0 0;font-size:13px;color:#344054} .note b{color:var(--back)}
.warn{color:var(--bad);font-weight:600}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:650;text-transform:lowercase}
.badge.new{background:var(--new-bg);color:var(--new)} .badge.ongoing{background:var(--ongoing-bg);color:var(--ongoing)}
.badge.back{background:var(--back-bg);color:var(--back)} .badge.quiet{background:var(--quiet-bg);color:var(--quiet)}
table{border-collapse:separate;border-spacing:0;width:100%;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{padding:9px 10px;text-align:left;vertical-align:middle;border-bottom:1px solid var(--line)}
tr:last-child td{border-bottom:0}
th{background:#f9fafb;color:var(--muted);font-size:11.5px;font-weight:650;text-transform:uppercase;letter-spacing:.4px;white-space:nowrap;position:sticky;top:0}
tbody tr:hover{background:#f9fbff}
td.n,th.n{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
td.rank{color:var(--muted);width:34px}
td.id{white-space:nowrap;font-family:ui-monospace,Consolas,monospace;font-size:12.5px}
.title a{color:var(--text);font-weight:600} .title .msg{color:var(--muted);font-size:12.5px;display:block;margin-top:1px}
.bar{position:relative;min-width:120px} .bar .fill{height:8px;border-radius:4px;background:var(--accent)}
.bar .fill.caught{background:#84adff} .bar .num{font-weight:700;font-variant-numeric:tabular-nums;font-size:13px}
.up{color:var(--bad);font-size:12px} .down{color:var(--good);font-size:12px}
.when{white-space:nowrap;font-size:12.5px} .when small{color:var(--muted);display:block;font-size:11.5px}
.rels{display:flex;gap:4px;flex-wrap:wrap}
.crumbs{font-size:13px;margin-bottom:10px}
.head{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:4px}
.head .id{font-family:ui-monospace,Consolas,monospace;color:var(--muted)}
.grid2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px} @media (max-width:1000px){.grid2{grid-template-columns:1fr}}
.variants li{margin:4px 0;font-family:ui-monospace,Consolas,monospace;font-size:12.5px} .variants span{font-family:system-ui;color:var(--muted)}
.mini{display:inline-block;height:8px;background:var(--accent);border-radius:4px;vertical-align:middle;margin-right:6px}
pre.trace{background:#0d1117;color:#8b949e;padding:14px 16px;border-radius:10px;overflow:auto;font:12.5px/1.55 ui-monospace,Consolas,monospace;margin:0}
pre.trace .exc{color:#ff7b72;font-weight:600} pre.trace .app{color:#e6edf3;font-weight:600} pre.trace .app::before{content:"\\25B8 ";color:#58a6ff}
.legend{font-size:12px;color:var(--muted);margin:6px 0 0}
.pager{display:flex;gap:10px;align-items:center;margin:12px 0}
.pager a{padding:5px 12px;border:1px solid var(--line);border-radius:7px;background:#fff}
.empty{text-align:center;color:var(--muted);padding:40px}
.yes{color:var(--bad);font-weight:600} .no{color:var(--muted)}
"""


class _NotFound(Exception):
    pass


def _e(value) -> str:
    return html.escape(str(value), quote=True)


def _badge(status: str | None) -> str:
    return f'<span class="badge {_e(status or "")}">{_e(status or "-")}</span>'


def _when(timestamp: str) -> str:
    if not timestamp:
        return ""
    date, _, time = timestamp.partition("T")
    return f'<span class="when">{_e(date)}<small>{_e(time[:5])} UTC</small></span>'


def _when_inline(timestamp: str) -> str:
    return _e(timestamp.replace("T", " ").replace("Z", " UTC")) if timestamp else ""


def _chips(releases: list[str]) -> str:
    return '<span class="rels">' + "".join(f'<span class="chip">{_e(r)}</span>' for r in releases) + "</span>"


def _split_title(view: IssueView) -> tuple[str, str]:
    """'NPE in Foo.bar: message' -> ('NPE in Foo.bar', 'message')."""
    head, sep, message = view.title.partition(": ")
    return (head, message) if sep else (view.title, "")


def _header(files) -> str:
    chips = []
    for index, f in enumerate(files):
        cls = "chip latest" if index == len(files) - 1 else "chip"
        chips.append(f'<span class="{cls}">#{f.seq} {_e(f.name)}</span>')
    trail = " &rarr; ".join(chips) if chips else '<span class="chip">no files processed yet</span>'
    return (f'<header class="top"><a class="brand" href="/">crash<span>cat</span></a>'
            f'<div class="files">Files processed: {trail}</div></header>')


def _page(title: str, body: str, files=()) -> bytes:
    return (f"<!DOCTYPE html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'><title>{_e(title)}</title>"
            f"<style>{_CSS}</style></head><body>{_header(list(files))}<main>{body}</main></body></html>").encode("utf-8")


def _tile(label: str, value, detail: str = "", href: str | None = None, on: bool = False) -> str:
    inner = f'<div class="k">{label}</div><div class="v">{value}</div>' + (f'<div class="d">{detail}</div>' if detail else "")
    if href is not None:
        return f'<a class="tile{" on" if on else ""}" href="{href}">{inner}</a>'
    return f'<div class="tile">{inner}</div>'


def _summary_html(result: IngestResult) -> str:
    reasons = ", ".join(f"{_e(r)} {n}" for r, n in result.invalid_reasons.most_common())
    tiles = "".join([
        _tile("Reports in file", f"{result.blocks:,}"),
        _tile("Added to issues", f"{result.added:,}"),
        _tile("Duplicates", f"{result.duplicates:,}"),
        _tile("Invalid", f"{result.invalid:,}", reasons),
        _tile("New issues", len(result.new_issue_ids)),
    ])
    notes = "".join(
        f'<p class="note"><b>Code change:</b> <a href="/issue/{issue_id}">ISSUE-{issue_id:04d}</a> now also covers '
        f'<code>{_e(describe_key(key))}</code> ({_e(RULE_NAMES.get(rule, rule))})</p>'
        for key, issue_id, rule in result.matched
    )
    warnings = "".join(f'<p class="note warn">Warning: {_e(w)}</p>' for w in result.warnings)
    return (f'<div class="card flash"><h3>Processed file #{result.seq}: {_e(result.name)}</h3>'
            f'<div class="tiles">{tiles}</div>{notes}{warnings}</div>')


def _highlight_trace(trace: str) -> str:
    lines = []
    for index, line in enumerate(trace.split("\n")):
        text = _e(line.replace("\t", "    "))
        frame = parse_frame(line)
        if frame is not None and is_app_frame(frame):
            lines.append(f'<span class="app">{text}</span>')
        elif frame is None and (index == 0 or line.lstrip().startswith(("Caused by:", "Suppressed:"))):
            lines.append(f'<span class="exc">{text}</span>')
        else:
            lines.append(text)
    return "\n".join(lines)


class _Handler(BaseHTTPRequestHandler):
    db_path = "crashcat-state.sqlite"

    # --- plumbing ---------------------------------------------------------------------

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass

    def _send(self, body: bytes, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def _guard(self, action) -> None:
        try:
            action()
        except Exception as exc:  # show the problem instead of dropping the connection
            detail = _e("".join(traceback.format_exception_only(type(exc), exc)))
            self._send(_page("Error", f"<h1>Something went wrong</h1><pre class=trace>{detail}</pre>"
                                      f"<p><a href='/'>Back to issues</a></p>"), 500)

    def do_GET(self):
        self._guard(self._get)

    def do_POST(self):
        self._guard(self._post)

    def _files(self):
        engine = Engine(self.db_path)
        try:
            return engine.store.files()
        finally:
            engine.close()

    # --- routes -----------------------------------------------------------------------

    def _get(self):
        try:
            self._route_get()
        except _NotFound:
            self._send(_page("Not found", "<div class='card empty'><h1>No such issue</h1>"
                                          "<p><a href='/'>Back to issues</a></p></div>", self._files()), 404)

    def _route_get(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path == "/":
            return self._send(self._index(query.get("status", [""])[0]))
        match = re.fullmatch(r"/issue/([\w-]+)(/reports)?", url.path)
        if match:
            issue_id = parse_issue_id(match.group(1))
            if match.group(2):
                offset = int(query.get("offset", ["0"])[0] or 0)
                return self._send(self._reports(issue_id, max(0, offset)))
            return self._send(self._issue(issue_id))
        raise _NotFound()

    def _post(self):
        length = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(length)
        if self.path == "/reset":
            reset_state(self.db_path)
            return self._redirect("/")
        if self.path == "/ingest":
            path = parse_qs(data.decode("utf-8", "replace")).get("path", [""])[0].strip().strip('"')
            return self._send(self._ingest_path(path))
        if self.path == "/upload":
            return self._send(self._ingest_upload(data))
        self._send(_page("Not found", "<h1>Not found</h1>"), 404)

    # --- actions ----------------------------------------------------------------------

    def _ingest_path(self, path: str) -> bytes:
        if not path or not os.path.isfile(path):
            return self._index(flash=f'<div class="card flash"><p class="warn">No such file: {_e(path)}</p></div>')
        engine = Engine(self.db_path)
        try:
            result = engine.ingest(path)
        finally:
            engine.close()
        return self._index(flash=_summary_html(result))

    def _ingest_upload(self, data: bytes) -> bytes:
        content_type = self.headers.get("Content-Type", "")
        message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + data
        )
        for part in message.iter_parts() if message.is_multipart() else []:
            filename = part.get_filename()
            if not filename:
                continue
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, os.path.basename(filename))
                with open(path, "wb") as handle:
                    handle.write(part.get_payload(decode=True) or b"")
                return self._ingest_path(path)
        return self._index(flash='<div class="card flash"><p class="warn">No file was uploaded.</p></div>')

    # --- pages ------------------------------------------------------------------------

    def _index(self, status_filter: str = "", flash: str = "") -> bytes:
        engine = Engine(self.db_path)
        try:
            files = engine.store.files()
            all_views = load_issues(engine.store)
        finally:
            engine.close()
        views = [v for v in all_views if v.status == status_filter] if status_filter else all_views
        latest = files[-1] if files else None

        toolbar = (
            '<div class="card toolbar">'
            '<form method=post action="/ingest"><label>Ingest file</label>'
            '<input type=text name=path placeholder="Path to a weekly file, e.g. C:\\data\\reports-week1.txt">'
            '<button>Ingest</button></form>'
            '<form method=post action="/upload" enctype="multipart/form-data"><label>or upload</label>'
            '<input type=file name=file><button>Upload</button></form><span class="spacer"></span>'
            '<form method=post action="/reset" onsubmit="return confirm(\'Forget every processed file and issue?\')">'
            '<button class="ghost">Reset</button></form></div>'
        )

        counts = {s: sum(1 for v in all_views if v.status == s) for s in STATUSES}
        overview = ""
        if all_views:
            tiles = [_tile("All issues", len(all_views), f"after file #{latest.seq}", "/", not status_filter)]
            hints = {"new": "first seen in this file", "ongoing": "this file and the previous",
                     "back": "returned after a gap", "quiet": "nothing in this file"}
            tiles += [_tile(_badge(s), counts[s], hints[s], f"/?status={s}", status_filter == s) for s in STATUSES]
            if not flash:
                tiles.append(_tile("Latest file", f"{latest.added:,}",
                                   f"added &middot; {latest.duplicates} dup &middot; {latest.invalid} invalid"))
            overview = f'<div class="tiles" style="margin-bottom:16px">{"".join(tiles)}</div>'

        if views:
            top = max((v.impact for v in views), default=0) or 1
            rows = []
            for rank, v in enumerate(views, start=1):
                head, message = _split_title(v)
                width = 100 * v.impact / top
                caught = " caught" if v.current_fatal_users == 0 and v.current_caught_only_users else ""
                change = ""
                if v.current_reports and v.previous_users:
                    delta = v.user_change
                    change = f'<span class="{"up" if delta > 0 else "down"}">{delta:+d}</span>' if delta else ""
                rows.append(
                    f"<tr><td class=rank>{rank}</td>"
                    f"<td>{_badge(v.status)}</td>"
                    f"<td class=id><a href='/issue/{v.id}'>{v.display_id}</a></td>"
                    f"<td class=title><a href='/issue/{v.id}'>{_e(head)}</a>"
                    f"{f'<span class=msg>{_e(message)}</span>' if message else ''}</td>"
                    f"<td class=bar><span class=num>{v.impact:g}</span>"
                    f"<div class='fill{caught}' style='width:{width:.1f}%'></div></td>"
                    f"<td class=n>{v.current_users:,} {change}</td><td class=n>{v.current_reports:,}</td>"
                    f"<td class=n>{v.users:,}</td><td class=n>{v.reports:,}</td>"
                    f"<td>{_when(v.first_seen)}</td><td>{_when(v.last_seen)}</td><td>{_chips(v.releases)}</td></tr>"
                )
            table = (
                "<table><thead><tr><th>#</th><th>Status</th><th>ID</th><th>Issue</th><th>Impact now</th>"
                "<th class=n>Users now</th><th class=n>Reports now</th><th class=n>Users</th><th class=n>Reports</th>"
                "<th>First report</th><th>Last report</th><th>Releases</th></tr></thead><tbody>"
                + "".join(rows) + "</tbody></table>"
            )
        elif all_views:
            table = f"<div class='card empty'>No issues with status {_badge(status_filter)} right now.</div>"
        else:
            table = ("<div class='card empty'><h2>No issues yet</h2>"
                     "<p>Ingest the first weekly file above to get started.</p></div>")

        heading = f"Issues after file #{latest.seq} &middot; {_e(latest.name)}" if latest else "Crash issues"
        body = (
            f"<h1>{heading}</h1>"
            f"<p class=sub>Most important first. <b>Impact</b> = people hit in the latest file: a user with a crash "
            f"counts 1, a user with only a caught error counts {CAUGHT_WEIGHT:g}. Users, reports, first/last report "
            f"and releases are cumulative over all files.</p>"
            f"{toolbar}{flash}{overview}{table}"
        )
        return _page("Crash issues", body, files)

    def _issue(self, issue_id: int | None) -> bytes:
        engine = Engine(self.db_path)
        try:
            files = engine.store.files()
            view = find_issue(engine.store, issue_id) if issue_id is not None else None
            if view is None:
                raise _NotFound()
            history = issue_history(engine.store, view.id)
            example = example_trace(engine.store, view.id)
            meta = get_report(engine.store, example[0]) if example else None
        finally:
            engine.close()
        head, message = _split_title(view)
        tiles = "".join([
            _tile("Impact now", f"{view.impact:g}",
                  f"{view.current_fatal_users} crashed &middot; {view.current_caught_only_users} caught only"),
            _tile("Users", f"{view.users:,}", f"{view.current_users:,} in the latest file"),
            _tile("Reports", f"{view.reports:,}", f"{view.current_reports:,} in the latest file &middot; "
                                                   f"{view.crashed_reports:,} crashed the app"),
            _tile("First report", _when(view.first_seen)),
            _tile("Last report", _when(view.last_seen)),
        ])
        most = max((h.reports for h in history), default=0) or 1
        history_rows = "".join(
            f"<tr><td class=id>#{h.seq}</td><td>{_e(h.name)}</td>"
            f"<td class=n><span class=mini style='width:{60 * h.reports / most:.0f}px'></span>{h.reports:,}</td>"
            f"<td class=n>{h.users:,}</td><td>{_badge(h.status)}</td></tr>" for h in history
        )
        variants = ""
        if len(view.aliases) > 1:
            items = "".join(
                f"<li>{_e(describe_key(k))} <span>&mdash; {_e(RULE_NAMES.get(how, how))}</span></li>"
                for k, how in view.aliases
            )
            variants = f"<h2>Code variants grouped here</h2><div class=card><ul class=variants>{items}</ul></div>"
        trace_html = ""
        if example:
            where = f" &middot; release {_e(meta.release)} &middot; {_e(meta.device)}" if meta else ""
            trace_html = (
                f"<h2>Example stack trace</h2><p class=sub>Most recent report {_e(example[0])}{where}</p>"
                f"<pre class=trace>{_highlight_trace(example[1])}</pre>"
                f"<p class=legend>Highlighted lines (&#9656;) are the app's own code.</p>"
            )
        body = (
            f"<div class=crumbs><a href='/'>&larr; All issues</a></div>"
            f"<div class=head>{_badge(view.status)}<span class=id>{view.display_id}</span></div>"
            f"<h1>{_e(head)}</h1><p class=sub>{_e(message) or _e(short_type(view.title.split(' ')[0]))}</p>"
            f"<div class=tiles>{tiles}</div>"
            f"<div class=grid2><div><h2>Releases</h2><div class=card>{_chips(view.releases)}</div>"
            f"{variants}<p><a href='/issue/{view.id}/reports'><b>View all {view.reports} reports &rarr;</b></a></p></div>"
            f"<div><h2>History</h2><table><thead><tr><th>File</th><th>Name</th><th class=n>Reports</th>"
            f"<th class=n>Users</th><th>Status after file</th></tr></thead><tbody>{history_rows}</tbody></table></div></div>"
            f"{trace_html}"
        )
        return _page(view.display_id, body, files)

    def _reports(self, issue_id: int | None, offset: int) -> bytes:
        engine = Engine(self.db_path)
        try:
            files = engine.store.files()
            view = find_issue(engine.store, issue_id) if issue_id is not None else None
            if view is None:
                raise _NotFound()
            total, rows = issue_reports(engine.store, view.id, limit=PAGE_SIZE, offset=offset)
        finally:
            engine.close()
        body_rows = "".join(
            f"<tr><td class=id>{_e(r.report_id)}</td><td>{_when_inline(r.time)}</td><td><span class=chip>{_e(r.release)}</span></td>"
            f"<td class=id>{_e(r.user or '-')}</td>"
            f"<td>{'<span class=yes>crashed</span>' if r.crashed else '<span class=no>caught</span>'}</td>"
            f"<td>#{r.file_seq}</td><td>{_e(r.device)}</td></tr>" for r in rows
        )
        nav = []
        if offset > 0:
            nav.append(f"<a href='/issue/{view.id}/reports?offset={max(0, offset - PAGE_SIZE)}'>&larr; Previous</a>")
        if offset + len(rows) < total:
            nav.append(f"<a href='/issue/{view.id}/reports?offset={offset + PAGE_SIZE}'>Next &rarr;</a>")
        pager = (f"<div class=pager><span class=sub style='margin:0'>Showing {offset + 1 if rows else 0}&ndash;"
                 f"{offset + len(rows)} of {total:,}, oldest first</span>{''.join(nav)}</div>")
        head, _ = _split_title(view)
        body = (
            f"<div class=crumbs><a href='/'>All issues</a> / <a href='/issue/{view.id}'>{view.display_id}</a></div>"
            f"<div class=head>{_badge(view.status)}<span class=id>{view.display_id}</span></div>"
            f"<h1>Reports of {view.display_id}</h1><p class=sub>{_e(view.title)}</p>{pager}"
            "<table><thead><tr><th>Report</th><th>Time</th><th>Release</th><th>User</th><th>Outcome</th><th>File</th>"
            f"<th>Device</th></tr></thead><tbody>{body_rows}</tbody></table>{pager}"
        )
        return _page(f"Reports of {view.display_id}", body, files)


def make_server(db_path: str, host: str = "127.0.0.1", port: int = 8000) -> HTTPServer:
    handler = type("Handler", (_Handler,), {"db_path": db_path})
    return HTTPServer((host, port), handler)


def serve(db_path: str, host: str = "127.0.0.1", port: int = 8000) -> int:
    server = make_server(db_path, host, port)
    print(f"crashcat web UI on http://{host}:{server.server_port}  (state: {db_path}; Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
