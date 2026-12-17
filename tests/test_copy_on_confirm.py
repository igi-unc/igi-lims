"""Files stay in the incoming bucket until a person confirms the delivery; confirmation names each one (data_name, its
v2.3 name for reads) and the worker then copies it into the data bucket. No run may use a library until its files are
there."""
from conftest import login
from lims import automation as A
from test_automation_api import READS, TOKEN, confirm, files, tubes, worker  # noqa: F401  (fixtures)

DATA = "gs://example-igi-data/deliveries/dlv-000001/"


def _verified_delivery(w, tubes, names=READS, extra=("report.pdf",)):
    assert w.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN).status_code == 201
    body = files(*names, *extra, state="verified")
    body["files"].append({**body["files"][0], "incoming_path": "batch-1/md5sums.txt", "is_reads": False,
                          "vendor_md5": None, "manifest_path": None})
    assert w.put("/api/deliveries/dlv-000001/files", json=body, headers=TOKEN).status_code == 200
    r = w.patch("/api/deliveries/dlv-000001", json={"state": "awaiting_association"}, headers=TOKEN)
    assert r.status_code == 200, r.get_json()
    r = w.put("/api/deliveries/dlv-000001/proposals", headers=TOKEN, json={"proposals": [
        {"files": [f"batch-1/{names[0]}", f"batch-1/{names[1]}"], "lims_number": tubes["DNA"],
         "library_type": "ad-wes-tumor", "output_id": "SQ00012", "evidence": "output_id"},
        {"files": [f"batch-1/{names[2]}", f"batch-1/{names[3]}"], "lims_number": None, "library_type": None,
         "evidence": "none"}]})
    assert r.status_code == 200, r.get_json()
    return [lib["library_id"] for lib in r.get_json()["libraries"]]


def _detail(w):
    return w.get("/api/deliveries/dlv-000001", headers=TOKEN).get_json()


def _copied(f):
    return {"incoming_path": f["incoming_path"], "generation": f["generation"], "size": f["size"], "state": "promoted",
            "is_reads": f["is_reads"], "computed_md5": f["computed_md5"], "vendor_md5": f["vendor_md5"],
            "manifest_path": f["manifest_path"], "data_uri": DATA + f["data_name"]}


def test_files_are_named_at_confirmation_and_recorded_once_copied(app, worker, client, tubes):
    ids = _verified_delivery(worker, tubes)
    login(client, "bob")
    r = confirm(client, tubes, ids)
    assert r.status_code == 200, r.get_json()
    d = _detail(worker)
    assert d["state"] == "associated" and d["copying"] == 6
    by = {f["incoming_path"].split("/", 1)[1]: f for f in d["files"]}
    wes = next(lib for lib in d["libraries"] if lib["library_type"] == "ad-wes-tumor")
    rna = next(lib for lib in d["libraries"] if lib["library_type"] == "ar-rna-tumor")
    # reads under their v2.3 name, flat; other files under their own path
    assert by[READS[0]]["data_name"] == by[READS[0]]["canonical_name"]
    assert by[READS[0]]["data_name"].endswith("_SQ00012_S1_L001_R1_001.fastq.gz")
    assert by[READS[2]]["data_name"].endswith(f"_{rna['output_id']}_rna_R1.fastq.gz")
    assert by["report.pdf"]["data_name"] == "report.pdf" and by["md5sums.txt"]["data_name"] == "md5sums.txt"
    assert all(f["state"] == "verified" and f["data_uri"] is None for f in d["files"])
    # nothing is in the data bucket yet: no data_file rows, and no run may start
    assert not wes["data_ready"] and wes["file_count"] == 2
    with app.app_context():
        from lims.db import get_db
        assert get_db().execute("SELECT count(*) FROM data_file").fetchone()[0] == 0
    ids2 = sorted([wes["library_id"], rna["library_id"]])
    run = {"workflow": "qc", "version": "1.0.0-dev", "runner": "raft", "participant": "P101", "input_library_ids": ids2,
           "idempotency_key": A.idempotency_key("qc", "1.0.0-dev", ids2, {}), "params": {}, "bypass_ids": []}
    r = worker.post("/api/runs", json=run, headers=TOKEN)
    assert r.status_code == 409 and "still being copied" in r.get_json()["error"]

    # the worker may record only the copy confirmation named
    wrong = _copied(by[READS[0]])
    wrong["data_uri"] = DATA + READS[0]
    assert worker.put("/api/deliveries/dlv-000001/files", json={"files": [wrong]}, headers=TOKEN).status_code == 409
    new = {**_copied(by[READS[0]]), "incoming_path": "batch-1/extra.fastq.gz"}
    assert worker.put("/api/deliveries/dlv-000001/files", json={"files": [new]}, headers=TOKEN).status_code == 409

    copies = [_copied(f) for f in d["files"]]
    assert worker.put("/api/deliveries/dlv-000001/files", json={"files": copies}, headers=TOKEN).status_code == 200
    assert worker.put("/api/deliveries/dlv-000001/files", json={"files": copies}, headers=TOKEN).status_code == 200  # again
    d = _detail(worker)
    assert d["copying"] == 0 and all(f["state"] == "promoted" for f in d["files"])
    assert all(lib["data_ready"] for lib in d["libraries"])
    with app.app_context():
        from lims.db import get_db
        rows = get_db().execute("SELECT uri, library_id, recorded_by FROM data_file ORDER BY uri").fetchall()
    assert len(rows) == 4 and {r["recorded_by"] for r in rows} == {"bob"}
    assert all(r["uri"].startswith(DATA) and "_SQ" in r["uri"] for r in rows)
    assert worker.post("/api/runs", json=run, headers=TOKEN).status_code == 201

    # a delivery may not await confirmation while a file is unverified
    assert worker.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-0"}, headers=TOKEN).status_code == 201
    body = files(READS[0], state="landed")
    body["files"][0]["incoming_path"] = "batch-0/" + READS[0]
    assert worker.put("/api/deliveries/dlv-000002/files", json=body, headers=TOKEN).status_code == 200
    assert worker.patch("/api/deliveries/dlv-000002", json={"state": "awaiting_association"},
                        headers=TOKEN).status_code == 409


def test_same_name_in_two_subfolders_takes_the_subfolder(app, worker, client, tubes):
    names = ["fc1/SQ00012_R1.fastq.gz", "fc1/SQ00012_R2.fastq.gz", "fc2/SQ00012_R1.fastq.gz", "fc2/SQ00012_R2.fastq.gz"]
    assert worker.post("/api/deliveries", json={"vendor": "VND-A", "folder": "batch-1"}, headers=TOKEN).status_code == 201
    assert worker.put("/api/deliveries/dlv-000001/files", json=files(*names, state="verified"), headers=TOKEN).status_code == 200
    assert worker.patch("/api/deliveries/dlv-000001", json={"state": "awaiting_association"}, headers=TOKEN).status_code == 200
    login(client, "bob")
    r = client.post("/deliveries/dlv-000001/confirm", json={"libraries": [
        {"files": [f"batch-1/{n}" for n in names], "lims_number": tubes["DNA"], "library_type": "ad-wes-tumor"}]})
    assert r.status_code == 200, r.get_json()
    got = sorted(f["data_name"] for f in _detail(worker)["files"])
    oid = _detail(worker)["libraries"][0]["output_id"]
    assert [g.split(f"_{oid}_", 1)[1] for g in got] == [
        "fc1_SQ00012_R1.fastq.gz", "fc1_SQ00012_R2.fastq.gz", "fc2_SQ00012_R1.fastq.gz", "fc2_SQ00012_R2.fastq.gz"]
    assert len(set(got)) == 4


def test_ignored_reads_are_not_copied(app, worker, client, tubes):
    ids = _verified_delivery(worker, tubes, names=READS + ["Undetermined_R1.fastq.gz"])
    login(client, "bob")
    r = confirm(client, tubes, ids, ignored=["batch-1/Undetermined_R1.fastq.gz"])
    assert r.status_code == 200, r.get_json()
    f = next(f for f in _detail(worker)["files"] if f["incoming_path"].endswith("Undetermined_R1.fastq.gz"))
    assert f["ignored"] and f["data_name"] is None and f["library_id"] is None


def test_data_names():
    reads = {"b/x/SQ1_R1.fq.gz": ("S_T_SQ00001", "S_T_SQ00001_SQ1_R1.fq.gz"),
             "b/y/SQ1_R1.fq.gz": ("S_T_SQ00001", "S_T_SQ00001_SQ1_R1.fq.gz"),
             "b/z/R2.fq.gz": ("S_T_SQ00001", "S_T_SQ00001_R2.fq.gz")}
    assert A.data_names("b", reads, ["b/notes/report.pdf"]) == {
        "b/x/SQ1_R1.fq.gz": "S_T_SQ00001_x_SQ1_R1.fq.gz", "b/y/SQ1_R1.fq.gz": "S_T_SQ00001_y_SQ1_R1.fq.gz",
        "b/z/R2.fq.gz": "S_T_SQ00001_R2.fq.gz", "b/notes/report.pdf": "notes/report.pdf"}


def test_a_topup_delivered_under_the_old_output_id_gets_a_distinct_name():
    # the facility reused SQ00009 for a re-sequencing; the LIMS issued SQ00043 for it
    first = A.canonical_name("S", "T-RNA-ILM", "SQ00009", "b1/SQ00009_S1_L001_R1_001.fastq.gz")
    again = A.canonical_name("S", "T-RNA-ILM", "SQ00043", "b2/SQ00009_S1_L001_R1_001.fastq.gz")
    assert first == "S_T-RNA-ILM_SQ00009_S1_L001_R1_001.fastq.gz"
    assert again == "S_T-RNA-ILM_SQ00043_SQ00009_S1_L001_R1_001.fastq.gz"
