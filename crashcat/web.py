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
from crashcat.issues import (
    example_trace,
    find_issue,
    get_report,
    issue_history,
    issue_reports,
    load_issues,
    parse_issue_id,
)
from crashcat.ranking import CAUGHT_WEIGHT
from crashcat.render import describe_key

PAGE_SIZE = 100

_CSS = """
body{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:24px;color:#1f2328;background:#fafafa}
h1{font-size:22px;margin:0 0 4px} h2{font-size:17px;margin:24px 0 8px}
a{color:#0b5cad;text-decoration:none} a:hover{text-decoration:underline}
table{border-collapse:collapse;background:#fff;font-size:13px;width:100%}
th,td{border-bottom:1px solid #e3e6ea;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#f0f2f5;font-weight:600;white-space:nowrap} td.n{text-align:right;white-space:nowrap}
.badge{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600}
.new{background:#ffe1e1;color:#a40e26}.ongoing{background:#fff1c9;color:#7a5200}
.back{background:#ead9ff;color:#5a189a}.quiet{background:#e5e8ec;color:#57606a}
.box{background:#fff;border:1px solid #e3e6ea;border-radius:6px;padding:12px 16px;margin:12px 0}
.muted{color:#57606a;font-size:13px} pre{background:#0d1117;color:#e6edf3;padding:12px;overflow:auto;font-size:12px;border-radius:6px}
form{display:inline-block;margin:4px 16px 4px 0} input[type=text]{width:420px;padding:4px}
.warn{color:#a40e26} .kv td:first-child{color:#57606a;width:160px}
"""


class _NotFound(Exception):
    pass


def _e(value) -> str:
    return html.escape(str(value), quote=True)


def _badge(status: str | None) -> str:
    return f'<span class="badge {_e(status or "")}">{_e(status or "-")}</span>'


def _when(timestamp: str) -> str:
    return _e(timestamp.replace("T", " ").replace("Z", " UTC")) if timestamp else ""


def _page(title: str, body: str) -> bytes:
    return (f"<!DOCTYPE html><html lang=en><head><meta charset=utf-8><title>{_e(title)}</title>"
            f"<style>{_CSS}</style></head><body>{body}</body></html>").encode("utf-8")


def _summary_html(result: IngestResult) -> str:
    reasons = ", ".join(f"{_e(r)} {n}" for r, n in result.invalid_reasons.most_common())
    rows = [("Reports in file", result.blocks), ("Added to issues", result.added),
            ("Duplicates", result.duplicates), ("Invalid", f"{result.invalid}" + (f" ({reasons})" if reasons else "")),
            ("New issues", len(result.new_issue_ids))]
    body = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in rows)
    for key, issue_id, rule in result.matched:
        body += (f"<tr><td>Code change</td><td>ISSUE-{issue_id:04d} now also covers {_e(describe_key(key))} "
                 f"({_e(rule)})</td></tr>")
    warnings = "".join(f'<p class="warn">Warning: {_e(w)}</p>' for w in result.warnings)
    return (f'<div class="box"><b>Processed file #{result.seq}: {_e(result.name)}</b>'
            f'<table class="kv">{body}</table>{warnings}</div>')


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
            self._send(_page("Error", f"<h1>Something went wrong</h1><pre>{detail}</pre><a href='/'>Back</a>"), 500)

    def do_GET(self):
        self._guard(self._get)

    def do_POST(self):
        self._guard(self._post)

    # --- routes -----------------------------------------------------------------------

    def _get(self):
        try:
            self._route_get()
        except _NotFound:
            self._send(_page("Not found", "<h1>No such issue</h1><a href='/'>Back</a>"), 404)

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
            return self._index(flash=f'<p class="warn">No such file: {_e(path)}</p>')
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
        return self._index(flash='<p class="warn">No file was uploaded.</p>')

    # --- pages ------------------------------------------------------------------------

    def _index(self, status_filter: str = "", flash: str = "") -> bytes:
        engine = Engine(self.db_path)
        try:
            files = engine.store.files()
            views = load_issues(engine.store)
        finally:
            engine.close()
        if status_filter:
            views = [v for v in views if v.status == status_filter]
        latest = files[-1] if files else None
        forms = (
            '<div class="box"><form method=post action="/ingest">Ingest file by path: '
            '<input type=text name=path placeholder="C:\\data\\reports-week1.txt"> <button>Ingest</button></form>'
            '<form method=post action="/upload" enctype="multipart/form-data">or upload: '
            '<input type=file name=file> <button>Upload &amp; ingest</button></form>'
            '<form method=post action="/reset" onsubmit="return confirm(\'Forget every processed file?\')">'
            '<button>Reset</button></form></div>'
        )
        processed = " &rarr; ".join(f"#{f.seq} {_e(f.name)}" for f in files) or "none yet"
        filters = " ".join(
            f'<a href="/?status={s}">{_badge(s)}</a>' for s in ("new", "ongoing", "back", "quiet")
        ) + ' <a href="/">all</a>'
        rows = []
        for rank, v in enumerate(views, start=1):
            rows.append(
                f"<tr><td class=n>{rank}</td><td><a href='/issue/{v.id}'>{v.display_id}</a></td>"
                f"<td>{_badge(v.status)}</td><td><a href='/issue/{v.id}'>{_e(v.title)}</a></td>"
                f"<td class=n>{v.impact:g}</td><td class=n>{v.current_users}</td><td class=n>{v.current_reports}</td>"
                f"<td class=n>{v.users}</td><td class=n>{v.reports}</td>"
                f"<td>{_when(v.first_seen)}</td><td>{_when(v.last_seen)}</td><td>{_e(', '.join(v.releases))}</td></tr>"
            )
        table = (
            "<table><tr><th>#</th><th>ID</th><th>Status</th><th>Title</th><th>Impact</th><th>Users now</th>"
            "<th>Reports now</th><th>Users</th><th>Reports</th><th>First report</th><th>Last report</th>"
            "<th>Releases</th></tr>" + "".join(rows) + "</table>"
        ) if rows else "<p class=muted>No issues yet.</p>"
        heading = f"after file #{latest.seq} ({_e(latest.name)})" if latest else ""
        last_summary = ""
        if latest and not flash:
            last_summary = (f'<p class=muted>Latest file: {latest.blocks} reports, {latest.added} added to issues, '
                            f'{latest.duplicates} duplicates, {latest.invalid} invalid, {latest.new_issues} new issues.</p>')
        body = (
            f"<h1>Crash issues {heading}</h1><p class=muted>Files processed: {processed}</p>{flash}{last_summary}{forms}"
            f"<p class=muted>Most important first. Impact = people hit in the latest file: a user with a crash counts 1, "
            f"a user with only a caught error counts {CAUGHT_WEIGHT:g}. Totals are cumulative.</p>"
            f"<p>{filters}</p>{table}"
        )
        return _page("Crash issues", body)

    def _issue(self, issue_id: int | None) -> bytes:
        engine = Engine(self.db_path)
        try:
            view = find_issue(engine.store, issue_id) if issue_id is not None else None
            if view is None:
                raise _NotFound()
            history = issue_history(engine.store, view.id)
            example = example_trace(engine.store, view.id)
            meta = get_report(engine.store, example[0]) if example else None
        finally:
            engine.close()
        facts = [
            ("Status", _badge(view.status)),
            ("Impact now", f"{view.impact:g} ({view.current_fatal_users} users crashed, "
                           f"{view.current_caught_only_users} only hit a caught error)"),
            ("Reports", f"{view.reports} total, {view.current_reports} in the latest file "
                        f"({view.crashed_reports} crashed the app)"),
            ("Users", f"{view.users} total, {view.current_users} in the latest file"),
            ("First report", _when(view.first_seen)), ("Last report", _when(view.last_seen)),
            ("Releases", _e(", ".join(view.releases))),
        ]
        if len(view.aliases) > 1:
            facts.append(("Code variants", "<br>".join(f"{_e(describe_key(k))} [{_e(how)}]" for k, how in view.aliases)))
        facts_html = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in facts)
        history_html = "".join(
            f"<tr><td>#{h.seq}</td><td>{_e(h.name)}</td><td class=n>{h.reports}</td><td class=n>{h.users}</td>"
            f"<td>{_badge(h.status)}</td></tr>" for h in history
        )
        trace_html = ""
        if example:
            where = f", release {_e(meta.release)}, {_e(meta.device)}" if meta else ""
            trace_html = (f"<h2>Example stack trace</h2><p class=muted>Most recent report {_e(example[0])}{where}</p>"
                          f"<pre>{_e(example[1])}</pre>")
        body = (
            f"<p><a href='/'>&larr; All issues</a></p><h1>{view.display_id}: {_e(view.title)}</h1>"
            f"<table class=kv>{facts_html}</table>"
            f"<p><a href='/issue/{view.id}/reports'>View all {view.reports} reports &rarr;</a></p>"
            f"<h2>History</h2><table><tr><th>File</th><th>Name</th><th>Reports</th><th>Users</th>"
            f"<th>Status after file</th></tr>{history_html}</table>{trace_html}"
        )
        return _page(view.display_id, body)

    def _reports(self, issue_id: int | None, offset: int) -> bytes:
        engine = Engine(self.db_path)
        try:
            view = find_issue(engine.store, issue_id) if issue_id is not None else None
            if view is None:
                raise _NotFound()
            total, rows = issue_reports(engine.store, view.id, limit=PAGE_SIZE, offset=offset)
        finally:
            engine.close()
        body_rows = "".join(
            f"<tr><td>{_e(r.report_id)}</td><td>{_when(r.time)}</td><td>{_e(r.release)}</td><td>{_e(r.user or '-')}</td>"
            f"<td>{'yes' if r.crashed else 'no'}</td><td>#{r.file_seq}</td><td>{_e(r.device)}</td></tr>" for r in rows
        )
        nav = []
        if offset > 0:
            nav.append(f"<a href='/issue/{view.id}/reports?offset={max(0, offset - PAGE_SIZE)}'>&larr; previous</a>")
        if offset + len(rows) < total:
            nav.append(f"<a href='/issue/{view.id}/reports?offset={offset + PAGE_SIZE}'>next &rarr;</a>")
        body = (
            f"<p><a href='/issue/{view.id}'>&larr; {view.display_id}</a></p><h1>Reports of {view.display_id}</h1>"
            f"<p class=muted>{_e(view.title)}<br>Showing {offset + 1 if rows else 0}-{offset + len(rows)} of {total}, "
            f"oldest first.</p><p>{' | '.join(nav)}</p>"
            "<table><tr><th>Report</th><th>Time</th><th>Release</th><th>User</th><th>Crashed</th><th>File</th>"
            f"<th>Device</th></tr>{body_rows}</table><p>{' | '.join(nav)}</p>"
        )
        return _page(f"Reports of {view.display_id}", body)


def make_server(db_path: str, host: str = "127.0.0.1", port: int = 8000) -> HTTPServer:
    handler = type("Handler", (_Handler,), {"db_path": db_path})
    return HTTPServer((host, port), handler)


def serve(db_path: str, host: str = "127.0.0.1", port: int = 8000) -> int:
    server = make_server(db_path, host, port)
    print(f"crashcat web UI on http://{host}:{server.server_port}  (state: {db_path}; Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
