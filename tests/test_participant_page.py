"""The participant page: clinical details and HLA (recorded by a person, handed to the worker), the libraries, and
re-running QC on some of them."""
from conftest import login
from lims import automation as A
from lims import hla
from lims.db import get_db
from test_analysis import _qc_run
from test_automation_api import TOKEN, confirmed, post_qc, tubes, worker  # noqa: F401  (fixtures)


def _qc_done(app, worker, L):
    """wrk-000001 QC'd both libraries: the WES passed (eligible), the RNA failed (blocked)."""
    wes, rna = L["ad-wes-tumor"], L["ar-rna-tumor"]
    rid = _qc_run(worker, sorted([wes, rna]))
    for lid in (wes, rna):
        assert worker.patch(f"/api/libraries/{lid}", json={"state": "qc_running", "run_id": rid}, headers=TOKEN).status_code == 200
    with app.app_context():
        nums = {lib["library_id"]: lib["lims_number"] for lib in A.participant_libraries(get_db(), "P101")["libraries"]}
    post_qc(worker, nums[wes], wes, "pass", "PASS", run=rid)
    post_qc(worker, nums[rna], rna, "fail", "PASS", run=rid)
    assert worker.patch(f"/api/libraries/{wes}", json={"state": "eligible", "reason_code": "qc_pass"}, headers=TOKEN).status_code == 200
    assert worker.patch(f"/api/libraries/{rna}", json={"state": "blocked", "reason_code": "qc_fail"}, headers=TOKEN).status_code == 200
    worker.patch(f"/api/runs/{rid}", json={"state": "running", "batch_job_id": "igi-wrk-000001-1",
                                          "started": "2099-01-01T00:00:00Z"}, headers=TOKEN)
    assert worker.patch(f"/api/runs/{rid}", json={"state": "succeeded", "ended": "2099-01-01T01:00:00Z"},
                        headers=TOKEN).status_code == 200
    return wes, rna


def test_rerun_qc_on_the_blocked_libraries(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)                           # logs in bob, a writer
    wes, rna = _qc_done(app, worker, L)
    page = client.get("/participants/P101").get_data(as_text=True)
    assert "Re-run QC on the ticked rows" in page
    assert f'value="{rna}" checked' in page and f'value="{wes}" data-name' in page
    assert "<th>Data</th><th>Library</th>" in page and f"<code>lib-{wes:06d}</code>" in page and "L1<" not in page

    url = "/participants/P101/qc/rerun"
    assert client.post(url, json={}).status_code == 400                                  # a reason is required
    assert client.post(url, json={"reason_code": "R999"}).status_code == 400
    r = client.post(url, json={"reason": "x", "library_ids": [99999]})
    assert r.status_code == 400 and "lib-099999 is not a library of P101" in r.get_json()["problems"]
    assert client.post(url, json={"reason": "x", "library_ids": "nonsense"}).status_code == 400
    assert client.post("/participants/P999/qc/rerun", json={"reason": "x"}).status_code == 404

    r = client.post(url, json={"reason": "read-length check fixed"})                     # default: the blocked ones
    assert r.status_code == 200, r.get_json()
    run = r.get_json()
    assert run["state"] == "queued" and run["workflow"] == "qc" and run["input_library_ids"] == [rna]
    assert run["trigger"] == "manual" and run["fresh"] is True and run["attempt"] == 1 and run["supersedes"] is None
    assert run["idempotency_key"] == A.idempotency_key("qc", "1.0.0-dev", [rna], {"rerun": 2})
    libs = {l["library_id"]: l for l in worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()["libraries"]}
    assert libs[rna]["state"] == "confirmed" and libs[wes]["state"] == "eligible"
    with app.app_context():
        row = get_db().execute("SELECT reason FROM audit_log WHERE table_name='library' AND record_id=? "
                               "ORDER BY id DESC LIMIT 1", (str(rna),)).fetchone()
    assert row["reason"] == "QC re-run: read-length check fixed"

    # one QC run at a time; the page says so
    r = client.post(url, json={"reason": "again"})
    assert r.status_code == 409 and r.get_json()["existing_run_id"] == run["run_id"]
    assert "QC can be re-run once it ends" in client.get("/participants/P101").get_data(as_text=True)

    # it ends (cancelled); a person may also re-run a library that passed, by choosing it
    assert client.post(f"/runs/{run['run_id']}/cancel", json={}).status_code == 200
    worker.patch(f"/api/runs/{run['run_id']}", json={"state": "running", "batch_job_id": "igi-wrk-000002-1",
                                                      "started": "2099-01-01T02:00:00Z"}, headers=TOKEN)
    worker.patch(f"/api/runs/{run['run_id']}", json={"state": "failed", "ended": "2099-01-01T02:10:00Z",
                                                      "detail_code": "cancelled"}, headers=TOKEN)
    r = client.post(url, json={"reason": "check both", "library_ids": [wes]})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["input_library_ids"] == sorted([wes, rna])                       # the waiting one goes too

    login(client, "vic")                                                                  # a viewer cannot
    assert "Re-run QC" not in client.get("/participants/P101").get_data(as_text=True)
    assert client.post(url, json={"reason": "x"}).status_code in (302, 403)


def test_normalize_class_ii():
    got, notes = hla.normalize_class_ii("DQB1*06:02:01, drb1*15:01 HLA-DRB1*04:01")
    assert got == ["HLA-DRB1*04:01", "HLA-DRB1*15:01", "HLA-DQB1*06:02"] and len(notes) == 1
    assert hla.normalize_class_ii("") == ([], [])
    for bad, msg in (("A*02:01", "not a class II"), ("DRB1*01:01 DRB1*03:01 DRB1*04:01", "at most two"),
                     ("DQB1*05:01N", "null allele")):
        try:
            hla.normalize_class_ii(bad)
            raise AssertionError(bad)
        except ValueError as e:
            assert msg in str(e)


def test_clinical_details_and_class_ii_reach_the_worker(app, worker, client, tubes):
    confirmed(worker, client, tubes)
    page = client.get("/participants/P101").get_data(as_text=True)
    assert "Record clinical details" in page and "not recorded" in page
    p = worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()
    assert (p["sex"], p["tumor_type"], p["oncotree_code"], p["hla_class_ii_alleles"]) == (None, None, None, None)

    r = client.post("/participants/P101/clinical", data={"sex": "male"}, follow_redirects=True)
    assert "say where the recorded sex comes from" in r.get_data(as_text=True)
    r = client.post("/participants/P101/clinical", data={"sex": "other"}, follow_redirects=True)
    assert "sex must be female, male or unknown" in r.get_data(as_text=True)
    r = client.post("/participants/P101/clinical", data={"oncotree_code": "lung adeno"}, follow_redirects=True)
    assert "OncoTree code" in r.get_data(as_text=True)
    r = client.post("/participants/P101/clinical", data={"sex": "Male", "sex_source": "clinical record",
                                                         "tumor_type": "lung adenocarcinoma", "oncotree_code": "luad"},
                    follow_redirects=True)
    page = r.get_data(as_text=True)
    assert "Clinical details saved" in page and "<code>LUAD</code>" in page and "(clinical record)" in page
    p = worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()
    assert (p["sex"], p["tumor_type"], p["oncotree_code"]) == ("male", "lung adenocarcinoma", "LUAD")
    with app.app_context():
        row = get_db().execute("SELECT after_json FROM audit_log WHERE table_name='participant' AND record_id='P101' "
                               "ORDER BY id DESC LIMIT 1").fetchone()
    assert '"sex": "male"' in row["after_json"]
    # unknown needs no source, and drops the old one
    client.post("/participants/P101/clinical", data={"sex": "unknown", "sex_source": "x"})
    with app.app_context():
        row = get_db().execute("SELECT sex, sex_source FROM participant WHERE participant_id='P101'").fetchone()
    assert (row["sex"], row["sex_source"]) == ("unknown", None)

    six = "A*02:01, A*24:02, B*07:02, B*44:02, C*05:01, C*07:02"
    r = client.post("/participants/P101/hla", data={"alleles": "", "alleles_ii": "DRB1*15:01", "source": "lab"},
                    follow_redirects=True)
    assert "give the class I alleles too" in r.get_data(as_text=True)
    r = client.post("/participants/P101/hla", data={"alleles": six, "alleles_ii": "DRB1*15:01 DQB1*06:02",
                                                    "source": "clinical HLA lab"}, follow_redirects=True)
    page = r.get_data(as_text=True)
    assert "HLA alleles saved" in page and "<code>HLA-DQB1*06:02</code>" in page
    p = worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()
    assert p["hla_class_ii_alleles"] == ["HLA-DRB1*15:01", "HLA-DQB1*06:02"] and len(p["hla_alleles"]) == 6

    login(client, "vic")
    assert "Record clinical details" not in client.get("/participants/P101").get_data(as_text=True)
    assert client.post("/participants/P101/clinical", data={"sex": "female"}).status_code in (302, 403)


def test_start_a_workflow_on_the_libraries_it_requires(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)
    wes, rna = _qc_done(app, worker, L)
    page = client.get("/participants/P101").get_data(as_text=True)
    assert "Start a workflow" in page
    assert "needs an eligible library of each of: nd-wes-normal; ar-rna-tumor" in page          # immunonx
    assert "Start immunonx" not in page and "Start rna_quant" not in page                      # RNA is blocked
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "immunonx", "reason": "try"})
    assert r.status_code == 400 and "nd-wes-normal" in r.get_json()["problems"][0]

    # the RNA admitted: rna_quant takes the RNA only, not the eligible WES
    assert client.post(f"/libraries/{rna}/bypass", json={"gate": "qc_status", "reason": "fine for a test"}).status_code == 200
    page = client.get("/participants/P101").get_data(as_text=True)
    assert f'data-workflow="rna_quant" data-group="T0" data-libs="{rna}"' in page
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "rna_quant", "reason": "x",
                                          "library_ids": [wes, rna]})
    assert r.status_code == 400 and "does not take" in r.get_json()["problems"][0]
    assert "Why it runs again" not in page                                                       # a first run
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "rna_quant", "library_ids": [rna]})
    assert r.status_code == 200 and r.get_json()["input_library_ids"] == [rna] and r.get_json()["trigger"] == "manual"
    page = client.get("/participants/P101").get_data(as_text=True)
    assert "Run rna_quant again" in page and "Why it runs again" in page and "Workflow or QC thresholds updated" in page
    assert '<select name="reason_code" required aria-label="Why QC runs again">' in page
    with app.app_context():
        assert [w["workflow"] for w in A.launchable(get_db(), "P101")] == ["lens", "rna_quant", "immunonx"]


def test_participants_have_their_own_tab(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)
    _qc_done(app, worker, L)
    client.post("/participants/P101/clinical", data={"sex": "female", "sex_source": "clinical record",
                                                     "tumor_type": "melanoma", "oncotree_code": "SKCM"})
    page = client.get("/participants/").get_data(as_text=True)
    assert "<h1>Participants</h1>" in page and 'href="/participants/P101"' in page
    assert "<td>female</td>" in page and "<code>SKCM</code>" in page and '<span class="pl st-blocked">1</span>' in page
    nav = client.get("/browse").get_data(as_text=True)
    assert '<a href="/participants/">Participants</a>' in nav and "<h1>Samples</h1>" in nav
    assert "All participants (table)" not in nav
    assert "participant page" in client.get("/browse?participant=P101").get_data(as_text=True)

