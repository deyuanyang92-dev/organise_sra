"""Phase 4: long_type_derived 级联判别 (design v2 5.2) + annotate 新增列 + 空清单不写文件 + 清单模式 -o."""
import pytest
from conftest import FIX

from organise_sra import classify
from organise_sra.io.tsv import write_list
from organise_sra.ncbi.parse import parse_sra_packages
from organise_sra.reports import genome

PB = {"LibraryStrategy": "WGS", "LibrarySource": "GENOMIC", "LibrarySelection": "RANDOM", "Platform": "PACBIO_SMRT"}


def row(**kw):
    return {**PB, **kw}


# (Run, 行, 期望类型, 期望规则前缀)
CASES = [
    ("ERR11673232", row(Model="Sequel IIe", original_files="m64094e_220101_000000.ccs.bc1020--bc1020.bam"),
     "HiFi", "file:"),
    ("ERR15416165", row(Model="Revio", original_files="ABA16989.m84289_240101_000000.bam"), "HiFi", "model"),
    ("SRR26151947", row(Model="Sequel II", original_files="filtered_subreads.fasta",
                        experiment_title="PacBio HiFi sequencing"), "CLR", "file:"),
    ("SRR17038928", row(Model="Sequel II", original_files="AG_1.bam", size_MB="2520", bases="10480000000"),
     "PacBio_unknown", "no signal"),
    ("Onso", row(Model="Onso", Platform="PACBIO_SMRT"), "short_read", "model"),
    ("ERR13385428", row(Model="PromethION", Platform="OXFORD_NANOPORE"), "ONT", "platform"),
    ("SRR27206452", row(Model="MinION", Platform="OXFORD_NANOPORE", LibraryStrategy="OTHER", LibrarySelection="other"),
     "ONT", "platform"),
    ("SRR41103027", row(Model="MinION", Platform="OXFORD_NANOPORE", LibraryStrategy="VALIDATION",
                        LibrarySelection="cDNA"), "other_strategy", "strategy="),
    ("ERR11679386", row(Model="Illumina NovaSeq 6000", Platform="ILLUMINA", LibraryStrategy="Hi-C"),
     "other_strategy", "strategy="),
    ("ccs_name", row(Model="Sequel", original_files="x_CCS_y.bam"), "HiFi", "file:"),
    ("subreads_name", row(Model="Sequel II", original_files="a.subreads.bam"), "CLR", "file:"),
]


@pytest.mark.parametrize("run,r,want,rule", CASES, ids=[c[0] for c in CASES])
def test_long_type_cases(run, r, want, rule):
    got, why = classify.long_type(r)
    assert got == want
    assert why.startswith(rule), why


def test_long_type_rule_recorded():
    rows = classify.add_long_type([c[1] for c in CASES] + [row(Model="Sequel", size_MB="1000", bases="9e9")])
    ok = ("file:", "model", "text", "bytes_per_base=", "no signal", "platform", "strategy=")
    for r in rows:
        assert r["long_type_rule_derived"].startswith(ok), r["long_type_rule_derived"]
    assert rows[3]["long_type_rule_derived"] == "no signal"
    assert rows[-1]["long_type_derived"] == "CLR" and rows[-1]["long_type_rule_derived"].startswith("bytes_per_base=")


def test_long_type_text_and_bpb():
    assert classify.long_type(row(Model="Sequel II", experiment_title="HiFi library"))[0] == "HiFi"
    assert classify.long_type(row(Model="Sequel II", library_protocol="Circular Consensus"))[1].startswith("text")
    assert classify.long_type(row(Model="Sequel II", size_MB="3000", bases="10000000000"))[0] == "HiFi"   # 0.314
    assert classify.long_type(row(Model="Sequel", size_MB="0", bases="10"))[0] == "PacBio_unknown"
    assert classify.long_type(row(Model="PacBio RS II"))[0] == "CLR"


def test_genome_uses_same_long_type():
    assert genome.long_type is classify.long_type
    r = row(Model="Sequel IIe", original_files="a.subreads.bam", experiment_title="HiFi")
    role, why = genome.assign_role(r)
    assert role == "PacBio" and why.startswith("CLR")
    assert genome.assign_role(row(Model="Revio"))[0] == "HiFi"


def test_annotate_original_files_and_protocol():
    rows = parse_sra_packages((FIX / "longread" / "PRJEB57261.sra.xml").read_text(encoding="utf-8"))
    assert rows and all("original_files" in r and "library_protocol" in r for r in rows)
    assert any(".ccs." in r["original_files"] for r in rows)
    assert any("HiFi" in r["library_protocol"] for r in rows)
    omni = parse_sra_packages((FIX / "longread" / "PRJEB77886.sra.xml").read_text(encoding="utf-8"))
    assert "Omni-C" in {r["library_protocol"] for r in omni}      # 只在 EXPERIMENT_ATTRIBUTE 里


def test_write_list_empty_writes_no_file(tmp_path):
    f = tmp_path / "x.txt"
    assert write_list(f, []) == 0 and not f.exists()
    assert write_list(f, ["a", "b"]) == 2 and f.read_text() == "a\nb\n"
    assert write_list(f, []) == 0 and not f.exists()      # 旧文件也删掉


def test_list_mode_outdir_defaults_to_cwd(tmp_path, monkeypatch):
    import argparse

    from organise_sra.paths import outdir_of
    monkeypatch.chdir(tmp_path)
    ns = lambda **k: argparse.Namespace(**{"outdir": None, "name": None, "taxon": None, "taxid": None, "query": None,  # noqa: E731
                                           "runs": None, "run_identifiers": None, "bioprojects": None,
                                           "runinfo_file": None, **k})
    assert str(outdir_of(ns(run_identifiers=["SRR1"], name="x"))) == "."
    assert str(outdir_of(ns(bioprojects=["PRJEB1"]))) == "."
    assert str(outdir_of(ns(runs="l.txt"))) == "."
    assert str(outdir_of(ns(taxon="Foo"))) == "Foo_sra"
    assert str(outdir_of(ns(runinfo_file="r.csv"))) == "r_sra"
    assert str(outdir_of(ns(runs="l.txt", outdir="out"))) == "out"
