"""worms: 跨门回退理由列 (离线)."""
import json
import urllib.parse

from conftest import TAXON

from organise_sra.core import runlog
from organise_sra.taxonomy import worms


def fetch(url):
    name = urllib.parse.unquote(url.split("?", 1)[0].rsplit("/", 1)[1])
    db = {"Foo": [{"AphiaID": 1, "status": "accepted", "valid_AphiaID": 1, "phylum": "Chordata", "family": "Fam"}],
          "Bar": [{"AphiaID": 2, "status": "accepted", "valid_AphiaID": 2, "phylum": "Annelida", "family": "Fam2"}]}
    return json.dumps(db.get(name, []))


def test_worms_phylum_mismatch(project):
    project.mkdir(parents=True)
    (project / "taxonomy.tsv").write_text(
        "TaxID\trank_derived\tphylum\tclass\torder\tfamily\tgenus\tspecies\n"
        "1\tspecies\tAnnelida\t\t\tF\tFoo\tFoo\n"          # WoRMS 只有 Chordata 的记录 -> 回退
        "2\tspecies\tAnnelida\t\t\tF\tBar\tBar\n")         # 同门命中
    assert worms.main(["--name", TAXON], fetch=fetch) == 0
    lines = (project / "worms.tsv").read_text().splitlines()
    t = {r.split("\t")[0]: dict(zip(lines[0].split("\t"), r.split("\t"))) for r in lines[1:]}
    assert t["1"]["worms_family"] == "Fam" and t["1"]["worms_note"] == "phylum_mismatch"
    assert t["2"]["worms_note"] == ""


def test_worms_requests_reach_run_log(tmp_path):
    """线程池里的 WoRMS 请求也写进 run.log (ContextVar 须随任务带入线程)."""
    runlog.start(tmp_path, ["worms"], "0")
    try:
        worms.match_names(["Foo", "Bar", "Baz", "Qux"], fetch=fetch, sleep=lambda s: None)
    finally:
        runlog.finish(0)
    log = (tmp_path / "run.log").read_text(encoding="utf-8")
    assert log.count("AphiaRecordsByName") == 4
