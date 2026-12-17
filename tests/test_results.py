"""Results (build spec, Results): the worker stores a succeeded run's summary; the LIMS draws it on the Results
page, the run's results page and the run page, and orders the menu Queue, QC, Analysis, Results."""
import copy
import re

from conftest import login
from lims.db import get_db
from test_analysis import _qc_run
from test_automation_api import TOKEN, confirmed, tubes, worker  # noqa: F401  (fixtures)

SUMMARY = {
    "schema_version": 1, "summarizer": "qc/1", "status": "partial",
    "headline": [{"label": "Same person (Somalier)", "value": 0.962, "hint": "ok"},
                 {"label": "Neoantigen candidates", "value": "12 Pass of 40"}],
    "sections": [
        {"title": "HLA", "note": "Class II comes only from the typing.",
         "facts": [{"label": "Class I", "value": "matches the typing", "hint": "ok"},
                   {"label": "  missense variant", "value": 12}],
         "tables": [{"columns": ["Locus", "Given", "Consensus"],
                     "rows": [["A", "A*02:01", "A*02:01"], ["B", "B*07:02", "B*44:02"]],
                     "row_hints": [None, "warn"], "total": 7, "caption": "Loci"}],
         "files": [{"label": "Consensus calls", "uri": "gs://example-results/P101/qc/x/hla_typing/consensus_calls.txt"},
                   {"label": "pVACview", "uri": "gs://example-results/P101/qc/x/pVACseq/", "note": "Download it."}]}],
    "problems": ["pVACsplice: no aggregated candidate table"]}


def _succeeded(worker, client, tubes):
    L = confirmed(worker, client, tubes)
    rid = _qc_run(worker, sorted(L.values()))
    return rid


def _finish(worker, rid):
    for body in ({"state": "running", "batch_job_id": "igi-x-1", "started": "2026-12-16T12:00:00Z",
                  "results_uri": f"gs://example-results/P101/qc/{rid}/"},
                 {"state": "succeeded", "ended": "2026-12-17T01:00:00Z"}):
        r = worker.patch(f"/api/runs/{rid}", json=body, headers=TOKEN)
        assert r.status_code == 200, r.get_json()


def test_the_worker_stores_a_summary_of_a_succeeded_run(app, worker, client, tubes):
    rid = _succeeded(worker, client, tubes)
    assert worker.get(f"/api/runs/{rid}", headers=TOKEN).get_json()["summary"] is None
    put = lambda body: worker.put(f"/api/runs/{rid}/summary", json=body, headers=TOKEN)
    assert put(SUMMARY).status_code == 409                                   # still queued
    assert client.put(f"/api/runs/{rid}/summary", json=SUMMARY).status_code in (401, 403)   # a session cannot
    _finish(worker, rid)
    for bad, why in (({**SUMMARY, "status": "great"}, "status"), ({**SUMMARY, "summarizer": "QC"}, "summarizer"),
                     ({**SUMMARY, "headline": [{"label": "x"}]}, "label and value"),
                     ({**SUMMARY, "headline": SUMMARY["headline"] * 5}, "at most 8"),
                     ({k: v for k, v in SUMMARY.items() if k != "problems"}, "exactly")):
        r = put(bad)
        assert r.status_code == 400 and why in str(r.get_json()), (why, r.get_json())
    bad = copy.deepcopy(SUMMARY)
    bad["sections"][0]["files"][0]["uri"] = "https://example.org/x"
    assert "gs:// URI" in str(put(bad).get_json())
    bad = copy.deepcopy(SUMMARY)
    bad["sections"][0]["tables"][0]["rows"] = [["x"]] * 51
    assert "at most 50 rows" in str(put(bad).get_json())
    r = put(SUMMARY)
    assert r.status_code == 200 and r.get_json()["summarizer"] == "qc/1" and r.get_json()["status"] == "partial"
    ref = worker.get(f"/api/runs/{rid}", headers=TOKEN).get_json()["summary"]
    assert (ref["summarizer"], ref["status"]) == ("qc/1", "partial")
    assert worker.get("/api/runs?state=succeeded", headers=TOKEN).get_json()["runs"][0]["summary"]["status"] == "partial"
    r = put({**SUMMARY, "summarizer": "qc/2", "status": "ok", "problems": []})          # replaced, not added
    assert r.status_code == 200
    with app.app_context():
        conn = get_db()
        assert conn.execute("SELECT count(*) FROM run_summary").fetchone()[0] == 1
        audits = conn.execute("SELECT after_json FROM audit_log WHERE table_name='workflow_run' AND record_id=? "
                              "AND after_json LIKE '%summary%' ORDER BY id", (rid,)).fetchall()
        assert len(audits) == 2 and '"qc/2"' in audits[1]["after_json"]


def test_results_pages_draw_the_summary(app, worker, client, tubes):
    rid = _succeeded(worker, client, tubes)
    assert "No summarized runs yet" in client.get("/results/").get_data(as_text=True)
    assert "No summary yet" not in client.get(f"/results/{rid}").get_data(as_text=True)   # not succeeded
    _finish(worker, rid)
    assert "No summary yet" in client.get(f"/results/{rid}").get_data(as_text=True)
    assert worker.put(f"/api/runs/{rid}/summary", json=SUMMARY, headers=TOKEN).status_code == 200

    page = client.get("/results/").get_data(as_text=True)
    assert f'href="/results/{rid}"' in page and "P101 · qc" in page and "Same person (Somalier)" in page
    assert "hl-ok" in page and "0.962" in page and ">partial<" in page
    assert "P101 · qc" not in client.get("/results/?workflow=immunonx").get_data(as_text=True)
    assert "P101 · qc" in client.get("/results/?participant=P101&workflow=qc").get_data(as_text=True)

    page = client.get(f"/results/{rid}").get_data(as_text=True)
    assert "Part of the summary is missing." in page and "pVACsplice: no aggregated candidate table" in page
    assert "<h2>HLA</h2>" in page and "Class II comes only from the typing." in page
    assert 'class="row-warn"' in page and "2 of 7 shown" in page and 'class="sub">missense variant' in page
    assert ("https://console.cloud.google.com/storage/browser/_details/example-results/P101/qc/x/hla_typing/"
            "consensus_calls.txt") in page
    assert "https://console.cloud.google.com/storage/browser/example-results/P101/qc/x/pVACseq/" in page
    assert f'href="/analysis/runs/{rid}"' in page

    page = client.get(f"/analysis/runs/{rid}").get_data(as_text=True)             # the run page points at it
    assert f'href="/results/{rid}"' in page and "Same person (Somalier)" in page

    assert client.get("/results/wrk-999999").status_code == 404
    assert client.get("/results/nonsense").status_code == 404
    login(client, "vic")                                                           # viewers read results
    assert client.get(f"/results/{rid}").status_code == 200


def test_menu_order(app, client):
    login(client, "alice")
    page = client.get("/results/").get_data(as_text=True)
    nav = re.search(r"<nav>(.*?)</nav>", page, re.S).group(1)
    parts = [re.findall(r">([A-Z][A-Za-z ]+?)(?: <span|</a>)", p) for p in nav.split('<span class="nav-sep"')]
    assert parts[:3] == [["Participants", "Samples", "Register", "Scan"], ["Task Queue"], ["QC", "Analysis", "Results"]]
    assert "Audit" not in nav and "Print queue" not in nav
    tools = re.search(r'<nav class="tools">(.*?)</nav>', page, re.S).group(1)
    assert re.findall(r">([A-Za-z ]+)</a>", tools) == ["Audit", "Print queue"] and tools.count("nav-sep") == 2
    assert page.index('class="tools"') < page.index('class="jump"')        # left of the search box


def test_pvacview_links_open_an_immunonx_runs_candidates(app):
    from lims.dashboard import pvacview_links
    uri = "gs://example-results/P101/immunonx/wrk-000007/"
    with app.app_context():
        app.config["PVACVIEW_URL"] = None
        assert pvacview_links("immunonx", "succeeded", uri) is None                  # no pVACview service
        app.config["PVACVIEW_URL"] = "http://localhost:8081/"
        assert pvacview_links("immunonx", "succeeded", uri) == {
            "class_i": "http://localhost:8081/?run=P101/immunonx/wrk-000007",
            "class_ii": "http://localhost:8081/?run=P101/immunonx/wrk-000007&class=II"}
        assert pvacview_links("qc", "succeeded", "gs://example-results/P101/qc/wrk-000008/") is None
        assert pvacview_links("immunonx", "running", uri) is None
        assert pvacview_links("immunonx", "succeeded", None) is None
        app.config["PVACVIEW_URL"] = None
