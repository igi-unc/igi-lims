"""Analysis groups (LENS's Group): one per collection with tumor libraries by default, every normal in each; workflows
run per group; rule workflows start by themselves once a group is ready, waiting for HLA alleles unless a person lets
a workflow that types HLA itself go without."""
from conftest import add_tubes, derive, login, new_collection, sid
from lims import automation as A
from lims import groups as G
from lims.db import get_db
from test_automation_api import TOKEN, tubes, worker  # noqa: F401  (fixtures)


def _libs(app, alice, tubes):
    """P101: T0 = the 2026-09-29 tumor collection (WES + RNA), T1 = a 2026-11-02 tumor collection (WES), one normal WES.
    All eligible. Returns {name: library id}."""
    cid = new_collection(alice, received_date="2026-11-02")
    add_tubes(alice, cid, created_datetime="2026-11-02T10:00")
    derive(alice, sid("PF", "PFM", "CPU", 1, received="26NOV02", processed="26NOV02"), fraction="TUM", material="DNA",
           created_datetime="2026-11-02T11:00")
    with app.app_context():
        conn = get_db()
        dna2 = conn.execute("SELECT serial FROM sample WHERE collection_id=? AND material_code='DNA'", (cid,)).fetchone()["serial"]
        out = {}
        for name, tube, lt in (("wes0", tubes["DNA"], "ad-wes-tumor"), ("rna0", tubes["RNA"], "ar-rna-tumor"),
                               ("normal", tubes["N-DNA"], "nd-wes-normal"), ("wes1", f"{dna2:06d}", "ad-wes-tumor")):
            [lib] = A.submit_libraries(conn, "bob", "HTSF", [{"lims_number": tube, "library_type": lt}])
            lid = lib["library_id"]
            conn.execute("UPDATE library SET state='eligible' WHERE id=?", (lid,))
            out[name] = lid
        conn.commit()
    return out


def _plan(plans, group, wf="lens"):
    return next(p for p in plans if p["group"] == group and p["workflow"] == wf)


def test_default_groups_plans_and_hla(app, worker, client, tubes):
    alice = client
    login(alice, "alice")
    L = _libs(app, alice, tubes)
    plans = worker.get("/api/automation/plans", headers=TOKEN).get_json()["plans"]
    with app.app_context():
        gs = {g["name"]: {x["library_id"] for x in g["libraries"]} for g in G.groups(get_db(), "P101")}
    assert gs == {"T0": {L["wes0"], L["rna0"], L["normal"]}, "T1": {L["wes1"], L["normal"]}}
    t0, t1 = _plan(plans, "T0"), _plan(plans, "T1")
    assert t0["waiting"] == ["hla_alleles"] and not t0["ready"] and set(t0["input_library_ids"]) == {L["wes0"], L["rna0"], L["normal"]}
    assert t1["waiting"] == ["libraries", "hla_alleles"] and "ar-rna-tumor" in t1["why"]
    assert _plan(plans, "T0", "rna_quant")["ready"]                  # no HLA needed

    # LENS types HLA itself: a person lets it go without recorded alleles (a launch-conditions bypass)
    login(client, "bob")
    r = client.post("/participants/P101/hla/workflow-types", json={"workflow": "rna_quant", "reason": "x"})
    assert r.status_code == 400 and "does not wait" in r.get_json()["problems"][0]
    assert client.post("/participants/P101/hla/workflow-types", json={"workflow": "lens"}).status_code == 400
    with app.app_context():
        A.open_task(get_db(), {"kind": "hla_alleles_needed", "subject": {"type": "participant", "id": "P101"},
                               "dedupe_key": "hla_alleles_needed:p101", "assignee_roles": ["confirmers"]}, A.WORKER)
        get_db().commit()
    page = client.get("/queue/").get_data(as_text=True)
    assert "Let the workflow type HLA itself" in page and "Record HLA alleles" in page
    r = client.post("/participants/P101/hla/workflow-types", json={"workflow": "lens", "reason_code": "R006"})
    assert r.status_code == 200, r.get_json()
    t0 = _plan(worker.get("/api/automation/plans", headers=TOKEN).get_json()["plans"], "T0")
    assert t0["ready"] and t0["waiting"] == [] and len(t0["bypass_ids"]) == 1
    with app.app_context():                                         # nothing else waits for alleles: the task closed
        assert get_db().execute("SELECT state FROM task WHERE dedupe_key='hla_alleles_needed:p101'").fetchone()[0] == "closed"

    # the worker's automatic run of T0 carries the group; a group's inputs must be its own
    params = {"group": "T0"}
    ids = sorted(t0["input_library_ids"])
    body = {"workflow": "lens", "version": "2.0.0-dev", "runner": "raft", "participant": "P101", "input_library_ids": ids,
            "idempotency_key": A.idempotency_key("lens", "2.0.0-dev", ids, params), "params": params,
            "bypass_ids": t0["bypass_ids"]}
    bad = dict(body, params={"group": "T1"}, idempotency_key=A.idempotency_key("lens", "2.0.0-dev", ids, {"group": "T1"}))
    r = worker.post("/api/runs", json=bad, headers=TOKEN)
    assert r.status_code == 400 and "not in group T1" in " ".join(r.get_json()["problems"])
    r = worker.post("/api/runs", json=body, headers=TOKEN)
    assert r.status_code == 201, r.get_json()
    assert r.get_json()["group"] == "T0" and r.get_json()["trigger"] == "auto"
    assert _plan(worker.get("/api/automation/plans", headers=TOKEN).get_json()["plans"], "T0")["waiting"] == ["in_flight"]

    # a person starts a workflow for one group; with two groups they must say which
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "rna_quant"})
    assert r.status_code == 400 and "choose one" in r.get_json()["problems"][0]
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "rna_quant", "group": "T0"})
    assert r.status_code == 200 and r.get_json()["group"] == "T0" and r.get_json()["input_library_ids"] == [L["rna0"]]

    page = client.get("/participants/P101").get_data(as_text=True)
    assert 'id="groups"' in page and "types HLA itself" in page and 'data-group="T1"' in page


def test_people_rename_regroup_add_and_remove_groups(app, client, tubes):
    login(client, "alice")
    L = _libs(app, client, tubes)
    with app.app_context():
        conn = get_db()
        gs = {g["name"]: g for g in G.sync(conn, "P101")}
        conn.commit()
    t1 = gs["T1"]["group_id"]
    login(client, "bob")
    assert client.post(f"/participants/P101/groups/{t1}", json={"name": "T0"}).status_code == 400     # taken
    assert client.post(f"/participants/P101/groups/{t1}", json={"name": "bad name!"}).status_code == 400
    assert client.post(f"/participants/P101/groups/{t1}", json={"name": "relapse"}).status_code == 200
    # choosing the libraries hands the group to people: new data no longer changes it
    r = client.post(f"/participants/P101/groups/{t1}", json={"library_ids": [L["wes1"], L["normal"], L["rna0"]]})
    assert r.status_code == 200
    r = client.post("/participants/P101/groups", json={"name": "post-tx", "library_ids": [L["wes0"], L["normal"]]})
    assert r.status_code == 200, r.get_json()
    assert client.post("/participants/P101/groups", json={"name": "x", "library_ids": [99999]}).status_code == 400
    with app.app_context():
        conn = get_db()
        gs = {g["name"]: g for g in G.sync(conn, "P101")}
    assert set(gs) == {"T0", "relapse", "post-tx"} and not gs["relapse"]["managed"] and gs["T0"]["managed"]
    assert {x["library_id"] for x in gs["relapse"]["libraries"]} == {L["wes1"], L["normal"], L["rna0"]}
    assert client.post(f"/participants/P101/groups/{gs['T0']['group_id']}/remove", json={}).status_code == 200
    with app.app_context():
        conn = get_db()
        names = {g["name"] for g in G.sync(conn, "P101")}               # a removed default group is not made again
    assert names == {"relapse", "post-tx"}


def test_blocked_libraries_can_rerun_qc_from_the_queue(app, worker, client, tubes):
    from test_participant_page import _qc_done
    from test_automation_api import confirmed
    L = confirmed(worker, client, tubes)
    login(client, "bob")
    _qc_done(app, worker, L)
    page = client.get("/queue/").get_data(as_text=True)
    assert "Re-run QC" in page and 'list="run-reasons"' in page
    r = client.post("/participants/P101/qc/rerun", json={"library_ids": str(L["ar-rna-tumor"]),
                                                          "reason": "Workflow or QC thresholds updated"})
    assert r.status_code == 200, r.get_json()


def test_the_analysis_page_lists_what_is_ready(app, client, tubes):
    login(client, "alice")
    _libs(app, client, tubes)
    page = client.get("/analysis/").get_data(as_text=True)
    assert 'id="ready"' in page and "waiting for HLA alleles" in page and "rna_quant" in page
