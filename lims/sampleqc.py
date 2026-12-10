"""Sample QC across tubes: the instrument values the import writes onto tubes (Qubit, NanoDrop, TapeStation, Countess),
one row per tube that has any. Read-only."""
from .db import format_serial
from .qc_parsers import COUNTESS_COLUMNS

# (key, column heading) in display order; the method keys are shown next to the value they qualify.
COLUMNS = [
    ("concentration_ng_ul", "Conc. (ng/µL)"),
    ("concentration_nm", "Molarity (nM)"),
    ("a260_280", "A260/280"),
    ("a260_230", "A260/230"),
    ("rin", "RIN"),
    ("din", "DIN"),
    ("dv200", "DV200 (%)"),
    ("mean_fragment_bp", "Mean fragment (bp)"),
    ("cfdna_peak_bp", "cfDNA peak (bp)"),
    ("concentration_cells_ml", "Cells/mL"),
    ("viability_pct", "Viability (%)"),
    ("cells_counted", "Cells counted"),
]
METHOD_KEYS = ("concentration_method", "count_method")
QC_KEYS = [k for k, _ in COLUMNS] + list(METHOD_KEYS) + [k for k, _ in COUNTESS_COLUMNS.values()]


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def rows(conn, participant=None, material=None):
    q = ",".join("?" for _ in QC_KEYS)
    sql = (f"SELECT a.sample_id, a.key, a.value, a.updated_at, s.serial, s.participant_id, s.material_code, "
           f"s.fraction_code FROM sample_attribute a JOIN sample s ON s.sample_id = a.sample_id "
           f"WHERE a.key IN ({q}) AND s.deleted_at IS NULL")
    params = list(QC_KEYS)
    if participant:
        sql += " AND s.participant_id=?"
        params.append(participant)
    if material:
        sql += " AND s.material_code=?"
        params.append(material)
    out = {}
    for r in conn.execute(sql + " ORDER BY s.participant_id, s.serial", params):
        row = out.setdefault(r["sample_id"], {"sample_id": r["sample_id"], "lims_number": format_serial(r["serial"]),
                                              "participant": r["participant_id"], "material": r["material_code"],
                                              "fraction": r["fraction_code"], "values": {}, "updated": r["updated_at"]})
        row["values"][r["key"]] = r["value"]
        row["updated"] = max(row["updated"], r["updated_at"])
    return list(out.values())


def overview(conn, participant=None, material=None):
    rs = rows(conn, participant, material)
    used = [(k, h) for k, h in COLUMNS if any(r["values"].get(k) not in (None, "") for r in rs)]
    for r in rs:
        r["cells"] = []
        for k, _h in used:
            v = r["values"].get(k)
            n = _num(v)
            r["cells"].append("" if v in (None, "") else (f"{n:,.0f}" if n is not None and abs(n) >= 1000 else
                                                          (f"{n:g}" if n is not None else v)))
        r["methods"] = ", ".join(sorted({r["values"][k] for k in METHOD_KEYS if r["values"].get(k)}))
    parts = [x["participant_id"] for x in conn.execute(
        "SELECT DISTINCT s.participant_id FROM sample_attribute a JOIN sample s ON s.sample_id = a.sample_id "
        "WHERE a.key IN (%s) ORDER BY 1" % ",".join("?" for _ in QC_KEYS), QC_KEYS)]
    mats = [x["material_code"] for x in conn.execute(
        "SELECT DISTINCT s.material_code FROM sample_attribute a JOIN sample s ON s.sample_id = a.sample_id "
        "WHERE a.key IN (%s) ORDER BY 1" % ",".join("?" for _ in QC_KEYS), QC_KEYS)]
    return {"rows": rs, "columns": used, "participants": parts, "materials": mats,
            "participant": participant or "", "material": material or "",
            "tiles": {"tubes": len(rs), "participants": len({r["participant"] for r in rs})}}
