"""Run summaries (build spec, Results).

The worker's summarizer for a workflow reads a succeeded run's result files and sends a summary in the
contract's RunSummary shape (igi-automaton contracts/openapi/lims-automation.yaml): headline values, sections of
facts and tables, links to files. The LIMS checks the shape, keeps the latest summary per run and draws every
workflow's summary the same way. It never parses workflow files itself, so a new workflow needs no change here.
"""
import json
import re

from . import automation as A

STATUSES = ("ok", "partial", "failed")
HINTS = ("ok", "warn", "fail")
SUMMARIZER = re.compile(r"[a-z][a-z0-9_-]{0,39}/[0-9]{1,4}")
MAX_BYTES = 512 * 1024


def _text(v, n):
    return isinstance(v, str) and len(v) <= n


def _value(v):
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)) or _text(v, 300)


def _fact(f, where, problems):
    if not isinstance(f, dict) or set(f) - {"label", "value", "hint", "note"} or not {"label", "value"} <= set(f):
        problems.append(f"{where}: a fact has label and value, and may have hint and note")
        return
    if not (_text(f["label"], 80) and f["label"]):
        problems.append(f"{where}: a label is 1 to 80 characters")
    if not _value(f["value"]):
        problems.append(f"{where}: a value is a number, null or text of at most 300 characters")
    if "hint" in f and f["hint"] not in HINTS:
        problems.append(f"{where}: a hint is ok, warn or fail")
    if "note" in f and not _text(f["note"], 300):
        problems.append(f"{where}: a note is at most 300 characters")


def _table(t, where, problems):
    if not isinstance(t, dict) or set(t) - {"caption", "columns", "rows", "row_hints", "total"} \
            or not {"columns", "rows", "total"} <= set(t):
        problems.append(f"{where}: a table has columns, rows and total, and may have caption and row_hints")
        return
    cols, rows = t["columns"], t["rows"]
    if not (isinstance(cols, list) and 1 <= len(cols) <= 16 and all(_text(c, 60) for c in cols)):
        problems.append(f"{where}: 1 to 16 columns of at most 60 characters")
        cols = []
    if not (isinstance(rows, list) and len(rows) <= 50
            and all(isinstance(r, list) and len(r) <= 16 and all(_value(v) for v in r) for r in rows)):
        problems.append(f"{where}: at most 50 rows of at most 16 values")
    if not (isinstance(t["total"], int) and not isinstance(t["total"], bool) and t["total"] >= 0):
        problems.append(f"{where}: total is a count")
    if "caption" in t and not _text(t["caption"], 300):
        problems.append(f"{where}: a caption is at most 300 characters")
    if "row_hints" in t and not (isinstance(t["row_hints"], list) and len(t["row_hints"]) <= 50
                                 and all(h is None or h in HINTS for h in t["row_hints"])):
        problems.append(f"{where}: row_hints are ok, warn, fail or null, one per row")


def _file(f, where, problems):
    if not isinstance(f, dict) or set(f) - {"label", "uri", "note"} or not {"label", "uri"} <= set(f):
        problems.append(f"{where}: a file has label and uri, and may have a note")
        return
    if not (_text(f["label"], 100) and f["label"]):
        problems.append(f"{where}: a file label is 1 to 100 characters")
    if not A._is("gcs_uri", f["uri"]):
        problems.append(f"{where}: a file uri is a gs:// URI")
    if "note" in f and not _text(f["note"], 300):
        problems.append(f"{where}: a note is at most 300 characters")


def check(body):
    """Raises Invalid unless body is a RunSummary."""
    need = {"schema_version", "summarizer", "status", "headline", "sections", "problems"}
    if not isinstance(body, dict) or set(body) != need:
        raise A.Invalid("a summary has exactly " + ", ".join(sorted(need)))
    if len(json.dumps(body)) > MAX_BYTES:
        raise A.Invalid("a summary is at most 512 KiB")
    problems = []
    if body["schema_version"] != 1:
        problems.append("schema_version must be 1")
    if not (isinstance(body["summarizer"], str) and SUMMARIZER.fullmatch(body["summarizer"])):
        problems.append("summarizer is a name and version, like immunonx/1")
    if body["status"] not in STATUSES:
        problems.append("status is ok, partial or failed")
    head = body["headline"]
    if not (isinstance(head, list) and len(head) <= 8):
        problems.append("headline is a list of at most 8 facts")
    else:
        for f in head:
            _fact(f, "headline", problems)
    secs = body["sections"]
    if not (isinstance(secs, list) and len(secs) <= 20):
        problems.append("sections is a list of at most 20")
        secs = []
    for s in secs:
        if not isinstance(s, dict) or set(s) - {"title", "note", "facts", "tables", "files"} or "title" not in s:
            problems.append("a section has a title and may have note, facts, tables and files")
            continue
        where = f"section {str(s['title'])[:40]}"
        if not (_text(s["title"], 80) and s["title"]):
            problems.append(f"{where}: a title is 1 to 80 characters")
        if "note" in s and not _text(s["note"], 1000):
            problems.append(f"{where}: a note is at most 1000 characters")
        for key, most, each in (("facts", 40, _fact), ("tables", 6, _table), ("files", 40, _file)):
            if key in s:
                if not (isinstance(s[key], list) and len(s[key]) <= most):
                    problems.append(f"{where}: at most {most} {key}")
                    continue
                for x in s[key]:
                    each(x, where, problems)
    if not (isinstance(body["problems"], list) and len(body["problems"]) <= 50
            and all(_text(p, 300) for p in body["problems"])):
        problems.append("problems is a list of at most 50 texts of at most 300 characters")
    if problems:
        raise A.Invalid(problems[:20])


def put(conn, run_id, body):
    """The worker's summary of a succeeded run; replaces any earlier one."""
    r = A._run_row(conn, run_id)
    check(body)
    if r["state"] != "succeeded":
        raise A.Conflict("only a succeeded run takes a summary")
    updated = A.now()
    old = conn.execute("SELECT summarizer, status FROM run_summary WHERE run_id=?", (r["id"],)).fetchone()
    if old:
        conn.execute("UPDATE run_summary SET summarizer=?, status=?, summary_json=?, updated=? WHERE run_id=?",
                     (body["summarizer"], body["status"], json.dumps(body), updated, r["id"]))
    else:
        conn.execute("INSERT INTO run_summary(run_id, summarizer, status, summary_json, updated) VALUES (?,?,?,?,?)",
                     (r["id"], body["summarizer"], body["status"], json.dumps(body), updated))
    A._audit(conn, "workflow_run", A.fmt("r", r["id"]), "update", A.WORKER,
             before={"summary": dict(old)} if old else None,
             after={"summary": {"summarizer": body["summarizer"], "status": body["status"]}})
    return {"summarizer": body["summarizer"], "status": body["status"], "updated": updated}


def ref(conn, run_id):
    row = conn.execute("SELECT summarizer, status, updated FROM run_summary WHERE run_id=?", (run_id,)).fetchone()
    return dict(row) if row else None


def get(conn, run_id):
    row = conn.execute("SELECT summary_json, updated FROM run_summary WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        return None
    out = json.loads(row["summary_json"])
    out["updated"] = row["updated"]
    return out


def listing(conn, participant=None, workflow=None, limit=200):
    """Summarized runs, newest first, with their headline values."""
    where, params = [], []
    if participant:
        where.append("r.participant_id=?")
        params.append(participant)
    if workflow:
        where.append("r.workflow=?")
        params.append(workflow)
    sql = ("SELECT r.id, r.workflow, r.version, r.participant_id, r.ended, r.params_json, s.status, s.summarizer, "
           "s.summary_json, s.updated FROM run_summary s JOIN workflow_run r ON r.id = s.run_id"
           + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY r.ended DESC, r.id DESC LIMIT ?")
    out = []
    for row in conn.execute(sql, params + [limit]):
        body = json.loads(row["summary_json"])
        out.append({"run_id": A.fmt("r", row["id"]), "workflow": row["workflow"], "version": row["version"],
                    "participant": row["participant_id"], "ended": row["ended"], "status": row["status"],
                    "group": (json.loads(row["params_json"] or "{}") or {}).get("group"),
                    "headline": body.get("headline") or [], "problems": len(body.get("problems") or []),
                    "updated": row["updated"]})
    return out


def filters(conn):
    """Participants and workflows that have summaries, for the Results page's filters."""
    rows = conn.execute("SELECT DISTINCT r.participant_id, r.workflow FROM run_summary s "
                        "JOIN workflow_run r ON r.id = s.run_id").fetchall()
    return sorted({r["participant_id"] for r in rows}), sorted({r["workflow"] for r in rows})
