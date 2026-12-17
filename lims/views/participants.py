import re
from flask import Blueprint, render_template, request, redirect, url_for, flash, g, abort, current_app

from ..auth import login_required, writer_required
from ..db import get_db
from .. import ids, audit, hla, samples as svc, automation as A, groups as G
from .helpers import codes, code_meaning_map

bp = Blueprint("participants", __name__, url_prefix="/participants")


@bp.route("/")
@login_required
def list_participants():
    conn = get_db()
    q = (request.args.get("q") or "").strip().upper()
    cohort = request.args.get("cohort") or ""
    where, params = ["p.deleted_at IS NULL"], []
    if q:
        where.append("(p.participant_id LIKE ? OR 'UNC' || p.unc_number LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    if cohort:
        where.append("p.cohort_code=?")
        params.append(cohort)
    rows = conn.execute(
        "SELECT p.*, (SELECT COUNT(*) FROM sample s WHERE s.participant_id=p.participant_id AND s.deleted_at IS NULL) n_samples, "
        "(SELECT COUNT(*) FROM collection c WHERE c.participant_id=p.participant_id AND c.deleted_at IS NULL) n_collections, "
        "(SELECT COUNT(*) FROM library l JOIN sample s ON s.sample_id=l.sample_id WHERE s.participant_id=p.participant_id "
        "AND l.state NOT IN ('submitted','proposed','withdrawn')) n_libraries, "
        "(SELECT COUNT(*) FROM library l JOIN sample s ON s.sample_id=l.sample_id WHERE s.participant_id=p.participant_id "
        "AND l.state='blocked') n_blocked "
        "FROM participant p WHERE " + " AND ".join(where) + " ORDER BY p.participant_id", params).fetchall()
    return render_template("participants/list.html", rows=rows, q=q, cohort=cohort, cohorts=codes("cohort"),
                           meanings=code_meaning_map())


def _form(p, editing=False, locked=False):
    return render_template("participants/form.html", p=p, cohorts=codes("cohort"), sites=codes("site"), editing=editing,
                           locked=locked, unc_digits=current_app.config["UNC_DIGITS"])


def _check_unc(conn, unc, own=None):
    digits = current_app.config["UNC_DIGITS"]
    if not re.fullmatch(r"\d{%d}" % digits, unc or ""):
        raise ValueError(f"UNC number must be exactly {digits} digits (UNC316 is entered as 316)")
    row = conn.execute("SELECT participant_id FROM participant WHERE unc_number=?", (unc,)).fetchone()
    if row and row["participant_id"] != own:
        raise ValueError(f"UNC{unc} is already participant {row['participant_id']}")


@bp.route("/new", methods=("GET", "POST"))
@writer_required
def new():
    conn = get_db()
    if request.method == "POST":
        f = request.form
        pid = (f.get("participant_id") or "").strip().upper()
        if not pid or g.user["role"] != "admin":     # only admins may enter an existing number
            pid = ids.new_participant_code(conn)
        unc = (f.get("unc_number") or "").strip().upper().removeprefix("UNC")
        try:
            pat = ids.participant_pattern()
            if pat and not re.match(pat, pid):
                raise ValueError(f"IGI patient ID must match {pat} (e.g. P101)")
            if conn.execute("SELECT 1 FROM participant WHERE participant_id=?", (pid,)).fetchone():
                raise ValueError(f"{pid} is already in use (IGI patient IDs are never reused)")
            _check_unc(conn, unc)
            if (f.get("site_code") or "UNC") != "UNC":
                raise ValueError("Only UNC participants are supported for now (the ID carries a UNC number)")
            if not conn.execute("SELECT 1 FROM code_list WHERE category='cohort' AND code=? AND active=1", (f.get("cohort_code"),)).fetchone():
                raise ValueError("Choose a cohort")
        except ValueError as e:
            flash(str(e), "error")
            return _form({**f, "participant_id": f.get("participant_id", "")})
        row = {"participant_id": pid, "cohort_code": f["cohort_code"], "unc_number": unc, "site_code": "UNC",
               "notes": f.get("notes", "").strip() or None, "created_by": g.user["username"]}
        conn.execute("INSERT INTO participant(participant_id, cohort_code, unc_number, site_code, notes, created_by) "
                     "VALUES (:participant_id, :cohort_code, :unc_number, :site_code, :notes, :created_by)", row)
        audit.log(conn, "participant", pid, "insert", after=row)
        conn.commit()
        flash(f"Participant {pid} (UNC{unc}) created", "ok")
        return redirect(url_for("participants.detail", participant_id=pid))
    return _form({"participant_id": ids.new_participant_code(conn), "site_code": "UNC"})


@bp.route("/<participant_id>")
@login_required
def detail(participant_id):
    conn = get_db()
    p = conn.execute("SELECT * FROM participant WHERE participant_id=?", (participant_id,)).fetchone()
    if p is None:
        abort(404)
    collections = conn.execute(
        "SELECT c.*, (SELECT COUNT(*) FROM sample s WHERE s.collection_id=c.collection_id AND s.deleted_at IS NULL) n, "
        "(SELECT COUNT(*) FROM sample s WHERE s.collection_id=c.collection_id AND s.deleted_at IS NULL AND s.status='Available') n_avail "
        "FROM collection c WHERE c.participant_id=? AND c.deleted_at IS NULL ORDER BY c.received_date, c.collection_id",
        (participant_id,)).fetchall()
    runs = conn.execute("SELECT id, workflow, version, state, attempt, created_at, ended FROM workflow_run "
                        "WHERE participant_id=? ORDER BY id DESC LIMIT 50", (participant_id,)).fetchall()
    libraries = A.participant_libraries(conn, participant_id)["libraries"]
    qc_active = conn.execute("SELECT 1 FROM workflow_run WHERE participant_id=? AND state IN ('queued','running') AND "
                             "workflow IN (%s)" % ",".join("?" * len(A.qc_workflows()) or "''"),
                             (participant_id, *A.qc_workflows())).fetchone() is not None
    launchable = A.launchable(conn, participant_id)     # brings the default analysis groups up to date
    groups = G.groups(conn, participant_id)
    conn.commit()
    return render_template("participants/detail.html", p=p, collections=collections, meanings=code_meaning_map(),
                           labels={c["collection_id"]: svc.collection_label(c) for c in collections},
                           hla_alleles=hla.as_list(p["hla_alleles"]), hla_ii=hla.as_list(p["hla_class_ii_alleles"]),
                           runs=runs, libraries=libraries, qc_active=qc_active, rerun_states=A.RERUN_QC_STATES,
                           launchable=launchable, groups=groups, run_reasons=A.run_reasons(conn),
                           sexes=SEXES)


SEXES = ("female", "male", "unknown")
_ONCOTREE = re.compile(r"^[A-Z][A-Z0-9_]{1,15}$")


@bp.route("/<participant_id>/clinical", methods=("POST",))
@writer_required
def set_clinical(participant_id):
    """Sex and tumor type, as recorded clinically. The automation compares the recorded sex with the sex QC reads
    from each library's DNA; workflow runs carry both."""
    conn = get_db()
    p = conn.execute("SELECT * FROM participant WHERE participant_id=?", (participant_id,)).fetchone()
    if p is None:
        abort(404)
    f = request.form
    back = redirect(url_for("participants.detail", participant_id=participant_id) + "#clinical")
    sex = (f.get("sex") or "").strip().lower() or None
    source = (f.get("sex_source") or "").strip()[:200] or None
    code = (f.get("oncotree_code") or "").strip().upper() or None
    tumor = (f.get("tumor_type") or "").strip()[:200] or None
    if sex is not None and sex not in SEXES:
        flash("Not saved: sex must be female, male or unknown", "error")
        return back
    if sex in ("female", "male") and not source:
        flash("Not saved: say where the recorded sex comes from (for example, the clinical record)", "error")
        return back
    if code is not None and not _ONCOTREE.match(code):
        flash("Not saved: an OncoTree code is letters and digits, like LUAD or SKCM", "error")
        return back
    new = {"sex": sex, "sex_source": source if sex in ("female", "male") else None, "tumor_type": tumor,
           "oncotree_code": code}
    old = {k: p[k] for k in new}
    if new != old:
        conn.execute("UPDATE participant SET sex=:sex, sex_source=:sex_source, tumor_type=:tumor_type, "
                     "oncotree_code=:oncotree_code WHERE participant_id=:pid", {**new, "pid": participant_id})
        audit.log(conn, "participant", participant_id, "update", before=old, after=new)
        conn.commit()
        flash("Clinical details saved; QC results posted from now on compare the recorded sex", "ok")
    return back


@bp.route("/<participant_id>/hla", methods=("POST",))
@writer_required
def set_hla(participant_id):
    """Record (or clear) the participant's class I HLA genotype. Later run manifests carry it in Alleles; runs
    already made keep the manifest they ran with."""
    conn = get_db()
    p = conn.execute("SELECT * FROM participant WHERE participant_id=?", (participant_id,)).fetchone()
    if p is None:
        abort(404)
    f = request.form
    try:
        alleles, notes = hla.normalize(f.get("alleles", ""))
    except ValueError as e:
        flash(f"HLA alleles not saved: {e}", "error")
        return redirect(url_for("participants.detail", participant_id=participant_id) + "#hla")
    try:
        alleles_ii, notes_ii = hla.normalize_class_ii(f.get("alleles_ii", ""))
    except ValueError as e:
        flash(f"HLA alleles not saved: {e}", "error")
        return redirect(url_for("participants.detail", participant_id=participant_id) + "#hla")
    notes += notes_ii
    if alleles_ii and not alleles:
        flash("HLA alleles not saved: give the class I alleles too (the workflows need all six to use the typing)", "error")
        return redirect(url_for("participants.detail", participant_id=participant_id) + "#hla")
    source = (f.get("source") or "").strip()[:200] or None
    if alleles and not source:
        flash("HLA alleles not saved: say where the typing comes from (for example, the clinical HLA lab report)", "error")
        return redirect(url_for("participants.detail", participant_id=participant_id) + "#hla")
    new = {"hla_alleles": ",".join(alleles) or None, "hla_class_ii_alleles": ",".join(alleles_ii) or None,
           "hla_source": source if alleles else None}
    old = {k: p[k] for k in new}
    if new != old:
        conn.execute("UPDATE participant SET hla_alleles=:hla_alleles, hla_class_ii_alleles=:hla_class_ii_alleles, "
                     "hla_source=:hla_source WHERE participant_id=:pid",
                     {**new, "pid": participant_id})
        audit.log(conn, "participant", participant_id, "update", before=old, after=new)
        A.close_hla_task(conn, g.user["username"], participant_id)
        conn.commit()
        for n in notes:
            flash(n, "ok")
        flash("HLA alleles saved; the next workflow runs for this participant use them" if alleles
              else "HLA alleles cleared; the next workflow runs will type HLA from the reads", "ok")
    return redirect(url_for("participants.detail", participant_id=participant_id) + "#hla")


@bp.route("/<participant_id>/edit", methods=("GET", "POST"))
@writer_required
def edit(participant_id):
    conn = get_db()
    p = conn.execute("SELECT * FROM participant WHERE participant_id=?", (participant_id,)).fetchone()
    if p is None:
        abort(404)
    locked = conn.execute("SELECT 1 FROM sample WHERE participant_id=?", (participant_id,)).fetchone() is not None
    if request.method == "POST":
        f = request.form
        new = {"cohort_code": f.get("cohort_code") or p["cohort_code"],
               "unc_number": (f.get("unc_number") or p["unc_number"] or "").strip().upper().removeprefix("UNC"),
               "notes": f.get("notes", "").strip() or None}
        try:
            if locked and (new["cohort_code"] != p["cohort_code"] or new["unc_number"] != p["unc_number"]):
                raise ValueError("Cohort and UNC number cannot change once tubes exist (they are part of every sample ID)")
            _check_unc(conn, new["unc_number"], own=participant_id)
        except ValueError as e:
            flash(str(e), "error")
            return _form(p, editing=True, locked=locked)
        conn.execute("UPDATE participant SET cohort_code=:cohort_code, unc_number=:unc_number, notes=:notes WHERE participant_id=:pid",
                     {**new, "pid": participant_id})
        audit.log(conn, "participant", participant_id, "update", before={k: p[k] for k in new}, after=new)
        conn.commit()
        flash("Participant updated", "ok")
        return redirect(url_for("participants.detail", participant_id=participant_id))
    return _form(p, editing=True, locked=locked)
