"""taxa: taxdump 索引 / merged 防环 / 三级回退 / ENA 优先 / 命令输出. 全部离线."""
import sqlite3
import tarfile
from pathlib import Path

import pytest
from conftest import FIX, fake_eutils

from organise_sra.cli import main as cli
from organise_sra.core.exceptions import DataError
from organise_sra.taxonomy import dump
from organise_sra.taxonomy.lineage import Resolver

XML = (FIX / "taxonomy.xml").read_text(encoding="utf-8")
NODES = [  # id parent rank gc mgc
    (1, 1, "no rank", 1, 0), (2759, 1, "superkingdom", 1, 1), (33208, 2759, "kingdom", 1, 4),
    (6340, 33208, "phylum", 1, 5), (100, 6340, "class", 1, 5), (200, 100, "order", 1, 5),
    (300, 200, "family", 1, 5), (400, 300, "genus", 1, 5), (500, 400, "species", 1, 5),
    (600, 1, "domain", 11, 0),
]
NAMES = {1: "root", 2759: "Eukaryota", 33208: "Metazoa", 6340: "Annelida", 100: "Polychaeta", 200: "Order1",
         300: "Fam1", 400: "Gen1", 500: "Gen1 sp1", 600: "Bacteria"}


def dmp(rows):
    return "".join("\t|\t".join(map(str, r)) + "\t|\n" for r in rows)


def write_dump(d: Path):
    d.mkdir(parents=True, exist_ok=True)
    (d / "nodes.dmp").write_text(dmp([(i, p, r, "", 0, 1, gc, 1, m, 0, 0, 0, 0, 0, 0, 0, "") for i, p, r, gc, m in NODES]))
    (d / "names.dmp").write_text(dmp([(i, n, "", "scientific name") for i, n in NAMES.items()]
                                     + [(500, "synonym", "", "synonym")]))
    (d / "merged.dmp").write_text(dmp([(11, 500), (12, 11), (21, 22), (22, 21), (31, 32)]))
    (d / "delnodes.dmp").write_text(dmp([(41,), (32,)]))
    return d


@pytest.fixture
def tdump(tmp_path):
    return write_dump(tmp_path / "taxdump")


def test_resolve_merged_deleted_cycle(tdump):
    db = dump.TaxdumpDB(dump.user_index(tdump))
    assert db.resolve("500") == (500, "ok", "")
    assert db.resolve("12") == (500, "ok", "merged 12->11->500")
    assert db.resolve("41") == (None, "deleted", "")
    assert db.resolve("31")[1] == "deleted" and "31->32" in db.resolve("31")[2]
    assert db.resolve("999")[1] == "not_found"
    assert db.resolve("21")[1] == "not_found" and "成环" in db.resolve("21")[2]
    assert db.resolve("abc")[1] == "not_found"


def test_lineage_domain_and_superkingdom_both(tdump):
    db = dump.TaxdumpDB(dump.user_index(tdump))
    lin = db.lineage(500)
    assert lin["lineage"]["domain"] == "Eukaryota" and lin["lineage"]["species"] == "Gen1 sp1"
    assert lin["name"] == "Gen1 sp1" and lin["genetic_code"] == "1" and lin["mito_genetic_code"] == "5"
    assert db.lineage(600)["lineage"]["domain"] == "Bacteria" and db.lineage(600)["genetic_code"] == "11"


def test_index_rebuilds_when_source_changes_and_is_atomic(tdump, tmp_path):
    p1 = dump.user_index(tdump)
    assert list(p1.parent.glob("*.tmp")) == []
    (tdump / "names.dmp").write_text(dmp([(i, n + "X", "", "scientific name") for i, n in NAMES.items()]))
    assert dump.TaxdumpDB(dump.user_index(tdump)).name(500) == "Gen1 sp1X"


def test_build_failure_leaves_nothing(tmp_path):
    d = tmp_path / "bad"
    d.mkdir()
    (d / "nodes.dmp").write_text("")
    with pytest.raises(DataError):
        dump.user_index(d)
    assert list((tmp_path / "_cache").rglob("*.sqlite*")) == []


def test_tar_gz_source(tdump, tmp_path):
    tgz = tmp_path / "taxdump.tar.gz"
    with tarfile.open(tgz, "w:gz") as tf:
        for f in tdump.iterdir():
            tf.add(f, arcname=f.name)
    assert dump.TaxdumpDB(dump.user_index(tgz)).resolve("12")[0] == 500


def test_no_default_taxdump_and_env(tdump, monkeypatch):
    assert dump.locate() is None                       # 不猜 /mnt/g/taxdump
    monkeypatch.setenv("ORGANISE_SRA_TAXDUMP", str(tdump))
    assert dump.locate() is not None
    monkeypatch.setenv("ORGANISE_SRA_TAXDUMP", str(tdump / "nope"))
    with pytest.raises(DataError):
        dump.locate()                                   # 显式给的路径不存在要报错


def test_update_taxdump_md5(tdump, tmp_path):
    import hashlib
    tgz = tmp_path / "src.tar.gz"
    with tarfile.open(tgz, "w:gz") as tf:
        for f in tdump.iterdir():
            tf.add(f, arcname=f.name)
    md5 = hashlib.md5(tgz.read_bytes()).hexdigest()

    def good(url, dest):
        dest.write_text(md5 + "  taxdump.tar.gz\n") if url.endswith(".md5") else dest.write_bytes(tgz.read_bytes())

    def bad(url, dest):
        dest.write_text("0" * 32 + "  x\n") if url.endswith(".md5") else dest.write_bytes(b"junk")

    with pytest.raises(DataError):
        dump.update_taxdump(download=bad)
    assert not dump.tool_index().exists() and list(dump.tool_index().parent.glob("*.tmp")) == []
    p = dump.update_taxdump(download=good)
    assert p == dump.tool_index() and list(p.parent.glob("*.tar*")) == []
    assert dump.locate() == p                           # 之后 auto 自动用它


def test_resolver_order_taxdump_cache_ncbi(tdump):
    eu, t = fake_eutils([("efetch", XML)])
    r = Resolver("auto", str(tdump), eu)
    out = r.lookup(["500", "12", "41", "46594"])
    assert out["500"]["lineage_source"] == "taxdump" and out["12"]["merged_note"] == "merged 12->11->500"
    assert out["41"]["status"] == "deleted"
    assert out["46594"]["lineage_source"] == "ncbi" and out["46594"]["genus"] == "Harmothoe"
    assert len(t.urls) == 1
    eu2, t2 = fake_eutils([])
    out2 = Resolver("auto", str(tdump), eu2).lookup(["46594"])
    assert out2["46594"]["lineage_source"] == "cache" and t2.urls == []


def test_resolver_local_and_remote_modes(tdump):
    eu, t = fake_eutils([])
    out = Resolver("local", str(tdump), eu).lookup(["500", "46594"])
    assert out["46594"]["status"] == "not_found" and t.urls == []
    with pytest.raises(DataError):
        Resolver("local", None, eu).lookup(["500"])
    eu2, t2 = fake_eutils([("efetch", XML)])
    out = Resolver("remote", str(tdump), eu2, use_cache=False).lookup(["46594"])
    assert out["46594"]["lineage_source"] == "ncbi" and len(t2.urls) == 1
    eu3, _ = fake_eutils([("efetch", XML)])
    Resolver("remote", None, eu3, use_cache=False).lookup(["46594"])
    assert not (Path(dump.cache_dir()) / "taxa.sqlite").exists()      # --no-cache 不写缓存


def test_cache_is_sqlite_not_tsv(project):
    eu, _ = fake_eutils([("efetch", XML)])
    Resolver("remote", None, eu).lookup(["46594"])
    db = Path(dump.cache_dir()) / "taxa.sqlite"
    assert db.exists() and not (Path(dump.cache_dir()) / "taxonomy.tsv").exists()
    assert sqlite3.connect(db).execute("SELECT count(*) FROM lineage").fetchone()[0] >= 1


ENA_RUN = ("run_accession\ttax_id\tscientific_name\tstudy_accession\n"
           "SRR1\t46594\tHarmothoe\tPRJNA1\n")
ENA_PRJ = ("run_accession\ttax_id\tscientific_name\tstudy_accession\n"
           "ERR1\t46594\tHarmothoe\tPRJEB1\nERR2\t3682672\tx\tPRJEB1\n")


def run_taxa(args, rules, tmp_path, capsys=None):
    from organise_sra.curate.taxa import command
    eu, t = fake_eutils(rules)
    out = tmp_path / "t.tsv"
    rc = command.main([*args, "--out", str(out)], eutils=eu)
    rows = [ln.split("\t") for ln in out.read_text(encoding="utf-8").splitlines()] if out.exists() else []
    return rc, [dict(zip(rows[0], r)) for r in rows[1:]], t


def test_taxa_run_ena_first(tmp_path):
    rc, rows, t = run_taxa(["-r", "SRR1"], [("ena/portal/api/search", ENA_RUN), ("efetch", XML)], tmp_path)
    assert rc == 0 and rows[0]["taxid_source"] == "ena" and rows[0]["bioproject"] == "PRJNA1"
    assert rows[0]["genus"] == "Harmothoe" and rows[0]["rank"] == "genus" and "limit=0" in t.urls[0]
    assert "lineage_source" in rows[0] and "source" not in rows[0]


def test_taxa_project_and_taxids(tmp_path):
    rc, rows, t = run_taxa(["-p", "PRJEB1", "--taxids", "46594"],
                           [("ena/portal/api/filereport", ENA_PRJ), ("efetch", XML)], tmp_path)
    assert rc == 0 and [r["run"] for r in rows] == ["ERR1", "ERR2", ""]
    assert [r["taxid_source"] for r in rows] == ["ena", "ena", "input"] and rows[1]["species"].startswith("Alentiana")


def test_taxa_taxid_source_ncbi_skips_ena(tmp_path, monkeypatch):
    from organise_sra.catalog import source
    monkeypatch.setattr(source, "_runinfo_rows", lambda eu, runs: [{"Run": "SRR1", "TaxID": "46594.0",
                                                                      "BioProject": "PRJNA1"}])
    rc, rows, t = run_taxa(["-r", "SRR1", "--taxid-source", "ncbi"], [("efetch", XML)], tmp_path)
    assert rc == 0 and rows[0]["taxid_source"] == "ncbi" and not any("ena/" in u for u in t.urls)


def test_taxa_ena_miss_falls_back_to_ncbi(tmp_path, monkeypatch):
    from organise_sra.catalog import source
    monkeypatch.setattr(source, "_runinfo_rows", lambda eu, runs: [{"Run": "SRR1", "TaxID": "46594",
                                                                      "BioProject": "PRJNA1"}])
    rc, rows, _ = run_taxa(["-r", "SRR1"], [("ena/portal/api/search", "run_accession\ttax_id\n"), ("efetch", XML)],
                           tmp_path)
    assert rows[0]["taxid_source"] == "ncbi" and rows[0]["status"] == "ok"


def test_taxa_stdout_and_local(tdump, capsys, monkeypatch):
    assert cli.main(["taxa", "--taxids", "12", "41", "--taxdump", str(tdump), "--taxonomy-source", "local",
                     "--out", "-"]) == 0
    cap = capsys.readouterr()
    lines = cap.out.splitlines()
    assert lines[0].startswith("input\tinput_type") and len(lines) == 3 and "taxa" in cap.err
    assert "merged 12->11->500" in lines[1] and "\tEukaryota\t" in lines[1] and "deleted" in lines[2]


def test_taxa_errors_create_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["taxa"]) == 2
    assert cli.main(["taxa", "--taxids", "abc"]) == 2
    assert cli.main(["taxa", "bogus"]) == 2
    assert [p.name for p in tmp_path.iterdir() if not p.name.startswith("_")] == []


def test_taxonomy_step_unchanged_columns(project):
    from conftest import TAXON, load_step
    d = project
    d.mkdir(parents=True)
    (d / "runinfo.tsv").write_text("Run\tTaxID\nSRR1\t3682672\nSRR3\t46594\n")
    eu, _ = fake_eutils([("efetch", XML)])
    assert load_step("03_taxonomy").main(["--name", TAXON], eutils=eu) == 0
    head = (d / "taxonomy.tsv").read_text(encoding="utf-8").splitlines()[0]
    assert head == "TaxID\trank_derived\tphylum\tclass\torder\tfamily\tgenus\tspecies"
