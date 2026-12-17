"""Analysis dashboard (WP3) and run progress on PATCH /api/runs/<id>."""
from datetime import datetime, timezone

from conftest import login
from lims import automation as A
from lims import dashboard
from lims.db import get_db
from test_automation_api import TOKEN, confirmed, post_qc, tubes, worker  # noqa: F401  (fixtures)


def test_empty_dashboard_for_every_role(app, client):
    login(client, "vic")                                    # viewers see it too
    r = client.get("/analysis/")
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    assert "No workflow runs are queued or running." in page
    for href, label in (("/queue/", "Task Queue"), ("/analysis/", "Analysis"), ("/qc/", "QC")):
        assert f'href="{href}">{label}' in page             # the menu
    assert "Import QC</a>" not in page and "Sequencing QC</a>" not in page.split("<main>")[0]
    assert "Nothing is waiting." in client.get("/queue/").get_data(as_text=True)
    assert client.get("/analysis/data.json").get_json()["totals"]["running"] == 0


def test_dashboard_needs_a_login(app):
    r = app.test_client().get("/analysis/")
    assert r.status_code in (302, 401)


def _qc_run(worker, ids):
    body = {"workflow": "qc", "version": "1.0.0-dev", "runner": "raft", "participant": "P101", "input_library_ids": ids,
            "idempotency_key": A.idempotency_key("qc", "1.0.0-dev", ids, {}), "params": {}, "bypass_ids": []}
    r = worker.post("/api/runs", json=body, headers=TOKEN)
    assert r.status_code == 201
    return r.get_json()["run_id"]


def _audits(app, rid):
    with app.app_context():
        return get_db().execute("SELECT count(*) FROM audit_log WHERE table_name='workflow_run' AND record_id=?",
                                (rid,)).fetchone()[0]


def test_progress_rules(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)
    rid = _qc_run(worker, sorted(L.values()))
    prog = {"tasks_completed": 3, "tasks_total": 10, "message": "fastp done; aligning"}
    assert worker.patch(f"/api/runs/{rid}", json={"progress": prog}, headers=TOKEN).status_code == 409    # still queued
    assert worker.patch(f"/api/runs/{rid}", json={"progress": {"tasks_total": 3}}, headers=TOKEN).status_code == 400
    assert worker.patch(f"/api/runs/{rid}", json={"progress": {"tasks_completed": -1}}, headers=TOKEN).status_code == 400
    assert worker.patch(f"/api/runs/{rid}", json={"progress": {"tasks_completed": 1, "message": "x" * 501}},
                        headers=TOKEN).status_code == 400
    r = worker.patch(f"/api/runs/{rid}", json={"state": "running", "started": "2026-12-10T12:00:00Z",
                                               "progress": {"tasks_completed": 0}}, headers=TOKEN)
    assert r.status_code == 200 and r.get_json()["progress"]["tasks_total"] is None
    before = _audits(app, rid)
    r = worker.patch(f"/api/runs/{rid}", json={"progress": prog}, headers=TOKEN)
    assert r.status_code == 200
    p = r.get_json()["progress"]
    assert (p["tasks_completed"], p["tasks_total"], p["tasks_cached"], p["message"]) == (3, 10, 0, "fastp done; aligning")
    assert p["updated"].endswith("Z")
    assert _audits(app, rid) == before                     # progress alone is not an audited change
    final = {"state": "succeeded", "ended": "2026-12-10T12:30:00Z", "progress": {"tasks_completed": 10, "tasks_total": 10}}
    assert worker.patch(f"/api/runs/{rid}", json=final, headers=TOKEN).status_code == 200
    assert _audits(app, rid) == before + 1
    assert worker.patch(f"/api/runs/{rid}", json=final, headers=TOKEN).status_code == 200            # a repeat is fine
    assert worker.patch(f"/api/runs/{rid}", json={"progress": {"tasks_completed": 11}}, headers=TOKEN).status_code == 409


def test_dashboard_follows_libraries_and_runs(app, worker, client, tubes):
    L = confirmed(worker, client, tubes)
    wes, rna = L["ad-wes-tumor"], L["ar-rna-tumor"]
    d = client.get("/analysis/data.json").get_json()
    assert {s["state"]: s["n"] for s in d["stages"]}["confirmed"] == 2
    conf = next(s for s in d["stages"] if s["state"] == "confirmed")
    assert sorted(x["library_id"] for x in conf["libraries"]) == sorted([wes, rna])
    assert {x["participant"] for x in conf["libraries"]} == {"P101"}
    page = client.get("/analysis/").get_data(as_text=True)
    # every stage, Blocked included, is clickable and has a list; only stages with 1-9 libraries get a hover list
    for k in ("submitted", "proposed", "confirmed", "qc_running", "eligible", "analysis", "summarizing", "reports", "blocked"):
        assert f'data-stage="{k}"' in page and f'id="pd-list-{k}"' in page
    assert 'id="pd-pop-confirmed"' in page and 'id="pd-pop-blocked"' not in page
    assert "from QC or the identity check" not in page
    rid = _qc_run(worker, sorted([wes, rna]))
    for lid in (wes, rna):
        worker.patch(f"/api/libraries/{lid}", json={"state": "qc_running", "run_id": rid}, headers=TOKEN)
    worker.patch(f"/api/runs/{rid}", json={"state": "running", "started": "2026-12-10T12:00:00Z",
                                           "results_uri": f"gs://example-igi-results/P101/qc/{rid}/",
                                           "progress": {"tasks_completed": 3, "tasks_total": 12, "tasks_cached": 1,
                                                        "message": "STAR alignment"}}, headers=TOKEN)
    d = client.get("/analysis/data.json").get_json()
    assert d["totals"]["running"] == 1 and d["active"][0]["percent"] == 25
    assert "SQ00012" in [x["label"] for x in d["active"][0]["inputs"]]
    page = client.get("/analysis/").get_data(as_text=True)
    assert d["active"][0]["logs_url"] == f"https://console.cloud.google.com/storage/browser/example-igi-results/P101/qc/{rid}/_run/logs/"
    assert f'href="{d["active"][0]["logs_url"]}"' in page
    assert "3 of 12 tasks" in page and "(1 reused)" in page and "STAR alignment" in page and 'aria-valuenow="25"' in page
    assert d["participants"][0]["participant"] == "P101" and d["participants"][0]["runs"]["qc"]["state"] == "running"

    # QC finishes: one library passes, one fails and is blocked; the blocked one waits on a person
    with app.app_context():
        nums = {lib["library_id"]: lib["lims_number"] for lib in A.participant_libraries(get_db(), "P101")["libraries"]}
    post_qc(worker, nums[wes], wes, "pass", "PASS", run=rid)
    post_qc(worker, nums[rna], rna, "fail", "PASS", run=rid)
    worker.patch(f"/api/libraries/{wes}", json={"state": "eligible", "reason_code": "qc_pass"}, headers=TOKEN)
    worker.patch(f"/api/libraries/{rna}", json={"state": "blocked", "reason_code": "qc_fail"}, headers=TOKEN)
    worker.patch(f"/api/runs/{rid}", json={"state": "succeeded", "ended": "2099-01-01T00:00:00Z"}, headers=TOKEN)
    d = client.get("/analysis/data.json").get_json()
    assert d["totals"]["running"] == 0 and d["recent"][0]["run_id"] == rid and d["recent"][0]["state"] == "succeeded"
    assert d["totals"]["needs_person"] == 1
    q = client.get("/queue/data.json").get_json()
    assert [b["library_id"] for b in q["blocked"]] == [rna] and q["blocked"][0]["why"] == "QC result fail"
    assert [f["gate"] for f in q["blocked"][0]["failing"]] == ["qc_status"]
    qpage = client.get("/queue/").get_data(as_text=True)
    assert f'class="qb qinline" data-library="{rna}"' in qpage and f'class="qw qinline" data-library="{rna}"' in qpage
    stages = {s["state"]: s["n"] for s in d["stages"] + d["side_stages"]}
    assert (stages["eligible"], stages["blocked"], stages["confirmed"]) == (1, 1, 0)
    assert [s["state"] for s in d["stages"]][-3:] == ["analysis", "summarizing", "reports"]

    # an analysis workflow on the eligible library: running workflows -> summarizing results -> reports available
    r = client.post("/runs/launch", json={"participant": "P101", "workflow": "lens", "library_ids": [wes],
                                          "reason": "dashboard test"})
    assert r.status_code == 200, r.get_json()
    arid = r.get_json()["run_id"]

    def stage_of_wes():
        d = client.get("/analysis/data.json").get_json()
        return {s["state"]: s["n"] for s in d["stages"]}, d
    st, _ = stage_of_wes()
    assert (st["eligible"], st["analysis"]) == (0, 1)                 # queued counts as running workflows
    worker.patch(f"/api/runs/{arid}", json={"state": "running", "started": "2026-12-10T13:00:00Z",
                                            "progress": {"tasks_completed": 5, "phase": "engine"}}, headers=TOKEN)
    assert stage_of_wes()[0]["analysis"] == 1
    worker.patch(f"/api/runs/{arid}", json={"progress": {"tasks_completed": 9, "phase": "summarizing"}}, headers=TOKEN)
    st, d = stage_of_wes()
    assert (st["analysis"], st["summarizing"]) == (0, 1)
    worker.patch(f"/api/runs/{arid}", json={"state": "succeeded", "ended": "2099-01-01T00:00:01Z"}, headers=TOKEN)
    st, d = stage_of_wes()
    assert (st["summarizing"], st["reports"], st["eligible"]) == (0, 1, 0)
    chips = {x["library_id"]: x["state"] for x in d["participants"][0]["libraries"]}
    assert chips[wes] == "reports" and chips[rna] == "blocked"
    assert worker.patch(f"/api/runs/{arid}", json={"progress": {"tasks_completed": 1, "phase": "later"}},
                        headers=TOKEN).status_code in (400, 409)
    page = client.get("/analysis/").get_data(as_text=True)
    assert "Blocked libraries" not in page and 'href="/queue/"' in page
    queue = client.get("/queue/").get_data(as_text=True)
    assert "Blocked libraries" in queue and "QC result (fail)" in queue and f'data-library="{rna}"' in queue
    assert 'Queue <span class="badge q-badge">1</span>' in queue


def test_stale_and_durations(app, worker, client, tubes):
    assert dashboard.duration(59) == "0 min" and dashboard.duration(3 * 3600 + 60) == "3 h 1 min"
    assert dashboard.duration(2 * 86400) == "2 d" and dashboard.duration(None) == ""
    L = confirmed(worker, client, tubes)
    rid = _qc_run(worker, sorted(L.values()))
    worker.patch(f"/api/runs/{rid}", json={"state": "running", "started": "2026-12-10T12:00:00Z"}, headers=TOKEN)
    with app.app_context():
        d = dashboard.build(get_db(), now=datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc))
    assert d["active"][0]["stale"] == "1 h" and d["active"][0]["elapsed"] == "1 h"
    with app.app_context():
        d = dashboard.build(get_db(), now=datetime(2026, 12, 10, 12, 10, tzinfo=timezone.utc))
    assert d["active"][0]["stale"] is None


def test_logs_url():
    from lims.dashboard import logs_url
    assert logs_url("gs://example-igi-results/P1/qc/wrk-000001/") == "https://console.cloud.google.com/storage/browser/example-igi-results/P1/qc/wrk-000001/_run/logs/"
    assert logs_url("gs://example-igi-results/") == "https://console.cloud.google.com/storage/browser/example-igi-results/_run/logs/"
    assert logs_url(None) is None and logs_url("s3://b/x/") is None
