"""Run / BioProject -> TaxID. --taxid-source auto: ENA 优先, ENA 没有或没给 TaxID 的回退 NCBI RunInfo; ena / ncbi 只用一个.

ENA portal: Run 用 search (每批 50 个), 项目用 filereport; 都带 limit=0, 否则默认只返回 10 万行.
输出每个 run 一行: {input, input_type, run, bioproject, taxid_source, TaxID_input}; 没有 TaxID 的行 taxid_source 为空.
"""
import urllib.parse

from ...catalog import source
from ...core.exceptions import UsageError
from ...ncbi.parse import norm_taxid

ENA_FIELDS = "run_accession,tax_id,scientific_name,study_accession"
ENA_SEARCH = ("https://www.ebi.ac.uk/ena/portal/api/search?result=read_run&query={q}"
              f"&fields={ENA_FIELDS}&format=tsv&limit=0")
ENA_REPORT = ("https://www.ebi.ac.uk/ena/portal/api/filereport?result=read_run&accession={acc}"
              f"&fields={ENA_FIELDS}&format=tsv&limit=0")
ENA_CHUNK = 50
SOURCES = ("auto", "ena", "ncbi")


def parse_rows(text):
    lines = [x for x in text.splitlines() if x.strip()]
    if len(lines) < 2:
        return []
    head = lines[0].split("\t")
    return [dict(zip(head, ln.split("\t") + [""] * len(head))) for ln in lines[1:]]


def ena_runs(eu, runs):
    """-> {run: ENA 行}; ENA 没有的 run 不在结果里."""
    out = {}
    runs = list(dict.fromkeys(runs))
    for i in range(0, len(runs), ENA_CHUNK):
        part = runs[i:i + ENA_CHUNK]
        q = urllib.parse.quote(" OR ".join(f'run_accession="{r}"' for r in part), safe="")
        for row in parse_rows(eu.ena_text(ENA_SEARCH.format(q=q), f"{len(part)} runs")):
            out[row.get("run_accession", "")] = row
    return out


def ena_project(eu, acc):
    return parse_rows(eu.ena_text(ENA_REPORT.format(acc=urllib.parse.quote(acc)), acc))


def _row(inp, typ, run, bp, src, tid):
    return {"input": inp, "input_type": typ, "run": run, "bioproject": bp,
            "taxid_source": src if tid else "", "TaxID_input": tid}


def resolve_inputs(eu, ids, taxids=(), taxid_source="auto", max_runs=source.DEFAULT_MAX_RUNS):
    """ids: io.intable.Ids (runs/projects); taxids: 直接给的 TaxID. -> 行列表 (run、项目展开后的每个 run、TaxID 各一行)."""
    if taxid_source not in SOURCES:
        raise UsageError(f"--taxid-source 只能是 {'/'.join(SOURCES)}")
    rows = []
    use_ena, use_ncbi = taxid_source in ("auto", "ena"), taxid_source in ("auto", "ncbi")
    ena = ena_runs(eu, ids.runs) if use_ena and ids.runs else {}
    miss = [r for r in ids.runs if not (ena.get(r) or {}).get("tax_id")]
    ncbi = {}
    if use_ncbi and miss:
        ncbi = {r["Run"]: r for r in source._runinfo_rows(eu, miss)}
    for run in ids.runs:
        if (ena.get(run) or {}).get("tax_id"):
            rows.append(_row(run, "run", run, ena[run].get("study_accession", ""), "ena", ena[run]["tax_id"]))
        elif run in ncbi and norm_taxid(ncbi[run].get("TaxID")):
            rows.append(_row(run, "run", run, ncbi[run].get("BioProject", ""), "ncbi", norm_taxid(ncbi[run]["TaxID"])))
        else:
            rows.append(_row(run, "run", run, "", "", ""))
    for acc in ids.projects:
        got = [(r.get("run_accession", ""), r.get("study_accession", acc), r["tax_id"], "ena")
               for r in (ena_project(eu, acc) if use_ena else []) if r.get("tax_id")]
        if not got and use_ncbi:
            nrows, _, _ = source.expand_projects(eu, [acc], max_runs)
            got = [(r["Run"], r.get("BioProject", acc), norm_taxid(r.get("TaxID")), "ncbi")
                   for r in nrows if norm_taxid(r.get("TaxID"))]
        if not got:
            rows.append(_row(acc, "bioproject", "", "", "", ""))
        for run, bp, tid, src in got:
            rows.append(_row(acc, "bioproject", run, bp, src, tid))
    for t in taxids:
        rows.append(_row(t, "taxid", "", "", "input", t))
    return rows
