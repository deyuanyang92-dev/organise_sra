"""stats: 类群 SRA 数据类型分布 (粗 / 精口径), 全离线."""
import csv
from pathlib import Path

import pytest

from organise_sra.catalog.classify import dist_type
from organise_sra.cli import main as cli
from organise_sra.curate import stats

FIX = Path(__file__).parent / "fixtures" / "runinfo.csv"


def table(tmp_path, rows, name="table.tsv"):
    cols = ["Run", "bases", "size_MB", "BioSample", "TaxID", "family", "genus", "species", "category_derived",
            "rna_type_derived", "LibraryStrategy", "LibrarySource", "Platform", "LibrarySelection"]
    p = tmp_path / name
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(cols)
        for r in rows:
            w.writerow([r.get(c, "") for c in cols])
    return p


def test_coarse_type_and_default_unchanged():
    r = {"category_derived": "RNA-Seq", "LibrarySource": "TRANSCRIPTOMIC", "rna_type_derived": "scRNA"}
    assert dist_type(r) == "scRNA"                       # 精口径行为不变
    assert dist_type(r, coarse=True) == "RNA-Seq_unsplit"
    r["LibrarySource"] = "TRANSCRIPTOMIC SINGLE CELL"
    assert dist_type(r, coarse=True) == "scRNA"
    assert dist_type({"category_derived": "long_read_RNA"}, coarse=True) == "long_RNA"
    assert dist_type({"category_derived": "RNA-Seq"}) == "bulk_RNA"


def test_coarse_runinfo_file_with_rank_and_out(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    t = table(tmp_path, [])  # noqa: F841 (占位: 保证同目录有 table.tsv 时 csv 输入不受影响)
    assert cli.main(["stats", str(FIX), "--out", "s.tsv"]) == 0
    out = capsys.readouterr().out
    assert "RNA-Seq_unsplit" in out and "shallow_WGS" in out and "download_GB" in out and "# 口径: coarse" in out
    rows = list(csv.DictReader(open("s.tsv", encoding="utf-8"), delimiter="\t"))
    assert [r["data_type"] for r in rows][:1] == ["shallow_WGS"] and "n_taxids" not in rows[0]
    wgs = rows[0]
    assert wgs["n_runs"] == "2" and float(wgs["total_Gb"]) == 3.0
    assert float(wgs["download_GB"]) == round(1200 * 1048576 / 1e9, 3)
    assert not any(p.name.endswith("_sra") for p in tmp_path.iterdir())    # 不建项目目录


def test_fine_mode_table_rank_and_n_taxids(tmp_path, capsys):
    p = table(tmp_path, [
        {"Run": "R1", "bases": "2e9", "size_MB": "10", "BioSample": "S1", "TaxID": "1", "family": "F1", "category_derived": "RNA-Seq",
         "rna_type_derived": "scRNA", "LibrarySource": "TRANSCRIPTOMIC"},
        {"Run": "R2", "bases": "1e9", "size_MB": "0", "BioSample": "S2", "TaxID": "2", "family": "F1", "category_derived": "RNA-Seq",
         "rna_type_derived": "bulk_RNA"},
        {"Run": "R3", "bases": "0", "size_MB": "0", "BioSample": "S3", "TaxID": "3", "family": "F2", "category_derived": "deep_WGS"},
        {"Run": "R4", "bases": "5e9", "size_MB": "100", "BioSample": "S4", "TaxID": "4", "family": "", "category_derived": "deep_WGS"}])
    out = tmp_path / "o.csv"
    assert cli.main(["stats", str(p), "--rank", "family", "--out", str(out)]) == 0
    rows = list(csv.DictReader(open(out, encoding="utf-8")))
    assert list(rows[0]) == ["family", "data_type", "n_taxids", "n_samples", "n_runs", "total_Gb", "download_GB"]
    key = {(r["family"], r["data_type"]): r for r in rows}
    assert ("F1", "scRNA") in key and ("F1", "bulk_RNA") in key and ("(unassigned)", "deep_WGS") in key
    assert ("F2", "deep_WGS") not in key                                  # bases=0 不统计
    text = capsys.readouterr().out
    assert "bases=0 的 run 1 个" in text and "size_MB=0 的 run 1 个" in text and "MiB" in text


def test_dir_source_and_xlsx_notes(tmp_path):
    d = tmp_path / "X_sra"
    d.mkdir()
    table(d, [{"Run": "R1", "bases": "1e9", "size_MB": "5", "BioSample": "S", "TaxID": "1", "category_derived": "deep_WGS"}])
    assert cli.main(["stats", str(d), "--out", str(tmp_path / "s.xlsx")]) == 0
    import zipfile
    names = zipfile.ZipFile(tmp_path / "s.xlsx").read("xl/workbook.xml").decode()
    assert "Stats" in names and "Notes" in names


def test_coarse_on_table_and_type_warning(tmp_path, capsys):
    p = table(tmp_path, [{"Run": "R1", "bases": "1e9", "size_MB": "5", "BioSample": "S", "TaxID": "1",
                          "LibraryStrategy": "RNA-Seq", "LibrarySource": "TRANSCRIPTOMIC", "Platform": "ILLUMINA",
                          "category_derived": "RNA-Seq", "rna_type_derived": "scRNA"}])
    assert cli.main(["stats", str(p), "--mode", "coarse", "--type", "bulk-rna,hifi"]) == 0
    cap = capsys.readouterr()
    assert "警告" in cap.err and "bulk-rna" in cap.err and "inventory" in cap.err
    assert "RNA-Seq_unsplit" in cap.out
    cli.main(["stats", str(p), "--mode", "coarse", "--type", "WGS"])
    assert "警告" not in capsys.readouterr().err


@pytest.mark.parametrize("arg", ["nope/x", "list.txt", "missing.tsv", "a.csv", "b.xlsx"])
def test_missing_path_like_source_is_file_error(tmp_path, monkeypatch, capsys, arg):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["stats", arg]) == 1
    assert "找不到文件" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_fine_mode_needs_table_and_bad_inputs(tmp_path, capsys):
    assert cli.main(["stats", str(FIX), "--mode", "fine"]) == 2
    assert cli.main(["stats", str(FIX), "--out", "x.parquet"]) == 2
    assert cli.main(["stats", str(tmp_path)]) == 1                       # 目录里没有 table.tsv
    assert cli.main(["stats", str(FIX), "--taxon", "Foo"]) == 2           # 位置参数与 --taxon 冲突
    capsys.readouterr()


def test_taxon_source_fetches_without_saving(tmp_path, monkeypatch, capsys):
    """类群名走 NCBI: 默认不落盘; --keep 才保存 RunInfo."""
    monkeypatch.chdir(tmp_path)
    seen = {}

    def fake_run(ns, eutils=None):
        seen["taxon"] = ns.taxon
        (Path(ns.outdir) / "runinfo.tsv").write_text(
            "Run\tbases\tsize_MB\tLibraryStrategy\tLibrarySource\tLibrarySelection\tPlatform\tBioSample\tTaxID\n"
            "SRR1\t1000000000\t10\tWGS\tGENOMIC\tRANDOM\tILLUMINA\tS1\t1\n", encoding="utf-8")
        return 0
    monkeypatch.setattr(stats.runinfo, "run", fake_run)
    monkeypatch.setattr("organise_sra.core.network.require_route", lambda **k: None)
    assert cli.main(["stats", "Polynoidae", "--no-log"]) == 0
    assert seen["taxon"] == "Polynoidae" and list(tmp_path.iterdir()) == []
    assert cli.main(["stats", "Polynoidae", "--no-log", "--keep"]) == 0
    assert (tmp_path / "Polynoidae_runinfo.tsv").exists()
    assert cli.main(["stats", "Polynoidae", "--no-log", "--keep", "k/r.tsv"]) == 0
    assert (tmp_path / "k" / "r.tsv").exists()
    capsys.readouterr()
