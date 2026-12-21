"""Automation records: deliveries, libraries, runs, tasks, bypasses and Slack notices (igi-automaton WP2).

The rules live here; two thin layers call them:

* lims/views/automation_api.py: the worker, with the write token (contract: igi-automaton
  contracts/openapi/lims-automation.yaml). It can only make worker-owned moves.
* lims/views/automation.py: people, in a browser session. The six session-only actions of the build spec
  (confirm a delivery, close one unverified, withdraw a library, bypass a gate, pause or resume, launch,
  retry or cancel a run) exist only there.

Every state change writes an audit_log row with the worker or the person as actor. No response built here
carries a sample ID: tubes are named by LIMS number.
"""
import functools
import hashlib
import json
import os
import posixpath
import re
from datetime import datetime, timedelta, timezone

import yaml
from flask import current_app

from . import audit, samples as svc
from .db import format_serial, is_postgres

WORKER = "worker"           # audit actor for the token API
CONTRACT_DIR = os.path.join(os.path.dirname(__file__), "contracts")

DELIVERY_STATES = ("receiving", "incomplete", "awaiting_association", "associated")
WORKER_DELIVERY_STATES = ("receiving", "incomplete", "awaiting_association")
FILE_STATES = ("landed", "verified", "mismatch", "unlisted", "promoted")
LIBRARY_STATES = ("submitted", "proposed", "confirmed", "qc_running", "eligible", "blocked", "withdrawn")
RUN_STATES = ("queued", "running", "succeeded", "failed", "cancelled")
FINAL_RUN_STATES = ("succeeded", "failed", "cancelled")
GATES = ("delivery_verification", "association_check", "qc_status", "same_person", "launch_conditions")
EVIDENCE = ("output_id", "lims_number", "sample_id", "sample_sheet", "none")
TASK_KINDS = ("delivery_incomplete", "delivery_no_manifest", "file_mismatch", "file_unlisted", "promotion_failed",
              "identity_failed", "duplicate_library_type", "library_withdrawn", "library_blocked", "run_failed",
              "run_stale", "missing_slack_id", "checksum_failed", "hla_alleles_needed", "files_not_kept")
SUBJECT_TYPES = ("delivery", "delivery_file", "library", "participant", "run")
ASSIGNEE_ROLES = ("admins", "confirmers", "subscribers_deliveries", "subscribers_runs")

# Moves the worker's token may make (contract: setLibraryState). Everything else is a person's.
TOKEN_LIBRARY_MOVES = {("confirmed", "qc_running"), ("qc_running", "eligible"), ("qc_running", "blocked"),
                       ("qc_running", "confirmed"), ("eligible", "blocked")}
REASON_CODES = ("qc_pass", "qc_fail", "identity_pass", "identity_fail", "identity_na", "qc_run_failed")
# queued -> failed is a launch that never started (bad image, quota): the worker records it with a detail_code.
RUN_PHASES = ("engine", "summarizing")       # contract RunPhase: the workflow's tasks, then publishing results
RUN_MOVES = {("queued", "running"), ("running", "succeeded"), ("running", "failed"), ("queued", "failed")}

RE = {
    "delivery_id": re.compile(r"dlv-[0-9]{6,}"), "run_id": re.compile(r"wrk-[0-9]{6,}"),
    "task_id": re.compile(r"tsk-[0-9]{6,}"), "bypass_id": re.compile(r"byp-[0-9]{6,}"),
    "notification_id": re.compile(r"png-[0-9]{6,}"), "participant": re.compile(r"P[0-9]{3}"),
    "lims_number": re.compile(r"[0-9]{6}"), "output_id": re.compile(r"(SQ|MS)[0-9]{5}"),
    "vendor_code": re.compile(r"[A-Z][A-Z0-9-]{1,15}"), "workflow": re.compile(r"[a-z][a-z0-9_-]{1,31}"),
    "version": re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}"), "md5": re.compile(r"[0-9a-f]{32}"),
    "sha256": re.compile(r"[0-9a-f]{64}"), "generation": re.compile(r"[0-9]+"),
    "gcs_uri": re.compile(r"gs://[a-z0-9][a-z0-9._-]{1,61}[a-z0-9](/.*)?"),
    "gcs_prefix": re.compile(r"gs://[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]/(.*/)?"),
    "dedupe_key": re.compile(r"[a-z0-9_:.-]{3,128}"), "template": re.compile(r"[a-z][a-z0-9_]{1,40}"),
    "detail_code": re.compile(r"[a-z][a-z0-9_]{1,63}"), "slack_ts": re.compile(r"[0-9]+\.[0-9]+"),
    "slack_user": re.compile(r"[UW][A-Z0-9]{6,}"),
}


class Invalid(ValueError):
    """400: the request does not validate."""
    def __init__(self, problems):
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


class Conflict(ValueError):
    """409: not allowed from the current state, or not with a token."""
    def __init__(self, message, **extra):
        self.extra = extra
        super().__init__(message)


class NotFound(LookupError):
    pass


# ------------------------------------------------------------------ contracts (vendored from igi-automaton)

@functools.lru_cache(maxsize=None)
def _contract(name):
    with open(os.path.join(CONTRACT_DIR, name)) as f:
        return yaml.safe_load(f)


def library_types():
    """code -> entry of contracts/library_types.yaml (tag, role, accepted_materials, ...)."""
    return {t["code"]: t for t in _contract("library_types.yaml")["library_types"]}


def workflow_config():
    return _contract("workflows.yaml")


def gate_config():
    return workflow_config()["gate"]


def templates():
    return _contract("notification_templates.yaml")


def seed(conn):
    """Load the library_type code list and the automation switch row. Runs on every init-db, so a new LIMS
    image carrying a new contract version updates the list (removed codes are deactivated, never deleted)."""
    types = _contract("library_types.yaml")["library_types"]
    for i, t in enumerate(types):
        conn.execute("INSERT OR IGNORE INTO code_list(category, code, meaning, active, sort_order) VALUES ('library_type',?,?,1,?)",
                     (t["code"], t["description"], i))
        conn.execute("UPDATE code_list SET meaning=?, active=1, sort_order=? WHERE category='library_type' AND code=?",
                     (t["description"], i, t["code"]))
    codes = [t["code"] for t in types]
    conn.execute("UPDATE code_list SET active=0 WHERE category='library_type' AND code NOT IN (%s)" % ",".join("?" * len(codes)), codes)
    conn.execute("INSERT OR IGNORE INTO automation_state(id, paused) VALUES (1, 0)")


# ------------------------------------------------------------------ small helpers

def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts(value, field, problems):
    """A worker-supplied timestamp, normalised to the LIMS's UTC format."""
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        problems.append(f"{field} must be an ISO 8601 date-time")
        return None
    if d.tzinfo is None:
        problems.append(f"{field} must carry a time zone")
        return None
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# What people see for each kind of record. The one-letter kinds are what the code calls them; before 2026-12-16 they
# were also the prefixes (d-0001, r-000010, ...), which parse() still accepts for old links and the audit log.
PREFIX = {"d": "dlv", "t": "tsk", "b": "byp", "n": "png", "r": "wrk", "lib": "lib"}
NAMES = {"d": "delivery", "t": "task", "b": "bypass", "n": "ping", "r": "workflow run", "lib": "library"}


def fmt(kind, n):
    """42 -> 'dlv-000042' (delivery), 'tsk-' task, 'byp-' bypass, 'png-' ping, 'wrk-' workflow run, 'lib-' library."""
    if n is None:
        return None
    return f"{PREFIX[kind]}-{int(n):06d}"


def parse(kind, text):
    """'dlv-000042' (or the older 'd-0042') -> 42. NotFound for anything else, so a malformed id reads as a missing
    object."""
    m = re.fullmatch(f"(?:{PREFIX[kind]}|{kind})" + r"-([0-9]+)", str(text or ""))
    if not m:
        raise NotFound(f"no such {NAMES[kind]} id")
    return int(m.group(1))


def _names(conn, ids):
    """lib_name for library ids, in the order given."""
    ids = list(ids)
    if not ids:
        return []
    rows = {r["id"]: lib_name(r) for r in conn.execute(
        "SELECT id, output_id FROM library WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}
    return [rows.get(i) or fmt("lib", i) for i in ids]


def lib_name(lib):
    """What a person calls a library's sequencing data: its output ID (SQ00014), or lib-000014 while it has none."""
    return lib["output_id"] or fmt("lib", lib["id"])


def _is(kind, value):
    return isinstance(value, str) and RE[kind].fullmatch(value) is not None


def _row(conn, sql, params=()):
    return conn.execute(sql, params).fetchone()


def _tube_by_number(conn, lims_number):
    if not _is("lims_number", lims_number):
        return None
    return _row(conn, "SELECT * FROM sample WHERE serial=?", (int(lims_number),))


def _participant_of(conn, sample_id):
    r = _row(conn, "SELECT participant_id FROM sample WHERE sample_id=?", (sample_id,)) if sample_id else None
    return r["participant_id"] if r else None


def touch_eligible_set(conn, participant_id):
    """Launch condition 3: the quiet period restarts whenever a participant's eligible set changes."""
    if participant_id is None:
        return
    conn.execute("INSERT OR IGNORE INTO participant_automation(participant_id) VALUES (?)", (participant_id,))
    conn.execute("UPDATE participant_automation SET eligible_set_changed_at=? WHERE participant_id=?", (now(), participant_id))


def _audit(conn, table, record_id, action, actor, before=None, after=None, reason=None):
    audit.log(conn, table, record_id, action, before=before, after=after, reason=reason, username=actor)


# ------------------------------------------------------------------ deliveries

def _delivery_row(conn, delivery_id):
    r = _row(conn, "SELECT * FROM delivery WHERE id=?", (delivery_id,))
    if r is None:
        raise NotFound("no such delivery")
    return r


def delivery_dict(conn, d):
    counts = {k: 0 for k in ("files",) + FILE_STATES}
    for r in conn.execute("SELECT state, count(*) AS n FROM delivery_file WHERE delivery_id=? GROUP BY state", (d["id"],)):
        counts[r["state"]] = r["n"]
        counts["files"] += r["n"]
    copying = sum(1 for f in conn.execute("SELECT state, data_name, data_uri FROM delivery_file WHERE delivery_id=?",
                                          (d["id"],)) if _to_copy(f)) if d["state"] == "associated" else 0
    return {"delivery_id": fmt("d", d["id"]), "vendor": d["vendor_code"], "folder": d["folder"], "state": d["state"],
            "unverified": bool(d["unverified"]), "first_seen": d["first_seen"], "last_upload_at": d["last_upload_at"],
            "completed_at": d["completed_at"], "closed_by": d["closed_by"], "counts": counts, "copying": copying}


def _to_copy(f):
    """A file confirmation named (data_name) that is not yet in the data bucket under that name: the worker copies it."""
    return f["data_name"] is not None and (f["state"] != "promoted" or not (f["data_uri"] or "").endswith("/" + f["data_name"]))


def _file_ready(d, f):
    """Verified, so the delivery may await confirmation: its checksum matched the manifest (or, in a delivery a person
    closed unverified, was computed). Files stay in the incoming bucket until the delivery is confirmed; `promoted`
    marks files copied before 2026-12-16, when promotion happened on arrival."""
    return f["state"] in ("verified", "promoted") or (bool(d["unverified"]) and f["state"] == "unlisted"
                                                       and f["computed_md5"] is not None)


def _file_dict(f):
    return {"incoming_path": f["incoming_path"], "generation": f["generation"], "size": f["size"],
            "computed_md5": f["computed_md5"], "vendor_md5": f["vendor_md5"], "state": f["state"],
            "data_uri": f["data_uri"], "is_reads": bool(f["is_reads"]), "manifest_path": f["manifest_path"],
            "ignored": bool(f["ignored"]), "library_id": f["library_id"], "canonical_name": f["canonical_name"],
            "data_name": f["data_name"], "discarded_at": f["discarded_at"],
            "discard_after": f["discard_after"], "updated_at": f["updated_at"]}


def delivery_detail(conn, delivery_id):
    d = _delivery_row(conn, delivery_id)
    out = delivery_dict(conn, d)
    out["files"] = [_file_dict(f) for f in conn.execute(
        "SELECT * FROM delivery_file WHERE delivery_id=? ORDER BY incoming_path", (d["id"],))]
    out["libraries"] = [library_dict(conn, r) for r in conn.execute(
        "SELECT * FROM library WHERE delivery_id=? ORDER BY id", (d["id"],))]
    return out


def create_or_fetch_delivery(conn, body):
    """(delivery dict, created?)."""
    vendor, folder = body.get("vendor"), body.get("folder")
    problems = []
    if not _is("vendor_code", vendor):
        problems.append("vendor must be a vendor code such as VND-A")
    if not isinstance(folder, str) or not 0 < len(folder) <= 255 or "/" in folder or folder in (".", ".."):
        problems.append("folder must be one path segment of 1 to 255 characters")
    extra = set(body) - {"vendor", "folder"}
    if extra:
        problems.append("unknown fields: " + ", ".join(sorted(extra)))
    if problems:
        raise Invalid(problems)
    d = _row(conn, "SELECT * FROM delivery WHERE vendor_code=? AND folder=?", (vendor, folder))
    if d:
        return delivery_dict(conn, d), False
    if _row(conn, "SELECT 1 FROM vendor WHERE code=?", (vendor,)) is None:
        conn.execute("INSERT INTO vendor(code, name) VALUES (?,?)", (vendor, vendor))
        _audit(conn, "vendor", vendor, "insert", WORKER, after={"code": vendor})
    cur = conn.execute("INSERT INTO delivery(vendor_code, folder) VALUES (?,?)", (vendor, folder))
    _audit(conn, "delivery", fmt("d", cur.lastrowid), "insert", WORKER, after={"vendor": vendor, "state": "receiving"})
    return delivery_dict(conn, _delivery_row(conn, cur.lastrowid)), True


def list_deliveries(conn, states=None):
    sql, params = "SELECT * FROM delivery", []
    if states:
        sql += " WHERE state IN (%s)" % ",".join("?" * len(states))
        params = list(states)
    return [delivery_dict(conn, d) for d in conn.execute(sql + " ORDER BY id", params)]


def set_delivery_state(conn, delivery_id, body):
    """Worker-owned moves only. `associated` is set when a person confirms the delivery."""
    state = body.get("state")
    if set(body) != {"state"} or state not in DELIVERY_STATES:
        raise Invalid("body must be {state: receiving | incomplete | awaiting_association}")
    if state not in WORKER_DELIVERY_STATES:
        raise Conflict("a delivery becomes associated only when a person confirms it in the LIMS")
    d = _delivery_row(conn, delivery_id)
    if d["state"] == "associated":
        raise Conflict("the delivery is associated; its state is final")
    if d["state"] == state:
        return delivery_dict(conn, d)
    completed = d["completed_at"]
    if state == "awaiting_association":
        fs = conn.execute("SELECT * FROM delivery_file WHERE delivery_id=?", (d["id"],)).fetchall()
        if not fs or not all(_file_ready(d, f) for f in fs):
            raise Conflict("every file must be verified before the delivery awaits association")
        completed = completed or now()
    else:
        completed = None
    conn.execute("UPDATE delivery SET state=?, completed_at=? WHERE id=?", (state, completed, d["id"]))
    _audit(conn, "delivery", fmt("d", d["id"]), "update", WORKER, before={"state": d["state"]}, after={"state": state})
    return delivery_dict(conn, _delivery_row(conn, d["id"]))


FILE_FIELDS = {"incoming_path", "generation", "size", "computed_md5", "vendor_md5", "state", "data_uri", "is_reads", "manifest_path"}


def _check_file(d, f, i, problems):
    p = f"files[{i}]"
    if not isinstance(f, dict):
        problems.append(f"{p} must be an object")
        return
    extra = set(f) - FILE_FIELDS
    if extra:
        problems.append(f"{p}: unknown fields " + ", ".join(sorted(extra)) + " (ignored and library_id are set by people)")
    for k in ("incoming_path", "generation", "size", "state", "is_reads"):
        if k not in f:
            problems.append(f"{p}.{k} is required")
    path = f.get("incoming_path")
    if not isinstance(path, str) or not path.startswith(d["folder"] + "/") or len(path) > 1024 \
            or any(seg in ("", ".", "..") for seg in path.split("/")):
        problems.append(f"{p}.incoming_path must be a clean path inside the delivery folder")
    if "generation" in f and not _is("generation", f.get("generation")):
        problems.append(f"{p}.generation must be a decimal string")
    if "size" in f and (not isinstance(f.get("size"), int) or isinstance(f.get("size"), bool) or f["size"] < 0):
        problems.append(f"{p}.size must be a whole number of bytes")
    for k in ("computed_md5", "vendor_md5"):
        if f.get(k) is not None and not _is("md5", f[k]):
            problems.append(f"{p}.{k} must be 32 lowercase hex digits or null")
    if "state" in f and f.get("state") not in FILE_STATES:
        problems.append(f"{p}.state must be one of " + ", ".join(FILE_STATES))
    if f.get("data_uri") is not None and not _is("gcs_uri", f["data_uri"]):
        problems.append(f"{p}.data_uri must be a gs:// URI")
    if f.get("state") == "promoted" and not f.get("data_uri"):
        problems.append(f"{p}: a promoted file needs its data_uri")
    if "is_reads" in f and not isinstance(f.get("is_reads"), bool):
        problems.append(f"{p}.is_reads must be true or false")
    mp = f.get("manifest_path")
    if mp is not None and (not isinstance(mp, str) or len(mp) > 1024):
        problems.append(f"{p}.manifest_path must be a path or null")


def upsert_files(conn, delivery_id, body):
    """Rows keyed by incoming_path. A newer generation replaces the row and restarts it at the given state; an
    older one is ignored; a promoted row is final."""
    d = _delivery_row(conn, delivery_id)
    files = body.get("files") if isinstance(body, dict) else None
    if not isinstance(files, list) or not files or set(body) != {"files"}:
        raise Invalid("body must be {files: [...]} with at least one file")
    problems = []
    for i, f in enumerate(files):
        _check_file(d, f, i, problems)
    paths = [f.get("incoming_path") for f in files if isinstance(f, dict)]
    if len(paths) != len(set(paths)):
        problems.append("each incoming_path may appear once per call")
    if problems:
        raise Invalid(problems)
    if d["state"] == "associated":
        return _record_copies(conn, d, files)
    stamp, uploaded = now(), False
    for f in files:
        old = _row(conn, "SELECT * FROM delivery_file WHERE delivery_id=? AND incoming_path=?", (d["id"], f["incoming_path"]))
        vals = (f["generation"], f["size"], f.get("computed_md5"), f.get("vendor_md5"), f["state"], f.get("data_uri"),
                1 if f["is_reads"] else 0, f.get("manifest_path"), stamp)
        if old is None:
            conn.execute("INSERT INTO delivery_file(generation, size, computed_md5, vendor_md5, state, data_uri, is_reads, "
                         "manifest_path, updated_at, delivery_id, incoming_path) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         vals + (d["id"], f["incoming_path"]))
            uploaded = True
            _audit(conn, "delivery_file", f"{fmt('d', d['id'])}:{f['incoming_path']}", "insert", WORKER,
                   after={"state": f["state"], "generation": f["generation"]})
            continue
        if old["state"] == "promoted":
            continue                                    # final
        if int(f["generation"]) < int(old["generation"]):
            continue                                    # a stale event
        if int(f["generation"]) > int(old["generation"]):
            uploaded = True                             # a re-upload: verified from the start
        before = {k: old[k] for k in ("state", "generation", "computed_md5", "vendor_md5", "data_uri")}
        after = {"state": f["state"], "generation": f["generation"], "computed_md5": f.get("computed_md5"),
                 "vendor_md5": f.get("vendor_md5"), "data_uri": f.get("data_uri")}
        conn.execute("UPDATE delivery_file SET generation=?, size=?, computed_md5=?, vendor_md5=?, state=?, data_uri=?, "
                     "is_reads=?, manifest_path=?, updated_at=? WHERE id=?", vals + (old["id"],))
        if before != after:
            _audit(conn, "delivery_file", f"{fmt('d', d['id'])}:{f['incoming_path']}", "update", WORKER, before=before, after=after)
    if uploaded:
        conn.execute("UPDATE delivery SET last_upload_at=? WHERE id=?", (stamp, d["id"]))
    return delivery_detail(conn, d["id"])


def _record_copies(conn, d, files):
    """The worker's report that files of a confirmed delivery are now in the data bucket under the names confirmation
    gave them (data_name). Each reads file of a library gets its data_file row now: until then no run can use it."""
    rows = {}
    for f in files:
        old = _row(conn, "SELECT * FROM delivery_file WHERE delivery_id=? AND incoming_path=?", (d["id"], f["incoming_path"]))
        if old is None or f["state"] != "promoted" or old["data_name"] is None \
                or not f["data_uri"].endswith(f"/deliveries/{fmt('d', d['id'])}/{old['data_name']}") \
                or f["generation"] != old["generation"]:
            raise Conflict("the delivery is associated: only copies of its files, under the names confirmation gave "
                           "them, can be recorded; new or changed files need a new delivery folder")
        rows[f["incoming_path"]] = (old, f)
    stamp = now()
    for path, (old, f) in rows.items():
        if not _to_copy(old):
            continue                                    # recorded before (a repeated report)
        md5 = f.get("computed_md5") or old["computed_md5"]
        conn.execute("UPDATE delivery_file SET state='promoted', data_uri=?, computed_md5=?, updated_at=? WHERE id=?",
                     (f["data_uri"], md5, stamp, old["id"]))
        _audit(conn, "delivery_file", f"{fmt('d', d['id'])}:{path}", "update", WORKER,
               before={"state": old["state"], "data_uri": old["data_uri"]}, after={"state": "promoted", "data_uri": f["data_uri"]})
        if old["library_id"] is not None and not old["ignored"]:
            _add_data_file(conn, d, {**dict(old), "data_uri": f["data_uri"], "computed_md5": md5},
                           _library_row(conn, old["library_id"]), d["confirmed_by"] or WORKER)
    return delivery_detail(conn, d["id"])


def _add_data_file(conn, d, f, lib, recorded_by):
    """The data_file row for one reads file of a confirmed library, once the file is in the data bucket."""
    if _row(conn, "SELECT 1 FROM data_file WHERE uri=? AND library_id=? AND deleted_at IS NULL", (f["data_uri"], lib["id"])):
        return
    lt = library_types()[lib["library_type"]]
    codes = {(r["category"], r["code"]) for r in conn.execute(
        "SELECT category, code FROM code_list WHERE category IN ('assay','platform') AND active=1")}
    assay = lt["assay"] if ("assay", lt["assay"]) in codes else None
    platform = lt["platform"] if ("platform", lt["platform"]) in codes else None
    cur = conn.execute("INSERT INTO data_file(sample_id, uri, assay_code, platform_code, checksum_md5, notes, "
                       "library_id, recorded_by) VALUES (?,?,?,?,?,?,?,?)",
                       (lib["sample_id"], f["data_uri"], assay, platform, f["computed_md5"] or f["vendor_md5"],
                        f"Delivery {fmt('d', d['id'])}, {lib['output_id']} (library {fmt('lib', lib['id'])}), {lt['code']}"
                        + ("" if f["computed_md5"] else " (checksum from the vendor; not verified)"), lib["id"], recorded_by))
    _audit(conn, "data_file", cur.lastrowid, "insert", recorded_by,
           after={"library_id": lib["id"], "delivery": fmt("d", d["id"]), "md5": f["computed_md5"]})


def _copying(conn, lib_ids):
    """Libraries whose files are not all in the data bucket yet (confirmed, the worker still copying)."""
    out = []
    for lid in lib_ids:
        fs = conn.execute("SELECT f.state, f.data_name, f.data_uri FROM delivery_file f JOIN delivery d ON d.id = f.delivery_id "
                          "WHERE f.library_id=? AND f.ignored=0 AND d.state='associated'", (lid,)).fetchall()
        if any(_to_copy(f) for f in fs):
            out.append(lid)
    return out


def _release_proposals(conn, delivery_id, actor, keep=()):
    """Undo the delivery's proposals: a submitted library goes back to waiting for data; a new one is deleted."""
    gone = []
    for lib in conn.execute("SELECT * FROM library WHERE delivery_id=? AND state='proposed'", (delivery_id,)).fetchall():
        if lib["id"] in keep:
            continue
        conn.execute("UPDATE delivery_file SET library_id=NULL WHERE library_id=?", (lib["id"],))
        if lib["submitted_at"]:
            conn.execute("UPDATE library SET state='submitted', delivery_id=NULL, evidence='none', state_changed_at=? WHERE id=?",
                         (now(), lib["id"]))
            _audit(conn, "library", lib["id"], "update", actor, before={"state": "proposed", "delivery": fmt("d", delivery_id)},
                   after={"state": "submitted"})
        else:
            conn.execute("DELETE FROM library WHERE id=?", (lib["id"],))
        gone.append(lib["id"])
    return gone


def _matches_submitted(conn, lib, lims_number, library_type):
    """A proposal or confirmation that names a submitted library may repeat its tube and type, not change them."""
    problems = []
    if lims_number is not None:
        own = _row(conn, "SELECT serial FROM sample WHERE sample_id=?", (lib["sample_id"],))
        if str(lims_number).zfill(6) not in (format_serial(own["serial"]), _submitted_tube(conn, lib)):
            problems.append(f"library {lib['id']} was submitted for tube {_submitted_tube(conn, lib)}")
    if library_type is not None and library_type != lib["library_type"]:
        problems.append(f"library {lib['id']} was submitted as {lib['library_type']}")
    return problems


def put_proposals(conn, delivery_id, body):
    """Replace the delivery's proposals. A proposal names a submitted library (library_id, found by its output ID, or
    by tube and type), or proposes a new one, possibly leaving the tube or the type empty."""
    d = _delivery_row(conn, delivery_id)
    props = body.get("proposals") if isinstance(body, dict) else None
    if not isinstance(props, list) or set(body) != {"proposals"}:
        raise Invalid("body must be {proposals: [...]}")
    if d["state"] == "associated":
        raise Conflict("the delivery was confirmed; proposals can no longer change")
    files = {f["incoming_path"]: f for f in conn.execute("SELECT * FROM delivery_file WHERE delivery_id=?", (d["id"],))}
    problems, seen, resolved, named = [], set(), [], set()
    types = library_types()
    for i, p in enumerate(props):
        q = f"proposals[{i}]"
        if not isinstance(p, dict):
            problems.append(f"{q} must be an object")
            continue
        extra = set(p) - {"files", "lims_number", "library_type", "output_id", "evidence", "library_id", "topup_of"}
        missing = {"files", "lims_number", "library_type", "evidence"} - set(p)
        if extra or missing:
            problems.append(f"{q}: " + "; ".join(filter(None, ["unknown " + ", ".join(sorted(extra)) if extra else "",
                                                               "missing " + ", ".join(sorted(missing)) if missing else ""])))
            continue
        fl = p["files"]
        if not isinstance(fl, list) or not fl:
            problems.append(f"{q}.files must list at least one file")
            fl = []
        for path in fl:
            if path not in files:
                problems.append(f"{q}: file {path!r} is not in this delivery")
            elif path in seen:
                problems.append(f"{q}: file {path!r} is in two proposals")
            elif not files[path]["is_reads"]:
                problems.append(f"{q}: file {path!r} is not reads; reports and sample sheets stay with the delivery")
            seen.add(path)
        target = None
        if p.get("library_id") is not None:
            lid = p["library_id"]
            target = _row(conn, "SELECT * FROM library WHERE id=?", (lid,)) if isinstance(lid, int) and not isinstance(lid, bool) else None
            open_here = target is not None and (target["state"] == "submitted" or
                                                (target["state"] == "proposed" and target["delivery_id"] == d["id"]))
            if not open_here or lid in named:
                problems.append(f"{q}.library_id is not a submitted library waiting for data")
                target = None
            else:
                named.add(lid)
                problems += [f"{q}: {x}" for x in _matches_submitted(conn, target, p["lims_number"], p["library_type"])]
        tube = None
        if p["lims_number"] is not None and target is None:
            tube = _tube_by_number(conn, p["lims_number"])
            if tube is None or tube["deleted_at"]:
                problems.append(f"{q}.lims_number does not name a tube in the LIMS")
        if p["library_type"] is not None and p["library_type"] not in types:
            problems.append(f"{q}.library_type is not a library type")
        if p.get("output_id") is not None and not _is("output_id", p["output_id"]):
            problems.append(f"{q}.output_id must look like SQ00012")
        if p.get("topup_of") is not None:
            ref = p["topup_of"]
            root = _row(conn, "SELECT * FROM library WHERE id=?", (ref,)) if isinstance(ref, int) and not isinstance(ref, bool) else None
            if root is None or root["state"] not in HAS_DATA or target is not None:
                problems.append(f"{q}.topup_of must be the id of a library whose data has arrived, without library_id")
            else:
                p = dict(p, _root=_library_row(conn, root_id(root)))
        if p["evidence"] not in EVIDENCE:
            problems.append(f"{q}.evidence must be one of " + ", ".join(EVIDENCE))
        resolved.append((p, tube, target))
    if problems:
        raise Invalid(problems)
    released = _release_proposals(conn, d["id"], WORKER)
    out = []
    for p, tube, target in resolved:
        if target is not None:
            conn.execute("UPDATE library SET state='proposed', delivery_id=?, evidence=?, state_changed_at=? WHERE id=?",
                         (d["id"], p["evidence"], now(), target["id"]))
            lid = target["id"]
        elif p.get("_root") is not None:                   # more data for a library that has some: a top-up
            root = p["_root"]
            lid = conn.execute("INSERT INTO library(delivery_id, sample_id, library_type, evidence, state, topup_of) "
                               "VALUES (?,?,?,?,'proposed',?)",
                               (d["id"], root["sample_id"], root["library_type"], p["evidence"], root["id"])).lastrowid
        else:
            lid = conn.execute("INSERT INTO library(delivery_id, sample_id, library_type, output_id, evidence, state) "
                               "VALUES (?,?,?,?,?,'proposed')",
                               (d["id"], tube["sample_id"] if tube else None, p["library_type"], p.get("output_id"),
                                p["evidence"])).lastrowid
        for path in p["files"]:
            conn.execute("UPDATE delivery_file SET library_id=? WHERE delivery_id=? AND incoming_path=?", (lid, d["id"], path))
        out.append(lid)
    _audit(conn, "library", fmt("d", d["id"]), "propose", WORKER, before={"released": released},
           after={"proposed": [{"library_id": lid, "submitted": t is not None, "lims_number": p["lims_number"],
                                "library_type": p["library_type"], "files": len(p["files"]), "evidence": p["evidence"]}
                               for lid, (p, _, t) in zip(out, resolved)]})
    return [library_dict(conn, _library_row(conn, lid)) for lid in out]


# ------------------------------------------------------------------ libraries

def _library_row(conn, library_id):
    r = _row(conn, "SELECT * FROM library WHERE id=?", (library_id,))
    if r is None:
        raise NotFound("no such library")
    return r


def _bypass_dict(b):
    sid = b["subject_id"]
    subject = {"type": b["subject_type"], "id": int(sid) if b["subject_type"] == "library" else sid}
    if b["subject_workflow"]:
        subject["workflow"] = b["subject_workflow"]
    return {"bypass_id": fmt("b", b["id"]), "gate": b["gate"], "subject": subject, "user": b["username"],
            "reason": b["reason"], "time": b["bypass_time"]}


def _library_bypasses(conn, library_id):
    return conn.execute("SELECT * FROM bypass WHERE subject_type='library' AND subject_id=? ORDER BY id",
                        (str(library_id),)).fetchall()


_IDENTITY = {"pass": "PASS", "fail": "FAIL", "not_assessed": "NA", "warn": "FAIL"}   # a warned identity is not a PASS


def qc_results(conn, lib):
    """The newest QC result posted for this library (POST /api/samples/<n>/qc with library 'L<id>'), and the newest
    same-person verdict."""
    none = {"status": None, "run_id": None, "recorded_at": None}
    if not lib["sample_id"]:
        return dict(none), dict(none)
    name = f"L{lib['id']}"
    q = _row(conn, "SELECT * FROM seq_qc WHERE sample_id=? AND library_name=? ORDER BY recorded_at DESC, id DESC LIMIT 1",
             (lib["sample_id"], name))
    run = lambda rid: rid if _is("run_id", rid) else None
    qc = {"status": q["qc_status"], "run_id": run(q["workflow_run_id"]), "recorded_at": q["recorded_at"]} if q else dict(none)
    c = _row(conn, "SELECT c.status, q.workflow_run_id, q.recorded_at FROM seq_qc_check c JOIN seq_qc q ON q.id = c.qc_id "
                   "WHERE q.sample_id=? AND q.library_name=? AND c.check_name=? ORDER BY q.recorded_at DESC, q.id DESC LIMIT 1",
             (lib["sample_id"], name, gate_config()["identity_check"]))
    ident = {"status": _IDENTITY.get(c["status"]), "run_id": run(c["workflow_run_id"]), "recorded_at": c["recorded_at"]} \
        if c else dict(none)
    return qc, ident


_NUMBER = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")
_WORST = {"fail": 3, "warn": 2, "pass": 1}


def _number(text):
    m = _NUMBER.search(text or "")
    return float(m.group(0).replace(",", "")) if m else None


def _siblings(conn, lib):
    """The library's other sequencing data that arrived (the original and its top-ups), not withdrawn."""
    root = root_id(lib)
    return conn.execute("SELECT * FROM library WHERE (id=? OR topup_of=?) AND id<>? AND state IN (%s) ORDER BY id"
                        % ",".join("?" * len(HAS_DATA)), (root, root, lib["id"]) + HAS_DATA).fetchall()


def library_qc_status(conn, lib):
    """(status, note): the data's newest QC status, with depth and coverage (CUMULATIVE_CHECKS) judged on all of
    the library's data together. A top-up exists to raise them, so data that is too shallow alone passes when the
    library's total meets the threshold. note says when the total decided it."""
    qc, _ = qc_results(conn, lib)
    sibs = _siblings(conn, lib) if lib["sample_id"] else []
    if qc["status"] in (None, "pass") or not sibs:
        return qc["status"], None
    q = _row(conn, "SELECT id FROM seq_qc WHERE sample_id=? AND library_name=? ORDER BY recorded_at DESC, id DESC LIMIT 1",
             (lib["sample_id"], f"L{lib['id']}"))
    others = [(s, _cumulative_checks(conn, s)) for s in sibs]
    worst, notes = "pass", []
    for c in conn.execute("SELECT check_name, status, observed, expected FROM seq_qc_check WHERE qc_id=?", (q["id"],)):
        st = (c["status"] or "").lower()
        if c["check_name"] in CUMULATIVE_CHECKS and st in ("warn", "fail"):
            mine, need = _number(c["observed"]), _number(c["expected"])
            more = [(lib_name(s), _number(ch.get(c["check_name"], {}).get("observed"))) for s, ch in others]
            more = [(n, v) for n, v in more if v is not None]
            if mine is not None and need is not None and more and mine + sum(v for _, v in more) >= need:
                st = "pass"
                notes.append(f"{c['check_name']}: {mine + sum(v for _, v in more):,.0f} with " + ", ".join(n for n, _ in more))
        if _WORST.get(st, 0) > _WORST[worst]:
            worst = st
    if not notes:
        return qc["status"], None
    return worst, "library total: " + "; ".join(notes)


def gate_status(conn, lib):
    """(qc ok, identity ok) counting bypasses and the library's other data (library_qc_status). A bypass never
    changes the recorded result."""
    _, ident = qc_results(conn, lib)
    status, _ = library_qc_status(conn, lib)
    gates = {b["gate"] for b in _library_bypasses(conn, lib["id"])}
    g = gate_config()
    qc_ok = status in g["qc_pass_statuses"] or "qc_status" in gates
    id_ok = ident["status"] in list(g["identity_pass_statuses"]) + ["NA"] or "same_person" in gates
    return qc_ok, id_ok


def _runs_using(conn, library_id):
    return [r["run_id"] for r in conn.execute("SELECT run_id FROM workflow_run_input WHERE library_id=? ORDER BY run_id", (library_id,))]


def _submitted_tube(conn, lib):
    """The tube handed over: the LIB tube itself when made in-house, its parent when the facility made it."""
    if not lib["sample_id"]:
        return None
    s = _row(conn, "SELECT serial, parent_id FROM sample WHERE sample_id=?", (lib["sample_id"],))
    if lib["made_by"] == "facility" and s["parent_id"]:
        s = _row(conn, "SELECT serial, parent_id FROM sample WHERE sample_id=?", (s["parent_id"],))
    return format_serial(s["serial"])


# Checks whose numbers add up across a library's sequencing data: a top-up exists to raise them.
CUMULATIVE_CHECKS = ("reads.depth", "reads.coverage")


def root_id(lib):
    """The library a row of sequencing data belongs to: the first data of that library (a top-up names it)."""
    return lib["topup_of"] or lib["id"]


def _cumulative_checks(conn, lib):
    """{check: {status, observed, expected}} from the library's newest QC result, for CUMULATIVE_CHECKS."""
    if not lib["sample_id"]:
        return {}
    q = _row(conn, "SELECT id FROM seq_qc WHERE sample_id=? AND library_name=? ORDER BY recorded_at DESC, id DESC LIMIT 1",
             (lib["sample_id"], f"L{lib['id']}"))
    if q is None:
        return {}
    return {c["check_name"]: {"status": c["status"], "observed": c["observed"], "expected": c["expected"]}
            for c in conn.execute("SELECT check_name, status, observed, expected FROM seq_qc_check WHERE qc_id=? AND "
                                  "check_name IN (%s)" % ",".join("?" * len(CUMULATIVE_CHECKS)), (q["id"],) + CUMULATIVE_CHECKS)}


def library_dict(conn, lib):
    tube = _row(conn, "SELECT serial, participant_id FROM sample WHERE sample_id=?", (lib["sample_id"],)) if lib["sample_id"] else None
    lt = library_types().get(lib["library_type"]) if lib["library_type"] else None
    qc, ident = qc_results(conn, lib)
    n = _row(conn, "SELECT count(*) AS n FROM delivery_file WHERE library_id=?", (lib["id"],))["n"]
    flagged = [fmt("r", r["id"]) for r in conn.execute(
        "SELECT r.id FROM workflow_run r JOIN workflow_run_input i ON i.run_id = r.id WHERE i.library_id=? AND r.flagged=1 "
        "ORDER BY r.id", (lib["id"],))]
    return {"library_id": lib["id"], "delivery_id": fmt("d", lib["delivery_id"]) if lib["delivery_id"] else None,
            "submitted_tube": _submitted_tube(conn, lib), "made_by": lib["made_by"], "facility": lib["facility"],
            "submission": lib["submission_code"], "submitted_at": lib["submitted_at"],
            "participant": tube["participant_id"] if tube else None,
            "lims_number": format_serial(tube["serial"]) if tube else None,
            "library_type": lib["library_type"], "output_id": lib["output_id"], "tag": lt["tag"] if lt else None,
            "state": lib["state"], "state_changed_at": lib["state_changed_at"], "confirmed_by": lib["confirmed_by"],
            "confirmed_at": lib["confirmed_at"], "qc": qc, "identity": ident,
            "bypasses": [_bypass_dict(b) for b in _library_bypasses(conn, lib["id"])], "file_count": n,
            "association_disagreement": bool(lib["association_disagreement"]), "flagged_runs": flagged,
            "library": fmt("lib", root_id(lib)), "topup_of": lib["topup_of"],
            "library_qc": dict(zip(("status", "note"), library_qc_status(conn, lib))),
            "cumulative_checks": _cumulative_checks(conn, lib), "data_ready": not _copying(conn, [lib["id"]])}


def list_libraries(conn, states):
    if not states:
        raise Invalid("state is required, e.g. ?state=confirmed")
    bad = [s for s in states if s not in LIBRARY_STATES]
    if bad:
        raise Invalid("unknown library state: " + ", ".join(bad))
    return [library_dict(conn, r) for r in conn.execute(
        "SELECT * FROM library WHERE state IN (%s) ORDER BY id" % ",".join("?" * len(states)), states)]


def participant_libraries(conn, participant_id):
    if not _is("participant", participant_id) or _row(
            conn, "SELECT 1 FROM participant WHERE participant_id=? AND deleted_at IS NULL", (participant_id,)) is None:
        raise NotFound("no such participant")
    libs = conn.execute("SELECT l.* FROM library l JOIN sample s ON s.sample_id = l.sample_id WHERE s.participant_id=? "
                        "AND l.state <> 'proposed' ORDER BY COALESCE(l.topup_of, l.id), l.id", (participant_id,)).fetchall()
    pending = _row(conn, "SELECT count(*) AS n FROM library l JOIN sample s ON s.sample_id = l.sample_id "
                         "JOIN delivery d ON d.id = l.delivery_id WHERE s.participant_id=? AND l.state='proposed' "
                         "AND d.state <> 'associated'", (participant_id,))["n"]
    pa = _row(conn, "SELECT eligible_set_changed_at FROM participant_automation WHERE participant_id=?", (participant_id,))
    p = _row(conn, "SELECT hla_alleles, hla_class_ii_alleles, sex, tumor_type, oncotree_code FROM participant "
                   "WHERE participant_id=?", (participant_id,))
    return {"participant": participant_id, "libraries": [library_dict(conn, r) for r in libs], "pending_proposals": pending,
            "eligible_set_changed_at": pa["eligible_set_changed_at"] if pa else None,
            "hla_alleles": [a for a in (p["hla_alleles"] or "").split(",") if a] or None,
            "hla_class_ii_alleles": [a for a in (p["hla_class_ii_alleles"] or "").split(",") if a] or None,
            "sex": p["sex"], "tumor_type": p["tumor_type"], "oncotree_code": p["oncotree_code"]}


def _flag_runs(conn, library_id, actor, why, skip_qc=False):
    """Flag the runs that used a library. A library blocked by QC does not flag the QC runs that judged it."""
    runs = _runs_using(conn, library_id)
    if skip_qc:
        qc = {name for name, wf in workflow_config()["workflows"].items() if wf.get("trigger") == "on_confirmation"}
        runs = [rid for rid in runs if _row(conn, "SELECT workflow FROM workflow_run WHERE id=?", (rid,))["workflow"] not in qc]
    for rid in runs:
        r = _row(conn, "SELECT flagged FROM workflow_run WHERE id=?", (rid,))
        if not r["flagged"]:
            conn.execute("UPDATE workflow_run SET flagged=1 WHERE id=?", (rid,))
            _audit(conn, "workflow_run", fmt("r", rid), "flag", actor, after={"flagged": True, "library_id": library_id},
                   reason=why)
    return runs


def _move_library(conn, lib, state, actor, reason=None, extra_after=None):
    """Write a library state change and its consequences: the eligible-set clock, flagged runs and the task."""
    stamp = now()
    conn.execute("UPDATE library SET state=?, state_changed_at=? WHERE id=?", (state, stamp, lib["id"]))
    _audit(conn, "library", lib["id"], "update", actor, before={"state": lib["state"]},
           after={"state": state, **(extra_after or {})}, reason=reason)
    if "eligible" in (lib["state"], state):
        touch_eligible_set(conn, _participant_of(conn, lib["sample_id"]))
    if state in ("blocked", "withdrawn"):
        runs = _flag_runs(conn, lib["id"], actor, f"{lib_name(lib)} {state}", skip_qc=state == "blocked")
        if runs:
            kind = "library_blocked" if state == "blocked" else "library_withdrawn"
            open_task(conn, {"kind": kind, "subject": {"type": "library", "id": lib["id"]},
                             "dedupe_key": f"{kind}:{lib['id']}", "assignee_roles": ["admins", "confirmers"]}, actor)


def set_library_state(conn, library_id, body):
    """The worker's moves: confirmed -> qc_running; qc_running -> eligible, blocked or confirmed; eligible -> blocked."""
    problems = []
    state = body.get("state") if isinstance(body, dict) else None
    if not isinstance(body, dict) or set(body) - {"state", "run_id", "reason_code"}:
        problems.append("body may carry state, run_id and reason_code only")
    if state not in LIBRARY_STATES:
        problems.append("state must be a library state")
    if body.get("run_id") is not None and not _is("run_id", body.get("run_id")):
        problems.append("run_id must look like wrk-000183")
    if body.get("reason_code") is not None and body.get("reason_code") not in REASON_CODES:
        problems.append("reason_code must be one of " + ", ".join(REASON_CODES))
    if problems:
        raise Invalid(problems)
    lib = _library_row(conn, library_id)
    if lib["state"] == state:
        return library_dict(conn, lib)
    if (lib["state"], state) not in TOKEN_LIBRARY_MOVES:
        raise Conflict(f"{lib['state']} -> {state} is not a worker move; withdrawing and bypassing are done by people "
                       "in the LIMS")
    if state == "eligible":
        qc_ok, id_ok = gate_status(conn, lib)
        if not (qc_ok and id_ok):
            raise Conflict("the recorded QC and same-person results do not make this library eligible "
                           f"(QC {'ok' if qc_ok else 'not passed'}, same-person {'ok' if id_ok else 'not passed'})")
    _move_library(conn, lib, state, WORKER, extra_after={k: body[k] for k in ("run_id", "reason_code") if body.get(k)})
    if state in ("eligible", "blocked"):
        _recheck_siblings(conn, lib, body.get("run_id"))
    return library_dict(conn, _library_row(conn, library_id))


def _recheck_siblings(conn, lib, run_id):
    """New data of a library can lift its other data over the depth threshold: blocked data whose gate now passes
    become eligible (the worker made the move, the audit says why)."""
    for s in _siblings(conn, lib):
        if s["state"] != "blocked":
            continue
        qc_ok, id_ok = gate_status(conn, s)
        if qc_ok and id_ok:
            _, note = library_qc_status(conn, s)
            _move_library(conn, s, "eligible", WORKER, reason=note or "the library's other data passed",
                          extra_after={"run_id": run_id, "reason_code": "qc_pass", "via": lib_name(lib)})


# ------------------------------------------------------------------ runs

def idempotency_key(workflow, version, library_ids, params):
    """contracts/README.md: SHA-256 of canonical JSON, sorted keys, no whitespace, UTF-8."""
    doc = {"library_ids": sorted(int(x) for x in library_ids), "params": params, "version": version, "workflow": workflow}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _run_row(conn, run_id):
    r = _row(conn, "SELECT * FROM workflow_run WHERE id=?", (run_id,))
    if r is None:
        raise NotFound("no such run")
    return r


def run_dict(conn, r):
    inputs = [x["library_id"] for x in conn.execute(
        "SELECT library_id FROM workflow_run_input WHERE run_id=? ORDER BY library_id", (r["id"],))]
    return {"run_id": fmt("r", r["id"]), "workflow": r["workflow"], "version": r["version"], "runner": r["runner"],
            "participant": r["participant_id"], "attempt": r["attempt"], "input_library_ids": inputs,
            "idempotency_key": r["idempotency_key"], "trigger": r["trigger"], "state": r["state"],
            "batch_job_id": r["batch_job_id"], "workflows_uri": r["workflows_uri"], "results_uri": r["results_uri"],
            "supersedes": fmt("r", r["supersedes"]), "bypass_ids": json.loads(r["bypass_ids_json"]),
            "cancel_requested": bool(r["cancel_requested"]), "fresh": bool(r["fresh"]), "flagged": bool(r["flagged"]),
            "group": (json.loads(r["params_json"] or "{}") or {}).get("group"), "created_at": r["created_at"],
            "started": r["started"], "ended": r["ended"], "detail_code": r["detail_code"], "progress": run_progress(r),
            "summary": _summary_ref(conn, r["id"])}


def _summary_ref(conn, run_id):
    from . import results
    return results.ref(conn, run_id)


def run_progress(r):
    if r["progress_updated"] is None:
        return None
    return {"tasks_completed": r["progress_completed"], "tasks_total": r["progress_total"],
            "tasks_cached": r["progress_cached"] or 0, "message": r["progress_message"],
            "phase": r["progress_phase"] or "engine", "updated": r["progress_updated"]}


def _input_states(workflow):
    """QC runs take freshly confirmed libraries; every other workflow takes eligible ones."""
    wf = workflow_config()["workflows"][workflow]
    return ("confirmed", "qc_running") if wf.get("trigger") == "on_confirmation" else ("eligible",)


def _insert_run(conn, actor, workflow, version, runner, participant, library_ids, key, trigger, params, bypass_ids,
                supersedes=None, attempt=1, fresh=False):
    cur = conn.execute(
        "INSERT INTO workflow_run(workflow, version, runner, participant_id, attempt, idempotency_key, trigger, "
        "params_json, bypass_ids_json, supersedes, fresh, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (workflow, version, runner, participant, attempt, key, trigger, json.dumps(params, sort_keys=True),
         json.dumps(bypass_ids), supersedes, 1 if fresh else 0, actor))
    for lid in sorted(set(library_ids)):
        conn.execute("INSERT INTO workflow_run_input(run_id, library_id) VALUES (?,?)", (cur.lastrowid, lid))
    _audit(conn, "workflow_run", fmt("r", cur.lastrowid), "insert", actor,
           after={"workflow": workflow, "version": version, "participant": participant, "inputs": sorted(set(library_ids)),
                  "trigger": trigger, "attempt": attempt, "bypass_ids": bypass_ids, **({"fresh": True} if fresh else {})})
    return cur.lastrowid


def create_run(conn, body):
    """The worker's automatic launch (trigger auto, attempt 1). Rejected when the idempotency key exists."""
    need = {"workflow", "version", "runner", "participant", "input_library_ids", "idempotency_key", "params", "bypass_ids"}
    if not isinstance(body, dict):
        raise Invalid("body must be an object")
    problems = []
    if set(body) - need - {"supersedes"} or need - set(body):
        problems.append("required: " + ", ".join(sorted(need)) + "; optional: supersedes")
        raise Invalid(problems)
    wf, ver = body["workflow"], body["version"]
    if not _is("workflow", wf) or wf not in workflow_config()["workflows"]:
        problems.append("workflow is not configured")
    if not _is("version", ver):
        problems.append("version is not a version string")
    if body["runner"] not in ("raft", "cromwell", "stub"):
        problems.append("runner must be raft, cromwell or stub")
    part = body["participant"]
    if not _is("participant", part) or _row(conn, "SELECT 1 FROM participant WHERE participant_id=? AND deleted_at IS NULL",
                                            (part,)) is None:
        problems.append("participant does not exist")
    ids = body["input_library_ids"]
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids) or \
            not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in ids):
        problems.append("input_library_ids must be distinct library ids")
        ids = []
    if not isinstance(body["params"], dict):
        problems.append("params must be an object")
    if not _is("sha256", body["idempotency_key"]):
        problems.append("idempotency_key must be 64 lowercase hex digits")
    bids = body["bypass_ids"]
    if not isinstance(bids, list) or not all(_is("bypass_id", b) for b in bids):
        problems.append("bypass_ids must be a list of bypass ids")
        bids = []
    if problems:
        raise Invalid(problems)
    for b in bids:
        if _row(conn, "SELECT 1 FROM bypass WHERE id=?", (parse("b", b),)) is None:
            problems.append(f"bypass {b} does not exist")
    allowed = _input_states(wf)
    for lid in ids:
        lib = _row(conn, "SELECT * FROM library WHERE id=?", (lid,))
        if lib is None:
            problems.append(f"library {lid} does not exist")
        elif _participant_of(conn, lib["sample_id"]) != part:
            problems.append(f"library {lid} does not belong to {part}")
        elif lib["state"] not in allowed:
            problems.append(f"library {lid} is {lib['state']}; {wf} takes {' or '.join(allowed)} libraries")
    copying = _copying(conn, [lid for lid in ids if isinstance(lid, int)])
    if copying and not problems:
        raise Conflict("still being copied into the data bucket: " + ", ".join(_names(conn, copying)))
    grp = body["params"].get("group") if isinstance(body["params"], dict) else None
    if grp is not None:
        from . import groups as G
        g = G.group_row(conn, part, grp) if isinstance(grp, str) else None
        if g is None:
            problems.append(f"params.group: {part} has no analysis group {grp!r}")
        else:
            roots = G.member_roots(conn, g["id"])
            rows = [_row(conn, "SELECT * FROM library WHERE id=?", (lid,)) for lid in ids]
            outside = [r["id"] for r in rows if r is not None and root_id(r) not in roots]
            if outside:
                problems.append(f"params.group: not in group {grp}: " + ", ".join(fmt("lib", x) for x in outside))
    key = idempotency_key(wf, ver, ids, body["params"])
    if body["idempotency_key"] != key:
        problems.append("idempotency_key does not match the workflow, version, inputs and params (contracts/README.md)")
    sup = body.get("supersedes")
    if sup is not None:
        try:
            s = _run_row(conn, parse("r", sup))
            if s["participant_id"] != part or s["workflow"] != wf:
                problems.append("supersedes must name an earlier run of the same workflow for the same participant")
        except NotFound:
            problems.append("supersedes names no run")
    if problems:
        raise Invalid(problems)
    old = _row(conn, "SELECT id FROM workflow_run WHERE idempotency_key=? ORDER BY attempt LIMIT 1", (key,))
    if old:
        raise Conflict("duplicate_idempotency_key", existing_run_id=fmt("r", old["id"]))
    rid = _insert_run(conn, WORKER, wf, ver, body["runner"], part, ids, key, "auto", body["params"], bids,
                      supersedes=parse("r", sup) if sup else None)
    return run_dict(conn, _run_row(conn, rid))


def _progress(value, problems):
    """Validate a progress object (contract RunProgressPatch) into column values."""
    if not isinstance(value, dict) or set(value) - {"tasks_completed", "tasks_total", "tasks_cached", "message", "phase"} \
            or "tasks_completed" not in value:
        problems.append("progress needs tasks_completed and may carry tasks_total, tasks_cached, message and phase")
        return {}
    out = {}
    for k, col in (("tasks_completed", "progress_completed"), ("tasks_total", "progress_total"),
                   ("tasks_cached", "progress_cached")):
        v = value.get(k, 0 if k == "tasks_cached" else None)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
            problems.append(f"progress.{k} must be a whole number, 0 or more")
        out[col] = v
    msg = value.get("message")
    if msg is not None and (not isinstance(msg, str) or len(msg) > 500):
        problems.append("progress.message must be text of at most 500 characters")
    out["progress_message"] = msg.strip() or None if isinstance(msg, str) else None
    phase = value.get("phase", "engine")
    if phase not in RUN_PHASES:
        problems.append("progress.phase must be " + " or ".join(RUN_PHASES))
    out["progress_phase"] = phase
    return out


MANIFEST_MAX = 1_000_000


def update_run(conn, run_id, body):
    """The worker's update. Progress (the runner's task count and message) is kept on the run for the LIMS pages; it is
    not an audited change, so a progress-only update writes no audit row."""
    allowed = {"state", "batch_job_id", "workflows_uri", "results_uri", "started", "ended", "detail_code", "progress",
               "manifest"}
    if not isinstance(body, dict) or not body or set(body) - allowed:
        raise Invalid("body may carry " + ", ".join(sorted(allowed)) + " (at least one)")
    problems, vals = [], {}
    progress = _progress(body["progress"], problems) if "progress" in body else None
    if "state" in body and body["state"] not in RUN_STATES:
        problems.append("state must be a run state")
    if "batch_job_id" in body and not (isinstance(body["batch_job_id"], str) and 0 < len(body["batch_job_id"]) <= 128):
        problems.append("batch_job_id must be 1 to 128 characters")
    for k in ("workflows_uri", "results_uri"):
        if k in body and not _is("gcs_prefix", body[k]):
            problems.append(f"{k} must be a gs:// prefix ending in /")
    for k in ("started", "ended"):
        if k in body:
            vals[k] = _ts(body[k], k, problems)
    if "detail_code" in body and not _is("detail_code", body["detail_code"]):
        problems.append("detail_code must be a snake_case code")
    manifest = body.get("manifest")
    if "manifest" in body and not (isinstance(manifest, str) and 0 < len(manifest) <= MANIFEST_MAX
                                   and "\t" in manifest.split("\n", 1)[0]):
        problems.append(f"manifest must be the run's tab-separated manifest, at most {MANIFEST_MAX} characters")
    if problems:
        raise Invalid(problems)
    r = _run_row(conn, run_id)
    if manifest is not None:
        # The manifest the runner gives the workflow engine, kept for the run page. Set at launch (queued, or with the
        # move to running) and never changed after; a repeat of the same text is accepted.
        if r["manifest"] is not None and r["manifest"] != manifest:
            raise Conflict("the run's manifest is already recorded")
        if r["manifest"] is None:
            if r["state"] != "queued":
                raise Conflict("the manifest is recorded at launch")
            conn.execute("UPDATE workflow_run SET manifest=? WHERE id=?", (manifest, r["id"]))
            _audit(conn, "workflow_run", fmt("r", r["id"]), "update", WORKER,
                   after={"manifest_sha256": hashlib.sha256(manifest.encode()).hexdigest(),
                          "manifest_rows": manifest.count("\n")})
            r = _run_row(conn, run_id)
        if set(body) == {"manifest"}:
            return run_dict(conn, r)
    cur, new = r["state"], body.get("state", r["state"])
    changes = {k: body[k] for k in ("batch_job_id", "workflows_uri", "results_uri", "detail_code") if k in body}
    changes.update(vals)
    if cur in FINAL_RUN_STATES:
        if new == cur and all(r[k] == v for k, v in changes.items()) and \
                (progress is None or all(r[k] == v for k, v in progress.items())):
            return run_dict(conn, r)          # a repeated final update
        raise Conflict(f"the run is {cur}; final states never change")
    if progress is not None and not (new == "running" or (cur == "running" and new in ("succeeded", "failed"))):
        raise Conflict("progress is reported while the run is running, or with its move to succeeded or failed")
    if new != cur:
        if new == "cancelled":
            if not r["cancel_requested"]:
                raise Conflict("a run is cancelled only after a person asks for it in the LIMS")
        elif (cur, new) not in RUN_MOVES:
            raise Conflict(f"{cur} -> {new} is not allowed")
    if ("workflows_uri" in changes or "results_uri" in changes) and cur != "queued":
        for k in ("workflows_uri", "results_uri"):
            if k in changes and changes[k] != r[k]:
                raise Conflict(f"{k} can be set only while the run is queued")
    if "batch_job_id" in changes and changes["batch_job_id"] != r["batch_job_id"] and not (
            cur == "queued" or (cur, new) == ("queued", "running")):
        raise Conflict("batch_job_id is set at launch")
    audited = changes and any(r[k] != v for k, v in changes.items()) or new != cur
    changes["state"] = new
    if progress is not None:
        conn.execute("UPDATE workflow_run SET progress_completed=?, progress_total=?, progress_cached=?, progress_message=?, "
                     "progress_phase=?, progress_updated=? WHERE id=?",
                     (progress["progress_completed"], progress["progress_total"], progress["progress_cached"],
                      progress["progress_message"], progress["progress_phase"], now(), r["id"]))
    if audited or progress is None:
        sets = ", ".join(f"{k}=?" for k in changes)
        conn.execute(f"UPDATE workflow_run SET {sets} WHERE id=?", tuple(changes.values()) + (r["id"],))
        _audit(conn, "workflow_run", fmt("r", r["id"]), "update", WORKER, before={k: r[k] for k in changes}, after=changes)
    return run_dict(conn, _run_row(conn, r["id"]))


def list_runs(conn, states=None, participant=None, workflow=None):
    where, params = [], []
    if states:
        bad = [s for s in states if s not in RUN_STATES]
        if bad:
            raise Invalid("unknown run state: " + ", ".join(bad))
        where.append("state IN (%s)" % ",".join("?" * len(states)))
        params += list(states)
    if participant:
        where.append("participant_id=?")
        params.append(participant)
    if workflow:
        where.append("workflow=?")
        params.append(workflow)
    sql = "SELECT * FROM workflow_run" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC"
    return [run_dict(conn, r) for r in conn.execute(sql, params)]


# ------------------------------------------------------------------ tasks

def assignees(conn, roles):
    names = set()
    for role in roles:
        if role == "admins":
            q = "SELECT username FROM account WHERE active=1 AND role='admin'"
        elif role == "confirmers":
            q = "SELECT username FROM account WHERE active=1 AND role IN ('admin','user')"
        else:
            topic = role.split("_", 1)[1]
            q = ("SELECT a.username FROM account a JOIN notification_subscription s ON s.username = a.username "
                 f"WHERE a.active=1 AND s.topic='{topic}'")
        names.update(r["username"] for r in conn.execute(q))
    return sorted(names)


def task_dict(conn, t):
    subject = {"type": t["subject_type"], "id": int(t["subject_id"]) if t["subject_type"] == "library" else t["subject_id"]}
    if t["subject_workflow"]:
        subject["workflow"] = t["subject_workflow"]
    return {"task_id": fmt("t", t["id"]), "kind": t["kind"], "subject": subject, "dedupe_key": t["dedupe_key"],
            "state": t["state"], "assignees": assignees(conn, json.loads(t["assignee_roles"])), "created": t["created"],
            "owner": t["owner"], "snoozed_until": t["snoozed_until"],
            "closed": t["closed"], "reminders_sent": t["reminders_sent"], "last_reminded_at": t["last_reminded_at"]}


def _task_row(conn, task_id):
    t = _row(conn, "SELECT * FROM task WHERE id=?", (task_id,))
    if t is None:
        raise NotFound("no such task")
    return t


def open_task(conn, body, actor=WORKER):
    """(task dict, created?). At most one open task per dedupe key."""
    need = {"kind", "subject", "dedupe_key", "assignee_roles"}
    if not isinstance(body, dict) or set(body) != need:
        raise Invalid("body must carry exactly " + ", ".join(sorted(need)))
    problems = []
    if body["kind"] not in TASK_KINDS:
        problems.append("kind is not a task kind")
    s = body["subject"]
    if not isinstance(s, dict) or set(s) - {"type", "id", "workflow"} or s.get("type") not in SUBJECT_TYPES \
            or not isinstance(s.get("id"), (str, int)) or isinstance(s.get("id"), bool) or str(s.get("id")) == "":
        problems.append("subject must be {type, id, workflow?} with type one of " + ", ".join(SUBJECT_TYPES))
    elif s.get("workflow") is not None and not _is("workflow", s["workflow"]):
        problems.append("subject.workflow must be a workflow name")
    if not _is("dedupe_key", body["dedupe_key"]):
        problems.append("dedupe_key must match [a-z0-9_:.-]{3,128}")
    roles = body["assignee_roles"]
    if not isinstance(roles, list) or not roles or len(set(roles)) != len(roles) or any(r not in ASSIGNEE_ROLES for r in roles):
        problems.append("assignee_roles must list distinct roles from " + ", ".join(ASSIGNEE_ROLES))
    if problems:
        raise Invalid(problems)
    t = _row(conn, "SELECT * FROM task WHERE dedupe_key=? AND state='open'", (body["dedupe_key"],))
    if t:
        return task_dict(conn, t), False
    cur = conn.execute("INSERT INTO task(kind, subject_type, subject_id, subject_workflow, dedupe_key, assignee_roles, created_by) "
                       "VALUES (?,?,?,?,?,?,?)", (body["kind"], s["type"], str(s["id"]), s.get("workflow"),
                                                  body["dedupe_key"], json.dumps(roles), actor))
    _audit(conn, "task", fmt("t", cur.lastrowid), "insert", actor,
           after={"kind": body["kind"], "subject": s, "dedupe_key": body["dedupe_key"]})
    return task_dict(conn, _task_row(conn, cur.lastrowid)), True


def update_task(conn, task_id, body, actor=WORKER):
    allowed = {"state", "reminders_sent", "last_reminded_at"}
    if not isinstance(body, dict) or not body or set(body) - allowed:
        raise Invalid("body may carry state (closed), reminders_sent and last_reminded_at")
    problems, changes = [], {}
    if "state" in body:
        if body["state"] != "closed":
            problems.append("state can only be set to closed")
    if "reminders_sent" in body:
        v = body["reminders_sent"]
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            problems.append("reminders_sent must be a whole number")
        changes["reminders_sent"] = v
    if "last_reminded_at" in body:
        changes["last_reminded_at"] = _ts(body["last_reminded_at"], "last_reminded_at", problems)
    if problems:
        raise Invalid(problems)
    t = _task_row(conn, task_id)
    if t["state"] == "closed":
        if changes:
            raise Conflict("the task is closed")
        return task_dict(conn, t)
    if body.get("state") == "closed":
        changes.update(state="closed", closed=now(), closed_by=actor)
    sets = ", ".join(f"{k}=?" for k in changes)
    conn.execute(f"UPDATE task SET {sets} WHERE id=?", tuple(changes.values()) + (t["id"],))
    _audit(conn, "task", fmt("t", t["id"]), "close" if "state" in changes else "update", actor,
           before={k: t[k] for k in changes}, after=changes)
    return task_dict(conn, _task_row(conn, t["id"]))


def list_tasks(conn, state=None):
    if state is not None and state not in ("open", "closed"):
        raise Invalid("state must be open or closed")
    sql, params = "SELECT * FROM task", ()
    if state:
        sql, params = sql + " WHERE state=?", (state,)
    return [task_dict(conn, t) for t in conn.execute(sql + " ORDER BY id", params)]


# ------------------------------------------------------------------ Slack notifications

_FIELD_TYPES = {"delivery_id": "delivery_id", "run_id": "run_id", "task_id": "task_id", "participant": "participant",
                "vendor_code": "vendor_code", "lims_number": "lims_number", "workflow": "workflow"}


def _check_fields(tpl, fields):
    problems = []
    spec = tpl.get("fields") or {}
    if not isinstance(fields, dict):
        return ["fields must be an object"]
    for k in sorted(set(fields) - set(spec)):
        problems.append(f"fields.{k} is not a field of this template")
    for k, f in spec.items():
        if k not in fields:
            problems.append(f"fields.{k} is required")
            continue
        v, t = fields[k], f["type"]
        if t == "count":
            ok = isinstance(v, int) and not isinstance(v, bool) and v >= 0
        elif t == "choice":
            ok = isinstance(v, str) and v in f["choices"]
        else:
            ok = _is(_FIELD_TYPES[t], v)
        if not ok:
            problems.append(f"fields.{k} is not a valid {t}")
    return problems


def notification_dict(conn, n):
    first = _row(conn, "SELECT slack_ts FROM notification WHERE thread_key=? AND state='sent' AND slack_ts IS NOT NULL "
                       "AND id <> ? ORDER BY id LIMIT 1", (n["thread_key"], n["id"]))
    return {"notification_id": fmt("n", n["id"]), "template": n["template"], "dedupe_key": n["dedupe_key"],
            "state": n["state"], "mentions": json.loads(n["mentions_json"]), "thread_key": n["thread_key"],
            "thread_ts": first["slack_ts"] if first else None, "slack_ts": n["slack_ts"], "link": n["link"]}


def claim_notification(conn, body, base_url):
    """(notification dict, created?). The worker posts to Slack only when created."""
    need = {"template", "dedupe_key", "fields"}
    if not isinstance(body, dict) or set(body) != need:
        raise Invalid("body must carry exactly template, dedupe_key and fields")
    tpl = templates()["templates"].get(body["template"]) if _is("template", body["template"]) else None
    problems = [] if tpl else ["template is not in notification_templates.yaml"]
    if not _is("dedupe_key", body["dedupe_key"]):
        problems.append("dedupe_key must match [a-z0-9_:.-]{3,128}")
    if tpl:
        problems += _check_fields(tpl, body["fields"])
    if problems:
        raise Invalid(problems)
    n = _row(conn, "SELECT * FROM notification WHERE dedupe_key=?", (body["dedupe_key"],))
    if n:
        return notification_dict(conn, n), False
    nid = _record_notification(conn, body["template"], tpl, body["dedupe_key"], body["fields"], base_url, WORKER)
    return notification_dict(conn, _row(conn, "SELECT * FROM notification WHERE id=?", (nid,))), True


def _mentions(conn, tpl, fields):
    """Slack ids for the template's mention roles. task_owner: the task's owner, or its assignees when it has none."""
    users = set()
    for role in tpl.get("mention") or []:
        if role in ("task_assignees", "task_owner"):
            t = _row(conn, "SELECT * FROM task WHERE id=?", (parse("t", fields["task_id"]),))
            if t is None:
                continue
            if role == "task_owner" and t["owner"]:
                users.add(t["owner"])
            else:
                users.update(assignees(conn, json.loads(t["assignee_roles"])))
        else:
            users.update(assignees(conn, [role]))
    if not users:
        return []
    ids = {r["slack_user_id"] for r in conn.execute(
        "SELECT slack_user_id FROM account WHERE active=1 AND slack_user_id IS NOT NULL AND username IN (%s)"
        % ",".join("?" * len(users)), sorted(users))}
    return [m for m in sorted(ids) if _is("slack_user", m)]


def _record_notification(conn, name, tpl, dedupe_key, fields, base_url, actor):
    """Insert a claimed notice; returns its id. The worker posts claimed notices (its own at once, the LIMS's from
    GET /api/notifications?state=claimed)."""
    thread_key = tpl["thread"].format(**fields)
    link = base_url.rstrip("/") + tpl["link"].format(**fields)
    cur = conn.execute("INSERT INTO notification(template, dedupe_key, fields_json, mentions_json, thread_key, link) "
                       "VALUES (?,?,?,?,?,?)", (name, dedupe_key, json.dumps(fields, sort_keys=True),
                                                json.dumps(_mentions(conn, tpl, fields)), thread_key, link))
    _audit(conn, "notification", fmt("n", cur.lastrowid), "insert", actor, after={"template": name, "dedupe_key": dedupe_key})
    return cur.lastrowid


def list_notifications(conn, state):
    if state != "claimed":
        raise Invalid("state must be claimed")
    return [notification_dict(conn, n) for n in conn.execute("SELECT * FROM notification WHERE state='claimed' ORDER BY id")]


def report_notification(conn, notification_id, body):
    if not isinstance(body, dict) or "state" not in body or set(body) - {"state", "slack_ts"}:
        raise Invalid("body must be {state: sent | failed, slack_ts?}")
    problems = []
    if body["state"] not in ("sent", "failed"):
        problems.append("state must be sent or failed")
    if body.get("slack_ts") is not None and not _is("slack_ts", body["slack_ts"]):
        problems.append("slack_ts must look like 1733670000.000100")
    if body["state"] == "sent" and not body.get("slack_ts"):
        problems.append("a sent notification needs its slack_ts")
    if problems:
        raise Invalid(problems)
    n = _row(conn, "SELECT * FROM notification WHERE id=?", (notification_id,))
    if n is None:
        raise NotFound("no such notification")
    if n["state"] == "sent":
        if body["state"] == "sent" and body.get("slack_ts") == n["slack_ts"]:
            return notification_dict(conn, n)
        raise Conflict("the notification was already sent")
    conn.execute("UPDATE notification SET state=?, slack_ts=?, updated_at=? WHERE id=?",
                 (body["state"], body.get("slack_ts"), now(), n["id"]))
    _audit(conn, "notification", fmt("n", n["id"]), "update", WORKER, before={"state": n["state"]}, after={"state": body["state"]})
    return notification_dict(conn, _row(conn, "SELECT * FROM notification WHERE id=?", (n["id"],)))


# ------------------------------------------------------------------ automation switches

def automation_state(conn):
    r = _row(conn, "SELECT * FROM automation_state WHERE id=1")
    return {"paused": bool(r["paused"]), "max_concurrent_runs": r["max_concurrent_runs"], "updated_at": r["updated_at"]}


# ================================================================== people's actions (browser session only)

def _need_reason(reason):
    reason = (reason or "").strip()
    if not reason:
        raise Invalid("a reason is required")
    if len(reason) > 2000:
        raise Invalid("the reason is longer than 2000 characters")
    return reason


def _bypass(conn, user, gate, subject_type, subject_id, reason, workflow=None):
    cur = conn.execute("INSERT INTO bypass(gate, subject_type, subject_id, subject_workflow, username, reason) "
                       "VALUES (?,?,?,?,?,?)", (gate, subject_type, str(subject_id), workflow, user, reason))
    _audit(conn, "bypass", fmt("b", cur.lastrowid), "insert", user,
           after={"gate": gate, "subject": f"{subject_type}:{subject_id}", "workflow": workflow}, reason=reason)
    return fmt("b", cur.lastrowid)


def _next_output_id(conn):
    """The next unused SQ number. Output IDs are never reused (nomenclature v2.3); the counter row is updated first,
    which takes the write lock, so concurrent confirmations queue."""
    conn.execute("INSERT OR IGNORE INTO id_counter(name, value) VALUES ('output_sq', 0)")
    while True:
        conn.execute("UPDATE id_counter SET value = value + 1 WHERE name='output_sq'")
        n = _row(conn, "SELECT value FROM id_counter WHERE name='output_sq'")["value"]
        oid = f"SQ{n:05d}"
        if _row(conn, "SELECT 1 FROM library WHERE output_id=?", (oid,)) is None:
            return oid


def _initials(conn, user):
    r = _row(conn, "SELECT initials FROM account WHERE username=?", (user,))
    return r["initials"] if r else None


def source_material(conn, sample_id):
    """What a library was made from (decision W5): walk up from the LIB record past LIB and CDN steps."""
    s = _row(conn, "SELECT sample_id, material_code, parent_id FROM sample WHERE sample_id=?", (sample_id,))
    while s is not None and s["material_code"] in ("LIB", "CDN") and s["parent_id"]:
        s = _row(conn, "SELECT sample_id, material_code, parent_id FROM sample WHERE sample_id=?", (s["parent_id"],))
    return s["material_code"] if s else None


def specimen_role(conn, tube):
    """T or N from the tube's specimen (decision W2), with per-cohort additions (AML blood is tumor)."""
    cfg = current_app.config
    tumor = set(cfg.get("TUMOR_SPECIMENS", ())) | set(cfg.get("TUMOR_SPECIMENS_BY_COHORT", {}).get(tube["cohort_code"], ()))
    return "T" if tube["specimen_code"] in tumor else "N"


def type_disagreements(conn, tube, lt):
    """Why this tube does not suit this library type: what the library was made from, and tumor or normal."""
    out = []
    src = source_material(conn, tube["sample_id"])
    if src not in lt["source_materials"]:
        out.append(f"{lt['code']} sequences {' or '.join(lt['source_materials'])}, but tube {format_serial(tube['serial'])} "
                   f"comes from {src}")
    role = specimen_role(conn, tube)
    if role != lt["role"]:
        out.append(f"{lt['code']} is a {'tumor' if lt['role'] == 'T' else 'normal'} type, but tube "
                   f"{format_serial(tube['serial'])} is from a {'tumor' if role == 'T' else 'normal'} specimen ({tube['specimen_code']})")
    return out


def _lib_in_use(conn, sample_id, except_id=None):
    return _row(conn, "SELECT id FROM library WHERE sample_id=? AND state NOT IN ('withdrawn','proposed') AND id <> ?",
                (sample_id, except_id or 0)) is not None


def _lib_record(conn, tube, lt, user, facility, note):
    """(LIB sample ID, made_by). A LIB tube is the library itself (made in-house); any other tube gets a LIB record
    derived from it, held by the facility that makes the library (decision W5)."""
    if tube["material_code"] == "LIB":
        return tube["sample_id"], "igi"
    stamp = now()
    payload = {"parent_id": tube["sample_id"], "fraction": tube["fraction_code"], "material": "LIB", "count": 1,
               "created_by": _initials(conn, user), "created_datetime": stamp[:16], "status": "Shipped",
               "quantity": None, "unit": "NA", "freezer": "NA", "rack": "NA", "box": "NA", "position": "NA",
               "sop_code": "NA", "biobank_source": tube["biobank_source"] or "IH",
               "notes": f"{lt['code']} library made by {facility}. {note}".strip()}
    try:
        made, violations = svc.create_samples(conn, payload)
    except ValueError as e:
        raise Invalid(f"cannot record the library for tube {format_serial(tube['serial'])}: {e}")
    if violations and all(v.startswith("Parent status is") for v in violations):
        # the extract is often used up making the library; that is no reason to refuse the record
        made, violations = svc.create_samples(conn, payload, force=True,
                                              reason=f"library record for an extract used up at {facility}")
    elif violations:
        raise Invalid(f"cannot record a library made from tube {format_serial(tube['serial'])}: " + "; ".join(violations))
    return made[0], "facility"


HAS_DATA = ("confirmed", "qc_running", "eligible", "blocked")


def _library_by_ref(conn, ref):
    """A library row from its output ID (SQ00012), lib-000012 (the library's first data), or its numeric id."""
    if isinstance(ref, int) and not isinstance(ref, bool):
        return _row(conn, "SELECT * FROM library WHERE id=?", (ref,))
    ref = str(ref or "").strip()
    if _is("output_id", ref):
        return _row(conn, "SELECT * FROM library WHERE output_id=? AND state <> 'proposed'", (ref,))
    try:
        return _row(conn, "SELECT * FROM library WHERE id=?", (parse("lib", ref),))
    except NotFound:
        return None


def topup_target(conn, ref, q="the top-up"):
    """The first data of the library a top-up adds to, or Invalid. Only a library whose data has arrived can be topped
    up; a withdrawn one cannot."""
    lib = _library_by_ref(conn, ref)
    if lib is None:
        raise Invalid([f"{q}: {ref!r} names no library (give its output ID, e.g. SQ00012, or lib-000012)"])
    root = _library_row(conn, root_id(lib))
    if root["state"] not in HAS_DATA:
        raise Invalid([f"{q}: {lib_name(root)} is {root['state']}; only a library whose data arrived can be topped up"])
    return root


def submit_libraries(conn, user, facility, libraries, submission=None, custody=True):
    """Record tubes sent for sequencing (decision W3). `libraries`: [{lims_number, library_type, reason?,
    facility_library_name?}] or, to sequence a library again, [{topup_of: SQ00012 or lib-000012}]. lims_number is the
    tube handed over: a LIB tube (made in-house) or the tube the facility makes the library from. Each library gets a
    LIB record, an output ID and state submitted; a top-up gets only a new output ID, for the same LIB record and
    type. A tube that does not suit the type (what it was made from, tumor or normal) needs a reason. Returns the
    libraries."""
    facility = (facility or "").strip()
    problems = []
    if not facility or len(facility) > 64:
        problems.append("name the facility the tubes go to, e.g. HTSF")
    submission = (submission or "").strip() or None
    if submission and len(submission) > 64:
        problems.append("the submission code is longer than 64 characters")
    if not isinstance(libraries, list) or not libraries:
        problems.append("list at least one library")
        libraries = []
    types, plan, lib_tubes = library_types(), [], set()
    for i, lib in enumerate(libraries):
        q = f"library {i + 1}"
        if not isinstance(lib, dict):
            problems.append(f"{q} must be an object")
            continue
        if lib.get("topup_of") is not None:
            extra = set(lib) - {"topup_of", "facility_library_name"}
            if extra:
                problems.append(f"{q}: a top-up names only topup_of (not {', '.join(sorted(extra))})")
                continue
            try:
                root = topup_target(conn, lib["topup_of"], q)
            except Invalid as e:
                problems += e.problems
                continue
            plan.append(("topup", root, None, None, (lib.get("facility_library_name") or "").strip() or None))
            continue
        ln = str(lib.get("lims_number") or "").strip()
        tube = _tube_by_number(conn, ln.zfill(6)) if ln.isdigit() and len(ln) <= 6 else None
        lt = types.get(lib.get("library_type"))
        if tube is None or tube["deleted_at"]:
            problems.append(f"{q}: LIMS number {lib.get('lims_number')!r} names no tube")
        if lt is None:
            problems.append(f"{q}: choose a library type")
        reason = (lib.get("reason") or "").strip()
        why = type_disagreements(conn, tube, lt) if tube is not None and lt is not None else []
        if why and not reason:
            problems.append(f"{q}: " + "; ".join(why) + ". Give a reason to submit it anyway")
        if tube is not None and tube["material_code"] == "LIB":
            if tube["sample_id"] in lib_tubes or _lib_in_use(conn, tube["sample_id"]):
                problems.append(f"{q}: LIB tube {format_serial(tube['serial'])} already holds a library; a second library "
                                "from the same tube is a new LIB tube")
            lib_tubes.add(tube["sample_id"])
        name = (lib.get("facility_library_name") or "").strip() or None
        plan.append((tube, lt, why, reason, name))
    if problems:
        raise Invalid(problems)
    stamp, out, handed = now(), [], {}
    for tube, lt, why, reason, name in plan:
        if tube == "topup":
            root = lt
            oid = _next_output_id(conn)
            lid = conn.execute(
                "INSERT INTO library(sample_id, library_type, output_id, state, state_changed_at, made_by, facility, "
                "submission_code, facility_library_name, submitted_by, submitted_at, topup_of) "
                "VALUES (?,?,?,'submitted',?,?,?,?,?,?,?,?)",
                (root["sample_id"], root["library_type"], oid, stamp, root["made_by"], facility, submission, name, user,
                 stamp, root["id"])).lastrowid
            _audit(conn, "library", lid, "submit", user, after={"state": "submitted", "topup_of": lib_name(root),
                                                               "output_id": oid, "facility": facility, "submission": submission})
            if root["made_by"] == "igi":                # an in-house LIB tube goes back to the facility
                handed.setdefault(root["sample_id"], []).append(f"top-up of {lib_name(root)} ({oid})")
            out.append(lid)
            continue
        note = f"Submission {submission}." if submission else ""
        lib_sid, made_by = _lib_record(conn, tube, lt, user, facility, note)
        oid = _next_output_id(conn)
        cur = conn.execute(
            "INSERT INTO library(sample_id, library_type, output_id, state, state_changed_at, made_by, facility, submission_code, "
            "facility_library_name, submitted_by, submitted_at, association_disagreement) VALUES (?,?,?,'submitted',?,?,?,?,?,?,?,?)",
            (lib_sid, lt["code"], oid, stamp, made_by, facility, submission, name, user, stamp, 1 if why else 0))
        lid = cur.lastrowid
        _audit(conn, "library", lid, "submit", user, after={"state": "submitted", "library_type": lt["code"], "output_id": oid,
                                                           "made_by": made_by, "facility": facility, "submission": submission})
        if why:
            _bypass(conn, user, "association_check", "library", lid, reason)
        handed.setdefault(tube["sample_id"], []).append(f"{lt['code']} ({oid})")
        out.append(lid)
    if custody:
        initials = _initials(conn, user)
        for sample_id, what in handed.items():
            cur = conn.execute(
                "INSERT INTO custody_event(sample_id, event_datetime, from_party, to_party, purpose, initials, notes, recorded_by) "
                "VALUES (?,?,?,?,?,?,?,?)", (sample_id, stamp[:16], "IGI", facility, "SEQ", initials,
                                             (f"Submission {submission}: " if submission else "Sequencing: ") + ", ".join(what), user))
            _audit(conn, "custody_event", cur.lastrowid, "insert", user,
                   after={"sample_id": sample_id, "to_party": facility, "purpose": "SEQ"})
    return [library_dict(conn, _library_row(conn, lid)) for lid in out]


def canonical_name(sample_id, tag, output_id, incoming_path):
    """Nomenclature v2.3 Section 6: <sample ID>_<tag>_<output ID>, then whatever the run added. When the vendor's name
    carries the output ID, what follows it is the run's part; otherwise the whole original name is kept after an
    underscore, so read numbers and lanes survive (decision W1: objects keep their original names; this is the
    name a runner may stage them under)."""
    base = incoming_path.rsplit("/", 1)[-1]
    rest = base[base.index(output_id) + len(output_id):] if output_id in base else "_" + base
    return f"{sample_id}_{tag}_{output_id}{rest}"


def data_names(folder, reads, others):
    """Each file's name under the delivery's folder in the data bucket. reads: {incoming_path: (sample ID_tag_output
    ID, v2.3 name)}, kept flat; two reads files that would share a name (the same name in two subfolders) take their
    subfolder into it, after the output ID. others:
    incoming paths of files that are not reads (reports, sample sheets, manifests), kept under their own relative path."""
    out = {p: p[len(folder) + 1:] for p in others}
    counts = {}
    for _, n in reads.values():
        counts[n] = counts.get(n, 0) + 1
    for p, (pre, n) in reads.items():
        sub = posixpath.dirname(p[len(folder) + 1:]).replace("/", "-")
        out[p] = f"{pre}_{sub}{n[len(pre):]}" if counts[n] > 1 and sub else n
    clash = len(set(out.values())) != len(out)
    if clash:
        raise Invalid("two files of this delivery would get the same name in the data bucket; ask the facility to "
                      "re-deliver with distinct names")
    return out


def proposals_token(conn, delivery_id):
    """A short fingerprint of the worker's current proposals (which library each file is proposed for). The Queue page
    sends back the one it was drawn from, so a confirmation made from a page the worker has since changed is refused."""
    rows = conn.execute("SELECT incoming_path, library_id FROM delivery_file WHERE delivery_id=? ORDER BY incoming_path",
                        (delivery_id,)).fetchall()
    return hashlib.sha256(json.dumps([[r["incoming_path"], r["library_id"]] for r in rows]).encode()).hexdigest()[:16]


_READS_KIND = (("fastq", re.compile(r"\.(fastq|fq)(\.(gz|bz2|zst))?$", re.I)), ("bam", re.compile(r"\.bam$", re.I)),
               ("cram", re.compile(r"\.cram$", re.I)), ("signal", re.compile(r"\.(pod5|fast5)$", re.I)))
# Which reads files each library-type platform (contracts/library_types.yaml) can deliver.
_PLATFORM_KINDS = {"ILM": {"fastq", "bam", "cram"}, "PCB": {"bam"}, "ONT": {"fastq", "bam", "signal"}}


def _reads_kind(path):
    return next((k for k, rx in _READS_KIND if rx.search(path)), None)


def _reads_stem(path):
    """The name a library's reads files share: read, index, lane and chunk parts removed (as the worker groups them)."""
    s = re.sub(r"\.(fastq|fq)(\.(gz|bz2|zst))?$|\.(bam|cram|pod5|fast5)$", "", path.rsplit("/", 1)[-1], flags=re.I)
    s = re.sub(r"[._-]\d{3}$", "", s)
    s = re.sub(r"[._-][RI][12]$", "", s, flags=re.I)
    s = re.sub(r"[._-][12]$", "", s)
    s = re.sub(r"[._-]L\d{3}$", "", s)
    s = re.sub(r"[._-]S\d+$", "", s)
    return s


def _association_doubts(lt, paths, exact_elsewhere):
    """Reasons a library's confirmed files look wrong; each needs a person's reason to go ahead."""
    out = []
    plat = lt.get("platform") if lt else None
    bad = sorted({k for k in map(_reads_kind, paths) if k and plat in _PLATFORM_KINDS and k not in _PLATFORM_KINDS[plat]})
    if bad:
        out.append(f"{lt['code']} ({plat}) does not deliver {' or '.join(bad)} files")
    stems = sorted({_reads_stem(p) for p in paths})
    if len(stems) > 1:
        out.append(f"its files come from {len(stems)} differently named read sets ({', '.join(stems[:3])}"
                   + (", ..." if len(stems) > 3 else "") + ")")
    if exact_elsewhere:
        out.append(f"{len(exact_elsewhere)} file(s) were matched exactly (output ID or sample sheet) to "
                   + ", ".join(sorted(exact_elsewhere)))
    return out


def confirm_delivery(conn, delivery_id, user, libraries, ignored=(), proposals=None):
    """A person's confirmation of a whole delivery: which library each group of reads files belongs to.
    `libraries`: [{library_id?, files: [incoming_path], lims_number?, library_type?, output_id?, topup_of?, reason?}].
    topup_of (SQ00012 or lib-000012) says the files are more data from a library that already has some: the LIMS issues
    a new output ID for the same LIB record and type. The worker proposes that when the files carry an output ID whose
    data already arrived.
    A library_id of a submitted library (proposed here or still waiting) keeps its LIB record, type and output ID.
    Without one, or for the worker's proposal of a new library, lims_number and library_type say what it is: the LIMS
    records the LIB (decision W5) and issues an output ID; a tube that does not suit the type needs a reason.
    `ignored`: reads files that belong to no library. Returns {delivery, libraries, tasks}."""
    d = _delivery_row(conn, delivery_id)
    if d["state"] != "awaiting_association":
        raise Conflict("the delivery is not ready to confirm" if d["state"] != "associated" else "the delivery is already confirmed")
    if proposals is not None and proposals != proposals_token(conn, d["id"]):
        raise Conflict("the worker changed this delivery's proposals after the page was loaded: reload the page and check "
                       "each row again")
    files = {f["incoming_path"]: f for f in conn.execute("SELECT * FROM delivery_file WHERE delivery_id=?", (d["id"],))}
    exact = {r["id"]: r for r in conn.execute(
        "SELECT * FROM library WHERE delivery_id=? AND state='proposed' AND evidence IN ('output_id','sample_sheet')", (d["id"],))}
    if not isinstance(libraries, list) or not libraries:
        raise Invalid("confirm at least one library")
    problems, used, plan, kept, out_ids = [], set(), [], set(), set()
    types = library_types()
    for i, lib in enumerate(libraries):
        q = f"library {i + 1}"
        if not isinstance(lib, dict):
            problems.append(f"{q} must be an object")
            continue
        fl = lib.get("files") or []
        if not isinstance(fl, list) or not fl:
            problems.append(f"{q} has no files")
            fl = []
        for path in fl:
            if path not in files:
                problems.append(f"{q}: {path!r} is not in this delivery")
            elif path in used:
                problems.append(f"{q}: {path!r} is in two libraries")
            elif not files[path]["is_reads"]:
                problems.append(f"{q}: {path!r} is not reads")
            used.add(path)
        ln = str(lib.get("lims_number") or "").strip() or None
        ltype = lib.get("library_type") or None
        row = None
        if lib.get("library_id") is not None:
            row = _row(conn, "SELECT * FROM library WHERE id=?", (lib["library_id"],)) if isinstance(lib["library_id"], int) else None
            usable = row is not None and (row["state"] == "submitted" or
                                          (row["state"] == "proposed" and row["delivery_id"] == d["id"]))
            if not usable or row["id"] in kept:
                problems.append(f"{q}: library {lib['library_id']} is not open for this delivery")
                row = None
            else:
                kept.add(row["id"])
        reason = (lib.get("reason") or "").strip()
        elsewhere = {f"{exact[files[p]['library_id']]['output_id'] or fmt('lib', files[p]['library_id'])}" for p in fl
                     if p in files and files[p]["library_id"] in exact and (row is None or files[p]["library_id"] != row["id"])}
        topup_ref = lib.get("topup_of")
        if topup_ref is None and row is not None and row["topup_of"] and not row["submitted_at"] and not ln and not ltype:
            topup_ref = row["topup_of"]                       # the worker's proposal, confirmed as it stands
        if topup_ref is not None and not (row is not None and row["submitted_at"]):
            try:
                root = topup_target(conn, topup_ref, q)
            except Invalid as e:
                problems += e.problems
                continue
            lt = types.get(root["library_type"])
            doubts = _association_doubts(lt, fl, elsewhere) if lt is not None else []
            if doubts and not reason:
                problems.append(f"{q} (top-up of {lib_name(root)}): " + "; ".join(doubts) + ". Check the rows, or give a "
                                "reason to confirm it anyway")
            plan.append({"files": fl, "row": row, "submitted": False, "topup": root, "lt": lt, "oid": None, "why": [],
                         "reason": reason, "doubts": doubts})
            continue
        if row is not None and row["submitted_at"]:            # a submitted library: fixed tube, type and output ID
            problems += [f"{q}: {x}" for x in _matches_submitted(conn, row, ln, ltype)]
            doubts = _association_doubts(types.get(row["library_type"]), fl, elsewhere)
            if doubts and not reason:
                problems.append(f"{q} ({row['output_id']}): " + "; ".join(doubts) + ". Check the rows, or give a reason "
                                "to confirm it anyway")
            plan.append({"files": fl, "row": row, "submitted": True, "doubts": doubts, "reason": reason})
            continue
        tube = _tube_by_number(conn, ln.zfill(6)) if ln and ln.isdigit() and len(ln) <= 6 else None
        if tube is None and row is not None and not ln and row["sample_id"]:
            tube = _row(conn, "SELECT * FROM sample WHERE sample_id=?", (row["sample_id"],))
        lt = types.get(ltype or (row["library_type"] if row is not None else None))
        if tube is None or tube["deleted_at"]:
            problems.append(f"{q}: give the LIMS number of the tube sequenced")
        if lt is None:
            problems.append(f"{q}: choose a library type")
        if tube is not None and tube["material_code"] == "LIB" and _lib_in_use(conn, tube["sample_id"]):
            problems.append(f"{q}: LIB tube {format_serial(tube['serial'])} already holds a library")
        why = type_disagreements(conn, tube, lt) if tube is not None and lt is not None else []
        if why and not reason:
            problems.append(f"{q}: " + "; ".join(why) + ". Give a reason to confirm it anyway")
        doubts = _association_doubts(lt, fl, elsewhere) if lt is not None else []
        if doubts and not reason:
            problems.append(f"{q}: " + "; ".join(doubts) + ". Check the rows, or give a reason to confirm it anyway")
        oid = lib.get("output_id") or (row["output_id"] if row is not None else None)
        if oid is not None:
            if not _is("output_id", oid):
                problems.append(f"{q}: output ID {oid!r} must look like SQ00012")
            elif oid in out_ids or _row(conn, "SELECT 1 FROM library WHERE output_id=? AND state <> 'proposed'", (oid,)):
                problems.append(f"{q}: output ID {oid} is already used; output IDs are never reused")
            out_ids.add(oid)
        plan.append({"files": fl, "row": row, "submitted": False, "tube": tube, "lt": lt, "oid": oid, "why": why,
                     "reason": reason, "doubts": doubts})
    ignored = list(ignored or [])
    for path in ignored:
        if path not in files:
            problems.append(f"ignored file {path!r} is not in this delivery")
        elif path in used:
            problems.append(f"{path!r} is both in a library and ignored")
    unplaced = [p for p, f in files.items() if f["is_reads"] and p not in used and p not in ignored]
    if unplaced:
        problems.append(f"{len(unplaced)} reads file(s) belong to no library and are not marked ignored")
    if any(not _file_ready(d, f) for f in files.values()):
        problems.append("every file must be verified first")
    for path in used:
        uri = files[path]["data_uri"] if path in files else None
        other = _row(conn, "SELECT s.serial FROM data_file f JOIN sample s USING(sample_id) WHERE f.uri=? "
                           "AND f.deleted_at IS NULL", (uri,)) if uri else None
        if other:
            problems.append(f"{path!r} is already linked to tube {format_serial(other['serial'])}")
    if problems:
        raise Invalid(problems)

    stamp, placed = now(), {}
    _release_proposals(conn, d["id"], user, keep=kept)
    conn.execute("UPDATE delivery_file SET library_id=NULL WHERE delivery_id=?", (d["id"],))
    done, tasks = [], []
    for p in plan:
        if p["submitted"]:
            lib = p["row"]
            conn.execute("UPDATE library SET state='confirmed', delivery_id=?, state_changed_at=?, confirmed_by=?, confirmed_at=? "
                         "WHERE id=?", (d["id"], stamp, user, stamp, lib["id"]))
            lid, lt, oid, lib_sid = lib["id"], types[lib["library_type"]], lib["output_id"], lib["sample_id"]
            _audit(conn, "library", lid, "confirm", user, before={"state": lib["state"]},
                   after={"state": "confirmed", "delivery": fmt("d", d["id"]), **({"doubts": p["doubts"]} if p["doubts"] else {})},
                   reason=p["reason"] or None)
        elif p.get("topup"):
            root, lt = p["topup"], p["lt"]
            lib_sid, oid = root["sample_id"], _next_output_id(conn)
            vals = (lib_sid, lt["code"], oid, stamp, root["made_by"], d["vendor_code"], user, stamp, root["id"])
            if p["row"] is not None:
                lid = p["row"]["id"]
                conn.execute("UPDATE library SET sample_id=?, library_type=?, output_id=?, state='confirmed', state_changed_at=?, "
                             "made_by=?, facility=?, confirmed_by=?, confirmed_at=?, topup_of=? WHERE id=?", vals + (lid,))
            else:
                lid = conn.execute("INSERT INTO library(sample_id, library_type, output_id, state, state_changed_at, made_by, "
                                   "facility, confirmed_by, confirmed_at, topup_of, delivery_id) "
                                   "VALUES (?,?,?,'confirmed',?,?,?,?,?,?,?)", vals + (d["id"],)).lastrowid
            _audit(conn, "library", lid, "confirm", user,
                   after={"state": "confirmed", "topup_of": lib_name(root), "output_id": oid, "submitted": False,
                          **({"doubts": p["doubts"]} if p["doubts"] else {})}, reason=p["reason"] or None)
        else:
            lt, tube = p["lt"], p["tube"]
            lib_sid, made_by = _lib_record(conn, tube, lt, user, d["vendor_code"], f"Found in delivery {fmt('d', d['id'])}.")
            oid = p["oid"] or _next_output_id(conn)
            vals = (lib_sid, lt["code"], oid, stamp, made_by, d["vendor_code"], user, stamp, 1 if p["why"] else 0)
            if p["row"] is not None:
                lid = p["row"]["id"]
                conn.execute("UPDATE library SET sample_id=?, library_type=?, output_id=?, state='confirmed', state_changed_at=?, "
                             "made_by=?, facility=?, confirmed_by=?, confirmed_at=?, association_disagreement=? WHERE id=?",
                             vals + (lid,))
            else:
                lid = conn.execute("INSERT INTO library(sample_id, library_type, output_id, state, state_changed_at, made_by, "
                                   "facility, confirmed_by, confirmed_at, association_disagreement, delivery_id) "
                                   "VALUES (?,?,?,'confirmed',?,?,?,?,?,?,?)", vals + (d["id"],)).lastrowid
            _audit(conn, "library", lid, "confirm", user,
                   after={"state": "confirmed", "lims_number": format_serial(tube["serial"]), "library_type": lt["code"],
                          "output_id": oid, "made_by": made_by, "submitted": False,
                          **({"doubts": p["doubts"]} if p["doubts"] else {})}, reason=p["reason"] or None)
            if p["why"]:
                _bypass(conn, user, "association_check", "library", lid, p["reason"])
        for path in p["files"]:
            placed[path] = (lid, f"{lib_sid}_{lt['tag']}_{oid}", canonical_name(lib_sid, lt["tag"], oid, path))
        done.append(lid)
        part = _participant_of(conn, lib_sid)
        dup = _row(conn, "SELECT count(DISTINCT COALESCE(l.topup_of, l.id)) AS n FROM library l JOIN sample s "
                         "ON s.sample_id = l.sample_id WHERE "
                         "s.participant_id=? AND l.library_type=? AND l.state NOT IN ('submitted','proposed','withdrawn')",
                   (part, lt["code"]))["n"]
        if dup > 1:
            t, created = open_task(conn, {"kind": "duplicate_library_type", "subject": {"type": "participant", "id": part},
                                          "dedupe_key": f"duplicate_library_type:{part.lower()}:{lt['code']}",
                                          "assignee_roles": ["confirmers"]}, user)
            if created:
                tasks.append(t["task_id"])
    names = data_names(d["folder"], {p: (pre, n) for p, (_, pre, n) in placed.items()},
                       [p for p, f in files.items() if not f["is_reads"]])
    for path, f in files.items():
        lid = placed[path][0] if path in placed else None
        canon = names.get(path) if path in placed else None
        # Where the worker copies it: reads of a library under their v2.3 name, other files under their own path. A file
        # copied before this change (promoted on arrival, no data_name) stays where it is. Ignored reads stay in incoming.
        target = names.get(path) if (f["state"] != "promoted" or f["data_name"] is not None) else None
        conn.execute("UPDATE delivery_file SET library_id=?, canonical_name=?, data_name=?, ignored=? WHERE id=?",
                     (lid, canon, target, 1 if path in ignored else 0, f["id"]))
        if lid is not None and not _to_copy({"state": f["state"], "data_name": target, "data_uri": f["data_uri"]}):
            _add_data_file(conn, d, f, _library_row(conn, lid), user)       # already in place
    conn.execute("UPDATE delivery SET state='associated', confirmed_by=?, confirmed_at=? WHERE id=?", (user, stamp, d["id"]))
    _audit(conn, "delivery", fmt("d", d["id"]), "confirm", user, before={"state": d["state"]},
           after={"state": "associated", "libraries": done, "ignored_files": len(ignored)})
    return {"delivery": delivery_dict(conn, _delivery_row(conn, d["id"])), "libraries": done, "tasks": tasks}


def close_unverified(conn, delivery_id, user, reason):
    """Delivery-verification bypass: the files present count as verified (the worker computes their checksums) and
    the delivery is flagged unverified. They are copied into the data bucket when the delivery is confirmed."""
    reason = _need_reason(reason)
    d = _delivery_row(conn, delivery_id)
    if d["state"] not in ("receiving", "incomplete"):
        raise Conflict("only a delivery that is still receiving or incomplete can be closed without verification")
    if d["unverified"]:
        raise Conflict("the delivery is already closed")
    bid = _bypass(conn, user, "delivery_verification", "delivery", fmt("d", d["id"]), reason)
    conn.execute("UPDATE delivery SET unverified=1, closed_by=? WHERE id=?", (user, d["id"]))
    _audit(conn, "delivery", fmt("d", d["id"]), "close", user, before={"unverified": False},
           after={"unverified": True, "bypass": bid}, reason=reason)
    return delivery_dict(conn, _delivery_row(conn, d["id"]))


def left_out_files(conn, delivery_id):
    """Reads of a confirmed delivery that a person marked as belonging to no library and nobody has discarded yet.
    They stay in the incoming bucket (the worker opens a files_not_kept task for them) until discarded."""
    return [f["incoming_path"] for f in conn.execute(
        "SELECT incoming_path FROM delivery_file WHERE delivery_id=? AND ignored=1 AND data_name IS NULL "
        "AND state != 'promoted' AND discarded_at IS NULL ORDER BY incoming_path", (delivery_id,))]


DISCARD_GRACE_DAYS = 7          # LIMS_DISCARD_GRACE_DAYS overrides
DISCARD_FINAL_HOURS = 1         # this close to the deadline, a discard can no longer be undone (the worker may be deleting)


def discard_grace():
    return timedelta(days=float(os.environ.get("LIMS_DISCARD_GRACE_DAYS", DISCARD_GRACE_DAYS)))


def _undoable(f, at=None):
    """A discarded file whose deletion is still far enough off to undo."""
    if not f["discarded_at"] or not f["discard_after"]:
        return False
    at = at or datetime.now(timezone.utc)
    return at < datetime.fromisoformat(f["discard_after"].replace("Z", "+00:00")) - timedelta(hours=DISCARD_FINAL_HOURS)


def discard_files(conn, delivery_id, user, paths, reason):
    """A person discards reads left out of a confirmed delivery. The LIMS records who, when and why, and sets
    discard_after, the end of a grace period (default 7 days); after it the worker deletes those objects from the
    incoming bucket (only the generation that was confirmed). Until shortly before then, Keep (keep_files) or reopening
    the delivery undoes the discard. Nothing is copied to the data bucket and nothing there is touched. When no
    left-out file remains, the delivery's files_not_kept task is closed."""
    reason = _need_reason(reason)
    d = _delivery_row(conn, delivery_id)
    did = fmt("d", d["id"])
    if d["state"] != "associated":
        raise Conflict("only files of a confirmed delivery can be discarded")
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
        raise Invalid("choose at least one file to discard")
    waiting = set(left_out_files(conn, d["id"]))
    problems = [f"{p!r} is not a file of {did} left out of every library" for p in dict.fromkeys(paths) if p not in waiting]
    if problems:
        raise Invalid(problems)
    at = datetime.now(timezone.utc)
    stamp, after = at.strftime("%Y-%m-%dT%H:%M:%SZ"), (at + discard_grace()).strftime("%Y-%m-%dT%H:%M:%SZ")
    for p in dict.fromkeys(paths):
        conn.execute("UPDATE delivery_file SET discarded_at=?, discarded_by=?, discard_reason=?, discard_after=? "
                     "WHERE delivery_id=? AND incoming_path=?", (stamp, user, reason, after, d["id"], p))
        _audit(conn, "delivery_file", f"{did}:{p}", "discard", user, before={"discarded": False},
               after={"discarded": True, "delete_after": after}, reason=reason)
    closed = []
    if not left_out_files(conn, d["id"]):
        for t in conn.execute("SELECT id FROM task WHERE kind='files_not_kept' AND subject_type='delivery' "
                              "AND subject_id=? AND state='open'", (did,)).fetchall():
            closed.append(close_task(conn, t["id"], user, f"left-out files discarded: {reason}")["task_id"])
    return {"delivery": delivery_dict(conn, _delivery_row(conn, d["id"])), "discarded": len(set(paths)),
            "delete_after": after, "left": left_out_files(conn, d["id"]), "tasks_closed": closed}


def _clear_discard(conn, did, f, user, reason, action):
    conn.execute("UPDATE delivery_file SET discarded_at=NULL, discarded_by=NULL, discard_reason=NULL, discard_after=NULL "
                 "WHERE id=?", (f["id"],))
    _audit(conn, "delivery_file", f"{did}:{f['incoming_path']}", action, user,
           before={"discarded": True, "delete_after": f["discard_after"]}, after={"discarded": False}, reason=reason)


def keep_files(conn, delivery_id, user, paths, reason=None):
    """Undo discards before their grace period ends: the files are left-out reads again (the worker opens a new
    files_not_kept task for them)."""
    reason = (reason or "").strip()[:2000] or None
    d = _delivery_row(conn, delivery_id)
    did = fmt("d", d["id"])
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
        raise Invalid("choose at least one file to keep")
    files = {f["incoming_path"]: f for f in conn.execute("SELECT * FROM delivery_file WHERE delivery_id=?", (d["id"],))}
    problems = []
    for p in dict.fromkeys(paths):
        f = files.get(p)
        if f is None or not f["discarded_at"]:
            problems.append(f"{p!r} is not a discarded file of {did}")
        elif not _undoable(f):
            problems.append(f"{p!r} is due to be deleted at {f['discard_after']}; it can no longer be kept")
    if problems:
        raise Invalid(problems)
    for p in dict.fromkeys(paths):
        _clear_discard(conn, did, files[p], user, reason, "keep")
    return {"delivery": delivery_dict(conn, _delivery_row(conn, d["id"])), "kept": len(set(paths)),
            "left": left_out_files(conn, d["id"])}


def pending_discards(conn):
    """Discarded files not yet past their deadline, soonest first, for the Queue."""
    return [{"delivery_id": fmt("d", f["delivery_id"]), "path": f["incoming_path"], "size": f["size"],
             "discarded_by": f["discarded_by"], "reason": f["discard_reason"], "delete_after": f["discard_after"],
             "undoable": _undoable(f)}
            for f in conn.execute("SELECT * FROM delivery_file WHERE discarded_at IS NOT NULL AND discard_after > ? "
                                  "ORDER BY discard_after, delivery_id, incoming_path", (now(),))]


def withdraw_library(conn, library_id, user, reason):
    """Undo an association: no future run uses the library, past runs are flagged, its data_file rows are removed
    (soft delete). Objects in the data bucket are never touched."""
    reason = _need_reason(reason)
    lib = _library_row(conn, library_id)
    if lib["state"] in ("proposed", "withdrawn"):
        raise Conflict(f"a {lib['state']} library cannot be withdrawn")
    conn.execute("UPDATE library SET withdrawn_reason=? WHERE id=?", (reason, lib["id"]))
    _move_library(conn, lib, "withdrawn", user, reason=reason)
    stamp = now()
    for f in conn.execute("SELECT id FROM data_file WHERE library_id=? AND deleted_at IS NULL", (lib["id"],)).fetchall():
        conn.execute("UPDATE data_file SET deleted_at=? WHERE id=?", (stamp, f["id"]))
        _audit(conn, "data_file", f["id"], "delete", user, reason=f"{lib_name(lib)} withdrawn: {reason}")
    return library_dict(conn, _library_row(conn, lib["id"]))


def _undo_association(conn, d, actor):
    """What confirming a delivery led to, removed: its libraries' runs (every attempt), their tasks, the libraries'
    QC results, data files and tasks. Returns (libraries, run ids, counts)."""
    libs = conn.execute("SELECT * FROM library WHERE delivery_id=?", (d["id"],)).fetchall()
    lib_ids = [x["id"] for x in libs]
    run_ids = sorted({r["run_id"] for lid in lib_ids for r in conn.execute(
        "SELECT run_id FROM workflow_run_input WHERE library_id=?", (lid,))})
    if run_ids:                                    # every attempt of those runs (retries share the key)
        keys = {r["idempotency_key"] for r in conn.execute(
            "SELECT idempotency_key FROM workflow_run WHERE id IN (%s)" % ",".join("?" * len(run_ids)), run_ids)}
        run_ids = sorted({r["id"] for k in keys for r in conn.execute(
            "SELECT id FROM workflow_run WHERE idempotency_key=?", (k,))})
    others = [r["library_id"] for r in conn.execute(
        "SELECT DISTINCT library_id FROM workflow_run_input WHERE run_id IN (%s)" % ",".join("?" * len(run_ids)), run_ids)
        if r["library_id"] not in lib_ids] if run_ids else []
    if others:
        raise Conflict("runs of this delivery also used libraries from other deliveries: "
                       + ", ".join(_names(conn, sorted(others))))
    counts = {"runs": len(run_ids), "qc_results": 0, "data_files": 0, "tasks": 0, "files": 0,
              "libraries_reset": 0, "libraries_deleted": 0}

    def drop_tasks(kind, ids):
        for i in ids:
            conn.execute("DELETE FROM task_note WHERE task_id IN (SELECT id FROM task WHERE subject_type=? AND subject_id=?)",
                         (kind, str(i)))
            counts["tasks"] += conn.execute("DELETE FROM task WHERE subject_type=? AND subject_id=?", (kind, str(i))).rowcount
    for lib in libs:
        if lib["sample_id"]:
            qids = [r["id"] for r in conn.execute("SELECT id FROM seq_qc WHERE sample_id=? AND library_name=?",
                                                  (lib["sample_id"], f"L{lib['id']}"))]
            for q in qids:
                conn.execute("DELETE FROM seq_qc_check WHERE qc_id=?", (q,))
                conn.execute("DELETE FROM seq_qc WHERE id=?", (q,))
            counts["qc_results"] += len(qids)
        fids = [r["id"] for r in conn.execute("SELECT id FROM data_file WHERE library_id=?", (lib["id"],))]
        for f in fids:
            for q in conn.execute("SELECT id FROM seq_qc WHERE data_file_id=?", (f,)).fetchall():
                conn.execute("DELETE FROM seq_qc_check WHERE qc_id=?", (q["id"],))
                conn.execute("DELETE FROM seq_qc WHERE id=?", (q["id"],))
                counts["qc_results"] += 1
            conn.execute("DELETE FROM data_file WHERE id=?", (f,))
        counts["data_files"] += len(fids)
    drop_tasks("library", lib_ids + [f"L{x}" for x in lib_ids])
    drop_tasks("run", [fmt("r", r) for r in run_ids])
    for rid in run_ids:
        conn.execute("UPDATE workflow_run SET supersedes=NULL WHERE supersedes=?", (rid,))
    for rid in run_ids:
        conn.execute("DELETE FROM workflow_run_input WHERE run_id=?", (rid,))
        conn.execute("DELETE FROM workflow_run WHERE id=?", (rid,))
    counts["_drop_tasks"] = drop_tasks
    return libs, run_ids, counts


def _release_libraries(conn, libs, counts):
    for lib in libs:
        if lib["submitted_at"]:
            conn.execute("UPDATE library SET state='submitted', delivery_id=NULL, evidence='none', confirmed_by=NULL, "
                         "confirmed_at=NULL, association_disagreement=0, withdrawn_reason=NULL, state_changed_at=? "
                         "WHERE id=?", (now(), lib["id"]))
            counts["libraries_reset"] += 1
        else:
            conn.execute("DELETE FROM library WHERE id=?", (lib["id"],))
            counts["libraries_deleted"] += 1


def reset_delivery(conn, delivery_id, actor, reason):
    """Test environments only (the CLI refuses without LIMS_ALLOW_DATA_RESET=1): take a delivery back out, as if it
    never arrived. Its runs (every attempt), their tasks, the libraries' QC results, data files and tasks, the delivery's
    files and tasks and the delivery itself are deleted; a submitted library goes back to submitted, keeping its
    output ID, and a library the delivery created is deleted. The audit log and bypass records are kept, and one audit
    row records the reset. Objects in the buckets are not touched."""
    reason = _need_reason(reason)
    d = _delivery_row(conn, delivery_id)
    did = fmt("d", d["id"])
    libs, run_ids, counts = _undo_association(conn, d, actor)
    drop_tasks = counts.pop("_drop_tasks")
    counts["files"] = conn.execute("DELETE FROM delivery_file WHERE delivery_id=?", (d["id"],)).rowcount
    _release_libraries(conn, libs, counts)
    drop_tasks("delivery", [did])
    conn.execute("DELETE FROM delivery WHERE id=?", (d["id"],))
    _audit(conn, "delivery", did, "delete", actor, reason=f"test data reset: {reason}",
           before={"folder": d["folder"], "vendor": d["vendor_code"], "libraries": [lib_name(x) for x in libs],
                   "runs": [fmt("r", r) for r in run_ids]}, after=counts)
    return {"delivery_id": did, **counts}


def reopen_delivery(conn, delivery_id, actor, reason):
    """Undo a delivery's confirmation (a wrong association), keeping the delivery and its promoted files: its runs,
    QC results, data files and tasks are deleted as in reset_delivery, submitted libraries go back to submitted, and
    the delivery returns to receiving, so the worker proposes again and a person confirms again. A delivery whose
    confirmation created libraries (no submission recorded) is refused: their LIB records would be left behind.
    Objects in the buckets are not touched; one audit row records the reopening."""
    reason = _need_reason(reason)
    d = _delivery_row(conn, delivery_id)
    did = fmt("d", d["id"])
    if d["state"] != "associated":
        raise Conflict("only a confirmed delivery can be reopened")
    discarded = conn.execute("SELECT * FROM delivery_file WHERE delivery_id=? AND discarded_at IS NOT NULL",
                             (d["id"],)).fetchall()
    gone = [f for f in discarded if not _undoable(f)]
    if gone:
        raise Conflict(f"{len(gone)} of its files were discarded and are deleted (or about to be) from the incoming "
                       "bucket; a new confirmation could not place them")
    made = [x["id"] for x in conn.execute("SELECT id FROM library WHERE delivery_id=? AND submitted_at IS NULL", (d["id"],))]
    if made:
        raise Conflict("the confirmation created libraries " + ", ".join(_names(conn, made))
                       + "; reopening would leave their LIB records behind")
    for f in discarded:                            # still in their grace period: reopening keeps them
        _clear_discard(conn, did, f, actor, f"delivery reopened: {reason}", "keep")
    libs, run_ids, counts = _undo_association(conn, d, actor)
    counts.pop("_drop_tasks")
    counts["files"] = conn.execute("UPDATE delivery_file SET library_id=NULL, canonical_name=NULL, ignored=0 "
                                   "WHERE delivery_id=?", (d["id"],)).rowcount
    _release_libraries(conn, libs, counts)
    conn.execute("UPDATE delivery SET state='receiving', confirmed_by=NULL, confirmed_at=NULL WHERE id=?", (d["id"],))
    _audit(conn, "delivery", did, "reopen", actor, reason=reason, before={"state": "associated",
           "libraries": [lib_name(x) for x in libs], "runs": [fmt("r", r) for r in run_ids]}, after=counts)
    return {"delivery_id": did, **counts}


def bypass_library_gate(conn, library_id, user, gate, reason):
    """QC-status or same-person bypass for a blocked library. The recorded result is unchanged; once every failing
    check is bypassed the library becomes eligible."""
    reason = _need_reason(reason)
    if gate not in ("qc_status", "same_person"):
        raise Invalid("gate must be qc_status or same_person")
    lib = _library_row(conn, library_id)
    if lib["state"] != "blocked":
        raise Conflict("only a blocked library can be admitted by a bypass")
    qc_ok, id_ok = gate_status(conn, lib)
    if (gate == "qc_status" and qc_ok) or (gate == "same_person" and id_ok):
        raise Invalid("that check is not failing; there is nothing to bypass")
    bid = _bypass(conn, user, gate, "library", lib["id"], reason)
    qc_ok, id_ok = gate_status(conn, lib)
    if qc_ok and id_ok:
        _move_library(conn, lib, "eligible", user, reason=reason, extra_after={"bypass": bid})
    return library_dict(conn, _library_row(conn, lib["id"]))


def set_paused(conn, user, paused, reason=None):
    r = _row(conn, "SELECT * FROM automation_state WHERE id=1")
    if bool(r["paused"]) != bool(paused):
        conn.execute("UPDATE automation_state SET paused=?, updated_at=?, updated_by=? WHERE id=1", (1 if paused else 0, now(), user))
        _audit(conn, "automation_state", 1, "update", user, before={"paused": bool(r["paused"])}, after={"paused": bool(paused)},
               reason=(reason or "").strip() or None)
    return automation_state(conn)


def set_max_concurrent_runs(conn, user, value):
    if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
        raise Invalid("max_concurrent_runs must be a whole number, or empty to use the configured limit")
    r = _row(conn, "SELECT * FROM automation_state WHERE id=1")
    if r["max_concurrent_runs"] != value:
        conn.execute("UPDATE automation_state SET max_concurrent_runs=?, updated_at=?, updated_by=? WHERE id=1", (value, now(), user))
        _audit(conn, "automation_state", 1, "update", user, before={"max_concurrent_runs": r["max_concurrent_runs"]},
               after={"max_concurrent_runs": value})
    return automation_state(conn)


def run_reasons(conn):
    return [dict(r) for r in conn.execute("SELECT code, meaning FROM code_list WHERE category='run_reason' AND active=1 "
                                          "ORDER BY sort_order, code")]


def run_reason(conn, user, reason=None, reason_code=None):
    """The reason for a re-run: one from the run_reason list (reason_code), or new text, which joins the list so the
    next person can pick it. Returns the reason text, or None when neither is given."""
    if reason_code:
        row = _row(conn, "SELECT meaning FROM code_list WHERE category='run_reason' AND code=? AND active=1", (reason_code,))
        if row is None:
            raise Invalid("not a reason on the list")
        return row["meaning"]
    text = " ".join((reason or "").split())
    if not text:
        return None
    if len(text) > 200:
        raise Invalid("a new reason is at most 200 characters")
    same = _row(conn, "SELECT meaning FROM code_list WHERE category='run_reason' AND lower(meaning)=lower(?)", (text,))
    if same:
        conn.execute("UPDATE code_list SET active=1 WHERE category='run_reason' AND lower(meaning)=lower(?)", (text,))
        return same["meaning"]
    n = _row(conn, "SELECT count(*) AS n FROM code_list WHERE category='run_reason'", ())["n"] + 1
    while _row(conn, "SELECT 1 FROM code_list WHERE category='run_reason' AND code=?", (f"R{n:03d}",)):
        n += 1
    conn.execute("INSERT INTO code_list(category, code, meaning, active, sort_order) VALUES ('run_reason',?,?,1,?)",
                 (f"R{n:03d}", text, 100 + n))
    _audit(conn, "code_list", f"run_reason:R{n:03d}", "insert", user, after={"meaning": text})
    return text


def _unmet(wf, libs):
    return [" or ".join(g["any_of"]) for g in (wf.get("requires") or [])
            if not any(l["library_type"] in g["any_of"] for l in libs)]


def launch_run(conn, user, participant, workflow, reason=None, library_ids=None, reason_code=None, group=None):
    """A person starts a workflow on one analysis group's usable libraries (one per type). The run is queued; the
    worker launches it on its next tick. A first run whose requirements are met needs no reason. A re-run (the
    workflow ran for this group before) needs one, as does a start without the required libraries (a
    launch-conditions bypass). group: the group's name; may be left out when the participant has one group."""
    from . import groups as G
    wfs = workflow_config()["workflows"]
    if workflow not in wfs:
        raise Invalid("no such workflow")
    if _row(conn, "SELECT 1 FROM participant WHERE participant_id=? AND deleted_at IS NULL", (participant,)) is None:
        raise NotFound("no such participant")
    states = _input_states(workflow)
    libs = conn.execute("SELECT l.* FROM library l JOIN sample s ON s.sample_id = l.sample_id WHERE s.participant_id=? "
                        "AND l.state IN (%s) ORDER BY l.id" % ",".join("?" * len(states)), (participant,) + states).fetchall()
    gs = G.sync(conn, participant, user) if wfs[workflow].get("trigger") == "rule" else []   # QC is not per group
    if group is not None and not gs:
        raise Invalid(f"{workflow} does not run per analysis group")
    if group is None and len(gs) > 1:
        raise Invalid(f"{participant} has {len(gs)} analysis groups: choose one (" + ", ".join(x["name"] for x in gs) + ")")
    grow = G.group_row(conn, participant, group) if group is not None else \
        (G.group_row(conn, participant, gs[0]["name"]) if gs else None)
    if group is not None and grow is None:
        raise Invalid(f"{participant} has no analysis group {group!r}")
    if grow is not None:
        roots = G.member_roots(conn, grow["id"])
        libs = [l for l in libs if root_id(l) in roots]
    if library_ids:
        chosen = [l for l in libs if l["id"] in set(library_ids)]
        missing = set(library_ids) - {l["id"] for l in chosen}
        if missing:
            raise Invalid("not usable for this workflow: " + ", ".join(_names(conn, sorted(missing))))
        roots = {root_id(l) for l in chosen}
        libs = [l for l in libs if root_id(l) in roots]       # a library's data go together: its top-ups too
    libs = _required_only(wfs[workflow], libs, library_ids)
    if not libs:
        raise Invalid(f"{participant} has no {' or '.join(states)} libraries")
    _one_library_per_type(conn, libs)
    copying = _copying(conn, [l["id"] for l in libs])
    if copying:
        raise Invalid("the worker is still copying the files of " + ", ".join(_names(conn, copying))
                      + " into the data bucket: start it in a minute or two")
    ids = [l["id"] for l in libs]
    wf = wfs[workflow]
    gname = grow["name"] if grow is not None else None
    prev = next((r for r in conn.execute("SELECT * FROM workflow_run WHERE participant_id=? AND workflow=? ORDER BY id DESC",
                                         (participant, workflow)) if (G.run_group(r) or "T0") == (gname or "T0")), None)
    unmet = _unmet(wf, libs)
    why = run_reason(conn, user, reason, reason_code)
    if (prev or unmet) and not why:
        raise Invalid("say why " + ("it runs again" if prev else "it runs without " + "; ".join(unmet))
                      + ": pick a reason or type a new one")
    params = {"group": gname} if gname else {}
    key = idempotency_key(workflow, wf["version"], ids, params)
    if _row(conn, "SELECT 1 FROM workflow_run WHERE idempotency_key=?", (key,)):
        n = _row(conn, "SELECT count(*) AS n FROM workflow_run WHERE participant_id=? AND workflow=?",
                 (participant, workflow))["n"]
        params = dict(params, rerun=n + 1)      # these libraries ran before: a new run, not an attempt of that one
        key = idempotency_key(workflow, wf["version"], ids, params)
    bypass_ids = sorted({fmt("b", b["id"]) for lid in ids for b in _library_bypasses(conn, lid)})
    if unmet:
        bypass_ids.append(_bypass(conn, user, "launch_conditions", "participant", participant, why, workflow=workflow))
    rid = _insert_run(conn, user, workflow, wf["version"], wf["runner"], participant, ids, key, "manual", params,
                      bypass_ids, supersedes=prev["id"] if prev else None)
    if why:
        _audit(conn, "workflow_run", fmt("r", rid), "update", user, after={"rerun": bool(prev)}, reason=why)
    return run_dict(conn, _run_row(conn, rid))


def _required_only(wf, libs, library_ids=None):
    """A workflow with include: required_only takes only libraries of the types its requires groups name, and
    needs one for each group."""
    groups = wf.get("requires") or []
    if wf.get("include") != "required_only" or not groups:
        return libs
    allowed = {t for g in groups for t in g["any_of"]}
    if library_ids:
        bad = [f"{lib_name(l)} is {l['library_type']}" for l in libs if l["library_type"] not in allowed]
        if bad:
            raise Invalid(["this workflow does not take " + ", ".join(bad)])
    libs = [l for l in libs if l["library_type"] in allowed]
    missing = [" or ".join(g["any_of"]) for g in groups if not any(l["library_type"] in g["any_of"] for l in libs)]
    if missing:
        raise Invalid(["needs an eligible library of each of: " + "; ".join(missing)])
    return libs


def _one_library_per_type(conn, libs):
    """A run takes one library of each type, with all of that library's data (its top-ups). Invalid when two libraries
    of one type are usable."""
    by_type = {}
    for l in libs:
        by_type.setdefault(l["library_type"], {}).setdefault(root_id(l), []).append(l["id"])
    dups = {t: roots for t, roots in by_type.items() if len(roots) > 1}
    if dups:
        raise Invalid(["choose one library per type: " + "; ".join(
            f"{t}: " + ", ".join(f"{fmt('lib', r)} ({', '.join(_names(conn, ids))})" for r, ids in sorted(roots.items()))
            for t, roots in sorted(dups.items()))])


def launchable(conn, participant):
    """[{group, workflow, version, runner, ready, why, libraries, unmet, rerun, auto, hla}] for the workflows a person
    starts (not QC), per analysis group: whether the group's eligible libraries meet each one's requirements, for the
    participant page. hla: 'waiting' when an automatic start waits for HLA alleles (bypassable when the workflow
    types HLA itself), 'typed' when a person let the workflow type them, None otherwise."""
    from . import groups as G
    out = []
    gs = G.sync(conn, participant)
    runs = conn.execute("SELECT * FROM workflow_run WHERE participant_id=? ORDER BY id DESC", (participant,)).fetchall()
    for g in gs:
        for name, wf in workflow_config()["workflows"].items():
            if wf.get("trigger") == "on_confirmation":
                continue
            r = G.readiness(conn, participant, g, name, wf)
            item = {"group": g["name"], "workflow": name, "version": wf["version"], "runner": wf["runner"],
                    "ready": bool(r["libraries"]), "why": r["why"] if not r["libraries"] else None, "unmet": r["unmet"],
                    "libraries": [{"library_id": l["id"], "library_type": l["library_type"], "output_id": l["output_id"]}
                                  for l in r["libraries"]],
                    "rerun": any(x["workflow"] == name and (G.run_group(x) or "T0") == g["name"] for x in runs),
                    "auto": bool(wf.get("auto")) and wf.get("trigger") == "rule",
                    "hla": "waiting" if G.needs_hla(conn, participant, name, wf) else
                           ("typed" if wf.get("hla_alleles") == "required" and G.hla_bypass(conn, participant, name)
                            and G.needs_hla(conn, participant, name, dict(wf, hla_typing=False)) else None),
                    "hla_typing": bool(wf.get("hla_typing"))}
            out.append(item)
    return out


def let_workflow_type_hla(conn, user, participant, workflow, reason=None, reason_code=None):
    """A person lets a workflow that types HLA itself start without recorded alleles: a launch-conditions bypass
    (subject hla_alleles) that the automatic start honours. Closes the HLA task when nothing else waits."""
    from . import groups as G
    wf = workflow_config()["workflows"].get(workflow)
    if wf is None:
        raise Invalid("no such workflow")
    if _row(conn, "SELECT 1 FROM participant WHERE participant_id=? AND deleted_at IS NULL", (participant,)) is None:
        raise NotFound("no such participant")
    if wf.get("hla_alleles") != "required":
        raise Invalid(f"{workflow} does not wait for HLA alleles")
    if not wf.get("hla_typing"):
        raise Invalid(f"{workflow} cannot type HLA itself: record the participant's alleles")
    why = run_reason(conn, user, reason, reason_code)
    if not why:
        raise Invalid("say why it should run without recorded alleles")
    if not G.hla_bypass(conn, participant, workflow):
        _bypass(conn, user, "launch_conditions", "hla_alleles", participant, why, workflow=workflow)
    close_hla_task(conn, user, participant)
    return {"participant": participant, "workflow": workflow}


def close_hla_task(conn, user, participant):
    """Closes the participant's HLA task when no automatic workflow still waits for alleles."""
    from . import groups as G
    wfs = workflow_config()["workflows"]
    if any(G.needs_hla(conn, participant, n, w) for n, w in wfs.items() if w.get("auto") and w.get("trigger") == "rule"):
        return
    t = _row(conn, "SELECT * FROM task WHERE dedupe_key=? AND state='open'", (f"hla_alleles_needed:{participant.lower()}",))
    if t is not None:
        close_task(conn, t["id"], user, "HLA alleles recorded or left to the workflow")


RERUN_QC_STATES = ("blocked", "eligible", "confirmed")


def qc_workflows():
    return [n for n, w in workflow_config()["workflows"].items() if w.get("trigger") == "on_confirmation"]


def rerun_qc(conn, user, participant, reason=None, library_ids=None, reason_code=None):
    """A person re-runs QC on some of a participant's libraries: by default the blocked ones (with any confirmed
    ones waiting for QC). The chosen libraries go back to confirmed and one fresh QC run over them is queued; the
    worker gives it the participant's other libraries that passed QC as earlier identity profiles, so the same-person
    check still compares against them. Libraries not chosen keep their verdicts. A reason is required (run_reason)."""
    reason = run_reason(conn, user, reason, reason_code)
    if not reason:
        raise Invalid("say why QC runs again: pick a reason or type a new one")
    wfs = workflow_config()["workflows"]
    qc = qc_workflows()
    if not qc:
        raise Invalid("no QC workflow is configured")
    workflow, wf = qc[0], wfs[qc[0]]
    if _row(conn, "SELECT 1 FROM participant WHERE participant_id=? AND deleted_at IS NULL", (participant,)) is None:
        raise NotFound("no such participant")
    active = _row(conn, "SELECT id FROM workflow_run WHERE participant_id=? AND workflow=? AND state IN ('queued','running')",
                  (participant, workflow))
    if active:
        raise Conflict(f"QC run {fmt('r', active['id'])} is still active for {participant}; wait for it or cancel it",
                       existing_run_id=fmt("r", active["id"]))
    libs = conn.execute("SELECT l.* FROM library l JOIN sample s ON s.sample_id = l.sample_id WHERE s.participant_id=? "
                        "ORDER BY l.id", (participant,)).fetchall()
    if library_ids:
        wanted = set(library_ids)
        chosen = [l for l in libs if l["id"] in wanted]
        bad = sorted(wanted - {l["id"] for l in chosen})
        problems = [f"{fmt('lib', x)} is not a library of {participant}" for x in bad]
        problems += [f"{lib_name(l)} is {l['state']}" for l in chosen if l["state"] not in RERUN_QC_STATES]
        if problems:
            raise Invalid(problems)
        chosen += [l for l in libs if l["state"] == "confirmed" and l["id"] not in wanted]
    else:
        chosen = [l for l in libs if l["state"] in ("blocked", "confirmed")]
    if not chosen:
        raise Invalid(f"{participant} has no blocked libraries; choose the libraries to re-run")
    for l in chosen:
        if l["state"] != "confirmed":
            _move_library(conn, l, "confirmed", user, reason=f"QC re-run: {reason}")
    ids = sorted(l["id"] for l in chosen)
    n = _row(conn, "SELECT count(*) AS n FROM workflow_run WHERE participant_id=? AND workflow=?",
             (participant, workflow))["n"]
    params = {"rerun": n + 1}                  # a re-run of a set QC'd before is a new run, not an attempt of it
    key = idempotency_key(workflow, wf["version"], ids, params)
    rid = _insert_run(conn, user, workflow, wf["version"], wf["runner"], participant, ids, key, "manual", params, [],
                      fresh=True)
    _audit(conn, "workflow_run", fmt("r", rid), "update", user, after={"qc_rerun": True}, reason=reason)
    return run_dict(conn, _run_row(conn, rid))


def retry_run(conn, run_id, user, fresh=False):
    """The next attempt of a failed or cancelled run: same inputs, same key. It resumes the attempt before it
    (the worker runs it in that attempt's engine project, reusing finished tasks) unless fresh: from scratch."""
    r = _run_row(conn, run_id)
    if r["state"] not in ("failed", "cancelled"):
        raise Conflict("only a failed or cancelled run can be retried")
    newest = _row(conn, "SELECT max(attempt) AS a FROM workflow_run WHERE idempotency_key=?", (r["idempotency_key"],))["a"]
    if newest != r["attempt"]:
        raise Conflict("a later attempt of this run exists")
    ids = [x["library_id"] for x in conn.execute("SELECT library_id FROM workflow_run_input WHERE run_id=?", (r["id"],))]
    bad = [f"{lib_name(x)} is {x['state']}" for x in conn.execute(
        "SELECT id, output_id, state FROM library WHERE id IN (%s)" % ",".join("?" * len(ids)), ids) if x["state"] in ("withdrawn", "blocked")]
    if bad:
        raise Conflict("an input can no longer be used: " + ", ".join(bad))
    rid = _insert_run(conn, user, r["workflow"], r["version"], r["runner"], r["participant_id"], ids, r["idempotency_key"],
                      "retry", json.loads(r["params_json"]), json.loads(r["bypass_ids_json"]), supersedes=r["supersedes"],
                      attempt=r["attempt"] + 1, fresh=bool(fresh))
    return run_dict(conn, _run_row(conn, rid))


def cancel_run(conn, run_id, user, reason=None):
    """Asks the worker to stop the run; the worker cancels the Batch job and records the state."""
    r = _run_row(conn, run_id)
    if r["state"] not in ("queued", "running"):
        raise Conflict("the run has already finished")
    if not r["cancel_requested"]:
        conn.execute("UPDATE workflow_run SET cancel_requested=1 WHERE id=?", (r["id"],))
        _audit(conn, "workflow_run", fmt("r", r["id"]), "update", user, before={"cancel_requested": False},
               after={"cancel_requested": True}, reason=(reason or "").strip() or None)
    return run_dict(conn, _run_row(conn, r["id"]))


def close_task(conn, task_id, user, reason=None):
    """A person closes a task they have dealt with. The reason, if any, is kept as a note and in the audit log."""
    t = _task_row(conn, task_id)
    if t["state"] == "closed":
        return task_dict(conn, t)
    reason = (reason or "").strip()[:TASK_NOTE_MAX] or None
    stamp = now()
    conn.execute("UPDATE task SET state='closed', closed=?, closed_by=? WHERE id=?", (stamp, user, t["id"]))
    _audit(conn, "task", fmt("t", t["id"]), "close", user, before={"state": "open"},
           after={"state": "closed", "closed": stamp, "closed_by": user}, reason=reason)
    if reason:
        conn.execute("INSERT INTO task_note(task_id, username, body) VALUES (?,?,?)", (t["id"], user, "Closed: " + reason))
    return task_dict(conn, _task_row(conn, t["id"]))


TASK_NOTE_MAX = 2000
TASK_PING_MINUTES = 60                 # a person can ping a task at most this often
SNOOZE_MAX_HOURS = 30 * 24


def _open_task(conn, task_id):
    t = _task_row(conn, task_id)
    if t["state"] != "open":
        raise Conflict("the task is closed")
    return t


def _task_fields(t):
    return {"task_id": fmt("t", t["id"]), "kind": t["kind"]}


def _task_notice(conn, t, name, actor, base_url):
    tid = fmt("t", t["id"])
    n = _row(conn, "SELECT count(*) AS n FROM notification WHERE template=? AND thread_key=?", (name, f"task:{tid}"))["n"]
    tpl = templates()["templates"][name]
    fields = _task_fields(t)
    problems = _check_fields(tpl, fields)
    if problems:
        raise Invalid(problems)
    return _record_notification(conn, name, tpl, f"{name}:{tid}:{n + 1}", fields, base_url, actor)


def task_owners(conn):
    """People a task can be assigned to: active accounts that can act on tasks."""
    return [r["username"] for r in conn.execute(
        "SELECT username FROM account WHERE active=1 AND role IN ('admin','user') ORDER BY username")]


def assign_task(conn, task_id, user, owner, base_url):
    """Give an open task to a person (owner) or to nobody (owner empty). Mentions the new owner in Slack, unless
    they took it themselves."""
    t = _open_task(conn, task_id)
    owner = (owner or "").strip() or None
    if owner is not None and owner not in task_owners(conn):
        raise Invalid("owner must be an active account that can act on tasks (admin or user)")
    if owner == t["owner"]:
        return task_dict(conn, t)
    conn.execute("UPDATE task SET owner=? WHERE id=?", (owner, t["id"]))
    _audit(conn, "task", fmt("t", t["id"]), "update", user, before={"owner": t["owner"]}, after={"owner": owner})
    t = _task_row(conn, t["id"])
    if owner is not None and owner != user:
        _task_notice(conn, t, "task_assigned", user, base_url)
    return task_dict(conn, t)


def snooze_task(conn, task_id, user, hours, reason=None):
    """Hide an open task from the Queue, and from reminders, for some hours. hours 0 or empty wakes it."""
    t = _open_task(conn, task_id)
    if hours in (None, "", 0, "0"):
        until = None
    else:
        try:
            h = int(hours)
        except (TypeError, ValueError):
            raise Invalid("hours must be a whole number")
        if not 1 <= h <= SNOOZE_MAX_HOURS:
            raise Invalid(f"hours must be between 1 and {SNOOZE_MAX_HOURS}")
        until = (datetime.now(timezone.utc) + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
    reason = (reason or "").strip()[:TASK_NOTE_MAX] or None
    conn.execute("UPDATE task SET snoozed_until=? WHERE id=?", (until, t["id"]))
    _audit(conn, "task", fmt("t", t["id"]), "update", user, before={"snoozed_until": t["snoozed_until"]},
           after={"snoozed_until": until}, reason=reason)
    if reason:
        conn.execute("INSERT INTO task_note(task_id, username, body) VALUES (?,?,?)",
                     (t["id"], user, (f"Snoozed until {until}: " if until else "Woken: ") + reason))
    return task_dict(conn, _task_row(conn, t["id"]))


def add_task_note(conn, task_id, user, body):
    t = _task_row(conn, task_id)
    body = (body or "").strip() if isinstance(body, str) else ""
    if not body:
        raise Invalid("write a note")
    if len(body) > TASK_NOTE_MAX:
        raise Invalid(f"a note is at most {TASK_NOTE_MAX} characters")
    cur = conn.execute("INSERT INTO task_note(task_id, username, body) VALUES (?,?,?)", (t["id"], user, body))
    _audit(conn, "task_note", str(cur.lastrowid), "insert", user, after={"task": fmt("t", t["id"])})
    return {"task_id": fmt("t", t["id"]), "notes": task_notes(conn, t["id"])}


def task_notes(conn, task_id):
    return [{"username": r["username"], "body": r["body"], "created": r["created"]} for r in conn.execute(
        "SELECT * FROM task_note WHERE task_id=? ORDER BY id", (task_id,))]


def ping_task(conn, task_id, user, base_url):
    """Mention the task's owner (or its assignees) in Slack now. At most once per TASK_PING_MINUTES per task."""
    t = _open_task(conn, task_id)
    tid = fmt("t", t["id"])
    last = _row(conn, "SELECT created_at FROM notification WHERE template='task_ping' AND thread_key=? ORDER BY id DESC LIMIT 1",
                (f"task:{tid}",))
    if last:
        nxt = datetime.fromisoformat(last["created_at"].replace("Z", "+00:00")) + timedelta(minutes=TASK_PING_MINUTES)
        if nxt > datetime.now(timezone.utc):
            raise Conflict(f"this task was pinged at {last['created_at'][11:16]} UTC; ping it again after "
                           f"{nxt.strftime('%H:%M')} UTC")
    nid = _task_notice(conn, t, "task_ping", user, base_url)
    _audit(conn, "task", tid, "ping", user, after={"notification": fmt("n", nid)})
    return task_dict(conn, t)
