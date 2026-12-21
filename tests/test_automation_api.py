"""Automation records and the worker API (igi-automaton WP2), and the six session-only actions."""
import json
import os

import pytest

from conftest import sid, new_collection, add_tubes, derive, login
from lims import automation as A
from lims.db import get_db

TOKEN = {"X-Api-Token": "worker-write"}
DATA = "gs://example-igi-data/deliveries/dlv-000001/"


@pytest.fixture
def worker(app, monkeypatch):
    monkeypatch.setenv("LIMS_API_WRITE_TOKEN", "worker-write")
    monkeypatch.setenv("LIMS_API_TOKEN", "reader")
    return app.test_client()


@pytest.fixture
def tubes(app, alice):
    """P101 tubes: a tumor CPU parent, three extracts and an in-house LIB; blood PBMC DNA (key N-DNA).
    Returns {name: LIMS number}."""
    cid = new_collection(alice)
    add_tubes(alice, cid)
    cpu = sid("PF", "PFM", "CPU", 1)
    derive(alice, cpu, fraction="TUM", material="DNA")
    derive(alice, cpu, fraction="TUM", material="RNA")
    derive(alice, cpu, fraction="TUM", material="HMD")
    derive(alice, sid("PF", "TUM", "DNA", 1), fraction="TUM", material="LIB")
    pb = new_collection(alice, specimen_code="PB")
    add_tubes(alice, pb, fraction="PBM")
    derive(alice, sid("PB", "PBM", "CPU", 1), fraction="PBM", material="DNA")
    with app.app_context():
        rows = get_db().execute("SELECT specimen_code, material_code, serial FROM sample").fetchall()
    out = {(r["material_code"] if r["specimen_code"] == "PF" else "N-" + r["material_code"]): f"{r['serial']:06d}" for r in rows}
    assert len(out) == 7, out
    return out


def lib_sample(app, library_id):
    with app.app_context():
        return get_db().execute("SELECT s.* FROM library l JOIN sample s ON s.sample_id = l.sample_id WHERE l.id=?",
                                (library_id,)).fetchone()


def files(*names, state="landed", gen="1"):
    out = []
    for n in names:
        f = {"incoming_path": f"batch-1/{n}", "generation": gen, "size": 100, "state": state, "is_reads": n.endswith(".gz"),
             "computed_md5": None, "vendor_md5": "0" * 32, "manifest_path": "batch-1/md5sums.txt"}
        if state in ("verified", "promoted"):
            f["computed_md5"] = "0" * 32
        if state == "promoted":
            f["data_uri"] = DATA + f["incoming_path"]
        out.append(f)
    return {"files": out}


READS = ["SQ00012_S1_L001_R1_001.fastq.gz", "SQ00012_S1_L001_R2_001.fastq.gz", "rna_R1.fastq.gz", "rna_R2.fastq.gz"]


def ready_delivery(w, tubes):
    """A delivery with every file promoted and two proposals, awaiting association."""
    assert w.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN).status_code == 201
    w.put("/api/deliveries/dlv-000001/files", json=files(*READS, "report.pdf", state="promoted"), headers=TOKEN)
    assert w.patch("/api/deliveries/dlv-000001", json={"state": "awaiting_association"}, headers=TOKEN).status_code == 200
    r = w.put("/api/deliveries/dlv-000001/proposals", headers=TOKEN, json={"proposals": [
        {"files": [f"batch-1/{READS[0]}", f"batch-1/{READS[1]}"], "lims_number": tubes["DNA"], "library_type": "ad-wes-tumor",
         "output_id": "SQ00012", "evidence": "output_id"},
        {"files": [f"batch-1/{READS[2]}", f"batch-1/{READS[3]}"], "lims_number": None, "library_type": None, "evidence": "none"}]})
    assert r.status_code == 200, r.get_json()
    return [lib["library_id"] for lib in r.get_json()["libraries"]]


def confirm(c, tubes, ids, **over):
    body = {"libraries": [
        {"library_id": ids[0], "files": [f"batch-1/{READS[0]}", f"batch-1/{READS[1]}"], "lims_number": tubes["DNA"],
         "library_type": "ad-wes-tumor"},
        {"library_id": ids[1], "files": [f"batch-1/{READS[2]}", f"batch-1/{READS[3]}"], "lims_number": tubes["RNA"],
         "library_type": "ar-rna-tumor"}]}
    body.update(over)
    return c.post("/deliveries/dlv-000001/confirm", json=body)


def post_qc(w, lims_number, library_id, status, identity, run="wrk-000001"):
    body = {"workflow_id": "qc", "workflow_run_id": run, "instance": "igi",
            "results": [{"library": f"L{library_id}", "qc_status": status,
                         "checks": [{"check": "identity.same_person", "status": identity}]}]}
    r = w.post(f"/api/samples/{lims_number}/qc", json=body, headers=TOKEN)
    assert r.status_code in (200, 201), r.get_json()


def test_contracts_are_igi_automatons():
    """The vendored copies must equal igi-automaton's. Set IGI_AUTOMATON_DIR to a checkout to compare."""
    root = os.environ.get("IGI_AUTOMATON_DIR")
    if not root:
        pytest.skip("IGI_AUTOMATON_DIR not set")
    pairs = {"library_types.yaml": "contracts/library_types.yaml",
             "notification_templates.yaml": "contracts/notifications/templates.yaml",
             "workflows.yaml": "config/workflows.yaml"}
    for ours, theirs in pairs.items():
        with open(os.path.join(A.CONTRACT_DIR, ours), "rb") as a, open(os.path.join(root, theirs), "rb") as b:
            assert a.read() == b.read(), f"lims/contracts/{ours} differs from igi-automaton {theirs}"


def test_library_type_code_list_and_key_vector(app):
    with app.app_context():
        codes = [r["code"] for r in get_db().execute(
            "SELECT code FROM code_list WHERE category='library_type' AND active=1 ORDER BY sort_order")]
    assert len(codes) == 15 and codes[0] == "ad-wes-tumor" and "ar-kinnex-sc" in codes
    # igi-automaton tests/test_contracts.py: every implementation reproduces this vector
    assert A.idempotency_key("lens", "2.0.0-dev", [414, 412, 413], {}) == \
        "962068d27f32cfdf068865748c256fd0a16049c24ae8da5f3983c2846356383b"


def test_worker_api_takes_the_write_token_only(app, worker, alice):
    assert worker.get("/api/automation/state").status_code == 401
    assert worker.get("/api/automation/state", headers={"X-Api-Token": "reader"}).status_code == 401
    assert alice.get("/api/automation/state").status_code == 401      # even an admin's session
    j = worker.get("/api/automation/state", headers=TOKEN).get_json()
    assert j["paused"] is False and j["max_concurrent_runs"] is None


def test_delivery_files_generations_and_states(app, worker, tubes):
    r = worker.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN)
    assert r.status_code == 201 and r.get_json()["delivery_id"] == "dlv-000001" and r.get_json()["state"] == "receiving"
    assert worker.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN).status_code == 200
    assert worker.post("/api/deliveries", json={"vendor": "vnd a", "folder": "a/b"}, headers=TOKEN).status_code == 400
    d = worker.put("/api/deliveries/dlv-000001/files", json=files(READS[0]), headers=TOKEN).get_json()
    assert d["counts"]["landed"] == 1
    # outside the delivery folder, unknown fields, a promoted file without its URI
    bad = files(READS[0])
    bad["files"][0]["incoming_path"] = "other/x.fastq.gz"
    assert worker.put("/api/deliveries/dlv-000001/files", json=bad, headers=TOKEN).status_code == 400
    bad = files(READS[0])
    bad["files"][0]["library_id"] = 3
    assert worker.put("/api/deliveries/dlv-000001/files", json=bad, headers=TOKEN).status_code == 400
    bad = files(READS[0], state="promoted")
    del bad["files"][0]["data_uri"]
    assert worker.put("/api/deliveries/dlv-000001/files", json=bad, headers=TOKEN).status_code == 400
    # mismatch, then a re-upload (newer generation) starts again; a stale event is ignored
    worker.put("/api/deliveries/dlv-000001/files", json=files(READS[0], state="mismatch"), headers=TOKEN)
    worker.put("/api/deliveries/dlv-000001/files", json=files(READS[0], gen="2"), headers=TOKEN)
    d = worker.put("/api/deliveries/dlv-000001/files", json=files(READS[0], state="mismatch", gen="1"), headers=TOKEN).get_json()
    assert d["files"][0]["state"] == "landed" and d["files"][0]["generation"] == "2"
    assert worker.patch("/api/deliveries/dlv-000001", json={"state": "awaiting_association"}, headers=TOKEN).status_code == 409
    worker.put("/api/deliveries/dlv-000001/files", json=files(READS[0], state="promoted", gen="2"), headers=TOKEN)
    # promoted is final
    d = worker.put("/api/deliveries/dlv-000001/files", json=files(READS[0], gen="3"), headers=TOKEN).get_json()
    assert d["files"][0]["state"] == "promoted" and d["files"][0]["generation"] == "2"
    r = worker.patch("/api/deliveries/dlv-000001", json={"state": "awaiting_association"}, headers=TOKEN)
    assert r.status_code == 200 and r.get_json()["completed_at"]
    assert worker.get("/api/deliveries?state=awaiting_association", headers=TOKEN).get_json()["deliveries"][0]["counts"]["promoted"] == 1
    assert worker.get("/api/deliveries/dlv-009999", headers=TOKEN).status_code == 404
    assert worker.get("/api/deliveries/nonsense", headers=TOKEN).status_code == 404
    with app.app_context():
        actions = [r["action"] for r in get_db().execute("SELECT action FROM audit_log WHERE table_name='delivery_file'")]
    assert actions == ["insert", "update", "update", "update"]     # mismatch, re-upload, promoted


def test_the_token_cannot_confirm_a_delivery(app, worker, tubes):
    """Build spec: confirming is a person's action, in a browser session. No token route reaches it."""
    ids = ready_delivery(worker, tubes)
    assert worker.patch("/api/deliveries/dlv-000001", json={"state": "associated"}, headers=TOKEN).status_code == 409
    r = confirm(worker, tubes, ids)                              # the worker's client has no session
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    for headers in (TOKEN, {"X-Api-Token": "reader"}):
        assert worker.post("/deliveries/dlv-000001/confirm", json={"libraries": []}, headers=headers).status_code == 302
    assert worker.patch(f"/api/libraries/{ids[0]}", json={"state": "confirmed"}, headers=TOKEN).status_code == 409
    for path in (f"/libraries/{ids[0]}/withdraw", f"/libraries/{ids[0]}/bypass", "/deliveries/dlv-000001/close",
                 "/automation/pause", "/runs/launch"):
        assert worker.post(path, json={"reason": "x"}, headers=TOKEN).status_code == 302, path
    d = worker.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()
    assert d["state"] == "awaiting_association" and all(lib["state"] == "proposed" for lib in d["libraries"])


def test_people_confirm_a_delivery(app, worker, client, tubes):
    ids = ready_delivery(worker, tubes)
    login(client, "vic")                                         # a viewer may not
    assert confirm(client, tubes, ids).status_code == 403
    client.get("/logout")
    login(client, "bob")
    # every reads file must be placed; the type must accept the tube's material, or a reason is given
    r = confirm(client, tubes, ids, libraries=[{"library_id": ids[0], "files": [f"batch-1/{READS[0]}"],
                                               "lims_number": tubes["DNA"], "library_type": "ad-wes-tumor"}])
    assert r.status_code == 400 and any("belong to no library" in p for p in r.get_json()["problems"])
    bad = confirm(client, tubes, ids, libraries=[
        {"library_id": ids[0], "files": [f"batch-1/{READS[0]}", f"batch-1/{READS[1]}"], "lims_number": tubes["DNA"],
         "library_type": "ad-wes-tumor"},
        {"library_id": ids[1], "files": [f"batch-1/{READS[2]}", f"batch-1/{READS[3]}"], "lims_number": tubes["CPU"],
         "library_type": "ar-rna-tumor"}])
    assert bad.status_code == 400 and "sequences RNA" in bad.get_json()["problems"][0]
    r = confirm(client, tubes, ids)
    assert r.status_code == 200, r.get_json()
    d = worker.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()
    assert d["state"] == "associated"
    libs = {lib["library_type"]: lib for lib in d["libraries"]}
    wes, rna = libs["ad-wes-tumor"], libs["ar-rna-tumor"]
    assert wes["state"] == rna["state"] == "confirmed" and wes["confirmed_by"] == "bob"
    assert wes["output_id"] == "SQ00012" and rna["output_id"] == "SQ00001"     # kept from the file name; issued by the LIMS
    assert wes["tag"] == "T-WES-ILM" and wes["submitted_tube"] == tubes["DNA"] and wes["participant"] == "P101"
    # no submission was recorded: the facility made these libraries, so the LIMS records each as a LIB from the extract
    lib = lib_sample(app, wes["library_id"])
    assert lib["material_code"] == "LIB" and lib["parent_id"] == sid("PF", "TUM", "DNA", 1) and wes["made_by"] == "facility"
    assert wes["lims_number"] == f"{lib['serial']:06d}" and wes["facility"] == "VND-A"
    names = {f["incoming_path"]: f["canonical_name"] for f in d["files"]}
    assert names[f"batch-1/{READS[0]}"] == lib["sample_id"] + "_T-WES-ILM_SQ00012_S1_L001_R1_001.fastq.gz"
    rna_lib = lib_sample(app, rna["library_id"])["sample_id"]
    assert names[f"batch-1/{READS[2]}"] == rna_lib + "_T-RNASEQ-ILM_SQ00001_rna_R1.fastq.gz"
    assert names["batch-1/report.pdf"] is None
    with app.app_context():
        n = get_db().execute("SELECT count(*) FROM data_file WHERE library_id IS NOT NULL AND deleted_at IS NULL").fetchone()[0]
    assert n == 4
    # nothing changes after confirmation
    assert worker.put("/api/deliveries/dlv-000001/proposals", json={"proposals": []}, headers=TOKEN).status_code == 409
    assert worker.put("/api/deliveries/dlv-000001/files", json=files("late.fastq.gz"), headers=TOKEN).status_code == 409
    assert confirm(client, tubes, ids).status_code == 409
    p = worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()
    assert p["pending_proposals"] == 0 and len(p["libraries"]) == 2 and p["eligible_set_changed_at"] is None


def test_material_disagreement_needs_a_reason_and_is_a_bypass(app, worker, client, tubes):
    ids = ready_delivery(worker, tubes)
    login(client, "bob")
    libs = [{"library_id": ids[0], "files": [f"batch-1/{READS[0]}", f"batch-1/{READS[1]}"], "lims_number": tubes["HMD"],
             "library_type": "ar-rna-tumor", "reason": "the vendor sequenced the HMD aliquot by mistake; confirmed by email"},
            {"files": [f"batch-1/{READS[2]}"], "lims_number": tubes["RNA"], "library_type": "ar-rna-tumor"}]
    r = confirm(client, tubes, ids, libraries=libs, ignored=[f"batch-1/{READS[3]}"])
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["tasks"]          # two RNA libraries for P101: a duplicate-type task
    d = worker.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()
    odd = next(lib for lib in d["libraries"] if lib["submitted_tube"] == tubes["HMD"])
    assert odd["association_disagreement"] and odd["bypasses"][0]["gate"] == "association_check"
    assert odd["bypasses"][0]["user"] == "bob"
    assert {f["incoming_path"]: f["ignored"] for f in d["files"]}[f"batch-1/{READS[3]}"] is True
    t = worker.get("/api/tasks?state=open", headers=TOKEN).get_json()["tasks"]
    assert t[0]["kind"] == "duplicate_library_type" and t[0]["subject"] == {"type": "participant", "id": "P101"}


def confirmed(worker, client, tubes):
    ids = ready_delivery(worker, tubes)
    login(client, "bob")
    assert confirm(client, tubes, ids).status_code == 200
    d = worker.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()
    return {lib["library_type"]: lib["library_id"] for lib in d["libraries"]}


def test_qc_gate_bypass_runs_and_withdrawal(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)
    wes, rna = L["ad-wes-tumor"], L["ar-rna-tumor"]
    ids = sorted([wes, rna])
    body = {"workflow": "qc", "version": "1.0.0-dev", "runner": "raft", "participant": "P101", "input_library_ids": ids,
            "idempotency_key": "0" * 64, "params": {}, "bypass_ids": []}
    assert worker.post("/api/runs", json=body, headers=TOKEN).status_code == 400          # wrong key
    body["idempotency_key"] = A.idempotency_key("qc", "1.0.0-dev", ids, {})
    r = worker.post("/api/runs", json=body, headers=TOKEN)
    assert r.status_code == 201 and r.get_json()["run_id"] == "wrk-000001" and r.get_json()["trigger"] == "auto"
    dup = worker.post("/api/runs", json=body, headers=TOKEN)
    assert dup.status_code == 409 and dup.get_json() == {"error": "duplicate_idempotency_key", "existing_run_id": "wrk-000001"}
    for lid in ids:
        assert worker.patch(f"/api/libraries/{lid}", json={"state": "qc_running", "run_id": "wrk-000001"}, headers=TOKEN).status_code == 200
    # eligible only when the recorded results allow it
    assert worker.patch(f"/api/libraries/{wes}", json={"state": "eligible"}, headers=TOKEN).status_code == 409
    num = {lib["library_id"]: lib["lims_number"] for lib in
           worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()["libraries"]}
    post_qc(worker, num[wes], wes, "pass", "PASS")          # QC is recorded on the library's LIB record
    post_qc(worker, num[rna], rna, "fail", "PASS")
    r = worker.patch(f"/api/libraries/{wes}", json={"state": "eligible", "reason_code": "qc_pass"}, headers=TOKEN)
    assert r.status_code == 200 and r.get_json()["qc"] == {"status": "pass", "run_id": "wrk-000001", "recorded_at": r.get_json()["qc"]["recorded_at"]}
    assert r.get_json()["identity"]["status"] == "PASS"
    assert worker.patch(f"/api/libraries/{rna}", json={"state": "eligible"}, headers=TOKEN).status_code == 409
    assert worker.patch(f"/api/libraries/{rna}", json={"state": "blocked", "reason_code": "qc_fail"}, headers=TOKEN).status_code == 200
    p = worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()
    assert p["eligible_set_changed_at"] is not None
    # a person admits the blocked library; the recorded QC result stays fail
    assert client.post(f"/libraries/{rna}/bypass", json={"gate": "qc_status"}).status_code == 400       # no reason
    assert client.post(f"/libraries/{rna}/bypass", json={"gate": "same_person", "reason": "x"}).status_code == 400   # not failing
    r = client.post(f"/libraries/{rna}/bypass", json={"gate": "qc_status", "reason": "RIN 6.8 is fine for this assay"})
    assert r.status_code == 200 and r.get_json()["state"] == "eligible" and r.get_json()["qc"]["status"] == "fail"
    bypass_id = r.get_json()["bypasses"][0]["bypass_id"]
    assert worker.get("/api/libraries?state=eligible", headers=TOKEN).get_json()["libraries"][1]["bypasses"][0]["reason"]
    # LENS-style run on eligible libraries
    lens = {"workflow": "lens", "version": "2.0.0-dev", "runner": "raft", "participant": "P101", "input_library_ids": ids,
            "idempotency_key": A.idempotency_key("lens", "2.0.0-dev", ids, {}), "params": {}, "bypass_ids": [bypass_id]}
    run = worker.post("/api/runs", json=lens, headers=TOKEN).get_json()
    rid = run["run_id"]
    assert run["bypass_ids"] == [bypass_id] and run["input_library_ids"] == ids
    upd = {"state": "running", "batch_job_id": "igi-wrk-000002-1", "started": "2026-12-09T16:00:00Z",
           "workflows_uri": "gs://example-igi-workflows/P101/lens/", "results_uri": "gs://example-igi-results/P101/lens/wrk-000002/"}
    assert worker.patch(f"/api/runs/{rid}", json=upd, headers=TOKEN).status_code == 200
    assert worker.patch(f"/api/runs/{rid}", json={"results_uri": "gs://example-igi-results/x/"}, headers=TOKEN).status_code == 409
    assert worker.patch(f"/api/runs/{rid}", json={"state": "cancelled"}, headers=TOKEN).status_code == 409   # nobody asked
    assert worker.patch(f"/api/runs/{rid}", json={"state": "failed", "ended": "2026-12-09T17:00:00Z",
                                                  "detail_code": "task_failed"}, headers=TOKEN).status_code == 200
    assert worker.patch(f"/api/runs/{rid}", json={"state": "running"}, headers=TOKEN).status_code == 409    # final
    # a person retries: the next attempt of the same key
    r = client.post(f"/runs/{rid}/retry", json={})
    assert r.status_code == 200 and r.get_json()["attempt"] == 2 and r.get_json()["trigger"] == "retry"
    retry = r.get_json()["run_id"]
    assert client.post(f"/runs/{rid}/retry", json={}).status_code == 409
    assert [x["run_id"] for x in worker.get("/api/runs?state=queued", headers=TOKEN).get_json()["runs"]] == [retry, "wrk-000001"]
    # a person cancels the queued retry; only then may the worker record it
    assert client.post(f"/runs/{retry}/cancel", json={"reason": "wrong reference"}).get_json()["cancel_requested"] is True
    assert worker.patch(f"/api/runs/{retry}", json={"state": "cancelled"}, headers=TOKEN).status_code == 200
    # withdrawing flags the runs that used it, opens a task and unlinks its files
    assert worker.patch(f"/api/libraries/{wes}", json={"state": "withdrawn"}, headers=TOKEN).status_code == 409
    assert client.post(f"/libraries/{wes}/withdraw", json={}).status_code == 400
    r = client.post(f"/libraries/{wes}/withdraw", json={"reason": "sample swap at the vendor"})
    assert r.status_code == 200 and r.get_json()["state"] == "withdrawn"
    assert r.get_json()["flagged_runs"] == ["wrk-000001", rid, retry]
    tasks = worker.get("/api/tasks?state=open", headers=TOKEN).get_json()["tasks"]
    assert [t["kind"] for t in tasks] == ["library_withdrawn"] and "alice" in tasks[0]["assignees"]
    with app.app_context():
        left = get_db().execute("SELECT count(*) FROM data_file WHERE library_id=? AND deleted_at IS NULL", (wes,)).fetchone()[0]
    assert left == 0
    assert client.post(f"/runs/{rid}/retry", json={}).status_code == 409     # an input is withdrawn


def test_manual_launch_needs_a_reason_only_to_run_again(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "lens", "reason": "urgent"})
    assert r.status_code == 400                                     # no eligible libraries yet
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "qc"})
    assert r.status_code == 200, r.get_json()                       # a first run: no reason
    run = r.get_json()
    assert run["trigger"] == "manual" and run["state"] == "queued" and run["bypass_ids"] == []
    assert run["input_library_ids"] == sorted(L.values())
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "qc"})
    assert r.status_code == 400 and "runs again" in r.get_json()["problems"][0]
    assert client.post("/runs/launch", json={"participant": "P101", "workflow": "qc", "reason_code": "R999"}).status_code == 400
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "qc", "reason_code": "R003"})
    assert r.status_code == 200, r.get_json()                       # same libraries: a new run, not an attempt
    again = r.get_json()
    assert again["idempotency_key"] == A.idempotency_key("qc", "1.0.0-dev", sorted(L.values()), {"rerun": 2})
    assert again["supersedes"] == run["run_id"]
    with app.app_context():
        row = get_db().execute("SELECT reason FROM audit_log WHERE table_name='workflow_run' AND record_id=? "
                               "AND reason IS NOT NULL", (again["run_id"],)).fetchone()
        assert row["reason"] == "New or corrected input data"
        assert get_db().execute("SELECT count(*) FROM bypass WHERE gate='launch_conditions'").fetchone()[0] == 0
    # a new reason joins the list; the same words again reuse it
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "qc", "reason": "  Vendor  re-sent the reads "})
    assert r.status_code == 200
    with app.app_context():
        assert [x["meaning"] for x in A.run_reasons(get_db())][-1] == "Vendor re-sent the reads"
    client.post("/runs/launch", json={"participant": "P101", "workflow": "qc", "reason": "vendor re-sent the reads"})
    with app.app_context():
        assert sum(x["meaning"].lower() == "vendor re-sent the reads" for x in A.run_reasons(get_db())) == 1


def test_close_unverified_delivery(app, worker, client, tubes):
    worker.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN)
    worker.put("/api/deliveries/dlv-000001/files", json=files(READS[0]), headers=TOKEN)
    login(client, "bob")
    assert client.post("/deliveries/dlv-000001/close", json={}).status_code == 400
    r = client.post("/deliveries/dlv-000001/close", json={"reason": "vendor lost the manifest; checksums recorded"})
    assert r.status_code == 200 and r.get_json()["unverified"] is True and r.get_json()["closed_by"] == "bob"
    assert client.post("/deliveries/dlv-000001/close", json={"reason": "again"}).status_code == 409
    assert worker.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()["unverified"] is True


def test_pause_is_for_admins(app, worker, client, alice):
    assert alice.post("/automation/pause", json={"reason": "reference update"}).get_json()["paused"] is True
    assert worker.get("/api/automation/state", headers=TOKEN).get_json()["paused"] is True
    assert alice.post("/automation/limits", json={"max_concurrent_runs": 2}).get_json()["max_concurrent_runs"] == 2
    alice.get("/logout")
    login(client, "bob")
    assert client.post("/automation/resume", json={}).status_code == 403
    with app.app_context():
        assert get_db().execute("SELECT count(*) FROM audit_log WHERE table_name='automation_state'").fetchone()[0] == 2


def test_tasks(app, worker):
    body = {"kind": "delivery_incomplete", "subject": {"type": "delivery", "id": "dlv-000042"},
            "dedupe_key": "delivery_incomplete:dlv-000042", "assignee_roles": ["admins"]}
    r = worker.post("/api/tasks", json=body, headers=TOKEN)
    assert r.status_code == 201 and r.get_json()["task_id"] == "tsk-000001" and r.get_json()["assignees"] == ["alice"]
    assert worker.post("/api/tasks", json=body, headers=TOKEN).status_code == 200
    assert worker.post("/api/tasks", json={**body, "kind": "nope"}, headers=TOKEN).status_code == 400
    r = worker.patch("/api/tasks/tsk-000001", json={"reminders_sent": 1, "last_reminded_at": "2026-12-09T15:00:00Z"}, headers=TOKEN)
    assert r.get_json()["reminders_sent"] == 1 and r.get_json()["last_reminded_at"] == "2026-12-09T15:00:00Z"
    assert worker.patch("/api/tasks/tsk-000001", json={"state": "closed"}, headers=TOKEN).get_json()["state"] == "closed"
    assert worker.patch("/api/tasks/tsk-000001", json={"reminders_sent": 2}, headers=TOKEN).status_code == 409
    assert worker.get("/api/tasks?state=open", headers=TOKEN).get_json()["tasks"] == []
    assert worker.post("/api/tasks", json=body, headers=TOKEN).status_code == 201      # the key is free again


def test_notifications_mentions_and_threads(app, worker, monkeypatch):
    monkeypatch.setenv("LIMS_PUBLIC_URL", "https://lims.example.org")
    with app.app_context():
        db = get_db()
        db.execute("UPDATE account SET slack_user_id='U0EXAMPLE1' WHERE username='alice'")
        db.execute("UPDATE account SET slack_user_id='U0EXAMPLE2' WHERE username='bob'")
        db.execute("INSERT INTO notification_subscription(username, topic) VALUES ('bob','deliveries')")
        db.commit()
    claim = {"template": "delivery_ready", "dedupe_key": "delivery_ready:dlv-000042",
             "fields": {"delivery_id": "dlv-000042", "vendor": "VND-A", "libraries": 14}}
    r = worker.post("/api/notifications", json=claim, headers=TOKEN)
    assert r.status_code == 201
    n = r.get_json()
    assert n["mentions"] == ["U0EXAMPLE2"] and n["thread_key"] == "delivery:dlv-000042" and n["thread_ts"] is None
    assert n["link"] == "https://lims.example.org/deliveries/dlv-000042" and n["state"] == "claimed"
    assert worker.post("/api/notifications", json=claim, headers=TOKEN).status_code == 200
    assert worker.patch(f"/api/notifications/{n['notification_id']}", json={"state": "sent"}, headers=TOKEN).status_code == 400
    assert worker.patch(f"/api/notifications/{n['notification_id']}", json={"state": "sent", "slack_ts": "1733670000.000100"},
                        headers=TOKEN).get_json()["state"] == "sent"
    second = {"template": "delivery_attention", "dedupe_key": "delivery_attention:dlv-000042:1",
              "fields": {"delivery_id": "dlv-000042", "vendor": "VND-A", "files": 2, "problem": "files_missing"}}
    assert worker.post("/api/notifications", json=second, headers=TOKEN).get_json()["thread_ts"] == "1733670000.000100"
    # typed fields only: no free text, no unknown fields, no sample-ID-shaped values
    for fields in ({**claim["fields"], "note": "hello"}, {**claim["fields"], "vendor": sid("PF", "TUM", "DNA")},
                   {**claim["fields"], "libraries": "14"}):
        assert worker.post("/api/notifications", json={**claim, "dedupe_key": "x:1", "fields": fields},
                           headers=TOKEN).status_code == 400
    assert worker.post("/api/notifications", json={**second, "dedupe_key": "x:2",
                                                   "fields": {**second["fields"], "problem": "files lost"}},
                       headers=TOKEN).status_code == 400


def test_existing_databases_gain_the_new_columns(app):
    """A LIMS database from before WP2 gets slack_user_id and data_file.library_id from init-db."""
    from lims.db import init_db, _has_column
    with app.app_context():
        db = get_db()
        db.execute("ALTER TABLE account DROP COLUMN slack_user_id")
        db.commit()
        assert not _has_column(db, "account", "slack_user_id")
        init_db(db)
        assert _has_column(db, "account", "slack_user_id")


def test_sequencing_submission_then_delivery(app, worker, client, tubes):
    """Decisions W2, W3, W5: libraries are recorded when tubes go to sequencing, each a LIB record with an output ID;
    the worker matches the delivery to them and a person confirms."""
    login(client, "bob")
    body = {"facility": "HTSF", "submission": "HTSF-26-0600", "libraries": [
        {"lims_number": tubes["DNA"], "library_type": "ad-wes-tumor"},           # the facility makes it
        {"lims_number": tubes["LIB"], "library_type": "ad-wgs-tumor"},           # made in-house
        {"lims_number": tubes["N-DNA"], "library_type": "nd-wes-normal"},
        {"lims_number": tubes["DNA"], "library_type": "nd-wgs-normal"}]}         # normal type on a tumor tube
    assert worker.post("/submissions", json=body, headers=TOKEN).status_code == 302      # never with the token
    r = client.post("/submissions", json=body)
    assert r.status_code == 400 and any("tumor specimen" in p for p in r.get_json()["problems"])
    body["libraries"][3]["reason"] = "matched normal unavailable; tumor DNA stands in"
    bad = dict(body, libraries=body["libraries"] + [{"lims_number": tubes["LIB"], "library_type": "ad-wes-tumor"}])
    assert "already holds a library" in " ".join(client.post("/submissions", json=bad).get_json()["problems"])
    r = client.post("/submissions", json=body)
    assert r.status_code == 200, r.get_json()
    libs = r.get_json()["libraries"]
    assert [lib["output_id"] for lib in libs] == ["SQ00001", "SQ00002", "SQ00003", "SQ00004"]
    assert all(lib["state"] == "submitted" and lib["delivery_id"] is None for lib in libs)
    wes, wgs, nwes, odd = libs
    assert wes["made_by"] == "facility" and wes["submitted_tube"] == tubes["DNA"] and wes["lims_number"] != tubes["DNA"]
    assert wgs["made_by"] == "igi" and wgs["lims_number"] == wgs["submitted_tube"] == tubes["LIB"]
    assert odd["association_disagreement"] and odd["bypasses"][0]["gate"] == "association_check"
    assert lib_sample(app, wes["library_id"])["status"] == "Shipped"
    with app.app_context():
        sent = get_db().execute("SELECT count(*) FROM custody_event WHERE purpose='SEQ' AND to_party='HTSF'").fetchone()[0]
    assert sent == 3                                     # one hand-off per tube
    p = worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()
    assert [lib["state"] for lib in p["libraries"]] == ["submitted"] * 4 and p["pending_proposals"] == 0
    assert len(worker.get("/api/libraries?state=submitted", headers=TOKEN).get_json()["libraries"]) == 4

    # the delivery: files named by output ID for two libraries, by the tube's LIMS number for the third
    worker.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN)
    names = ["SQ00001_R1.fastq.gz", "SQ00001_R2.fastq.gz", "SQ00002.bam.fastq.gz", f"{tubes['N-DNA']}_R1.fastq.gz"]
    worker.put("/api/deliveries/dlv-000001/files", json=files(*names, state="promoted"), headers=TOKEN)
    worker.patch("/api/deliveries/dlv-000001", json={"state": "awaiting_association"}, headers=TOKEN)
    props = [{"library_id": wes["library_id"], "files": [f"batch-1/{names[0]}", f"batch-1/{names[1]}"],
              "lims_number": None, "library_type": None, "output_id": "SQ00001", "evidence": "output_id"},
             {"library_id": wgs["library_id"], "files": [f"batch-1/{names[2]}"], "lims_number": tubes["LIB"],
              "library_type": "ad-wgs-tumor", "output_id": "SQ00002", "evidence": "output_id"},
             {"library_id": nwes["library_id"], "files": [f"batch-1/{names[3]}"], "lims_number": tubes["N-DNA"],
              "library_type": "nd-wes-normal", "evidence": "lims_number"}]
    wrong = [dict(props[0], library_type="ad-wgs-tumor")]
    assert "was submitted as ad-wes-tumor" in " ".join(
        worker.put("/api/deliveries/dlv-000001/proposals", json={"proposals": wrong}, headers=TOKEN).get_json()["problems"])
    r = worker.put("/api/deliveries/dlv-000001/proposals", json={"proposals": props}, headers=TOKEN)
    assert r.status_code == 200 and {lib["state"] for lib in r.get_json()["libraries"]} == {"proposed"}
    assert worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()["pending_proposals"] == 3
    # replacing proposals returns a submitted library to waiting, it is not deleted
    worker.put("/api/deliveries/dlv-000001/proposals", json={"proposals": props[:2]}, headers=TOKEN)
    states = {lib["library_id"]: lib["state"] for lib in worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()["libraries"]}
    assert states[nwes["library_id"]] == "submitted"
    worker.put("/api/deliveries/dlv-000001/proposals", json={"proposals": props}, headers=TOKEN)
    # a person confirms: submitted libraries keep their LIB, type and output ID
    r = client.post("/deliveries/dlv-000001/confirm", json={"libraries": [
        {"library_id": x["library_id"], "files": x["files"]} for x in props]})
    assert r.status_code == 200, r.get_json()
    d = worker.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()
    got = {lib["library_id"]: lib for lib in d["libraries"]}
    assert got[wes["library_id"]]["state"] == "confirmed" and got[wes["library_id"]]["output_id"] == "SQ00001"
    assert got[odd["library_id"]]["state"] == "submitted" if odd["library_id"] in got else True
    canon = {f["incoming_path"]: f["canonical_name"] for f in d["files"]}
    assert canon[f"batch-1/{names[0]}"] == lib_sample(app, wes["library_id"])["sample_id"] + "_T-WES-ILM_SQ00001_R1.fastq.gz"
    assert canon[f"batch-1/{names[2]}"] == sid("PF", "TUM", "LIB", 1) + "_T-WGS-ILM_SQ00002.bam.fastq.gz"
    p = worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()
    assert sorted(lib["state"] for lib in p["libraries"]) == ["confirmed", "confirmed", "confirmed", "submitted"]
    # a submission that never yields data can be withdrawn; its output ID is never issued again
    assert client.post(f"/libraries/{odd['library_id']}/withdraw", json={"reason": "library failed at HTSF"}).status_code == 200
    r = client.post("/submissions", json={"facility": "HTSF", "libraries": [{"lims_number": tubes["N-DNA"],
                                                                             "library_type": "nd-wgs-normal"}]})
    assert r.get_json()["libraries"][0]["output_id"] == "SQ00005"


def test_aml_blood_is_tumor(app):
    from lims.automation import specimen_role
    with app.app_context():
        assert specimen_role(None, {"specimen_code": "PB", "cohort_code": "AM"}) == "T"
        assert specimen_role(None, {"specimen_code": "PB", "cohort_code": "MP"}) == "N"
        assert specimen_role(None, {"specimen_code": "TU", "cohort_code": "MP"}) == "T"


def test_a_confirmation_from_an_outdated_page_is_refused(app, worker, client, tubes):
    ids = ready_delivery(worker, tubes)
    login(client, "bob")
    token = client.get("/queue/data.json").get_json()["deliveries"][0]["proposals"]
    assert f'data-proposals="{token}"' in client.get("/queue/").get_data(as_text=True)
    # the worker proposes again (a sample sheet arrived) while the page is open
    r = worker.put("/api/deliveries/dlv-000001/proposals", headers=TOKEN, json={"proposals": [
        {"files": [f"batch-1/{READS[0]}", f"batch-1/{READS[1]}"], "lims_number": tubes["DNA"], "library_type": "ad-wes-tumor",
         "output_id": "SQ00012", "evidence": "output_id"},
        {"files": [f"batch-1/{READS[2]}", f"batch-1/{READS[3]}"], "lims_number": tubes["RNA"], "library_type": "ar-rna-tumor",
         "evidence": "lims_number"}]})
    assert r.status_code == 200
    ids = [lib["library_id"] for lib in r.get_json()["libraries"]]
    stale = confirm(client, tubes, ids, proposals=token)
    assert stale.status_code == 409 and "reload the page" in json.dumps(stale.get_json())
    fresh = client.get("/queue/data.json").get_json()["deliveries"][0]["proposals"]
    assert fresh != token and confirm(client, tubes, ids, proposals=fresh).status_code == 200


def test_files_that_do_not_fit_their_library_need_a_reason(app, worker, client, tubes):
    ids = ready_delivery(worker, tubes)
    login(client, "bob")
    everything = [f"batch-1/{n}" for n in READS]
    libs = [{"library_id": ids[1], "files": everything, "lims_number": tubes["RNA"], "library_type": "ar-rna-tumor"}]
    r = confirm(client, tubes, ids, libraries=libs)
    assert r.status_code == 400
    msg = json.dumps(r.get_json())
    assert "differently named read sets" in msg and "matched exactly" in msg and "SQ00012" in msg
    libs = [{"library_id": ids[0], "files": everything[:2], "lims_number": tubes["DNA"],
             "library_type": "ad-hifi-wgs-tumor"}]
    r = confirm(client, tubes, ids, libraries=libs, ignored=everything[2:])
    assert r.status_code == 400 and "does not deliver fastq files" in json.dumps(r.get_json())
    libs = [{"library_id": ids[1], "files": everything, "lims_number": tubes["RNA"], "library_type": "ar-rna-tumor",
             "reason": "one library run under two names; the vendor confirmed by email"}]
    r = confirm(client, tubes, ids, libraries=libs)
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        a = get_db().execute("SELECT * FROM audit_log WHERE table_name='library' AND action='confirm' AND reason IS NOT NULL").fetchone()
        assert "vendor confirmed" in a["reason"] and "doubts" in a["after_json"]


def test_people_discard_reads_left_out_of_every_library(app, worker, client, tubes):
    """Reads marked as belonging to no library stay in incoming; a person discards them with a reason. The worker is
    told when it may delete them (discard_after, 7 days on); the files_not_kept task closes once none is left. Until
    an hour before the deadline, Keep or reopening the delivery undoes a discard; after that both are refused."""
    assert worker.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN).status_code == 201
    worker.put("/api/deliveries/dlv-000001/files", json=files(*READS, state="verified"), headers=TOKEN)
    assert worker.patch("/api/deliveries/dlv-000001", json={"state": "awaiting_association"}, headers=TOKEN).status_code == 200
    login(client, "bob")
    left = [f"batch-1/{READS[2]}", f"batch-1/{READS[3]}"]
    r = client.post("/deliveries/dlv-000001/confirm", json={"ignored": left, "libraries": [
        {"files": [f"batch-1/{READS[0]}", f"batch-1/{READS[1]}"], "lims_number": tubes["DNA"], "library_type": "ad-wes-tumor"}]})
    assert r.status_code == 200, r.get_json()
    t = worker.post("/api/tasks", headers=TOKEN, json={"kind": "files_not_kept", "subject": {"type": "delivery", "id": "dlv-000001"},
                                                        "dedupe_key": "files_not_kept:dlv-000001", "assignee_roles": ["admins"]})
    tid = t.get_json()["task_id"]
    page = client.get(f"/tasks/{tid}").get_data(as_text=True)
    assert 'class="qx"' in page and READS[2] in page and READS[0] not in page

    url = "/deliveries/dlv-000001/discard"
    assert client.post(url, json={"paths": left}).status_code == 400                          # no reason
    r = client.post(url, json={"paths": [f"batch-1/{READS[0]}"], "reason": "not ours"})       # a library's file
    assert r.status_code == 400 and "left out" in r.get_json()["problems"][0]
    assert worker.post(url, json={"paths": left, "reason": "x"}, headers=TOKEN).status_code in (302, 401, 403)

    r = client.post(url, json={"paths": left[:1], "reason": "vendor's control library, not ours"})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["left"] == left[1:] and r.get_json()["tasks_closed"] == []
    d = worker.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()
    by = {f["incoming_path"]: f for f in d["files"]}
    assert by[left[0]]["discarded_at"] and by[left[1]]["discarded_at"] is None and by[f"batch-1/{READS[0]}"]["discarded_at"] is None
    assert client.post(url, json={"paths": left[:1], "reason": "again"}).status_code == 400   # already discarded

    r = client.post(url, json={"paths": left[1:], "reason": "vendor's control library, not ours"})
    assert r.status_code == 200 and r.get_json()["tasks_closed"] == [tid]
    from datetime import datetime, timedelta, timezone
    after = datetime.fromisoformat(by[left[0]]["discard_after"].replace("Z", "+00:00"))
    assert timedelta(days=6, hours=23) < after - datetime.now(timezone.utc) <= timedelta(days=7)
    with app.app_context():
        db = get_db()
        rows = db.execute("SELECT * FROM audit_log WHERE table_name='delivery_file' AND action='discard'").fetchall()
        assert len(rows) == 2 and {x["username"] for x in rows} == {"bob"}

    queue = client.get("/queue/").get_data(as_text=True)                  # both listed, each with Keep
    assert "Scheduled for deletion" in queue and queue.count('class="qk qinline"') == 2
    r = client.post("/deliveries/dlv-000001/keep", json={"path": left[0]})  # the Queue's form: one path
    assert r.status_code == 200 and r.get_json()["left"] == left[:1], r.get_json()
    assert worker.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()["files"][2]["discarded_at"] is None
    assert client.post("/deliveries/dlv-000001/keep", json={"paths": left[:1]}).status_code == 400   # not discarded now

    with app.app_context():                     # an hour before the deadline it is too late to keep or reopen
        db = get_db()
        soon = (datetime.now(timezone.utc) + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.execute("UPDATE delivery_file SET discard_after=? WHERE incoming_path=?", (soon, left[1]))
        db.execute("UPDATE library SET submitted_at='2026-11-01T00:00:00Z' WHERE delivery_id=1")   # reopenable
        db.commit()
    r = client.post("/deliveries/dlv-000001/keep", json={"paths": left[1:]})
    assert r.status_code == 400 and "no longer be kept" in r.get_json()["problems"][0]
    assert "too late to keep" in client.get("/queue/").get_data(as_text=True)
    with app.app_context():
        db = get_db()
        with pytest.raises(A.Conflict, match="discarded"):
            A.reopen_delivery(db, 1, "admin", "wrong association")
        later = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.execute("UPDATE delivery_file SET discard_after=? WHERE incoming_path=?", (later, left[1]))
        A.reopen_delivery(db, 1, "admin", "wrong association")          # in its grace period: reopening keeps it
        db.commit()
        f = db.execute("SELECT * FROM delivery_file WHERE incoming_path=?", (left[1],)).fetchone()
        assert f["discarded_at"] is None and f["discard_after"] is None and f["ignored"] == 0
        assert db.execute("SELECT count(*) FROM audit_log WHERE table_name='delivery_file' AND action='keep'").fetchone()[0] == 2


def test_only_a_confirmed_delivery_has_files_to_discard(app, worker, client, tubes):
    worker.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN)
    worker.put("/api/deliveries/dlv-000001/files", json=files(READS[0]), headers=TOKEN)
    login(client, "bob")
    r = client.post("/deliveries/dlv-000001/discard", json={"paths": [f"batch-1/{READS[0]}"], "reason": "junk"})
    assert r.status_code == 409
