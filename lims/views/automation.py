"""People's automation actions: browser session only, never a token (build spec, Contracts > LIMS API additions).

Recording a sequencing submission, confirming a delivery, closing one unverified, discarding the reads left out of
one, withdrawing a library, bypassing a gate, pausing or resuming automation, and launching, retrying or cancelling
a run. Each needs the user or admin role (pausing: admin) and is recorded in the audit log, a bypass also as a bypass row. The forms that call these arrive with the LIMS pages
(WP3); until then they take a JSON body or form fields and answer in JSON.
"""
import functools
import json
import os

from flask import Blueprint, current_app, g, jsonify, request

from .. import automation as A
from ..auth import admin_required, writer_required
from ..db import get_db

bp = Blueprint("automation", __name__)


def _input():
    if request.is_json:
        d = request.get_json(silent=True)
        if not isinstance(d, dict):
            raise A.Invalid("the body must be a JSON object")
        return d
    d = request.form.to_dict()
    if "payload" in d:                        # a page may post a structured confirmation as one JSON field
        try:
            d.update(json.loads(d.pop("payload")))
        except ValueError:
            raise A.Invalid("payload is not JSON")
    return d


def _base_url():
    """The LIMS address for links in Slack notices (as POST /api/notifications uses)."""
    return os.environ.get("LIMS_PUBLIC_URL") or current_app.config.get("PUBLIC_URL") or request.url_root


def action(view):
    @functools.wraps(view)
    def wrapped(**kw):
        conn = get_db()
        try:
            out = view(conn, g.user["username"], _input(), **kw)
            conn.commit()
            return jsonify(out)
        except A.Invalid as e:
            conn.rollback()
            return jsonify({"error": "invalid request", "problems": e.problems}), 400
        except A.Conflict as e:
            conn.rollback()
            return jsonify({"error": str(e), **e.extra}), 409
        except A.NotFound as e:
            conn.rollback()
            return jsonify({"error": str(e)}), 404
        except Exception:
            conn.rollback()
            raise
    return wrapped


@bp.route("/submissions", methods=("POST",))
@writer_required
@action
def submit(conn, user, d):
    """Record tubes sent for sequencing: {facility, submission?, libraries: [{lims_number, library_type, reason?,
    facility_library_name?}]}. Returns the libraries with their output IDs for the facility's sample sheet."""
    return {"libraries": A.submit_libraries(conn, user, d.get("facility"), d.get("libraries"), d.get("submission"))}


@bp.route("/deliveries/<did>/confirm", methods=("POST",))
@writer_required
@action
def confirm_delivery(conn, user, d, did):
    return A.confirm_delivery(conn, A.parse("d", did), user, d.get("libraries"), d.get("ignored") or [],
                              proposals=d.get("proposals"))


@bp.route("/deliveries/<did>/close", methods=("POST",))
@writer_required
@action
def close_delivery(conn, user, d, did):
    return A.close_unverified(conn, A.parse("d", did), user, d.get("reason"))


@bp.route("/deliveries/<did>/discard", methods=("POST",))
@writer_required
@action
def discard_files(conn, user, d, did):
    """Discard reads left out of every library at confirmation: {paths: [incoming_path], reason}."""
    return A.discard_files(conn, A.parse("d", did), user, d.get("paths"), d.get("reason"))


@bp.route("/deliveries/<did>/keep", methods=("POST",))
@writer_required
@action
def keep_files(conn, user, d, did):
    """Undo discards still in their grace period: {paths: [incoming_path], reason?}."""
    paths = d.get("paths") if "paths" in d else ([d["path"]] if d.get("path") else None)    # the Queue's Keep sends one path
    return A.keep_files(conn, A.parse("d", did), user, paths, d.get("reason"))


@bp.route("/libraries/<int:library_id>/withdraw", methods=("POST",))
@writer_required
@action
def withdraw_library(conn, user, d, library_id):
    return A.withdraw_library(conn, library_id, user, d.get("reason"))


@bp.route("/libraries/<int:library_id>/bypass", methods=("POST",))
@writer_required
@action
def bypass_library(conn, user, d, library_id):
    return A.bypass_library_gate(conn, library_id, user, d.get("gate"), d.get("reason"))


@bp.route("/automation/pause", methods=("POST",))
@admin_required
@action
def pause(conn, user, d):
    return A.set_paused(conn, user, True, d.get("reason"))


@bp.route("/automation/resume", methods=("POST",))
@admin_required
@action
def resume(conn, user, d):
    return A.set_paused(conn, user, False, d.get("reason"))


@bp.route("/automation/limits", methods=("POST",))
@admin_required
@action
def limits(conn, user, d):
    v = d.get("max_concurrent_runs")
    if isinstance(v, str):
        v = None if v.strip() == "" else (int(v) if v.strip().isdigit() else v)
    return A.set_max_concurrent_runs(conn, user, v)


@bp.route("/runs/launch", methods=("POST",))
@writer_required
@action
def launch_run(conn, user, d):
    ids = d.get("library_ids")
    if isinstance(ids, str):
        ids = [int(x) for x in ids.replace(",", " ").split() if x.isdigit()]
    return A.launch_run(conn, user, d.get("participant"), d.get("workflow"), d.get("reason"), ids or None,
                        reason_code=d.get("reason_code") or None, group=d.get("group") or None)


def _ids(d):
    ids = d.get("library_ids")
    if isinstance(ids, str):
        ids = [x for x in ids.replace(",", " ").split()]
    if ids is None:
        return None
    if not isinstance(ids, list) or not all(str(x).isdigit() for x in ids):
        raise A.Invalid("library_ids must be library ids")
    return [int(x) for x in ids]


@bp.route("/participants/<pid>/groups", methods=("POST",))
@writer_required
@action
def create_group(conn, user, d, pid):
    """{name, library_ids}: a new analysis group (a condition, or a timepoint the defaults do not split)."""
    from .. import groups as G
    G.sync(conn, pid, user)
    return {"group_id": G.create(conn, user, pid, d.get("name"), _ids(d) or [])}


@bp.route("/participants/<pid>/groups/<int:gid>", methods=("POST",))
@writer_required
@action
def update_group(conn, user, d, pid, gid):
    """{name?, library_ids?}: rename a group or choose its libraries (the LIMS then stops managing them)."""
    from .. import groups as G
    G.update(conn, user, pid, gid, name=d.get("name") or None, library_ids=_ids(d))
    return {"group_id": gid}


@bp.route("/participants/<pid>/groups/<int:gid>/remove", methods=("POST",))
@writer_required
@action
def remove_group(conn, user, d, pid, gid):
    from .. import groups as G
    G.remove(conn, user, pid, gid)
    return {"group_id": gid}


@bp.route("/participants/<pid>/hla/workflow-types", methods=("POST",))
@writer_required
@action
def let_workflow_type_hla(conn, user, d, pid):
    """{workflow, reason | reason_code}: start the workflow without recorded HLA alleles; it types them itself."""
    return A.let_workflow_type_hla(conn, user, pid, d.get("workflow"), d.get("reason"), d.get("reason_code") or None)


@bp.route("/participants/<pid>/qc/rerun", methods=("POST",))
@writer_required
@action
def rerun_qc(conn, user, d, pid):
    """{reason, library_ids?}: re-run QC on these libraries (default: the blocked ones)."""
    ids = d.get("library_ids")
    if isinstance(ids, str):
        tokens = ids.replace(",", " ").split()
        if not all(x.isdigit() for x in tokens):
            raise A.Invalid("library_ids must be library ids")
        ids = [int(x) for x in tokens]
    if ids is not None and not (isinstance(ids, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in ids)):
        raise A.Invalid("library_ids must be a list of library ids")
    return A.rerun_qc(conn, user, pid, d.get("reason"), ids or None, reason_code=d.get("reason_code") or None)


@bp.route("/runs/<rid>/retry", methods=("POST",))
@writer_required
@action
def retry_run(conn, user, d, rid):
    """{fresh?}: true starts from scratch; otherwise the retry resumes the attempt before it."""
    fresh = d.get("fresh")
    if fresh not in (None, True, False, "true", "false", "1", "0", ""):
        raise A.Invalid("fresh must be true or false")
    return A.retry_run(conn, A.parse("r", rid), user, fresh=fresh in (True, "true", "1"))


@bp.route("/runs/<rid>/cancel", methods=("POST",))
@writer_required
@action
def cancel_run(conn, user, d, rid):
    return A.cancel_run(conn, A.parse("r", rid), user, d.get("reason"))


@bp.route("/tasks/<tid>/close", methods=("POST",))
@writer_required
@action
def close_task(conn, user, d, tid):
    return A.close_task(conn, A.parse("t", tid), user, d.get("reason"))


@bp.route("/tasks/<tid>/assign", methods=("POST",))
@writer_required
@action
def assign_task(conn, user, d, tid):
    """{owner}: a username, or empty for nobody. "Take it" sends the user's own name."""
    return A.assign_task(conn, A.parse("t", tid), user, d.get("owner"), _base_url())


@bp.route("/tasks/<tid>/snooze", methods=("POST",))
@writer_required
@action
def snooze_task(conn, user, d, tid):
    """{hours, reason?}: hide the task for that many hours; 0 wakes it."""
    return A.snooze_task(conn, A.parse("t", tid), user, d.get("hours"), d.get("reason"))


@bp.route("/tasks/<tid>/notes", methods=("POST",))
@writer_required
@action
def add_task_note(conn, user, d, tid):
    return A.add_task_note(conn, A.parse("t", tid), user, d.get("body"))


@bp.route("/tasks/<tid>/ping", methods=("POST",))
@writer_required
@action
def ping_task(conn, user, d, tid):
    return A.ping_task(conn, A.parse("t", tid), user, _base_url())
