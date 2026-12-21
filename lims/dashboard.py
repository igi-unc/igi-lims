"""Analysis dashboard: where every library and workflow run is, and what is waiting on a person.

Read-only. Built from the automation records (deliveries, libraries, runs, tasks); nothing here changes them.
"""
import json

from flask import current_app
import re
from urllib.parse import quote
from datetime import datetime, timedelta, timezone

from . import automation as A
from .db import format_serial

# Library states in pipeline order, with the label people see.
# The main line a library moves along. The last three are not library states: they come from the analysis runs
# (every workflow except QC) that use an eligible library (library_stage).
LIBRARY_STAGES = [
    ("submitted", "Submitted", "sent for sequencing; no data yet"),
    ("proposed", "Data in", "files arrived; waiting for a person to confirm them"),
    ("confirmed", "Confirmed", "waiting for QC to start"),
    ("qc_running", "In QC", "the QC workflow is running"),
    ("eligible", "Eligible", "passed the gate; no analysis started yet"),
    ("analysis", "Running workflows", "an analysis workflow that uses it is queued or running"),
    ("summarizing", "Summarizing results", "the workflow finished; its results are being collected and published"),
    ("reports", "Reports available", "an analysis workflow that used it finished; its results are published"),
]
# Off the main line: a library leaves it here when QC or the identity check fails, until a person decides.
SIDE_STAGES = [("blocked", "Blocked", "failed QC or the identity check; a person decides")]
ALL_STAGES = LIBRARY_STAGES + SIDE_STAGES


def analysis_by_library(conn):
    """{library_id: stage} for eligible libraries used by analysis runs: analysis (queued or running),
    summarizing (running, the runner publishing results) or reports (a succeeded run). A new run in flight wins
    over results already published."""
    qc = [n for n, w in A.workflow_config()["workflows"].items() if w.get("trigger") == "on_confirmation"]
    q = ("SELECT i.library_id, r.state, r.progress_phase FROM workflow_run_input i JOIN workflow_run r ON r.id = i.run_id "
         "JOIN library l ON l.id = i.library_id WHERE l.state='eligible'")
    if qc:
        q += " AND r.workflow NOT IN (%s)" % ",".join("?" * len(qc))
    rank = {"reports": 1, "summarizing": 2, "analysis": 3}
    out = {}
    for r in conn.execute(q, qc):
        if r["state"] in ("queued", "running"):
            st = "summarizing" if r["state"] == "running" and r["progress_phase"] == "summarizing" else "analysis"
        elif r["state"] == "succeeded":
            st = "reports"
        else:
            continue
        if rank[st] > rank.get(out.get(r["library_id"]), 0):
            out[r["library_id"]] = st
    return out


def library_stage(state, library_id, analysis):
    return analysis.get(library_id, "eligible") if state == "eligible" else state
RECENT_DAYS = 14
STALE_MINUTES = 30          # a running run whose progress is older than this is flagged


def _parse(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if ts else None


def duration(seconds):
    """3 min, 2 h 14 min, 3 d 4 h."""
    if seconds is None:
        return ""
    m = int(seconds // 60)
    if m < 60:
        return f"{max(m, 0)} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} d {h} h" if h else f"{d} d"


def _inputs(conn, run_ids):
    """{run_id: [library summaries]} for the given runs."""
    out = {rid: [] for rid in run_ids}
    if not run_ids:
        return out
    rows = conn.execute(
        "SELECT i.run_id, l.id, l.output_id, l.library_type, l.state, s.serial FROM workflow_run_input i "
        "JOIN library l ON l.id = i.library_id LEFT JOIN sample s ON s.sample_id = l.sample_id "
        "WHERE i.run_id IN (%s) ORDER BY l.id" % ",".join("?" * len(run_ids)), tuple(run_ids)).fetchall()
    types = A.library_types()
    for r in rows:
        out[r["run_id"]].append(_lib_chip(r["id"], r["output_id"], r["library_type"], r["state"], r["serial"], types))
    return out


def _lib_chip(lid, output_id, library_type, state, serial, types):
    lt = types.get(library_type) if library_type else None
    return {"library_id": lid, "label": output_id or A.fmt("lib", lid), "library_type": library_type,
            "tag": lt["tag"] if lt else None, "state": state,
            "lims_number": format_serial(serial) if serial is not None else None}


def logs_url(results_uri):
    """The Cloud console page of a run's logs folder (<results_uri>_run/logs/, kept by the runner); None without one."""
    m = re.fullmatch(r"gs://([a-z0-9][a-z0-9._-]*[a-z0-9])/(.*)", results_uri or "")
    if not m:
        return None
    path = (m.group(2).rstrip("/") + "/" if m.group(2) else "") + "_run/logs/"
    return f"https://console.cloud.google.com/storage/browser/{m.group(1)}/{path}"


def _run_view(r, inputs, now):
    started, created, ended = _parse(r["started"]), _parse(r["created_at"]), _parse(r["ended"])
    p = A.run_progress(r)
    pct = None
    if p and p["tasks_total"]:
        pct = min(100, round(100 * p["tasks_completed"] / p["tasks_total"]))
    stale = None
    if r["state"] == "running":
        last = _parse(p["updated"]) if p else started
        if last and (now - last) > timedelta(minutes=STALE_MINUTES):
            stale = duration((now - last).total_seconds())
    if r["state"] in A.FINAL_RUN_STATES:
        elapsed = (ended - (started or created)).total_seconds() if ended else None
    else:
        elapsed = (now - (started or created)).total_seconds()
    return {"run_id": A.fmt("r", r["id"]), "workflow": r["workflow"], "version": r["version"],
            "participant": r["participant_id"], "attempt": r["attempt"], "trigger": r["trigger"], "state": r["state"],
            "cancel_requested": bool(r["cancel_requested"]), "flagged": bool(r["flagged"]), "detail_code": r["detail_code"],
            "created_at": r["created_at"], "started": r["started"], "ended": r["ended"],
            "elapsed": duration(elapsed), "waiting": duration((now - created).total_seconds()) if r["state"] == "queued" else "",
            "progress": p, "percent": pct, "stale": stale, "inputs": inputs.get(r["id"], []),
            "logs_url": logs_url(r["results_uri"]) if r["state"] != "queued" else None}


def parse_manifest(text):
    """(header, rows) of a tab-separated manifest; ([], []) without one."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return [], []
    header = lines[0].split("\t")
    return header, [ln.split("\t") + [""] * (len(header) - len(ln.split("\t"))) for ln in lines[1:]]


def run_page(conn, rid, now=None):
    now = now or datetime.now(timezone.utc)
    r = A._run_row(conn, rid)
    view = _run_view(r, _inputs(conn, [r["id"]]), now)
    header, rows = parse_manifest(r["manifest"])
    attempts = conn.execute("SELECT id, attempt, state, created_at, ended, detail_code, fresh FROM workflow_run "
                            "WHERE idempotency_key=? ORDER BY attempt", (r["idempotency_key"],)).fetchall()
    view.update({"manifest_header": header, "manifest_rows": rows, "manifest_text": r["manifest"],
                 "batch_job_id": r["batch_job_id"], "workflows_uri": r["workflows_uri"], "results_uri": r["results_uri"],
                 "bypass_ids": json.loads(r["bypass_ids_json"]), "created_by": r["created_by"],
                 "attempts": [{"run_id": A.fmt("r", a["id"]), "attempt": a["attempt"], "state": a["state"],
                               "created_at": a["created_at"], "ended": a["ended"], "detail_code": a["detail_code"],
                               "fresh": bool(a["fresh"])}
                              for a in attempts],
                 "results_url": _console_url(r["results_uri"]), "workflows_url": _console_url(r["workflows_uri"]),
                 "retention_days": (A.workflow_config().get("limits") or {}).get("workflows_bucket_retention_days"),
                 "live": bool(current_app.config.get("RUN_FILES")),
                 "fresh": bool(r["fresh"]),
                 "group": (json.loads(r["params_json"] or "{}") or {}).get("group"),
                 "summary": _summary_head(conn, r["id"]),
                 "pvacview": pvacview_links(view["workflow"], r["state"], r["results_uri"]),
                 "cancellable": r["state"] in ("queued", "running") and not r["cancel_requested"],
                 "retryable": r["state"] in ("failed", "cancelled") and attempts[-1]["attempt"] == r["attempt"]})
    return view


PVACVIEW_WORKFLOWS = {"immunonx"}   # runs whose results hold a pVACseq/ folder pVACview can open


def pvacview_links(workflow, state, results_uri):
    """Links that open a run's pVACseq candidates in pVACview (igi-automaton services/pvacview), class I and II,
    or None: only for a succeeded run of a workflow with pVACseq output, and only where a pVACview service is set
    (config PVACVIEW_URL, from LIMS_PVACVIEW_URL). The service reads the results bucket itself, so the link names the
    run's folder in it, <participant>/<workflow>/<run id>."""
    base = current_app.config.get("PVACVIEW_URL")
    m = re.fullmatch(r"gs://[a-z0-9][a-z0-9._-]*[a-z0-9]/([A-Za-z0-9._/-]+?)/?", results_uri or "")
    if not base or workflow not in PVACVIEW_WORKFLOWS or state != "succeeded" or not m:
        return None
    run = quote(m.group(1), safe="/")
    base = base.rstrip("/")
    return {"class_i": f"{base}/?run={run}", "class_ii": f"{base}/?run={run}&class=II"}


def _summary_head(conn, run_id):
    from . import results
    s = results.get(conn, run_id)
    return None if s is None else {"status": s["status"], "headline": s["headline"], "problems": len(s["problems"])}


def _console_url(uri):
    m = re.fullmatch(r"gs://([a-z0-9][a-z0-9._-]*[a-z0-9])/(.*)", uri or "")
    return f"https://console.cloud.google.com/storage/browser/{m.group(1)}/{m.group(2)}" if m else None


STAGE_LIST_MAX = 200      # libraries listed under a clicked stage; the rest are counted
STAGE_HOVER_MAX = 9       # a stage with at most this many libraries lists them on hover


def build(conn, now=None):
    now = now or datetime.now(timezone.utc)
    types = A.library_types()
    workflows = list(A.workflow_config()["workflows"])

    active = conn.execute("SELECT * FROM workflow_run WHERE state IN ('queued','running') "
                          "ORDER BY CASE state WHEN 'running' THEN 0 ELSE 1 END, id").fetchall()
    since = (now - timedelta(days=RECENT_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = conn.execute("SELECT * FROM workflow_run WHERE state IN ('succeeded','failed','cancelled') "
                          "AND COALESCE(ended, created_at) >= ? ORDER BY COALESCE(ended, created_at) DESC, id DESC LIMIT 25",
                          (since,)).fetchall()
    inputs = _inputs(conn, [r["id"] for r in list(active) + list(recent)])
    active_v = [_run_view(r, inputs, now) for r in active]
    recent_v = [_run_view(r, inputs, now) for r in recent]

    # library funnel
    analysis = analysis_by_library(conn)
    members = {k: [] for k, _, _ in ALL_STAGES}
    for r in conn.execute("SELECT l.id, l.output_id, l.library_type, l.state, s.serial, s.participant_id FROM library l "
                          "LEFT JOIN sample s ON s.sample_id = l.sample_id ORDER BY l.id"):
        st = library_stage(r["state"], r["id"], analysis)
        if st in members:
            chip = _lib_chip(r["id"], r["output_id"], r["library_type"], st, r["serial"], types)
            chip["participant"] = r["participant_id"]
            members[st].append(chip)

    def stage(k, label, help_):
        libs = members[k]
        return {"state": k, "label": label, "help": help_, "n": len(libs), "libraries": libs[:STAGE_LIST_MAX],
                "more": max(0, len(libs) - STAGE_LIST_MAX)}
    stages = [stage(*s) for s in LIBRARY_STAGES]
    side = [stage(*s) for s in SIDE_STAGES]

    # per participant: each library's stage and the latest run of each workflow
    parts = {}
    for lib in conn.execute("SELECT l.id, l.output_id, l.library_type, l.state, s.serial, s.participant_id FROM library l "
                            "JOIN sample s ON s.sample_id = l.sample_id WHERE l.state <> 'withdrawn' ORDER BY l.id"):
        parts.setdefault(lib["participant_id"], {"libraries": [], "runs": {}})["libraries"].append(
            _lib_chip(lib["id"], lib["output_id"], lib["library_type"], library_stage(lib["state"], lib["id"], analysis),
                      lib["serial"], types))
    for r in conn.execute("SELECT * FROM workflow_run ORDER BY id"):
        p = parts.setdefault(r["participant_id"], {"libraries": [], "runs": {}})
        p["runs"][r["workflow"]] = {"run_id": A.fmt("r", r["id"]), "state": r["state"], "attempt": r["attempt"],
                                    "percent": None}
        if r["state"] == "running" and r["progress_total"]:
            p["runs"][r["workflow"]]["percent"] = min(100, round(100 * (r["progress_completed"] or 0) / r["progress_total"]))
    order = {k: i for i, (k, _, _) in enumerate(LIBRARY_STAGES)}
    participants = []
    for pid in sorted(parts):
        libs = parts[pid]["libraries"]
        participants.append({"participant": pid, "libraries": libs, "runs": parts[pid]["runs"],
                             "stage_counts": [(k, label, sum(1 for x in libs if x["state"] == k))
                                              for k, label, _ in ALL_STAGES],
                             "furthest": max((order.get(x["state"], -1) for x in libs), default=-1)})
    wf_seen = [w for w in workflows if any(w in p["runs"] for p in participants)]
    wf_seen += sorted({w for p in participants for w in p["runs"]} - set(wf_seen))

    week = (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    finished = conn.execute("SELECT state, count(*) AS n FROM workflow_run WHERE state IN ('succeeded','failed') "
                            "AND COALESCE(ended, created_at) >= ? GROUP BY state", (week,)).fetchall()
    fin = {r["state"]: r["n"] for r in finished}
    auto = A.automation_state(conn)
    return {
        "generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "automation": auto,
        "totals": {"running": sum(1 for r in active_v if r["state"] == "running"),
                   "queued": sum(1 for r in active_v if r["state"] == "queued"),
                   "needs_person": queue_count(conn),
                   "succeeded_7d": fin.get("succeeded", 0), "failed_7d": fin.get("failed", 0)},
        "active": active_v, "recent": recent_v, "recent_days": RECENT_DAYS, "stages": stages, "side_stages": side,
        "hover_max": STAGE_HOVER_MAX,
        "participants": participants, "workflows": wf_seen,
    }


# ------------------------------------------------------------------ the Queue: what is waiting on a person

def queue_count(conn):
    """Deliveries to confirm + blocked libraries + open tasks (the menu badge)."""
    n = 0
    for sql in ("SELECT count(*) AS n FROM delivery WHERE state='awaiting_association'",
                "SELECT count(*) AS n FROM library WHERE state='blocked'",
                "SELECT count(*) AS n FROM task WHERE state='open' AND (snoozed_until IS NULL OR snoozed_until <= ?)"):
        n += conn.execute(sql, (A.now(),) if "snoozed_until" in sql else ()).fetchone()["n"]
    return n


def _go(label, endpoint, anchor="", **args):
    return {"label": label, "endpoint": endpoint, "args": args, "anchor": anchor}


def task_view(conn, t, now, types):
    """A task dict plus how long it has waited, links to where it is fixed, and the action that fits its kind."""
    t = dict(t)
    t["waiting"] = duration((now - _parse(t["created"])).total_seconds())
    t["go"], t["action"] = [], None
    kind, subj = t["kind"], t["subject"]
    if subj["type"] == "run":
        r = conn.execute("SELECT * FROM workflow_run WHERE id=?", (A.parse("r", subj["id"]),)).fetchone()
        t["go"].append(_go("Run page", "analysis.run", run_id=subj["id"]))
        if r is not None:
            newest = conn.execute("SELECT max(attempt) AS a FROM workflow_run WHERE idempotency_key=?",
                                  (r["idempotency_key"],)).fetchone()["a"]
            t["run"] = {"workflow": r["workflow"], "participant": r["participant_id"], "state": r["state"],
                        "attempt": r["attempt"], "detail_code": r["detail_code"], "message": r["progress_message"],
                        "retryable": r["state"] in ("failed", "cancelled") and newest == r["attempt"]}
            t["go"].append(_go(r["participant_id"], "participants.detail", participant_id=r["participant_id"]))
            if kind == "run_stale" and r["state"] in ("queued", "running"):
                t["action"] = {"type": "cancel_run", "run_id": subj["id"]}
    elif subj["type"] in ("delivery", "delivery_file"):
        did = str(subj["id"]).split("/", 1)[0]
        t["go"].append(_go(f"Delivery {did} in the Queue", "queue.index", anchor=f"#delivery-{did}"))
        d = conn.execute("SELECT state FROM delivery WHERE id=?", (A.parse("d", did),)).fetchone()
        if kind == "delivery_incomplete" and d is not None and d["state"] == "incomplete":
            t["action"] = {"type": "close_delivery", "delivery_id": did}
        if kind == "files_not_kept" and d is not None and d["state"] == "associated":
            files = [{"path": f["incoming_path"], "size": f["size"]} for f in conn.execute(
                "SELECT incoming_path, size FROM delivery_file WHERE delivery_id=? AND ignored=1 AND data_name IS NULL "
                "AND state != 'promoted' AND discarded_at IS NULL ORDER BY incoming_path", (A.parse("d", did),))]
            if files:
                t["action"] = {"type": "discard", "delivery_id": did, "files": files,
                               "grace_days": f"{A.discard_grace().total_seconds() / 86400:g}"}
    elif subj["type"] == "library":
        row = conn.execute("SELECT l.*, s.serial, s.participant_id FROM library l LEFT JOIN sample s ON s.sample_id = l.sample_id "
                           "WHERE l.id=?", (int(subj["id"]),)).fetchone()
        if row is not None:
            chip = _lib_chip(row["id"], row["output_id"], row["library_type"], row["state"], row["serial"], types)
            t["library"] = chip
            if chip["lims_number"]:
                t["go"].append(_go(f"Tube {chip['lims_number']}", "main.go", q=chip["lims_number"]))
            if row["participant_id"]:
                t["go"].append(_go(row["participant_id"], "participants.detail", participant_id=row["participant_id"]))
            if row["state"] == "blocked":
                t["go"].append(_go("Blocked libraries", "queue.index", anchor="#blocked"))
    elif subj["type"] == "participant":
        pid = str(subj["id"])
        t["go"].append(_go(pid, "participants.detail", participant_id=pid))
        if kind == "hla_alleles_needed":
            from . import groups as G
            t["go"].append(_go("Record HLA alleles", "participants.detail", anchor="#hla", participant_id=pid))
            wfs = A.workflow_config()["workflows"]
            t["action"] = {"type": "hla", "participant": pid,
                           "workflows": [n for n, w in wfs.items() if w.get("hla_typing") and G.needs_hla(conn, pid, n, w)]}
        if kind == "duplicate_library_type":
            code = t["dedupe_key"].rsplit(":", 1)[-1]
            libs = [_lib_chip(r["id"], r["output_id"], r["library_type"], r["state"], r["serial"], types) for r in conn.execute(
                "SELECT l.*, s.serial FROM library l JOIN sample s ON s.sample_id = l.sample_id WHERE s.participant_id=? "
                "AND l.library_type=? AND l.state NOT IN ('submitted','proposed','withdrawn') ORDER BY l.id", (pid, code))]
            if len(libs) > 1:
                t["action"] = {"type": "withdraw", "library_type": code, "libraries": libs}
    if kind == "missing_slack_id":
        t["go"].append(_go("Users", "admin.users"))
    t["snoozed"] = bool(t["snoozed_until"] and t["snoozed_until"] > now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return t


GATE_LABELS = {"qc_status": "QC result", "same_person": "identity check"}


READ_MARKS = (re.compile(r"(?<=[._])[RI][123](?=[._])"), re.compile(r"(?<=[._])[12](?=\.f(?:ast)?q)"))


def read_set(name):
    """The name a library's read files share: SQ00012_S1_L001_R1_001.fastq.gz, its R2 and I1 -> SQ00012_S1_L001__001.
    An explicit R1/R2/I1 marker wins; a bare _1/_2 counts only just before .fastq/.fq."""
    base = name.rsplit("/", 1)[-1]
    for mark in READ_MARKS:
        if mark.search(base):
            return mark.sub("", base, count=1)
    return base


def _choice(lib, note):
    if lib.get("topup_of"):
        bits = [f"top-up of {lib['library']}", lib["library_type"] or "type not set"]
        if lib["lims_number"]:
            bits.append(f"tube {lib['lims_number']}")
        return {"value": f"lib:{lib['library_id']}", "label": " · ".join(bits) + f" ({note}; gets a new output ID)"}
    bits = [lib["output_id"] or "no output ID yet", lib["library_type"] or "type not set"]
    if lib["lims_number"]:
        bits.append(f"tube {lib['lims_number']}")
    return {"value": f"lib:{lib['library_id']}", "label": " · ".join(bits) + f" ({note})"}


def _delivery_card(conn, d, now, waiting_libs):
    """One delivery to confirm: its reads files as read sets (R1 + R2 together), each with the worker's guess, and
    the libraries a set can belong to, grouped by participant (one delivery can hold several participants)."""
    det = A.delivery_detail(conn, d["id"])
    libs = {lib["library_id"]: lib for lib in det["libraries"] if lib["state"] == "proposed"}
    sets = {}
    for f in det["files"]:
        if not f["is_reads"]:
            continue
        guess = f["library_id"] if f["library_id"] in libs else None
        key = (read_set(f["incoming_path"]), guess)
        st = sets.setdefault(key, {"name": key[0], "files": [], "size": 0, "guess": guess, "ignored": True})
        st["files"].append({"path": f["incoming_path"], "name": f["incoming_path"].rsplit("/", 1)[-1]})
        st["size"] += f["size"] or 0
        st["ignored"] = st["ignored"] and f["ignored"]
    groups = {}
    for lib in libs.values():
        note = "proposed" if lib["submitted_at"] else "proposed, no submission recorded"
        groups.setdefault(lib["participant"] or "", []).append(_choice(lib, note) | {
            "new": not lib["submitted_at"] and not lib["topup_of"], "lims_number": lib["lims_number"] or "",
            "library_type": lib["library_type"] or ""})
    # More data for a library that already has some (a top-up), for the participants in this delivery
    for pid in sorted({lib["participant"] for lib in libs.values() if lib["participant"]}):
        for r in conn.execute("SELECT l.* FROM library l JOIN sample s ON s.sample_id = l.sample_id WHERE s.participant_id=? "
                              "AND l.topup_of IS NULL AND l.state IN (%s) ORDER BY l.id" % ",".join("?" * len(A.HAS_DATA)),
                              (pid,) + A.HAS_DATA):
            groups[pid].append({"value": f"topup:{r['id']}", "new": False,
                                "label": f"Top-up of {A.lib_name(r)} · {r['library_type']} ({A.fmt('lib', r['id'])}; "
                                         "gets a new output ID)"})
    for lib in waiting_libs:
        groups.setdefault(lib["participant"] or "", []).append(_choice(lib, "submitted, waiting for data") | {"new": False})
    rows = []
    for st in sets.values():
        lib = libs.get(st["guess"])
        st["choice"] = f"lib:{lib['library_id']}" if lib else ("ignore" if st["ignored"] else "")
        st["participant"] = (lib["participant"] if lib else "") or ""
        rows.append(st)
    rows.sort(key=lambda r: (r["participant"] == "", r["participant"], r["name"]))
    since = _parse(d["completed_at"] or d["last_upload_at"])
    return {"delivery_id": det["delivery_id"], "vendor": det["vendor"], "folder": det["folder"],
            "proposals": A.proposals_token(conn, d["id"]),
            "waiting": duration((now - since).total_seconds()) if since else "",
            "sets": rows, "reads_files": sum(len(r["files"]) for r in rows),
            "other_files": len(det["files"]) - sum(len(r["files"]) for r in rows),
            "participants": sorted({r["participant"] for r in rows if r["participant"]}),
            "choices": [{"participant": k or "No participant yet", "options": v}
                        for k, v in sorted(groups.items(), key=lambda kv: (kv[0] == "", kv[0]))]}


def queue(conn, now=None):
    now = now or datetime.now(timezone.utc)
    types = A.library_types()
    deliveries, from_vendor = [], []
    waiting_libs = A.list_libraries(conn, ["submitted"])
    for d in conn.execute("SELECT * FROM delivery WHERE state IN ('awaiting_association','incomplete') ORDER BY id"):
        if d["state"] == "awaiting_association":
            deliveries.append(_delivery_card(conn, d, now, waiting_libs))
        else:
            since = _parse(d["last_upload_at"])
            n = conn.execute("SELECT count(*) AS n FROM delivery_file WHERE delivery_id=? AND is_reads=1",
                             (d["id"],)).fetchone()["n"]
            from_vendor.append({"delivery_id": A.fmt("d", d["id"]), "vendor": d["vendor_code"], "folder": d["folder"],
                                "reads_files": n, "waiting": duration((now - since).total_seconds()) if since else ""})
    arriving = []
    for d in conn.execute("SELECT * FROM delivery WHERE state='receiving' ORDER BY id"):
        c = {r["state"]: r["n"] for r in conn.execute(
            "SELECT state, count(*) AS n FROM delivery_file WHERE delivery_id=? AND vendor_md5 IS NOT NULL GROUP BY state",
            (d["id"],))}
        listed = sum(c.values())
        since = _parse(d["last_upload_at"])
        arriving.append({"delivery_id": A.fmt("d", d["id"]), "vendor": d["vendor_code"], "folder": d["folder"],
                         "listed": listed, "checked": listed - c.get("landed", 0), "checking": c.get("landed", 0),
                         "mismatch": c.get("mismatch", 0),
                         "waiting": duration((now - since).total_seconds()) if since else ""})
    blocked = []
    for row in conn.execute("SELECT l.*, s.serial, s.participant_id FROM library l LEFT JOIN sample s ON s.sample_id = l.sample_id "
                            "WHERE l.state='blocked' ORDER BY l.state_changed_at"):
        qc, ident = A.qc_results(conn, row)
        qc_ok, id_ok = A.gate_status(conn, row)
        failing = [{"gate": gate, "label": GATE_LABELS[gate], "status": status or "not recorded"}
                   for gate, status, ok in (("qc_status", qc["status"], qc_ok), ("same_person", ident["status"], id_ok))
                   if not ok]
        blocked.append({**_lib_chip(row["id"], row["output_id"], row["library_type"], row["state"], row["serial"], types),
                        "participant": row["participant_id"], "failing": failing,
                        "why": ", ".join(f"{f['label']} {f['status']}" for f in failing) or "see the library",
                        "waiting": duration((now - _parse(row["state_changed_at"])).total_seconds())})
    every = [task_view(conn, A.task_dict(conn, t), now, types) for t in conn.execute("SELECT * FROM task WHERE state='open' ORDER BY id")]
    notes = {r["task_id"]: r["n"] for r in conn.execute(
        "SELECT task_id, count(*) AS n FROM task_note n JOIN task t ON t.id = n.task_id WHERE t.state='open' GROUP BY task_id")}
    for t in every:
        t["notes"] = notes.get(A.parse("t", t["task_id"]), 0)
    tasks = [t for t in every if not t["snoozed"]]
    snoozed = [t for t in every if t["snoozed"]]
    return {"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "deliveries": deliveries, "from_vendor": from_vendor,
            "arriving": arriving, "discards": A.pending_discards(conn),
            "blocked": blocked, "tasks": tasks, "snoozed": snoozed, "owners": A.task_owners(conn),
            "run_reasons": [r["meaning"] for r in A.run_reasons(conn)],
            "library_types": sorted(types), "count": len(deliveries) + len(blocked) + len(tasks)}


# ------------------------------------------------------------------ one task (Slack links here: /tasks/<id>)

NOTICE_STATES = {"claimed": "waiting to be posted", "sent": "posted", "failed": "could not be posted"}


def task_page(conn, task_id, now=None):
    now = now or datetime.now(timezone.utc)
    row = conn.execute("SELECT * FROM task WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise A.NotFound("no such task")
    t = task_view(conn, A.task_dict(conn, row), now, A.library_types())
    tid = t["task_id"]
    t.update(roles=json.loads(row["assignee_roles"]), created_by=row["created_by"], closed_by=row["closed_by"])
    notices = [{"template": n["template"].replace("_", " "), "state": NOTICE_STATES.get(n["state"], n["state"]),
                "sent": n["state"] == "sent", "created": n["created_at"], "mentions": len(json.loads(n["mentions_json"]))}
               for n in conn.execute("SELECT * FROM notification WHERE thread_key=? ORDER BY id", (f"task:{tid}",))]
    history = []
    for a in conn.execute("SELECT * FROM audit_log WHERE table_name='task' AND record_id=? ORDER BY id", (tid,)):
        after = json.loads(a["after_json"]) if a["after_json"] else {}
        if a["action"] == "insert":
            what = "opened"
        elif a["action"] == "close":
            what = "closed"
        elif a["action"] == "ping":
            what = "pinged on Slack"
        elif "owner" in after:
            what = f"assigned to {after['owner']}" if after["owner"] else "unassigned"
        elif "snoozed_until" in after:
            what = f"snoozed until {after['snoozed_until'][:16].replace('T', ' ')} UTC" if after["snoozed_until"] else "woken"
        elif "reminders_sent" in after:
            what = f"reminder {after['reminders_sent']} sent"
        else:
            what = a["action"]
        history.append({"ts": a["ts"], "username": a["username"], "what": what, "reason": a["reason"]})
    return {"task": t, "notes": A.task_notes(conn, task_id), "notices": notices, "history": history,
            "owners": A.task_owners(conn)}
