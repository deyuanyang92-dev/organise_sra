"""WGA / mt_assembly / id_level / brief / dist / clean / worms (离线)."""
import json
import urllib.parse

from conftest import TAXON, load_step
from test_classify import R, run
from test_table import setup
from xlsx_read import Book

from organise_sra.catalog.classify import classify_runs, id_level
from organise_sra.cli import main as cli
from organise_sra.curate.reports.dist import dist_rows
from organise_sra.taxonomy import worms


def test_wga_same_thresholds_as_wgs():
    df = classify_runs([run(strategy="WGA", gb=3.0), run(run="R2", bs="S2", strategy="WGA", gb=0.1),
                        run(run="R3", bs="S3", strategy="WGA", gb=12)], R)
    assert [r["category_derived"] for r in df] == ["shallow_WGS", "shallow_WGS", "deep_WGS"]
    assert "WGA" in df[0]["category_rule_derived"]


def test_wga_and_wgs_same_biosample_summed_and_metagenomic_excluded():
    df = classify_runs([run(gb=1.0), run(run="R2", strategy="WGA", gb=1.5)], R)
    assert {r["sample_total_Gb_derived"] for r in df} == {2.5}
    assert classify_runs([run(strategy="WGA", src="METAGENOMIC", gb=5)], R)[0]["category_derived"] == "WGS_metagenomic"


def test_mt_assembly_threshold_and_scope():
    rows = [run(run="A", bs="A", gb=1.99), run(run="B", bs="B", gb=2.0), run(run="C", bs="C", strategy="RNA-Seq", gb=9),
            run(run="D", bs="D", src="METAGENOMIC", gb=9), run(run="E", bs="E", plat="PACBIO_SMRT", gb=30)]
    assert [r["mt_assembly_derived"] for r in classify_runs(rows, R)] == ["unlikely", "likely", "na", "na", "likely"]
    assert classify_runs([run(gb=5)], dict(R, mt_min_gb=6))[0]["mt_assembly_derived"] == "unlikely"


def test_id_level():
    t = lambda **k: id_level(dict({"rank_derived": "species", "family": "F", "genus": "G", "species": "G x"}, **k))  # noqa: E731
    assert t(ScientificName="G x") == ("species", "")
    assert t(ScientificName="G sp. A1769", species="G sp. A1769") == ("genus", "sp.")
    assert t(ScientificName="G cf. x") == ("species", "cf.")
    assert t(rank_derived="genus", species="") == ("genus", "")
    assert t(rank_derived="family", genus="", species="") == ("family", "")
    assert t(rank_derived="order", family="", genus="", species="") == ("higher", "")


ROWS = ["SRR1\tX1\tWGS\tRANDOM\tGENOMIC\tPAIRED\tILLUMINA\t3000000000\tP1\tS1\t11\tA b\n",
        "SRR2\tX2\tWGA\tRANDOM\tGENOMIC\tPAIRED\tILLUMINA\t1000000000\tP1\tS2\t12\tA sp. Z\n",
        "SRR3\tX3\tRNA-Seq\tcDNA\tTRANSCRIPTOMIC\tPAIRED\tILLUMINA\t5000000000\tP1\tS3\t11\tA b\n"]
TAX = ("TaxID\trank_derived\tphylum\tclass\torder\tfamily\tgenus\tspecies\n"
       "11\tspecies\tAnnelida\t\t\tF\tA\tA b\n12\tspecies\tAnnelida\t\t\tF\tA\tA sp. Z\n")


def test_brief_default_columns_and_add(project):
    d = setup(project, ROWS, None, TAX)
    assert load_step("04_table").main(["--name", TAXON]) == 0
    assert cli.main(["report", "brief", "--name", TAXON, "--add", "BioProject"]) == 0
    lines = (d / "brief.tsv").read_text().splitlines()
    assert lines[0] == "family\tgenus\tspecies\tdata_type\taccession\tBioProject"
    assert "F\tA\t\tshallow_WGS\tSRR2\tP1" in lines            # 只到属: 种列留空
    assert "F\tA\tA b\tshallow_WGS\tSRR1\tP1" in lines
    assert list((project / "reports").glob("*_brief_*.xlsx"))
    assert cli.main(["report", "brief", "--name", TAXON, "--type", "RNA-Seq"]) == 2     # 有歧义, 改用 RNA / bulk_RNA
    assert cli.main(["report", "brief", "--name", TAXON, "--type", "bulk_RNA"]) == 0
    assert len((d / "brief.tsv").read_text().splitlines()) == 2
    assert cli.main(["report", "brief", "--name", TAXON, "--type", "RNA"]) == 0          # 别名同样可用
    assert len((d / "brief.tsv").read_text().splitlines()) == 2


def test_dist_groups_by_taxid(project):
    d = setup(project, ROWS, None, TAX)
    load_step("04_table").main(["--name", TAXON])
    assert cli.main(["report", "dist", "--name", TAXON]) == 0
    rows = dist_rows([dict(zip(c := (d / "table.tsv").read_text().splitlines()[0].split("\t"), x.split("\t")))
                      for x in (d / "table.tsv").read_text().splitlines()[1:]])
    assert {(r["TaxID"], r["data_type"]): (r["n_samples"], r["n_runs"]) for r in rows} == {
        ("11", "shallow_WGS"): (1, 1), ("11", "bulk_RNA"): (1, 1), ("12", "shallow_WGS"): (1, 1)} and c
    wb = Book(next((project / "reports").glob("*_dist_*.xlsx")))
    assert wb.sheetnames == ["Summary", "Long", "Matrix"]
    summ = wb.values("Summary")
    assert summ[0][:4] == ["family", "genus", "shallow_WGS", "bulk_RNA"] and summ[-1][0] == "TOTAL"
    assert all(isinstance(x, (int, float)) for row in summ[1:] for x in row[2:])     # 数值块为纯数字


def test_dist_splits_long_reads():
    from organise_sra.catalog.classify import add_long_type
    from organise_sra.curate.reports.dist import dist_type, summary_table
    base = {"family": "F", "genus": "G", "TaxID": "1", "LibraryStrategy": "WGS", "LibrarySource": "GENOMIC",
            "category_derived": "long_read_WGS", "bases": "2000000000"}
    rows = add_long_type([
        {**base, "Run": "R1", "sample_key_derived": "S1", "Platform": "PACBIO_SMRT", "Model": "Revio"},
        {**base, "Run": "R2", "sample_key_derived": "S2", "Platform": "PACBIO_SMRT", "Model": "Sequel II"},
        {**base, "Run": "R3", "sample_key_derived": "S3", "Platform": "PACBIO_SMRT", "Model": "Sequel",
         "experiment_title": "subreads"},
        {**base, "Run": "R4", "sample_key_derived": "S4", "Platform": "OXFORD_NANOPORE", "Model": "MinION"},
        {**base, "Run": "R5", "sample_key_derived": "S4", "Platform": "OXFORD_NANOPORE", "Model": "MinION",
         "LibraryStrategy": "RNA-Seq", "LibrarySource": "TRANSCRIPTOMIC", "category_derived": "long_read_RNA"},
        {**base, "Run": "R6", "sample_key_derived": "S5", "Platform": "ILLUMINA", "category_derived": "shallow_WGS",
         "Model": "NovaSeq"}])
    assert [dist_type(r) for r in rows] == ["HiFi", "HiFi", "CLR", "ONT", "long_RNA", "shallow_WGS"]
    cols, out = summary_table(rows)
    assert cols[:8] == ["family", "genus", "shallow_WGS", "HiFi", "CLR", "ONT", "long_RNA", "n_samples"]
    g, tot = out
    assert (g["HiFi"], g["CLR"], g["ONT"], g["long_RNA"], g["shallow_WGS"]) == (2, 1, 1, 1, 1)
    assert g["n_samples"] == 5 and g["Gb_HiFi"] == 4.0 and tot["family"] == "TOTAL" and tot["n_samples"] == 5


def test_dist_splits_rna_and_drops_empty(project, capsys):
    from organise_sra.curate.reports.dist import dist_type
    r = {"category_derived": "RNA-Seq", "rna_type_derived": "scRNA"}
    assert dist_type(r) == "scRNA" and dist_type({**r, "rna_type_derived": "bulk_RNA"}) == "bulk_RNA"
    assert dist_type({"category_derived": "long_read_RNA", "rna_type_derived": "long_RNA"}) == "long_RNA"
    d = setup(project, ROWS + ["SRR4\tX4\tWGS\tRANDOM\tGENOMIC\tPAIRED\tILLUMINA\t0\tP9\tS4\t11\tA b\n"], None, TAX)
    assert load_step("04_table").main(["--name", TAXON]) == 0
    assert "bases=0" in capsys.readouterr().out and "P9" in (d / "lists" / "empty_runs.tsv").read_text()
    assert "SRR4" in (d / "table.tsv").read_text() and "SRR4" not in (d / "samples.tsv").read_text()
    assert cli.main(["report", "dist", "--name", TAXON]) == 0
    assert "SRR4" not in (d / "dist.tsv").read_text() and "P9" in capsys.readouterr().out


def test_dist_propagates_partial_runinfo_to_notes_and_sidecars(project, capsys):
    d = setup(project, ROWS, None, TAX)
    assert load_step("04_table").main(["--name", TAXON]) == 0
    (d / "state" / "manifest.json").write_text(json.dumps({
        "partial": True,
        "problems": ["1 条记录 NCBI 无法返回, 已跳过 (见 lists/records_skipped.txt)"],
    }), encoding="utf-8")
    (d / "lists" / "records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
    assert cli.main(["report", "dist", "--name", TAXON]) == 0
    assert "RunInfo 不完整 (partial)" in capsys.readouterr().out
    report = next((project / "reports").glob("*_dist_*.xlsx"))
    wb = Book(report)
    assert "Notes" in wb.sheetnames
    assert any("RunInfo 不完整 (partial)" in str(row) for row in wb.values("Notes"))
    for out in (report, d / "dist.tsv", d / "dist_summary.tsv"):
        assert out.with_name(out.name + ".records_skipped.txt").read_text(encoding="utf-8").split() == ["1", "22"]
        manifest = json.loads(out.with_name(out.name + ".manifest.json").read_text(encoding="utf-8"))
        assert manifest["partial"] is True


def test_clean_keeps_incremental_inputs(project):
    d = setup(project, ROWS, None, TAX)
    (d / "state").mkdir(exist_ok=True)
    (d / "state" / "sra_uids.txt").write_text("1\n")
    (d / "state" / "update_history.tsv").write_text("x\n")
    load_step("04_table").main(["--name", TAXON])
    cli.main(["report", "brief", "--name", TAXON])
    assert cli.main(["clean", "--name", TAXON, "--dry-run"]) == 0 and (d / "table.tsv").exists()
    assert cli.main(["clean", "--name", TAXON]) == 0
    for gone in ("table.tsv", "samples.tsv", "species_summary.tsv", "table.stamp.json"):
        assert not (d / gone).exists()
    for kept in ("runinfo.tsv", "taxonomy.tsv", "state/manifest.json", "state/sra_uids.txt", "state/update_history.tsv",
                 "brief.tsv"):
        assert (d / kept).exists()
    assert list((project / "reports").glob("*_SRA_*.xlsx"))
    assert load_step("04_table").main(["--name", TAXON]) == 0 and (d / "table.tsv").exists()   # 可再生


def test_table_mt_min_gb_param(project):
    d = setup(project, ROWS, None, TAX)
    load_step("04_table").main(["--name", TAXON, "--mt-min-gb", "3.5"])
    t = (d / "table.tsv").read_text().splitlines()
    h = t[0].split("\t")
    assert [dict(zip(h, x.split("\t")))["mt_assembly_derived"] for x in t[1:]] == ["unlikely", "unlikely", "na"]


def fake_worms(url):
    names = [urllib.parse.unquote(url.split("?", 1)[0].rsplit("/", 1)[1])]
    db = {"Travisia": [{"AphiaID": 1, "status": "accepted", "valid_name": "Travisia", "valid_AphiaID": 1,
                        "phylum": "Annelida", "order": "Opheliida", "family": "Travisiidae", "genus": "Travisia",
                        "match_type": "exact"}],
          "Old name": [{"AphiaID": 2, "status": "unaccepted", "valid_name": "New name", "valid_AphiaID": 3,
                        "phylum": "Annelida", "family": "Old", "match_type": "exact"}],
          "New name": [{"AphiaID": 3, "status": "accepted", "valid_name": "New name", "valid_AphiaID": 3,
                        "phylum": "Annelida", "family": "NewFam", "match_type": "exact"}],
          "Dup": [{"AphiaID": 5, "status": "accepted", "valid_AphiaID": 5, "phylum": "Annelida", "family": "X"},
                  {"AphiaID": 6, "status": "accepted", "valid_AphiaID": 6, "phylum": "Annelida", "family": "Y"}],
          "Homo": [{"AphiaID": 7, "status": "accepted", "valid_AphiaID": 7, "phylum": "Chordata", "family": "Z"},
                   {"AphiaID": 8, "status": "accepted", "valid_AphiaID": 8, "phylum": "Annelida", "family": "W"}]}
    return json.dumps(db.get(names[0], []))


def test_worms_match_synonym_homonym_unmatched(project):
    tax = ("TaxID\trank_derived\tphylum\tclass\torder\tfamily\tgenus\tspecies\n"
           "1\tgenus\tAnnelida\t\t\tOpheliidae\tTravisia\t\n"
           "2\tspecies\tAnnelida\t\t\tOld\tOld\tOld name\n"
           "3\tspecies\tAnnelida\t\t\tF\tDup\tDup\n"
           "4\tspecies\tAnnelida\t\t\tF\tHomo\tHomo\n"
           "5\tspecies\tAnnelida\t\t\tF\tNope\tNope\n"
           "6\tspecies\tAnnelida\t\t\tF\tTravisia\tTravisia sp. A12\n")
    d = setup(project, ROWS, None, tax)
    assert worms.main(["--name", TAXON], fetch=fake_worms) == 0
    t = {r.split("\t")[0]: dict(zip(worms.COLS, r.split("\t"))) for r in (d / "worms.tsv").read_text().splitlines()[1:]}
    assert t["1"]["worms_family"] == "Travisiidae" and t["1"]["family_agree"] == "false"
    assert t["2"]["worms_family"] == "NewFam" and t["2"]["worms_valid_name"] == "New name"   # 异名取有效名分类
    assert t["4"]["worms_family"] == "W"                                                    # 同名异物按门过滤
    assert t["6"]["query_name"] == "Travisia" and t["6"]["query_level"] == "genus"           # sp. 按属查
    un = (d / "worms_unmatched.txt").read_text()
    assert "3\tDup\tambiguous" in un and "5\tNope\tno_match" in un
