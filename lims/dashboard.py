"""Processing dashboard: where every library and workflow run is, and what is waiting on a person.

Read-only. Built from the automation records (deliveries, libraries, runs, tasks); nothing here changes them.
"""
from datetime import datetime, timedelta, timezone

from . import automation as A
from .db import format_serial

# Library states in pipeline order, with the label people see.
LIBRARY_STAGES = [
    ("submitted", "Submitted", "sent for sequencing; no data yet"),
    ("proposed", "Data in", "files arrived; waiting for a person to confirm them"),
    ("confirmed", "Confirmed", "waiting for QC to start"),
    ("qc_running", "In QC", "the QC workflow is running"),
    ("eligible", "Eligible", "passed the gate; ready for analysis"),
    ("blocked", "Blocked", "failed QC or the identity check; a person decides"),
]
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
    return {"library_id": lid, "label": output_id or f"L{lid}", "library_type": library_type,
            "tag": lt["tag"] if lt else None, "state": state,
            "lims_number": format_serial(serial) if serial is not None else None}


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
            "progress": p, "percent": pct, "stale": stale, "inputs": inputs.get(r["id"], [])}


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
    counts = {k: 0 for k, _, _ in LIBRARY_STAGES}
    for r in conn.execute("SELECT state, count(*) AS n FROM library GROUP BY state"):
        if r["state"] in counts:
            counts[r["state"]] = r["n"]
    stages = [{"state": k, "label": label, "help": help_, "n": counts[k]} for k, label, help_ in LIBRARY_STAGES]

    # waiting on a person
    deliveries = []
    for d in conn.execute("SELECT * FROM delivery WHERE state IN ('awaiting_association','incomplete') ORDER BY id"):
        n_files = conn.execute("SELECT count(*) AS n FROM delivery_file WHERE delivery_id=? AND is_reads=1",
                               (d["id"],)).fetchone()["n"]
        since_ts = _parse(d["completed_at"] or d["last_upload_at"])
        deliveries.append({"delivery_id": A.fmt("d", d["id"]), "vendor": d["vendor_code"], "folder": d["folder"],
                           "state": d["state"], "reads_files": n_files,
                           "waiting": duration((now - since_ts).total_seconds()) if since_ts else ""})
    blocked = []
    for lib in conn.execute("SELECT l.*, s.serial, s.participant_id FROM library l LEFT JOIN sample s ON s.sample_id = l.sample_id "
                            "WHERE l.state='blocked' ORDER BY l.state_changed_at"):
        qc, ident = A.qc_results(conn, lib)
        qc_ok, id_ok = A.gate_status(conn, lib)
        why = [f"{name} {status or 'not recorded'}" for name, status, ok in
               (("QC", qc["status"], qc_ok), ("identity", ident["status"], id_ok)) if not ok]
        blocked.append({**_lib_chip(lib["id"], lib["output_id"], lib["library_type"], lib["state"], lib["serial"], types),
                        "participant": lib["participant_id"], "why": ", ".join(why) or "see the library",
                        "waiting": duration((now - _parse(lib["state_changed_at"])).total_seconds())})
    tasks = [A.task_dict(conn, t) for t in conn.execute("SELECT * FROM task WHERE state='open' ORDER BY id")]
    for t in tasks:
        t["waiting"] = duration((now - _parse(t["created"])).total_seconds())

    # per participant: each library's stage and the latest run of each workflow
    parts = {}
    for lib in conn.execute("SELECT l.id, l.output_id, l.library_type, l.state, s.serial, s.participant_id FROM library l "
                            "JOIN sample s ON s.sample_id = l.sample_id WHERE l.state <> 'withdrawn' ORDER BY l.id"):
        parts.setdefault(lib["participant_id"], {"libraries": [], "runs": {}})["libraries"].append(
            _lib_chip(lib["id"], lib["output_id"], lib["library_type"], lib["state"], lib["serial"], types))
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
                                              for k, label, _ in LIBRARY_STAGES],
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
                   "needs_person": sum(1 for d in deliveries if d["state"] == "awaiting_association") + len(blocked) + len(tasks),
                   "succeeded_7d": fin.get("succeeded", 0), "failed_7d": fin.get("failed", 0)},
        "active": active_v, "recent": recent_v, "recent_days": RECENT_DAYS, "stages": stages,
        "deliveries": deliveries, "blocked": blocked, "tasks": tasks,
        "participants": participants, "workflows": wf_seen,
    }
