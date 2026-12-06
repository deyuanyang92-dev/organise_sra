"""download --merge: 按 BioSample / BioProject 合并 fastq.gz (全部离线)."""
import gzip
import os

import pytest
from conftest import TAXON
from test_download import fake_kf, gz

from organise_sra.acquire import merge
from organise_sra.cli.commands import download
from organise_sra.core.exceptions import DataError, UsageError

# run -> (BioSample, BioProject, 布局)
RUNS = {
    "SRR1": ("S1", "P1", "pe"), "SRR2": ("S1", "P1", "pe"), "SRR3": ("S2", "P1", "pe"),
    "SRR4": ("S3", "P2", "se"), "SRR5": ("S3", "P2", "se"),
}


def text(run, i):
    return f"@{run}.{i}\nACGT\n+\nIIII\n"


def setup(project, runs=RUNS, partial=()):
    (project / "lists").mkdir(parents=True)
    (project / "lists" / "run_list_default.txt").write_text("".join(r + "\n" for r in runs))
    rows = ["Run\tBioSample\tBioProject\tScientificName"] + [
        f"{r}\t{s}\t{p}\tSp{s}" for r, (s, p, _) in runs.items()]
    (project / "runinfo.tsv").write_text("\n".join(rows) + "\n")
    fq = project / "fastq"
    fq.mkdir()
    for r, (_, _, lay) in runs.items():
        if lay == "pe":
            gz(fq / f"{r}_1.fastq.gz", text(r, 1))
            gz(fq / f"{r}_2.fastq.gz", text(r, 2))
        elif lay == "se":
            gz(fq / f"{r}.fastq.gz", text(r, 0))
    return fq


def go(project, tmp_path, *extra):
    return download.main(["--name", TAXON, "--kingfisher-bin", fake_kf(tmp_path) if not (tmp_path / "bin").exists()
                          else str(tmp_path / "bin" / "kingfisher"), "--no-check", *extra])


def read(p):
    with gzip.open(p, "rt") as f:
        return f.read()


def manifest(project):
    lines = (project / "merged" / "merge_manifest.tsv").read_text().splitlines()
    cols = lines[0].split("\t")
    return {(r.split("\t")[0], r.split("\t")[1]): dict(zip(cols, r.split("\t"))) for r in lines[1:]}


def test_sample_merge_pe_se_and_single(project, tmp_path):
    setup(project)
    assert go(project, tmp_path, "--merge", "sample") == 0
    m = project / "merged"
    assert read(m / "S1_1.fastq.gz") == text("SRR1", 1) + text("SRR2", 1)           # 按 accession 排序, 内容与顺序一致
    assert read(m / "S1_2.fastq.gz") == text("SRR1", 2) + text("SRR2", 2)
    assert read(m / "S3.fastq.gz") == text("SRR4", 0) + text("SRR5", 0)
    assert read(m / "S2_1.fastq.gz") == text("SRR3", 1)                              # 单 run 分组也产出统一命名
    assert os.path.samefile(m / "S2_1.fastq.gz", project / "fastq" / "SRR3_1.fastq.gz")   # 硬链接
    mf = manifest(project)
    assert mf[("S1", "paired")]["status"] == "merged" and mf[("S1", "paired")]["runs"] == "SRR1;SRR2"
    assert mf[("S2", "paired")]["status"] == "linked"
    assert mf[("S3", "single")]["size_bytes"] == str((m / "S3.fastq.gz").stat().st_size)
    assert (project / "fastq" / "SRR1_1.fastq.gz").exists()                           # 原文件保留
    assert not list(m.glob("*.tmp"))


def test_project_merge_warns_multi_sample(project, tmp_path, capsys):
    setup(project)
    assert go(project, tmp_path, "--merge", "project", "--merged-dir", str(project / "m2")) == 0
    m = project / "m2"
    assert read(m / "P1_1.fastq.gz") == text("SRR1", 1) + text("SRR2", 1) + text("SRR3", 1)
    assert read(m / "P2.fastq.gz") == text("SRR4", 0) + text("SRR5", 0)
    assert "P1: 含 2 个 BioSample" in capsys.readouterr().err


def test_project_key_prefers_runinfo_biosampleproject_over_input():
    rows = [{"Run": "SRR1", "BioProject": "PRJ_SUB", "input_bioproject": "PRJ_UMB"},
            {"Run": "SRR2", "BioProject": "", "input_bioproject": "PRJ_UMB"}]
    key, _ = merge.collect_meta(["SRR1", "SRR2"], "project", [rows])
    assert key == {"SRR1": "PRJ_SUB", "SRR2": "PRJ_UMB"}


def test_mixed_se_pe_in_one_group_merged_separately(project, tmp_path, capsys):
    runs = {"SRR1": ("S1", "P1", "pe"), "SRR2": ("S1", "P1", "pe"), "SRR3": ("S1", "P1", "se")}
    setup(project, runs)
    assert go(project, tmp_path, "--merge", "sample") == 0
    m = project / "merged"
    assert read(m / "S1_1.fastq.gz") == text("SRR1", 1) + text("SRR2", 1)
    assert read(m / "S1.fastq.gz") == text("SRR3", 0)
    assert "单端与双端并存" in capsys.readouterr().err


def test_half_pair_skips_group(project, tmp_path):
    fq = setup(project)
    (fq / "SRR2_2.fastq.gz").unlink()
    (fq / ".done").mkdir(exist_ok=True)
    go(project, tmp_path, "--merge", "sample", "--no-verify")
    mf = manifest(project)
    assert mf[("S1", "")]["status"] == "skipped_incomplete" and "只有 _1 或 _2" in mf[("S1", "")]["note"]
    assert not (project / "merged" / "S1_1.fastq.gz").exists()
    assert (project / "merged" / "S2_1.fastq.gz").exists()                            # 其他组不受影响


def test_failed_run_skips_group_and_rerun_retries(project, tmp_path, monkeypatch):
    fq = setup(project)
    for f in fq.glob("SRR2_*"):
        f.unlink()
    monkeypatch.setenv("FAKE_FAIL", "FAIL SRR2")
    assert go(project, tmp_path, "--merge", "sample") == 1
    assert manifest(project)[("S1", "")]["status"] == "skipped_incomplete"
    assert not list((project / "merged").glob("S1*"))
    monkeypatch.delenv("FAKE_FAIL")                                                   # 重跑: 下载成功后补合并
    assert go(project, tmp_path, "--merge", "sample") == 0
    mf = manifest(project)
    assert ("S1", "") not in mf and mf[("S1", "paired")]["status"] == "merged"


def test_idempotent_skip_then_rerun_on_change_or_force(project, tmp_path):
    fq = setup(project)
    assert go(project, tmp_path, "--merge", "sample") == 0
    out = project / "merged" / "S1_1.fastq.gz"
    ino = out.stat().st_ino
    assert go(project, tmp_path, "--merge", "sample") == 0
    assert out.stat().st_ino == ino and "组成未变" in manifest(project)[("S1", "paired")]["note"]
    gz(fq / "SRR1_1.fastq.gz", text("SRR1", 1) * 2)                                   # 输入变了 (字节数不同) -> 重合并
    gz(fq / "SRR1_2.fastq.gz", text("SRR1", 2) * 2)
    for f in (fq / ".done").glob("SRR1.json"):
        f.unlink()
    assert go(project, tmp_path, "--merge", "sample") == 0
    assert read(out) == text("SRR1", 1) * 2 + text("SRR2", 1)
    assert "组成未变" not in manifest(project)[("S1", "paired")]["note"]
    ino = out.stat().st_ino
    assert go(project, tmp_path, "--merge", "sample", "--force") == 0                 # --force 重做
    assert out.stat().st_ino != ino or "组成未变" not in manifest(project)[("S1", "paired")]["note"]


def test_run_list_change_remerges(project, tmp_path):
    setup(project)
    assert go(project, tmp_path, "--merge", "sample") == 0
    (project / "lists" / "run_list_default.txt").write_text("SRR1\nSRR2\nSRR3\nSRR4\n")
    assert go(project, tmp_path, "--merge", "sample") == 0
    mf = manifest(project)
    assert mf[("S3", "single")]["runs"] == "SRR4" and mf[("S3", "single")]["status"] == "linked"
    assert read(project / "merged" / "S3.fastq.gz") == text("SRR4", 0)


def test_dry_run_prints_plan_writes_nothing(project, tmp_path, capsys):
    setup(project)
    assert go(project, tmp_path, "--merge", "sample", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "合并计划 (sample, 3 组)" in out and "S1: paired 2 run [SRR1 SRR2]" in out and "S1_1.fastq.gz" in out
    assert not (project / "merged").exists()


def test_partial_run_flagged(project, tmp_path, capsys):
    fq = setup(project)
    (fq / ".done").mkdir()
    (fq / ".done" / "SRR1.json").write_text('{"run": "SRR1", "partial": true, "partial_mode": "stream"}')
    plans = merge.plan(list(RUNS), {r: v[0] for r, v in RUNS.items()}, fq, set(), {"SRR1"})
    assert [p["has_partial"] for p in plans] == [True, False, False]
    merge.merge_all(plans, project / "mm")
    assert manifest_of(project / "mm")["S1"] == "true"


def manifest_of(d):
    lines = (d / "merge_manifest.tsv").read_text().splitlines()
    cols = lines[0].split("\t")
    return {r.split("\t")[0]: dict(zip(cols, r.split("\t")))["has_partial"] for r in lines[1:]}


def test_missing_metadata_errors_before_download(project, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    kf = fake_kf(tmp_path)
    with pytest.raises(DataError, match="BioSample"):
        download.main(["--name", "X", "-r", "SRR9", "--kingfisher-bin", kf, "--no-check", "--merge", "sample"])
    assert not (tmp_path / "calls.txt").exists()


def test_arg_validation(project, tmp_path):
    with pytest.raises(UsageError, match="--merged-dir"):
        download.main(["--name", TAXON, "--merged-dir", "x"])
    with pytest.raises(UsageError, match="fastq.gz"):
        download.main(["--name", TAXON, "--merge", "sample", "-f", "sra"])
