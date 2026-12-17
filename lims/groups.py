"""Analysis groups: a participant's libraries that are analysed together, LENS's Group (T0, T1, ...).

A participant with several timepoints or conditions has several groups. By default there is one per
collection holding tumor libraries, named T0, T1, ... in the order the collections were received, and every
normal library joins every group. The LIMS keeps a default group's members up to date as data arrives
(managed); a person may rename a group, choose its libraries (it is then theirs: the LIMS stops managing
it), add a group, or remove one. Members are libraries (their first data); a library's top-ups go with it.
Workflows run once per group, and the group's name becomes the manifest's Group column.
"""
from __future__ import annotations

import re

from . import automation as A

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")


def _roots(conn, participant):
    """The participant's libraries whose data arrived (their first data, not withdrawn), with collection and role."""
    types = A.library_types()
    out = []
    for r in conn.execute(
            "SELECT l.id, l.library_type, l.output_id, s.collection_id, c.received_date FROM library l "
            "JOIN sample s ON s.sample_id = l.sample_id LEFT JOIN collection c ON c.collection_id = s.collection_id "
            "WHERE s.participant_id=? AND l.topup_of IS NULL AND l.state IN (%s) ORDER BY l.id"
            % ",".join("?" * len(A.HAS_DATA)), (participant,) + A.HAS_DATA):
        t = types.get(r["library_type"]) or {}
        out.append({"id": r["id"], "library_type": r["library_type"], "output_id": r["output_id"],
                    "collection_id": r["collection_id"], "received_date": r["received_date"],
                    "normal": t.get("role") == "N"})
    return out


def _free_name(conn, participant, start):
    taken = {r["name"] for r in conn.execute(
        "SELECT name FROM analysis_group WHERE participant_id=? AND deleted_at IS NULL", (participant,))}
    i = start
    while f"T{i}" in taken:
        i += 1
    return f"T{i}"


def sync(conn, participant, user=A.WORKER):
    """Creates the default group of each collection holding tumor libraries (never again once a person removed
    it), and brings every managed group's members up to date: its collection's tumor libraries and every normal.
    Safe to repeat. Returns the participant's groups."""
    roots = _roots(conn, participant)
    normals = {r["id"] for r in roots if r["normal"]}
    by_coll = {}
    for r in roots:
        if not r["normal"] and r["collection_id"] is not None:
            by_coll.setdefault(r["collection_id"], {"date": r["received_date"] or "", "ids": set()})["ids"].add(r["id"])
    stamp = A.now()
    order = sorted(by_coll, key=lambda c: (by_coll[c]["date"], c))
    for i, coll in enumerate(order):
        if A._row(conn, "SELECT 1 FROM analysis_group WHERE participant_id=? AND collection_id=?", (participant, coll)):
            continue
        name = _free_name(conn, participant, i)
        gid = conn.execute("INSERT INTO analysis_group(participant_id, name, collection_id, managed, created_by, created_at) "
                           "VALUES (?,?,?,1,?,?)", (participant, name, coll, user, stamp)).lastrowid
        A._audit(conn, "analysis_group", gid, "insert", user,
                 after={"participant": participant, "name": name, "default_for_collection": coll})
    for g in conn.execute("SELECT * FROM analysis_group WHERE participant_id=? AND managed=1 AND deleted_at IS NULL",
                          (participant,)).fetchall():
        want = (by_coll.get(g["collection_id"], {}).get("ids") or set()) | normals
        _set_members(conn, g, want, user, audit=False)
    return groups(conn, participant)


def _set_members(conn, g, want, user, audit=True):
    have = {r["library_id"] for r in conn.execute("SELECT library_id FROM analysis_group_member WHERE group_id=?", (g["id"],))}
    for lid in sorted(want - have):
        conn.execute("INSERT INTO analysis_group_member(group_id, library_id) VALUES (?,?)", (g["id"], lid))
    for lid in sorted(have - want):
        conn.execute("DELETE FROM analysis_group_member WHERE group_id=? AND library_id=?", (g["id"], lid))
    if (want != have) and (audit or g["managed"]):
        A._audit(conn, "analysis_group", g["id"], "update", user,
                 before={"libraries": [A.fmt("lib", x) for x in sorted(have)]},
                 after={"libraries": [A.fmt("lib", x) for x in sorted(want)]})


def groups(conn, participant):
    """[{group_id, name, managed, collection, libraries: [{library_id, library, library_type, output_id, normal}]}]."""
    out = []
    for g in conn.execute("SELECT g.*, c.received_date FROM analysis_group g LEFT JOIN collection c "
                          "ON c.collection_id = g.collection_id WHERE g.participant_id=? AND g.deleted_at IS NULL "
                          "ORDER BY g.name", (participant,)):
        libs = []
        for r in conn.execute("SELECT l.* FROM analysis_group_member m JOIN library l ON l.id = m.library_id "
                              "WHERE m.group_id=? ORDER BY l.library_type, l.id", (g["id"],)):
            libs.append({"library_id": r["id"], "library": A.fmt("lib", r["id"]), "library_type": r["library_type"],
                         "output_id": r["output_id"], "state": r["state"]})
        out.append({"group_id": g["id"], "name": g["name"], "managed": bool(g["managed"]),
                    "collection_id": g["collection_id"], "received_date": g["received_date"], "libraries": libs})
    return out


def group_row(conn, participant, name):
    return A._row(conn, "SELECT * FROM analysis_group WHERE participant_id=? AND name=? AND deleted_at IS NULL",
                  (participant, name))


def member_roots(conn, group_id):
    return {r["library_id"] for r in conn.execute("SELECT library_id FROM analysis_group_member WHERE group_id=?", (group_id,))}


def _check(conn, participant, name, library_ids, gid=None):
    problems = []
    if not isinstance(name, str) or not NAME.match(name):
        problems.append("a group name is 1-32 letters, digits, '.', '_' or '-', starting with a letter or digit (e.g. T1)")
    else:
        other = group_row(conn, participant, name)
        if other is not None and other["id"] != gid:
            problems.append(f"{participant} already has a group named {name}")
    if library_ids is not None:
        mine = {r["id"] for r in _roots(conn, participant)}
        bad = [x for x in library_ids if x not in mine]
        if bad:
            problems.append("not a library of " + participant + " with data: " + ", ".join(A.fmt("lib", x) for x in bad))
    if problems:
        raise A.Invalid(problems)


def create(conn, user, participant, name, library_ids):
    """A person adds a group (a condition, or a timepoint the defaults do not split) with the libraries they choose."""
    ids = sorted({int(x) for x in library_ids or []})
    _check(conn, participant, name, ids)
    if not ids:
        raise A.Invalid("choose the group's libraries")
    gid = conn.execute("INSERT INTO analysis_group(participant_id, name, collection_id, managed, created_by, created_at) "
                       "VALUES (?,?,NULL,0,?,?)", (participant, name, user, A.now())).lastrowid
    for lid in ids:
        conn.execute("INSERT INTO analysis_group_member(group_id, library_id) VALUES (?,?)", (gid, lid))
    A._audit(conn, "analysis_group", gid, "insert", user,
             after={"participant": participant, "name": name, "libraries": [A.fmt("lib", x) for x in ids]})
    return gid


def update(conn, user, participant, group_id, name=None, library_ids=None):
    """Rename a group, or choose its libraries (the LIMS then stops managing it)."""
    g = A._row(conn, "SELECT * FROM analysis_group WHERE id=? AND participant_id=? AND deleted_at IS NULL",
               (group_id, participant))
    if g is None:
        raise A.NotFound("no such group")
    ids = sorted({int(x) for x in library_ids}) if library_ids is not None else None
    _check(conn, participant, name if name is not None else g["name"], ids, gid=g["id"])
    if ids is not None and not ids:
        raise A.Invalid("a group needs at least one library; remove the group instead")
    if name is not None and name != g["name"]:
        conn.execute("UPDATE analysis_group SET name=? WHERE id=?", (name, g["id"]))
        A._audit(conn, "analysis_group", g["id"], "update", user, before={"name": g["name"]}, after={"name": name})
    if ids is not None and set(ids) != member_roots(conn, g["id"]):
        conn.execute("UPDATE analysis_group SET managed=0 WHERE id=?", (g["id"],))
        _set_members(conn, g, set(ids), user)


def remove(conn, user, participant, group_id):
    g = A._row(conn, "SELECT * FROM analysis_group WHERE id=? AND participant_id=? AND deleted_at IS NULL",
               (group_id, participant))
    if g is None:
        raise A.NotFound("no such group")
    conn.execute("UPDATE analysis_group SET deleted_at=? WHERE id=?", (A.now(), g["id"]))
    A._audit(conn, "analysis_group", g["id"], "delete", user, before={"name": g["name"]})


# ------------------------------------------------------------------ what each group is ready to run

ACTIVE = ("queued", "running")
IN_FLIGHT = ("proposed", "confirmed", "qc_running")


def run_group(run_row):
    import json
    return (json.loads(run_row["params_json"] or "{}") or {}).get("group")


def _inputs(conn, run_id):
    return {r["library_id"] for r in conn.execute("SELECT library_id FROM workflow_run_input WHERE run_id=?", (run_id,))}


def hla_bypass(conn, participant, workflow):
    """The launch-conditions bypass by which a person let the workflow type HLA itself, or None."""
    return A._row(conn, "SELECT * FROM bypass WHERE gate='launch_conditions' AND subject_type='hla_alleles' "
                        "AND subject_id=? AND subject_workflow=? ORDER BY id DESC LIMIT 1", (participant, workflow))


def needs_hla(conn, participant, workflow, wf):
    """True when the workflow waits for the participant's HLA alleles: it requires them, none are recorded, and
    nobody let a workflow that types HLA itself go without."""
    if wf.get("hla_alleles") != "required":
        return False
    p = A._row(conn, "SELECT hla_alleles FROM participant WHERE participant_id=?", (participant,))
    if p is not None and (p["hla_alleles"] or "").strip():
        return False
    return not (wf.get("hla_typing") and hla_bypass(conn, participant, workflow))


def readiness(conn, participant, group, workflow, wf):
    """{ready, why, libraries (rows), unmet} for one group and workflow: the group's eligible libraries (and their
    top-ups), reduced as the workflow takes them."""
    roots = member_roots(conn, group["group_id"])
    libs = [l for l in conn.execute(
        "SELECT l.* FROM library l JOIN sample s ON s.sample_id = l.sample_id WHERE s.participant_id=? "
        "AND l.state='eligible' ORDER BY l.id", (participant,)) if A.root_id(l) in roots]
    out = {"ready": False, "why": None, "libraries": [], "unmet": []}
    try:
        chosen = A._required_only(wf, libs)
        A._one_library_per_type(conn, chosen)
        if not chosen:
            raise A.Invalid(["no eligible libraries"])
        out["libraries"] = chosen
        out["unmet"] = A._unmet(wf, chosen)
        out["ready"] = not out["unmet"]
        if out["unmet"]:
            out["why"] = "waiting for " + "; ".join(out["unmet"])
    except A.Invalid as e:
        out["why"] = "; ".join(e.problems)
    return out


def plans(conn):
    """GET /api/automation/plans: per participant with eligible libraries, analysis group and rule workflow, whether
    it is ready to run (contract Plan). The worker decides whether to start it (auto, quiet minutes, pause)."""
    wfs = {n: w for n, w in A.workflow_config()["workflows"].items() if w.get("trigger") == "rule"}
    parts = [r["participant_id"] for r in conn.execute(
        "SELECT DISTINCT s.participant_id FROM library l JOIN sample s ON s.sample_id = l.sample_id "
        "WHERE l.state='eligible' ORDER BY s.participant_id")]
    out = []
    for p in parts:
        gs = sync(conn, p)
        busy = A._row(conn, "SELECT 1 FROM library l JOIN sample s ON s.sample_id = l.sample_id WHERE s.participant_id=? "
                            "AND l.state IN (%s) LIMIT 1" % ",".join("?" * len(IN_FLIGHT)), (p,) + IN_FLIGHT) is not None
        clock = A._row(conn, "SELECT eligible_set_changed_at FROM participant_automation WHERE participant_id=?", (p,))
        runs = conn.execute("SELECT * FROM workflow_run WHERE participant_id=? ORDER BY id DESC", (p,)).fetchall()
        for g in gs:
            for name, wf in wfs.items():
                r = readiness(conn, p, g, name, wf)
                mine = [x for x in runs if x["workflow"] == name and (run_group(x) or "T0") == g["name"]]
                ids = [l["id"] for l in r["libraries"]]
                waiting = [] if r["ready"] else ["libraries"]
                if busy or any(x["state"] in ACTIVE for x in mine):
                    waiting.append("in_flight")
                elif ids and any(_inputs(conn, x["id"]) == set(ids) for x in mine):
                    waiting.append("already_run")        # these libraries ran (or failed: a person retries)
                if needs_hla(conn, p, name, wf):
                    waiting.append("hla_alleles")
                bypass_ids = sorted({A.fmt("b", b["id"]) for lid in ids for b in A._library_bypasses(conn, lid)})
                hb = hla_bypass(conn, p, name) if wf.get("hla_alleles") == "required" else None
                if hb is not None and needs_hla(conn, p, name, dict(wf, hla_typing=False)):
                    bypass_ids.append(A.fmt("b", hb["id"]))      # the run goes without recorded alleles
                why = r["why"] or ("waiting for HLA alleles" if "hla_alleles" in waiting else None)
                out.append({"participant": p, "group": g["name"], "workflow": name, "ready": not waiting,
                            "waiting": waiting, "why": why, "input_library_ids": ids, "bypass_ids": bypass_ids,
                            "eligible_set_changed_at": clock["eligible_set_changed_at"] if clock else None,
                            "last_run": A.fmt("r", mine[0]["id"]) if mine else None})
    return out
