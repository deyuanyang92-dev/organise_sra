"""P1: --scope organism|all 检索式、差集清单与增量 manifest key."""
import json

import pytest
from conftest import FIX, TAXON, fake_eutils, load_step

from organise_sra.catalog import source
from organise_sra.core.exceptions import UsageError

RUNINFO = (FIX / "runinfo.csv").read_text(encoding="utf-8-sig")     # SRR1, SRR2 (SRX1); SRR3 (SRX2)


def test_scope_term_organism_unchanged():
    assert source.scope_term("46593", "X") == "txid46593[Organism:exp]"
    assert source.scope_term("46593", "X", query="WGS[Strategy]") == "txid46593[Organism:exp] AND (WGS[Strategy])"


def test_scope_term_all_excludes_metagenome_by_default():
    t = source.scope_term("46593", "Polynoidae", "all")
    assert t == '(txid46593[Organism:exp] OR "Polynoidae"[All Fields]) NOT txid408169[Organism:exp]'
    t = source.scope_term("46593", "Polynoidae", "all", include_metagenome=True, query="WGS[Strategy]")
    assert t == '((txid46593[Organism:exp] OR "Polynoidae"[All Fields])) AND (WGS[Strategy])'
    assert "408169" not in t


def test_scope_all_needs_taxon_name():
    with pytest.raises(UsageError):
        source.scope_term("46593", None, "all")


def esearch_by_term(inside, everything):
    """organism 检索式 (无 All Fields) 返回 inside; 含 All Fields 的返回 everything."""
    def body(url):
        if "All+Fields" in url or "All%20Fields" in url or "All Fields" in url:
            ids = everything
        else:
            ids = inside
        if "retstart" not in url:
            return json.dumps({"esearchresult": {"count": str(len(ids)), "webenv": "W", "querykey": "1", "idlist": []}})
        return json.dumps({"esearchresult": {"count": str(len(ids)), "idlist": list(ids)}})
    return ("esearch.fcgi", body)


ESUM = ("esummary.fcgi", json.dumps({"result": {"uids": ["2"], "2": {"uid": "2", "expxml": '<Experiment acc="SRX2" ver="1"/>'}}}))


def run_all(project, extra=()):
    eu, t = fake_eutils([esearch_by_term(["1"], ["1", "2"]), ESUM, ("efetch", RUNINFO)])
    rc = load_step("01_runinfo").main(["--name", TAXON, "--taxon", "Polynoidae", "--taxid", "46593", "--scope", "all", *extra],
                                      eutils=eu)
    return rc, t


def test_scope_all_writes_extra_and_manifest(project):
    rc, t = run_all(project)
    assert rc == 0
    m = json.loads((project / "state" / "manifest.json").read_text())
    assert m["scope"] == "all" and m["key"].startswith("scope=all|") and m["scope_extra"] == 1
    extra = (project / "lists" / "runs_scope_extra.tsv").read_text().splitlines()
    assert [x.split("\t")[0] for x in extra[1:]] == ["SRR3"]         # SRX2 只靠 All Fields 命中
    assert any("NOT" in u and "408169" in u for u in t.urls + [p.decode() for p in t.posts if p])


def test_scope_change_forces_full_refetch(project):
    run_all(project)
    eu, _ = fake_eutils([("esearch.fcgi", json.dumps({"esearchresult": {"count": "2", "webenv": "W", "querykey": "1",
                                                                         "idlist": ["1", "2"]}})), ("efetch", RUNINFO)])
    rc = load_step("01_runinfo").main(["--name", TAXON, "--taxid", "46593"], eutils=eu)
    assert rc == 0
    m = json.loads((project / "state" / "manifest.json").read_text())
    assert m["incremental"] is False and m["scope"] == "organism" and m["key"] == "txid46593[Organism:exp]"
    assert not (project / "lists" / "runs_scope_extra.tsv").exists()


def test_scope_all_rejects_list_sources(project):
    with pytest.raises(UsageError):
        load_step("01_runinfo").main(["--name", TAXON, "--runs", "x.txt", "--scope", "all"], eutils=fake_eutils([])[0])
