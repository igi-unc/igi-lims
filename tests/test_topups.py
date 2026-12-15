"""Top-ups: a library sequenced again. The new data gets its own output ID but stays the same library (its LIB record
and type); depth is judged on the library's data together, and workflows take all of it."""
from conftest import login
from lims import automation as A
from lims.db import get_db
from test_automation_api import TOKEN, confirmed, files, tubes, worker  # noqa: F401  (fixtures)


def _qc(w, lims_number, library_id, depth, need="10,000,000", run="wrk-000001"):
    status = "PASS" if int(depth.replace(",", "")) >= int(need.replace(",", "")) else "FAIL"
    body = {"workflow_id": "qc", "workflow_run_id": run, "instance": "igi",
            "results": [{"library": f"L{library_id}", "qc_status": status.lower(),
                         "checks": [{"check": "identity.same_person", "status": "PASS"},
                                    {"check": "reads.depth", "status": status, "observed": f"{depth} reads",
                                     "expected": f">= {need}"}]}]}
    r = w.post(f"/api/samples/{lims_number}/qc", json=body, headers=TOKEN)
    assert r.status_code in (200, 201), r.get_json()


def _judge(w, lid, run):
    assert w.patch(f"/api/libraries/{lid}", json={"state": "qc_running", "run_id": run}, headers=TOKEN).status_code == 200
    r = w.patch(f"/api/libraries/{lid}", json={"state": "eligible", "run_id": run, "reason_code": "qc_pass"}, headers=TOKEN)
    if r.status_code == 409:
        r = w.patch(f"/api/libraries/{lid}", json={"state": "blocked", "run_id": run, "reason_code": "qc_fail"}, headers=TOKEN)
    assert r.status_code == 200, r.get_json()
    return r.get_json()["state"]


def _lib(w, lid):
    return next(x for x in w.get("/api/participants/P101/libraries", headers=TOKEN).get_json()["libraries"]
                if x["library_id"] == lid)


def _second_delivery(w, names):
    assert w.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-2"}, headers=TOKEN).status_code == 201
    body = files(*names, state="promoted")
    for f in body["files"]:
        f["incoming_path"] = f["incoming_path"].replace("batch-1/", "batch-2/")
        f["data_uri"] = f["data_uri"].replace("batch-1/", "batch-2/")
    w.put("/api/deliveries/dlv-000002/files", json=body, headers=TOKEN)
    assert w.patch("/api/deliveries/dlv-000002", json={"state": "awaiting_association"}, headers=TOKEN).status_code == 200


def test_unplanned_topup_adds_depth_to_its_library(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)
    wes = L["ad-wes-tumor"]
    first = _lib(worker, wes)
    _qc(worker, first["lims_number"], wes, "4,000,000")
    assert _judge(worker, wes, "wrk-000001") == "blocked"           # too shallow alone

    # the facility sequenced it again: files carry SQ00012, whose data already arrived -> the worker proposes a top-up
    names = ["SQ00012_S1_L002_R1_001.fastq.gz", "SQ00012_S1_L002_R2_001.fastq.gz"]
    _second_delivery(worker, names)
    bad = worker.put("/api/deliveries/dlv-000002/proposals", headers=TOKEN, json={"proposals": [
        {"files": [f"batch-2/{n}" for n in names], "lims_number": None, "library_type": None, "evidence": "output_id",
         "topup_of": 999}]})
    assert bad.status_code == 400
    r = worker.put("/api/deliveries/dlv-000002/proposals", headers=TOKEN, json={"proposals": [
        {"files": [f"batch-2/{n}" for n in names], "lims_number": None, "library_type": None, "evidence": "output_id",
         "topup_of": wes}]})
    assert r.status_code == 200, r.get_json()
    prop = r.get_json()["libraries"][0]
    assert prop["topup_of"] == wes and prop["library"] == first["library"] and prop["library_type"] == "ad-wes-tumor"

    # the Queue offers it as a top-up
    login(client, "bob")
    page = client.get("/queue/").get_data(as_text=True)
    assert f"top-up of {first['library']}" in page and f"topup:{wes}" in page

    r = client.post("/deliveries/dlv-000002/confirm", json={"libraries": [
        {"library_id": prop["library_id"], "files": [f"batch-2/{n}" for n in names]}]})
    assert r.status_code == 200, r.get_json()
    top = _lib(worker, prop["library_id"])
    assert top["state"] == "confirmed" and top["output_id"] not in (None, "SQ00012") and top["topup_of"] == wes
    assert top["library"] == first["library"] and top["lims_number"] == first["lims_number"]
    with app.app_context():
        conn = get_db()
        assert conn.execute("SELECT count(*) FROM task WHERE kind='duplicate_library_type'").fetchone()[0] == 0
        assert conn.execute("SELECT count(DISTINCT sample_id) FROM library WHERE id IN (?,?)", (wes, top["library_id"])).fetchone()[0] == 1

    # 4M + 7M >= 10M: the top-up passes on the library's total, and its first data with it
    _qc(worker, top["lims_number"], top["library_id"], "7,000,000", run="wrk-000002")
    assert _judge(worker, top["library_id"], "wrk-000002") == "eligible"
    again = _lib(worker, wes)
    assert again["state"] == "eligible" and again["qc"]["status"] == "fail"           # the recorded result is unchanged
    assert again["library_qc"]["status"] == "pass" and "11,000,000" in again["library_qc"]["note"]

    # a workflow takes both data of the library, and they do not count as two libraries of one type
    with app.app_context():
        item = next(x for x in A.launchable(get_db(), "P101") if x["workflow"] == "lens")
    assert not item["why"] or "one library per type" not in item["why"]
    got = {x["library_id"] for x in item["libraries"]}
    assert {wes, top["library_id"]} <= got

    page = client.get("/participants/P101").get_data(as_text=True)
    assert page.count(first["library"]) >= 2 and "top-up" in page


def test_planned_topup_is_submitted_against_a_library(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)
    wes = L["ad-wes-tumor"]
    login(client, "bob")
    r = client.post("/submissions", json={"facility": "HTSF", "libraries": [{"topup_of": "SQ00099"}]})
    assert r.status_code == 400 and "names no library" in " ".join(r.get_json()["problems"])
    r = client.post("/submissions", json={"facility": "HTSF", "libraries": [{"topup_of": "SQ00012", "lims_number": "1"}]})
    assert r.status_code == 400 and "names only topup_of" in " ".join(r.get_json()["problems"])
    r = client.post("/submissions", json={"facility": "HTSF", "submission": "HTSF-26-0700",
                                          "libraries": [{"topup_of": "SQ00012"}]})
    assert r.status_code == 200, r.get_json()
    (sub,) = r.get_json()["libraries"]
    assert sub["state"] == "submitted" and sub["topup_of"] == wes and sub["library_type"] == "ad-wes-tumor"
    assert sub["output_id"] != "SQ00012" and sub["library"] == A.fmt("lib", wes)
    with app.app_context():                                         # a facility-made library: no tube changes hands
        assert get_db().execute("SELECT count(*) FROM custody_event WHERE purpose='SEQ'").fetchone()[0] == 0
