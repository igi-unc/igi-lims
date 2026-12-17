"""Run page with the run's manifest, and a participant's HLA alleles (recorded by a person, handed to the worker)."""
import pytest

from conftest import login
from lims import hla
from lims.db import get_db
from test_analysis import _qc_run
from test_automation_api import TOKEN, confirmed, tubes, worker  # noqa: F401  (fixtures)

MANIFEST = ("Patient_Name\tDataset\tRun_Name\tFile_Prefix\tSequencing_Method\tNormal\tGroup\tPlatform\tRead_Type\t"
            "Sample_Type\tAlleles\n"
            "P101\tIGI\tar-rna-tumor\tSQ00012_S1\tRNA-Seq\tFALSE\tT0\tIllumina\tshort-read\ttumor\t"
            "HLA-A*02:01,HLA-A*24:02,HLA-B*07:02,HLA-B*44:02,HLA-C*05:01,HLA-C*07:02\n")


def test_normalize_hla():
    with pytest.raises(ValueError, match="C0702"):
        hla.normalize("A*24:02, A*02:01, B*44:02, B*07:02, C0702, C*05:01")
    got, notes = hla.normalize("A*24:02, hla-a*02:01:01  B*44:02;B*07:02 HLA-C07:02 C*05:01")
    assert got == ["HLA-A*02:01", "HLA-A*24:02", "HLA-B*07:02", "HLA-B*44:02", "HLA-C*05:01", "HLA-C*07:02"]
    assert notes == ["hla-a*02:01:01 was shortened to HLA-A*02:01: the binding predictors use two fields"]
    assert hla.normalize("A*02:01 A*02:01 B*07:02 B*07:02 C*07:02 C*07:02")[0][0:2] == ["HLA-A*02:01", "HLA-A*02:01"]
    with pytest.raises(ValueError, match="exactly two HLA-B"):
        hla.normalize("A*02:01 A*02:01 B*07:02 C*07:02 C*07:02")
    with pytest.raises(ValueError, match="null allele"):
        hla.normalize("A*02:01 A*01:11N B*07:02 B*07:02 C*07:02 C*07:02")
    with pytest.raises(ValueError, match="DRB1"):
        hla.normalize("DRB1*15:01")
    assert hla.normalize("  ") == ([], [])


def test_hla_recorded_by_a_person_reaches_the_worker(app, worker, client, tubes):
    confirmed(worker, client, tubes)                               # logs in a writer and makes P101's libraries
    page = client.get("/participants/P101").get_data(as_text=True)
    assert "None recorded. LENS types HLA from the reads." in page and "Record HLA alleles" in page
    assert worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()["hla_alleles"] is None
    six = "A*02:01, A*24:02, B*07:02, B*44:02, C*05:01, C*07:02"
    r = client.post("/participants/P101/hla", data={"alleles": six, "source": ""}, follow_redirects=True)
    assert "say where the typing comes from" in r.get_data(as_text=True)
    r = client.post("/participants/P101/hla", data={"alleles": "A*02:01", "source": "clinical report"}, follow_redirects=True)
    assert "exactly two HLA-A" in r.get_data(as_text=True)
    r = client.post("/participants/P101/hla", data={"alleles": six, "source": "clinical HLA lab, 2026-11-02"},
                    follow_redirects=True)
    page = r.get_data(as_text=True)
    assert "HLA alleles saved" in page and "<code>HLA-B*44:02</code>" in page and "clinical HLA lab, 2026-11-02" in page
    got = worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()["hla_alleles"]
    assert got == ["HLA-A*02:01", "HLA-A*24:02", "HLA-B*07:02", "HLA-B*44:02", "HLA-C*05:01", "HLA-C*07:02"]
    with app.app_context():
        row = get_db().execute("SELECT before_json, after_json FROM audit_log WHERE table_name='participant' "
                               "AND record_id='P101' ORDER BY id DESC LIMIT 1").fetchone()
        assert "HLA-C*07:02" in row["after_json"]
    r = client.post("/participants/P101/hla", data={"alleles": "", "source": ""}, follow_redirects=True)
    assert "HLA alleles cleared" in r.get_data(as_text=True)
    assert worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()["hla_alleles"] is None
    login(client, "vic")                                           # a viewer sees them but cannot change them
    assert "Record HLA alleles" not in client.get("/participants/P101").get_data(as_text=True)
    assert client.post("/participants/P101/hla", data={"alleles": six, "source": "x"}).status_code in (302, 403)


def test_run_page_shows_the_manifest(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)
    rid = _qc_run(worker, sorted(L.values()))
    page = client.get(f"/analysis/runs/{rid}").get_data(as_text=True)
    assert "Recorded when the run starts." in page
    assert worker.patch(f"/api/runs/{rid}", json={"manifest": "no tabs here"}, headers=TOKEN).status_code == 400
    r = worker.patch(f"/api/runs/{rid}", json={"manifest": MANIFEST, "state": "running", "batch_job_id": "igi-x-1",
                                               "results_uri": f"gs://example-igi-results/P101/qc/{rid}/",
                                               "started": "2026-12-11T12:00:00Z"}, headers=TOKEN)
    assert r.status_code == 200 and r.get_json()["state"] == "running"
    assert worker.patch(f"/api/runs/{rid}", json={"manifest": MANIFEST}, headers=TOKEN).status_code == 200   # repeat
    assert worker.patch(f"/api/runs/{rid}", json={"manifest": MANIFEST + "x\ty\n"}, headers=TOKEN).status_code == 409
    page = client.get(f"/analysis/runs/{rid}").get_data(as_text=True)
    assert "<th>Alleles</th>" in page and "<td>SQ00012_S1</td>" in page and "HLA-C*07:02</td>" in page
    assert f"storage/browser/example-igi-results/P101/qc/{rid}/_run/logs/" in page
    assert f'href="/analysis/runs/{rid}"' in client.get("/analysis/").get_data(as_text=True)
    assert f'href="/analysis/runs/{rid}"' in client.get("/participants/P101").get_data(as_text=True)
    assert client.get("/analysis/runs/wrk-999999").status_code == 404
    assert client.get("/analysis/runs/nonsense").status_code == 404


def test_reset_delivery_takes_test_data_back_out(app, worker, client, tubes, monkeypatch):
    L = confirmed(worker, client, tubes)
    wes, rna = L["ad-wes-tumor"], L["ar-rna-tumor"]
    with app.app_context():                     # make RNA a submitted library (as the synthetic P105 ones are)
        db = get_db()
        db.execute("UPDATE library SET submitted_at='2026-11-01T00:00:00Z', submitted_by='bob', facility='HTSF', "
                   "output_id='SQ00042' WHERE id=?", (rna,))
        db.commit()
    rid = _qc_run(worker, sorted([wes, rna]))
    worker.patch(f"/api/runs/{rid}", json={"state": "running", "started": "2026-12-11T12:00:00Z"}, headers=TOKEN)
    worker.patch(f"/api/runs/{rid}", json={"state": "failed", "ended": "2026-12-11T12:10:00Z",
                                           "detail_code": "engine_failed"}, headers=TOKEN)
    retry = client.post(f"/runs/{rid}/retry", json={})
    assert retry.status_code == 200
    num = {x["library_id"]: x["lims_number"] for x in
           worker.get("/api/participants/P101/libraries", headers=TOKEN).get_json()["libraries"]}
    from test_automation_api import post_qc
    post_qc(worker, num[rna], rna, "fail", "PASS", run=retry.get_json()["run_id"])
    worker.post("/api/tasks", json={"kind": "library_blocked", "subject": {"type": "library", "id": rna},
                                    "dedupe_key": f"blocked:{rna}", "assignee_roles": ["admins"]}, headers=TOKEN)
    cli = app.test_cli_runner()

    def run_cli(args):
        with app.app_context():
            return cli.invoke(args=args)
    out = run_cli(["reset-delivery", "dlv-000001", "--reason", "replace the 2M test reads"])
    assert out.exit_code != 0 and "LIMS_ALLOW_DATA_RESET" in out.output
    monkeypatch.setenv("LIMS_ALLOW_DATA_RESET", "1")
    out = run_cli(["reset-delivery", "dlv-000001", "--reason", "replace the 2M test reads"])
    assert out.exit_code == 0, out.output
    import json as _json
    got = _json.loads(out.output.strip().splitlines()[-1])
    assert got["runs"] == 2 and got["libraries_reset"] == 1 and got["libraries_deleted"] == 1 and got["qc_results"] == 1
    with app.app_context():
        db = get_db()
        lib = db.execute("SELECT * FROM library WHERE id=?", (rna,)).fetchone()
        assert (lib["state"], lib["delivery_id"], lib["output_id"], lib["confirmed_by"]) == ("submitted", None, "SQ00042", None)
        assert db.execute("SELECT 1 FROM library WHERE id=?", (wes,)).fetchone() is None
        for t in ("delivery", "delivery_file", "workflow_run", "workflow_run_input", "seq_qc"):
            assert db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0, t
        assert db.execute("SELECT count(*) FROM data_file WHERE library_id IS NOT NULL").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM task WHERE subject_type IN ('library','run','delivery')").fetchone()[0] == 0
        a = db.execute("SELECT * FROM audit_log WHERE table_name='delivery' AND record_id='dlv-000001' AND action='delete'").fetchone()
        assert a is not None and "replace the 2M test reads" in a["reason"]
        assert db.execute("SELECT count(*) FROM audit_log WHERE table_name='workflow_run'").fetchone()[0] > 0   # kept
    assert worker.get("/api/deliveries/dlv-000001", headers=TOKEN).status_code == 404
    assert run_cli(["reset-delivery", "dlv-000001", "--reason", "again"]).exit_code != 0


def test_reopen_delivery_undoes_a_wrong_confirmation(app, worker, client, tubes, monkeypatch):
    L = confirmed(worker, client, tubes)
    wes, rna = L["ad-wes-tumor"], L["ar-rna-tumor"]
    cli = app.test_cli_runner()

    def run_cli(args):
        with app.app_context():
            return cli.invoke(args=args)
    monkeypatch.setenv("LIMS_ALLOW_DATA_RESET", "1")
    out = run_cli(["reopen-delivery", "dlv-000001", "--reason", "files under the wrong library"])
    assert out.exit_code != 0 and "created libraries" in out.output      # their LIB records would be left behind
    with app.app_context():                     # both submitted, as the synthetic P105 libraries are
        db = get_db()
        db.execute("UPDATE library SET submitted_at='2026-11-01T00:00:00Z', submitted_by='bob', facility='HTSF' "
                   "WHERE id IN (?,?)", (wes, rna))
        db.commit()
    rid = _qc_run(worker, sorted([wes, rna]))
    worker.patch(f"/api/runs/{rid}", json={"state": "running", "started": "2026-12-11T12:00:00Z"}, headers=TOKEN)
    out = run_cli(["reopen-delivery", "dlv-000001", "--reason", "files under the wrong library"])
    assert out.exit_code == 0, out.output
    import json as _json
    got = _json.loads(out.output.strip().splitlines()[-1])
    assert got["runs"] == 1 and got["libraries_reset"] == 2 and got["data_files"] == 4
    d = worker.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()
    assert d["state"] == "receiving" and all(f["state"] == "promoted" and f["library_id"] is None for f in d["files"])
    with app.app_context():
        db = get_db()
        assert {r["state"] for r in db.execute("SELECT state FROM library WHERE id IN (?,?)", (wes, rna))} == {"submitted"}
        assert db.execute("SELECT count(*) FROM workflow_run").fetchone()[0] == 0
        a = db.execute("SELECT * FROM audit_log WHERE record_id='dlv-000001' AND action='reopen'").fetchone()
        assert a is not None and a["reason"] == "files under the wrong library"
    # the worker's next pass proposes again; then the delivery can be confirmed again
    assert worker.patch("/api/deliveries/dlv-000001", json={"state": "awaiting_association"}, headers=TOKEN).status_code == 200
    assert run_cli(["reopen-delivery", "dlv-000001", "--reason", "again"]).exit_code != 0   # not confirmed now


def test_run_page_shows_the_live_output(app, worker, client, tubes, tmp_path):
    import json
    L = confirmed(worker, client, tubes)
    rid = _qc_run(worker, sorted(L.values()))
    worker.patch(f"/api/runs/{rid}", json={"state": "running", "batch_job_id": "igi-x-1", "started": "2026-12-11T12:00:00Z",
                                           "results_uri": f"gs://example-igi-results/P101/qc/{rid}/"}, headers=TOKEN)
    assert 'id="live"' not in client.get(f"/analysis/runs/{rid}").get_data(as_text=True)      # RUN_FILES unset
    app.config["RUN_FILES"] = str(tmp_path)
    try:
        assert 'id="live"' in client.get(f"/analysis/runs/{rid}").get_data(as_text=True)
        d = client.get(f"/analysis/runs/{rid}/live.json").get_json()
        assert d["state"] == "running" and d["live"] is None and d["error"] is None             # not written yet
        live = {"schema_version": 1, "run_id": rid, "updated": "2026-12-11T12:05:00Z", "console_lines": 2,
                "console": ["executor >  google-batch (1)", "[ab/123456] process > qc (SQ00001) [  0%] 0 of 1"],
                "tasks": [{"name": "qc (SQ00001)", "status": "COMPLETED", "exit": "0"}], "task_counts": {"COMPLETED": 1}}
        f = tmp_path / "example-igi-results" / "P101" / "qc" / rid / "_run" / "live.json"
        f.parent.mkdir(parents=True)
        f.write_text(json.dumps(live))
        d = client.get(f"/analysis/runs/{rid}/live.json").get_json()
        assert d["live"] == live
        login(client, "vic")                                       # viewers may watch
        assert client.get(f"/analysis/runs/{rid}/live.json").get_json()["live"]["console_lines"] == 2
        assert client.get("/analysis/runs/wrk-999999/live.json").status_code == 404
        assert app.test_client().get(f"/analysis/runs/{rid}/live.json").status_code in (302, 401)
    finally:
        app.config["RUN_FILES"] = None


def test_run_page_cancels_and_retries(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)                           # logs in a writer
    rid = _qc_run(worker, sorted(L.values()))
    page = client.get(f"/analysis/runs/{rid}").get_data(as_text=True)
    assert "Cancel workflow run" in page and "Retry (same workflow run)" not in page
    assert client.post(f"/runs/{rid}/cancel", json={"reason": "new quick-qc commit"}).status_code == 200
    page = client.get(f"/analysis/runs/{rid}").get_data(as_text=True)
    assert "cancel requested" in page and "Cancel workflow run" not in page
    assert worker.patch(f"/api/runs/{rid}", json={"state": "running", "batch_job_id": "igi-x-1"},
                        headers=TOKEN).status_code == 200
    assert worker.patch(f"/api/runs/{rid}", json={"state": "cancelled"}, headers=TOKEN).status_code == 200
    page = client.get(f"/analysis/runs/{rid}").get_data(as_text=True)
    assert "Retry (same workflow run)" in page and "Cancel workflow run" not in page
    r = client.post(f"/runs/{rid}/retry", json={})
    assert r.status_code in (200, 201)
    nxt = r.get_json()["run_id"]
    assert nxt != rid
    assert "Retry (same workflow run)" not in client.get(f"/analysis/runs/{rid}").get_data(as_text=True)   # a later attempt exists
    assert "Cancel workflow run" in client.get(f"/analysis/runs/{nxt}").get_data(as_text=True)
    assert r.get_json()["fresh"] is False
    # cancel the retry too, then retry it from scratch
    assert client.post(f"/runs/{nxt}/cancel", json={}).status_code == 200
    assert worker.patch(f"/api/runs/{nxt}", json={"state": "running", "batch_job_id": "igi-x-2"}, headers=TOKEN).status_code == 200
    assert worker.patch(f"/api/runs/{nxt}", json={"state": "cancelled"}, headers=TOKEN).status_code == 200
    assert "Retry (from scratch)" in client.get(f"/analysis/runs/{nxt}").get_data(as_text=True)
    assert client.post(f"/runs/{nxt}/retry", json={"fresh": "maybe"}).status_code == 400
    r = client.post(f"/runs/{nxt}/retry", json={"fresh": True})
    third = r.get_json()
    assert third["fresh"] is True and third["attempt"] == 3
    assert worker.get(f"/api/runs/{third['run_id']}", headers=TOKEN).get_json()["fresh"] is True
    assert "retried from scratch" in client.get(f"/analysis/runs/{third['run_id']}").get_data(as_text=True)
