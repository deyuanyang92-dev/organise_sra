"""stats: 类群 SRA 数据类型分布 (粗 / 精口径), 全离线."""
import csv
import json
import zipfile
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


def test_partial_taxon_preserves_metadata_in_notes_and_sidecars(tmp_path, monkeypatch, capsys):
    """stats 的类群检索遇到不可返回 UID: 统计 Notes 与保存的 RunInfo 都保留 partial 信息."""
    monkeypatch.chdir(tmp_path)

    def fake_run(ns, eutils=None):
        out = Path(ns.outdir)
        (out / "runinfo.tsv").write_text(
            "Run\tbases\tsize_MB\tLibraryStrategy\tLibrarySource\tLibrarySelection\tPlatform\tBioSample\tTaxID\n"
            "SRR1\t1000000000\t10\tWGS\tGENOMIC\tRANDOM\tILLUMINA\tS1\t1\n", encoding="utf-8")
        (out / "state").mkdir()
        (out / "lists").mkdir()
        (out / "state" / "manifest.json").write_text(json.dumps(
            {"partial": True, "problems": ["1 条记录 NCBI 无法返回, 已跳过 (见 lists/records_skipped.txt)"]}), encoding="utf-8")
        (out / "lists" / "records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(stats.runinfo, "run", fake_run)
    monkeypatch.setattr("organise_sra.core.network.require_route", lambda **k: None)
    out = tmp_path / "s.xlsx"
    keep = tmp_path / "kept" / "r.tsv"
    assert cli.main(["stats", "Polynoidae", "--no-log", "--out", str(out), "--keep", str(keep)]) == 0
    captured = capsys.readouterr().out
    assert "RunInfo 不完整 (partial)" in captured and "已跳过" in captured
    with zipfile.ZipFile(out) as z:
        blob = "".join(z.read(n).decode("utf-8", errors="ignore") for n in z.namelist() if n.endswith(".xml"))
    assert "RunInfo 不完整 (partial)" in blob and "已跳过" in blob
    assert (keep.with_name(keep.name + ".records_skipped.txt")).read_text(encoding="utf-8").split() == ["1", "22"]
    saved = json.loads((keep.with_name(keep.name + ".manifest.json")).read_text(encoding="utf-8"))
    assert saved["partial"] is True
    assert (out.with_name(out.name + ".records_skipped.txt")).exists()
    assert (out.with_name(out.name + ".manifest.json")).exists()


def test_saved_partial_runinfo_relays_metadata_to_notes_and_export(tmp_path, capsys):
    runinfo = tmp_path / "partial.tsv"
    runinfo.write_text(
        "Run\tbases\tsize_MB\tLibraryStrategy\tLibrarySource\tPlatform\tBioSample\tTaxID\n"
        "SRR1\t1000000000\t10\tWGS\tGENOMIC\tILLUMINA\tS1\t1\n", encoding="utf-8")
    (tmp_path / "partial.tsv.manifest.json").write_text(json.dumps({
        "partial": True,
        "problems": ["1 条记录 NCBI 无法返回, 已跳过 (见 partial.tsv.records_skipped.txt)"],
    }), encoding="utf-8")
    (tmp_path / "partial.tsv.records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
    out = tmp_path / "stats.xlsx"

    assert cli.main(["stats", str(runinfo), "--out", str(out)]) == 0
    captured = capsys.readouterr().out
    assert "RunInfo 不完整 (partial)" in captured and "已跳过" in captured
    with zipfile.ZipFile(out) as z:
        blob = "".join(z.read(n).decode("utf-8", errors="ignore") for n in z.namelist() if n.endswith(".xml"))
    assert "RunInfo 不完整 (partial)" in blob and "已跳过" in blob


def test_project_state_partial_metadata_reaches_stats_and_export(tmp_path, capsys):
    d = tmp_path / "Proj_sra"
    d.mkdir()
    table(d, [{"Run": "R1", "bases": "1e9", "size_MB": "5", "BioSample": "S", "TaxID": "1", "category_derived": "deep_WGS"}])
    (d / "state").mkdir()
    (d / "lists").mkdir()
    (d / "state" / "manifest.json").write_text(json.dumps({
        "partial": True,
        "problems": ["1 条记录 NCBI 无法返回, 已跳过 (见 lists/records_skipped.txt)"],
    }), encoding="utf-8")
    (d / "lists" / "records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
    out = tmp_path / "project.xlsx"

    assert cli.main(["stats", str(d), "--out", str(out)]) == 0
    captured = capsys.readouterr().out
    assert "RunInfo 不完整 (partial)" in captured and "已跳过" in captured
    with zipfile.ZipFile(out) as z:
        blob = "".join(z.read(n).decode("utf-8", errors="ignore") for n in z.namelist() if n.endswith(".xml"))
    assert "RunInfo 不完整 (partial)" in blob and "已跳过" in blob
    assert (out.with_name(out.name + ".manifest.json")).exists()
    assert (out.with_name(out.name + ".records_skipped.txt")).read_text(encoding="utf-8").split() == ["1", "22"]


def test_inventory_runinfo_partial_metadata_reaches_stats_and_export(tmp_path, capsys):
    d = tmp_path / "Proj_sra"
    d.mkdir()
    (d / "runinfo.tsv").write_text(
        "Run\tbases\tsize_MB\tLibraryStrategy\tLibrarySource\tLibrarySelection\tPlatform\tBioSample\tTaxID\n"
        "SRR1\t1000000000\t10\tWGS\tGENOMIC\tRANDOM\tILLUMINA\tS1\t1\n", encoding="utf-8")
    (d / "state").mkdir()
    (d / "lists").mkdir()
    (d / "state" / "manifest.json").write_text(json.dumps({
        "partial": True,
        "problems": ["1 条记录 NCBI 无法返回, 已跳过 (见 lists/records_skipped.txt)"],
    }), encoding="utf-8")
    (d / "lists" / "records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
    out = tmp_path / "inventory-stats.xlsx"

    assert cli.main(["stats", str(d / "runinfo.tsv"), "--out", str(out)]) == 0
    captured = capsys.readouterr().out
    assert "RunInfo 不完整 (partial)" in captured and "已跳过" in captured
    with zipfile.ZipFile(out) as z:
        blob = "".join(z.read(n).decode("utf-8", errors="ignore") for n in z.namelist() if n.endswith(".xml"))
    assert "RunInfo 不完整 (partial)" in blob and "已跳过" in blob
    assert json.loads((out.with_name(out.name + ".manifest.json")).read_text(encoding="utf-8"))["partial"] is True
    assert (out.with_name(out.name + ".records_skipped.txt")).read_text(encoding="utf-8").split() == ["1", "22"]


def test_inventory_overwrite_clears_stale_filename_sidecars(tmp_path, capsys):
    from conftest import FIX, TAXON

    d = tmp_path / "Proj_sra"
    d.mkdir()
    (d / "runinfo.tsv").write_text("Run\nSRR0\n", encoding="utf-8")
    (d / "runinfo.tsv.manifest.json").write_text(json.dumps({
        "partial": True,
        "problems": ["old partial fetch"],
    }), encoding="utf-8")
    (d / "runinfo.tsv.records_skipped.txt").write_text("1\t22\n", encoding="utf-8")

    assert cli.main(["inventory", "--only", "runinfo", "--name", TAXON,
                     "--runinfo-file", str(FIX / "runinfo.csv"), "--outdir", str(d)]) == 0
    capsys.readouterr()
    assert not (d / "runinfo.tsv.manifest.json").exists()
    assert not (d / "runinfo.tsv.records_skipped.txt").exists()

    out = tmp_path / "inventory-stats.xlsx"
    assert cli.main(["stats", str(d / "runinfo.tsv"), "--out", str(out)]) == 0
    captured = capsys.readouterr().out
    assert "RunInfo 不完整 (partial)" not in captured
    assert "已跳过" not in captured
    assert not (out.with_name(out.name + ".manifest.json")).exists()
    assert not (out.with_name(out.name + ".records_skipped.txt")).exists()

    # Even if a stale filename sidecar reappears, project state wins for a project runinfo.tsv.
    (d / "runinfo.tsv.manifest.json").write_text(json.dumps({"partial": True}), encoding="utf-8")
    (d / "runinfo.tsv.records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
    assert cli.main(["stats", str(d / "runinfo.tsv"), "--out", str(out)]) == 0
    captured = capsys.readouterr().out
    assert "RunInfo 不完整 (partial)" not in captured
    assert not (out.with_name(out.name + ".manifest.json")).exists()


def test_fetch_over_inventory_runinfo_updates_project_provenance(tmp_path, monkeypatch, capsys):
    from conftest import FIX, TAXON

    import organise_sra.catalog.runinfo_file as runinfo_file

    d = tmp_path / "Proj_sra"
    d.mkdir()
    assert cli.main(["inventory", "--only", "runinfo", "--name", TAXON,
                     "--runinfo-file", str(FIX / "runinfo.csv"), "--outdir", str(d)]) == 0
    capsys.readouterr()

    def fake_run(ns, eutils=None, skipped_path=None):
        st = Path(ns.outdir)
        st.mkdir(parents=True, exist_ok=True)
        (st / "runinfo.tsv").write_text(
            "Run\tbases\tsize_MB\tLibraryStrategy\tLibrarySource\tPlatform\tBioSample\tTaxID\n"
            "SRR1\t1000000000\t10\tWGS\tGENOMIC\tILLUMINA\tS1\t1\n", encoding="utf-8")
        (st / "state").mkdir(exist_ok=True)
        (st / "state" / "manifest.json").write_text(json.dumps({
            "partial": True,
            "problems": ["1 条记录 NCBI 无法返回, 已跳过 (见 runinfo.tsv.records_skipped.txt)"],
        }), encoding="utf-8")
        if skipped_path is not None:
            Path(skipped_path).write_text("1\t22\n", encoding="utf-8")
        else:
            (st / "lists").mkdir(exist_ok=True)
            (st / "lists" / "records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(runinfo_file.runinfo, "run", fake_run)
    out_file = d / "runinfo.tsv"
    assert runinfo_file.main(["--taxon", TAXON, "--taxid", "46593", "--out", str(out_file)]) == 0
    capsys.readouterr()
    project_manifest = json.loads((d / "state" / "manifest.json").read_text(encoding="utf-8"))
    assert project_manifest["partial"] is True
    assert (d / "lists" / "records_skipped.txt").read_text(encoding="utf-8").split() == ["1", "22"]

    stats_out = tmp_path / "fresh-fetch-stats.xlsx"
    assert cli.main(["stats", str(out_file), "--out", str(stats_out)]) == 0
    captured = capsys.readouterr().out
    assert "RunInfo 不完整 (partial)" in captured
    assert json.loads(stats_out.with_name(stats_out.name + ".manifest.json").read_text(encoding="utf-8"))["partial"] is True
    assert stats_out.with_name(stats_out.name + ".records_skipped.txt").read_text(encoding="utf-8").split() == ["1", "22"]


def test_stats_keep_writes_complete_project_manifest_and_clears_skipped(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "Proj_sra"
    d.mkdir()
    (d / "runinfo.tsv").write_text(
        "Run\tbases\tsize_MB\tLibraryStrategy\tLibrarySource\tLibrarySelection\tPlatform\tBioSample\tTaxID\n"
        "SRR1\t1000000000\t10\tWGS\tGENOMIC\tRANDOM\tILLUMINA\tS1\t1\n", encoding="utf-8")
    (d / "state").mkdir()
    (d / "lists").mkdir()
    (d / "state" / "manifest.json").write_text(json.dumps({"partial": True}), encoding="utf-8")
    (d / "lists" / "records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
    complete = {"partial": False, "ok": True, "scope": "all", "key": "scope=all|txid46593", "incremental": False}

    def fake_run(ns, eutils=None):
        out = Path(ns.outdir)
        (out / "runinfo.tsv").write_text(
            "Run\tbases\tsize_MB\tLibraryStrategy\tLibrarySource\tLibrarySelection\tPlatform\tBioSample\tTaxID\n"
            "SRR1\t1000000000\t10\tWGS\tGENOMIC\tRANDOM\tILLUMINA\tS1\t1\n", encoding="utf-8")
        (out / "state").mkdir()
        (out / "state" / "manifest.json").write_text(json.dumps(complete), encoding="utf-8")
        return 0

    monkeypatch.setattr(stats.runinfo, "run", fake_run)
    monkeypatch.setattr("organise_sra.core.network.require_route", lambda **k: None)
    assert cli.main(["stats", "Polynoidae", "--no-log", "--keep", str(d / "runinfo.tsv")]) == 0
    capsys.readouterr()
    assert json.loads((d / "state" / "manifest.json").read_text(encoding="utf-8")) == complete
    assert not (d / "lists" / "records_skipped.txt").exists()
    assert not (d / "runinfo.tsv.manifest.json").exists()
    assert not (d / "runinfo.tsv.records_skipped.txt").exists()


def test_stats_keep_existing_project_invalidates_annotations(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "Proj_sra"
    d.mkdir()
    (d / "runinfo.tsv").write_text("Run\nSRR1\n", encoding="utf-8")
    (d / "annotate.tsv").write_text("Run\nSRR1\n", encoding="utf-8")
    (d / "state").mkdir()
    (d / "lists").mkdir()
    (d / "state" / "manifest.json").write_text(json.dumps({"date": "2026-12-01", "incremental": True}), encoding="utf-8")
    (d / "state" / "runs_changed.txt").write_text("SRR9\n", encoding="utf-8")
    complete = {"partial": False, "date": "2026-12-24", "incremental": True, "key": "scope=all|txid46593"}

    def fake_run(ns, eutils=None):
        out = Path(ns.outdir)
        (out / "runinfo.tsv").write_text(
            "Run\tbases\tsize_MB\tLibraryStrategy\tLibrarySource\tLibrarySelection\tPlatform\tBioSample\tTaxID\n"
            "SRR1\t1000000000\t10\tWGS\tGENOMIC\tRANDOM\tILLUMINA\tS1\t1\n"
            "SRR2\t1000000000\t10\tWGS\tGENOMIC\tRANDOM\tILLUMINA\tS2\t1\n", encoding="utf-8")
        (out / "state").mkdir()
        (out / "state" / "manifest.json").write_text(json.dumps(complete), encoding="utf-8")
        return 0

    monkeypatch.setattr(stats.runinfo, "run", fake_run)
    monkeypatch.setattr("organise_sra.core.network.require_route", lambda **k: None)
    assert cli.main(["stats", "Polynoidae", "--no-log", "--keep", str(d / "runinfo.tsv")]) == 0
    capsys.readouterr()
    assert json.loads((d / "state" / "manifest.json").read_text(encoding="utf-8")) == complete
    changed = (d / "state" / "runs_changed.txt").read_text(encoding="utf-8").split()
    assert changed == ["SRR9", "SRR1", "SRR2"]


def test_file_stats_export_syncs_and_clears_partial_sidecars(tmp_path, capsys):
    partial = tmp_path / "partial.tsv"
    partial.write_text(
        "Run\tbases\tsize_MB\tLibraryStrategy\tLibrarySource\tPlatform\tBioSample\tTaxID\n"
        "SRR1\t1000000000\t10\tWGS\tGENOMIC\tILLUMINA\tS1\t1\n", encoding="utf-8")
    (tmp_path / "partial.tsv.manifest.json").write_text(json.dumps({
        "partial": True,
        "problems": ["1 条记录 NCBI 无法返回, 已跳过 (见 partial.tsv.records_skipped.txt)"],
    }), encoding="utf-8")
    (tmp_path / "partial.tsv.records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
    out = tmp_path / "stats.csv"

    assert cli.main(["stats", str(partial), "--out", str(out)]) == 0
    assert "RunInfo 不完整 (partial)" in capsys.readouterr().out
    assert json.loads((tmp_path / "stats.csv.manifest.json").read_text(encoding="utf-8"))["partial"] is True
    assert (tmp_path / "stats.csv.records_skipped.txt").read_text(encoding="utf-8").split() == ["1", "22"]

    assert cli.main(["stats", str(FIX), "--out", str(out)]) == 0
    capsys.readouterr()
    assert not (tmp_path / "stats.csv.manifest.json").exists()
    assert not (tmp_path / "stats.csv.records_skipped.txt").exists()
