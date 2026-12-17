"""A participant's HLA genotype. Class I as RAFT's manifest Alleles column takes it; class II for workflows that
predict class II binding (ImmunoNX).

RAFT (check-manifest) wants exactly six class I alleles, two each of HLA-A, HLA-B and HLA-C, at two-field
(four-digit) resolution; a homozygous locus repeats its allele. The LIMS keeps the same canonical form the run
manifests carry, HLA-A*02:01, sorted by locus, so what a person enters is what the workflows get.
"""
import re

LOCI = ("A", "B", "C")
_TOKEN = re.compile(r"^(?:HLA-)?([ABC])\*?([0-9]{2,3}):([0-9]{2,3})((?::[0-9]{2,3})*)([NLSCAQ]?)$", re.I)


def normalize(text):
    """(canonical list or [] to clear, notes). Raises ValueError with a message a person can act on."""
    tokens = [t for t in re.split(r"[\s,;/]+", (text or "").strip()) if t]
    if not tokens:
        return [], []
    alleles, notes, bad = [], [], []
    for t in tokens:
        m = _TOKEN.match(t)
        if not m:
            bad.append(t)
            continue
        locus, f1, f2, more, suffix = m.group(1).upper(), m.group(2), m.group(3), m.group(4), m.group(5).upper()
        if suffix == "N":
            raise ValueError(f"{t} is a null allele (not expressed); leave it out and repeat the other allele of HLA-{locus}")
        allele = f"HLA-{locus}*{f1}:{f2}"
        if more or suffix:
            notes.append(f"{t} was shortened to {allele}: the binding predictors use two fields")
        alleles.append(allele)
    if bad:
        raise ValueError("not a class I HLA allele (like HLA-A*02:01): " + ", ".join(bad))
    for locus in LOCI:
        n = sum(1 for a in alleles if a[4] == locus)
        if n != 2:
            raise ValueError(f"give exactly two HLA-{locus} alleles (repeat one if homozygous); found {n}")
    return sorted(alleles, key=lambda a: (LOCI.index(a[4]), a)), notes


def as_list(stored):
    """The stored comma list as a list ([] when unset)."""
    return [a for a in (stored or "").split(",") if a]


LOCI_II = ("DRB1", "DRB3", "DRB4", "DRB5", "DQA1", "DQB1", "DPA1", "DPB1")
_TOKEN_II = re.compile(r"^(?:HLA-)?(DRB[1345]|DQA1|DQB1|DPA1|DPB1)\*?([0-9]{2,3}):([0-9]{2,3})((?::[0-9]{2,3})*)([NLSCAQ]?)$", re.I)


def normalize_class_ii(text):
    """(canonical list or [] to clear, notes) for class II alleles, HLA-DRB1*15:01 form, at most two per locus.
    Typing reports often give only some loci (DRB1 and DQB1, say): any subset is accepted."""
    tokens = [t for t in re.split(r"[\s,;/]+", (text or "").strip()) if t]
    alleles, notes, bad = [], [], []
    for t in tokens:
        m = _TOKEN_II.match(t)
        if not m:
            bad.append(t)
            continue
        locus, f1, f2, more, suffix = m.group(1).upper(), m.group(2), m.group(3), m.group(4), m.group(5).upper()
        if suffix == "N":
            raise ValueError(f"{t} is a null allele (not expressed); leave it out")
        allele = f"HLA-{locus}*{f1}:{f2}"
        if more or suffix:
            notes.append(f"{t} was shortened to {allele}: the binding predictors use two fields")
        alleles.append(allele)
    if bad:
        raise ValueError("not a class II HLA allele (like HLA-DRB1*15:01 or DQB1*06:02): " + ", ".join(bad))
    for locus in LOCI_II:
        n = sum(1 for a in alleles if a.split("*")[0] == "HLA-" + locus)
        if n > 2:
            raise ValueError(f"give at most two HLA-{locus} alleles; found {n}")
    return sorted(alleles, key=lambda a: (LOCI_II.index(a.split("*")[0][4:]), a)), notes
