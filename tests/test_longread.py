"""Phase 4: long_type_derived 级联判别 (design v2 5.2) + annotate 新增列 + 空清单不写文件 + 清单模式 -o."""
import pytest
from conftest import FIX

from organise_sra.acquire import engine, longread
from organise_sra.catalog import classify
from organise_sra.core.exceptions import UsageError
from organise_sra.core.io.tsv import write_list
from organise_sra.curate import selection
from organise_sra.curate.reports import genome
from organise_sra.ncbi.parse import parse_runinfo, parse_sra_packages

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
     "HiFi", "model=Sequel II"),
    ("sequel_clr_text", row(Model="Sequel II", experiment_title="CLR continuous long read library"), "CLR", "text"),
    ("sequel_default_clr", row(Model="Sequel", original_files="AG_1.bam"), "CLR", "model=Sequel"),
    ("unknown_model", row(Model="Mystery", original_files="AG_1.bam"), "PacBio_unknown", "no signal"),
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
    assert rows[3]["long_type_rule_derived"] == "model=Sequel II"
    assert rows[-1]["long_type_derived"] == "CLR" and rows[-1]["long_type_rule_derived"] == "model=Sequel"


def test_long_type_text_and_bpb():
    assert classify.long_type(row(Model="Sequel II", experiment_title="HiFi library"))[0] == "HiFi"
    assert classify.long_type(row(Model="Sequel II", library_protocol="Circular Consensus"))[1].startswith("text")
    assert classify.long_type(row(Model="Sequel II", size_MB="3000", bases="10000000000"))[0] == "HiFi"   # 0.314
    assert classify.long_type(row(Model="Sequel", size_MB="0", bases="10"))[0] == "CLR"      # 其余 PacBio 一律 CLR
    assert classify.long_type(row(Model="Sequel II", size_MB="2000", bases="10000000000"))[0] == "HiFi"   # 0.19, 无信号仍 HiFi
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

    from organise_sra.core.paths import outdir_of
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


# ---- Phase 5: 长读长限量选择 (design v2 5.3-5.5) ----
LR = FIX / "longread"
CAP = 20480
CONFIGS = {
    "default": ("both", 20, "skip", False),
    "smallest": ("both", 20, "smallest", False),
    "ont100": ("ont", 100, "skip", False),
    "hifi10": ("hifi", 10, "skip", False),
}


def load_groups():
    groups = {}
    for p in sorted(LR.glob("*.runinfo.csv")):
        bp = p.name.split(".")[0]
        xml = {r["Run"]: r for r in parse_sra_packages((LR / f"{bp}.sra.xml").read_text(encoding="utf-8"))}
        rows = []
        for r in parse_runinfo(p.read_text(encoding="utf-8")):
            x = xml.get(r["Run"], {})
            rows.append({**r, "original_files": x.get("original_files", ""),
                         "library_protocol": x.get("library_protocol", ""),
                         "experiment_title": x.get("experiment_title", ""),
                         "design_description": x.get("design_description", "")})
        groups[bp] = rows
    return groups


def run_config(name, tmp_path):
    lr, gb, over, unk = CONFIGS[name]
    pl, sm = longread.plan(load_groups(), lr, selection.cap_mib(gb), over, unk)
    info = longread.write(tmp_path, pl, sm)
    return pl, sm, info, tmp_path / "lists"


@pytest.mark.parametrize("name", list(CONFIGS))
def test_plan_matches_expected(name, tmp_path):
    _, _, _, lists = run_config(name, tmp_path)
    assert (lists / "longread_plan.tsv").read_bytes() == (LR / f"expected_{name}_plan.tsv").read_bytes()


@pytest.mark.parametrize("name", list(CONFIGS))
def test_summary_matches_expected(name, tmp_path):
    _, _, _, lists = run_config(name, tmp_path)
    assert (lists / "longread_summary.tsv").read_bytes() == (LR / f"expected_{name}_summary.tsv").read_bytes()


def test_plan_invariants(tmp_path):
    for name in CONFIGS:
        pl, sm, _, _ = run_config(name, tmp_path / name)
        for s in sm:
            tot = sum(r["size_MB"] for r in pl if r["input_bioproject"] == s["input_bioproject"]
                      and r["selected"] == "yes")
            if not any(r["reason"] == "over_limit_smallest" for r in pl
                       if r["input_bioproject"] == s["input_bioproject"]):
                assert tot <= s["cap_MiB"]
            assert tot == s["selected_MiB"]
        assert all(r["long_type_derived"] in ("HiFi", "ONT") for r in pl if r["selected"] == "yes")


def test_size_zero_reason(tmp_path):
    pl, _, _, _ = run_config("default", tmp_path)
    zero = {r["Run"]: r["reason"] for r in pl if r["input_bioproject"] == "PRJEB77886"}
    for n in range(13385430, 13385434):
        assert zero[f"ERR{n}"] == "size_zero"


def _greedy(items, cap):
    tot, sel = 0, []
    for run, s in sorted(items, key=lambda x: (-x[1], x[0])):
        if tot + s <= cap:
            tot += s
            sel.append(run)
    return sel, tot


def _tsv(path):
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        bp, run, size = line.split("\t")
        out.setdefault(bp, []).append((run, int(size)))
    return out


def test_knapsack_beats_greedy():
    items = _tsv(LR / "knap5.tsv")["PRJEB57261"]
    sel = selection.knapsack(items, CAP)
    assert sel == ["ERR10462069", "ERR10462070"]
    assert sum(s for r, s in items if r in sel) == 16709
    g, gt = _greedy(items, CAP)
    assert g == ["ERR10462068"] and gt == 12529


def test_knapsack_vs_greedy_values():
    want = {"PRJEB57261": (12529, 16709), "PRJEB71219": (20228, 20307), "PRJEB73889": (11564, 20249),
            "PRJEB74264": (20196, 20311), "PRJNA736170": (20096, 20339)}
    data = _tsv(LR / "knap5.tsv")
    assert set(data) == set(want)
    for bp, (g, k) in want.items():
        sel = selection.knapsack(data[bp], CAP)
        assert _greedy(data[bp], CAP)[1] == g, bp
        assert sum(s for r, s in data[bp] if r in sel) == k, bp


def _all134():
    groups = {}
    for bp, items in _tsv(LR / "all134.tsv").items():
        groups[bp] = [{"Run": r, "Platform": "OXFORD_NANOPORE", "Model": "PromethION", "LibraryStrategy": "WGS",
                       "LibrarySource": "GENOMIC", "LibrarySelection": "RANDOM", "size_MB": str(s)}
                      for r, s in items]
    return groups


ZERO4 = ["PRJEB101787", "PRJEB110003", "PRJEB128349", "PRJEB128907"]


def test_all_zero_projects(tmp_path):
    groups = {bp: rows for bp, rows in _all134().items() if bp in ZERO4}
    assert sorted(groups) == ZERO4 and all(int(r["size_MB"]) == 0 for g in groups.values() for r in g)
    pl, sm = longread.plan(groups, "both", CAP)
    info = longread.write(tmp_path, pl, sm)
    assert all(r["reason"] == "size_zero" for r in pl)
    assert all(s["selected"] == 0 and s["selected_MiB"] == 0 for s in sm)
    assert info["size_zero_projects"] == ZERO4
    assert "size_zero_projects: " + ",".join(ZERO4) in info["lines"]
    head = (tmp_path / "lists" / "longread_summary.tsv").read_text(encoding="utf-8").splitlines()[0]
    assert head == "input_bioproject\tcandidates\tcandidate_MiB\tselected\tselected_MiB\tcap_MiB"


def test_zero_selection_total(tmp_path):
    groups = _all134()
    assert len(groups) == 134
    pl, sm = longread.plan(groups, "both", CAP)
    by = {}
    for r in pl:
        by.setdefault(r["input_bioproject"], []).append(r)
    over_cap = [bp for bp, rs in by.items() if not any(r["selected"] == "yes" for r in rs)
                and any(r["size_MB"] > 0 for r in rs)
                and all(r["reason"] == "run_over_limit" for r in rs if r["size_MB"] > 0)]
    zero = longread.write(tmp_path, pl, sm)["size_zero_projects"]
    none = [s["input_bioproject"] for s in sm if s["selected"] == 0]
    assert len(over_cap) == 19 and len(zero) == 4 and len(none) == 23
    assert len(over_cap) + len(zero) == len(none)


def test_knapsack_tie_break():
    assert selection.knapsack([("SRR2", 5), ("SRR1", 5), ("SRR3", 10)], 10) == ["SRR3"]
    assert selection.knapsack([("SRR2", 5), ("SRR1", 5)], 5) == ["SRR1"]


def test_no_selected_no_runlist(tmp_path):
    groups = {"PRJX": [{"Run": "SRR1", "Platform": "OXFORD_NANOPORE", "Model": "MinION", "LibraryStrategy": "WGS",
                        "LibrarySource": "GENOMIC", "LibrarySelection": "RANDOM", "size_MB": "99999"}]}
    pl, sm = longread.plan(groups, "both", CAP)
    longread.write(tmp_path, pl, sm)
    assert not (tmp_path / "lists" / "run_list_longread.txt").exists()
    assert pl[0]["reason"] == "run_over_limit"
    # 旧文件也要删掉
    (tmp_path / "lists" / "run_list_longread.txt").write_text("old\n")
    longread.write(tmp_path, pl, sm)
    assert not (tmp_path / "lists" / "run_list_longread.txt").exists()


def test_cap_is_gib():
    assert selection.cap_mib(1.5) == 1536 and selection.cap_mib(20) == 20480


def test_empty_project_has_summary_row(tmp_path):
    pl, sm = longread.plan({"PRJEMPTY": []}, "both", CAP)
    assert pl == [] and sm == [{"input_bioproject": "PRJEMPTY", "candidates": 0, "candidate_MiB": 0,
                                "selected": 0, "selected_MiB": 0, "cap_MiB": CAP}]


# ---- Phase 6: download 长读长 CLI 与确认 (design v2 5.1 / 5.5) ----
def _fake_ncbi(monkeypatch, bps):
    """假传输: esearch 给 1 条, efetch runinfo / xml 返回各夹具; 返回传输对象 (可查请求)."""
    from conftest import fake_eutils

    csv_all = "".join((LR / f"{bp}.runinfo.csv").read_text(encoding="utf-8") for bp in bps)
    header, *_ = csv_all.splitlines()
    body = header + "\n" + "".join(ln + "\n" for bp in bps
                                 for ln in (LR / f"{bp}.runinfo.csv").read_text(encoding="utf-8").splitlines()[1:])
    xml = (LR / "PRJEB64071.sra.xml").read_text(encoding="utf-8")
    if "PRJEB77886" in bps:
        xml = (LR / "PRJEB77886.sra.xml").read_text(encoding="utf-8")
    eu, t = fake_eutils([
        ("esearch.fcgi", '{"esearchresult": {"count": "1", "webenv": "W", "querykey": "1", "idlist": ["1"]}}'),
        ("rettype=runinfo", body),
        ("efetch.fcgi", xml),
    ])
    monkeypatch.setattr(engine, "Eutils", lambda *a, **k: eu)
    monkeypatch.setattr(longread, "Eutils", lambda *a, **k: eu)
    return t


def _cli(*argv):
    from organise_sra.cli.main import main
    return main(list(argv))


def _plan_rows(path):
    return [ln for ln in path.read_text(encoding="utf-8").splitlines()[1:]]


def test_cli_prjeb64071_dry_run(tmp_path, monkeypatch, capsys):
    from test_download import fake_kf
    kf = fake_kf(tmp_path)
    _fake_ncbi(monkeypatch, ["PRJEB64071"])
    out = tmp_path / "o"
    assert _cli("download", "-p", "PRJEB64071", "--long-read", "both", "--max-project-gb", "20", "--dry-run", "-o",
                str(out), "--kingfisher-bin", kf) == 0
    got = _plan_rows(out / "lists" / "longread_plan.tsv")
    want = [ln for ln in _plan_rows(LR / "expected_default_plan.tsv") if ln.startswith("PRJEB64071\t")]
    assert len(got) == 3 and got == want
    text = capsys.readouterr().out
    assert "PRJEB64071" in text and "选 1 run" in text
    assert not (out / "calls.txt").exists() and not (out / "fastq").exists()


def test_dry_run_without_kingfisher(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("KINGFISHER", raising=False)
    _fake_ncbi(monkeypatch, ["PRJEB64071"])
    out = tmp_path / "o"
    assert _cli("download", "-p", "PRJEB64071", "--long-read", "both", "--dry-run", "-o", str(out)) == 0
    assert (out / "lists" / "longread_plan.tsv").exists()


def test_not_confirmed_exit3(tmp_path, monkeypatch, capsys):
    from test_download import fake_kf
    kf = fake_kf(tmp_path)
    _fake_ncbi(monkeypatch, ["PRJEB64071"])
    out = tmp_path / "o"
    assert _cli("download", "-p", "PRJEB64071", "--long-read", "both", "-o", str(out),
                "--kingfisher-bin", kf, "--no-check") == 3
    assert "--yes" in capsys.readouterr().err
    assert not (out / "calls.txt").exists()


def test_yes_downloads_selected(tmp_path, monkeypatch):
    from test_download import fake_kf
    kf = fake_kf(tmp_path)
    _fake_ncbi(monkeypatch, ["PRJEB64071"])
    out = tmp_path / "o"
    assert _cli("download", "-p", "PRJEB64071", "--long-read", "both", "--max-project-gb", "20", "--yes", "-o",
                str(out), "--kingfisher-bin", kf, "--no-check") == 0
    calls = (out / "calls.txt").read_text().splitlines()
    assert len(calls) == 1 and "-r ERR11673233 " in calls[0]


def test_long_read_default_unlimited(tmp_path, monkeypatch, capsys):
    """--long-read 不给 --max-project-gb 时不限量 (旧默认 20 GiB 已取消)."""
    from test_download import fake_kf
    kf = fake_kf(tmp_path)
    _fake_ncbi(monkeypatch, ["PRJEB64071"])
    out = tmp_path / "o"
    assert _cli("download", "-p", "PRJEB64071", "--long-read", "both", "--yes", "-o", str(out),
                "--kingfisher-bin", kf, "--no-check") == 0
    assert len((out / "calls.txt").read_text().splitlines()) == 2
    assert "上限 无" in capsys.readouterr().out


def test_confirm_gb_requires_terminal(tmp_path, monkeypatch):
    from test_download import fake_kf
    kf = fake_kf(tmp_path)
    _fake_ncbi(monkeypatch, ["PRJEB64071"])
    out = tmp_path / "o"
    assert _cli("download", "-p", "PRJEB64071", "--long-read", "both", "--yes", "--confirm-gb", "5", "-o", str(out),
                "--kingfisher-bin", kf, "--no-check") == 3
    assert not (out / "calls.txt").exists()


def test_summary_warns_zero(tmp_path, monkeypatch, capsys):
    _fake_ncbi(monkeypatch, ["PRJEB77886"])
    out = tmp_path / "o"
    assert _cli("download", "-p", "PRJEB77886", "--long-read", "both", "--max-project-gb", "20", "--dry-run", "-o",
                str(out)) == 0
    text = capsys.readouterr().out
    assert "0 个 run 可选" in text and "21.8 GiB" in text


def test_plain_download_unchanged(tmp_path, monkeypatch):
    from test_download import fake_kf

    kf = fake_kf(tmp_path)
    monkeypatch.setattr(engine, "bioproject_runs", lambda eu, accs, *_, **kw: ([], {a: ["SRR5", "SRR1"] for a in accs}))
    monkeypatch.setattr(engine, "Eutils", lambda *a, **k: None)
    out = tmp_path / "o"
    assert _cli("download", "-p", "PRJEB1", "-o", str(out), "--kingfisher-bin", kf, "--no-check") == 0
    assert sorted((out / "fastq").glob("*_1.fastq.gz"))[0].name == "SRR1_1.fastq.gz"
    assert not (out / "lists" / "longread_plan.tsv").exists()          # 不做类型过滤, 也不写长读长计划


def test_runinfo_file_input(tmp_path, monkeypatch):
    _fake_ncbi(monkeypatch, ["PRJEB64071"])
    out = tmp_path / "o"
    assert _cli("download", "--runinfo-file", str(LR / "PRJEB64071.runinfo.csv"), "--long-read", "both",
                "--dry-run", "-o", str(out)) == 0
    assert len(_plan_rows(out / "lists" / "longread_plan.tsv")) == 3


@pytest.mark.parametrize("argv", [
    ["-p", "PRJEB64071", "--long-read", "both", "--type", "wgs", "--dry-run"],
    ["-p", "PRJEB64071", "--type", "nosuch", "--dry-run"],
    ["-p", "PRJEB64071", "--type", "wgs", "--include-unknown", "--dry-run"],
    ["-p", "PRJEB64071", "--max-gb", "0", "--dry-run"],
    ["-p", "PRJEB64071", "--long-read", "both", "--max-gb", "0", "--dry-run"],
    ["-p", "PRJEB64071", "--long-read", "both", "--max-gb", "-1", "--dry-run"],
    ["--taxon", "Polynoidae", "--long-read", "hifi", "--dry-run"],
    ["-p", "PRJEB64071", "--long-read", "pacbio"],
    ["-p", "PRJEB64071", "--over-limit", "smallest"],
    ["-p", "PRJEB64071", "--include-unknown"],
    ["--long-read", "both", "--dry-run"],
    ["-p", "PRJEB64071", "--runinfo-file", "x.csv", "--long-read", "both"],
])
def test_usage_errors_rc2_no_files(argv, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert _cli("download", *argv) == 2
    assert not list(tmp_path.iterdir())


def test_invalid_long_read_lists_choices(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert _cli("download", "-p", "PRJEB64071", "--long-read", "pacbio") == 2
    err = capsys.readouterr().err
    assert "both" in err and "hifi" in err and "ont" in err


def test_help_lists_long_read_options(capsys):
    with pytest.raises(SystemExit):
        from organise_sra.cli.parser import build_parser
        build_parser().parse_args(["download", "--full-help"])
    out = capsys.readouterr().out
    for opt in ("--long-read", "--max-gb", "--over-limit", "--include-unknown", "--confirm-gb", "--max-runs"):
        assert opt in out


# ---- download --type / --max-gb 放开到所有模式 ----
def _typed(tmp_path, monkeypatch, *args):
    _fake_ncbi(monkeypatch, ["PRJEB64071"])
    out = tmp_path / "o"
    rc = _cli("download", "-p", "PRJEB64071", *args, "--dry-run", "-o", str(out))
    return rc, out


def _typed_plan(out):
    return {ln.split("\t")[1]: ln.split("\t") for ln in _plan_rows(out / "lists" / "typed_plan.tsv")}


def test_type_wgs_with_cap(tmp_path, monkeypatch):
    rc, out = _typed(tmp_path, monkeypatch, "--type", "long_read_WGS", "--max-gb", "20")
    assert rc == 0
    p = _typed_plan(out)
    assert p["ERR11673233"][2:] == ["long_read_WGS", "11657", "yes", "selected"]
    assert p["ERR11673232"][4:] == ["no", "cap_full"]            # 9406 + 11657 > 20 GiB
    assert p["ERR11679386"][2:] == ["Hi-C", "36650", "no", "type"]
    assert (out / "lists" / "run_list_typed.txt").read_text().split() == ["ERR11673233"]


def test_type_without_cap_selects_all_of_type(tmp_path, monkeypatch):
    rc, out = _typed(tmp_path, monkeypatch, "--type", "hi-c")
    assert rc == 0
    p = _typed_plan(out)
    assert p["ERR11679386"][4:] == ["yes", "selected"]            # 36650 MiB, 无上限
    assert (out / "lists" / "run_list_typed.txt").read_text().split() == ["ERR11679386"]


def test_max_gb_alone_is_all_types(tmp_path, monkeypatch):
    rc, out = _typed(tmp_path, monkeypatch, "--max-gb", "20")
    assert rc == 0
    p = _typed_plan(out)
    assert p["ERR11679386"][4:] == ["no", "run_over_limit"]       # 单个 run 大于上限: 跳过
    assert p["ERR11673233"][4] == "yes"


def test_type_no_match_writes_no_list(tmp_path, monkeypatch, capsys):
    rc, out = _typed(tmp_path, monkeypatch, "--type", "rna")
    assert rc == 0 and not (out / "lists" / "run_list_typed.txt").exists()
    assert "选 0 run" in capsys.readouterr().out


def test_presets_resolve_from_dictionary():
    from organise_sra.catalog import typedict
    td = typedict.load()
    got = typedict.resolve_presets("rna, Hi-C", td)
    assert got[0] == ("rna", {"LibraryStrategy": ["RNA-Seq"]})
    assert got[1][1] == {"category_derived": ["Hi-C"]}
    assert typedict.resolve_presets("ATAC-seq", td)[0][1] == {"LibraryStrategy": ["ATAC-seq"]}   # SRA 词表兜底
    with pytest.raises(UsageError):
        typedict.resolve_presets("nope", td)


def test_wgs_rna_presets_are_orthogonal_to_category():
    """bases=0 的二代 WGS 照选; 长读长不进 wgs; 宏基因组排除; 单细胞不进 short-rna; 旧造词已删."""
    from organise_sra.catalog import typedict
    td = typedict.load()

    def sel(t, platform=None, **r):
        res = typedict.resolve_presets(t, td)
        if platform:
            res = typedict.with_platform(res, platform, td)
        return typedict.matcher(res)(r)
    wgs0 = {"LibraryStrategy": "WGS", "LibrarySource": "GENOMIC", "category_derived": "", "platform_type_derived": "short"}
    assert sel("wgs", **wgs0)
    assert not sel("wgs", **{**wgs0, "platform_type_derived": "long"})
    assert not sel("wgs", **{**wgs0, "LibrarySource": "METAGENOMIC"})
    assert sel("shallow-wgs", **{**wgs0, "category_derived": "shallow_WGS"}) and not sel("shallow-wgs", **wgs0)
    assert sel("deep-wgs", **{**wgs0, "category_derived": "deep_WGS"})
    sc = {"LibraryStrategy": "RNA-Seq", "LibrarySource": "TRANSCRIPTOMIC SINGLE CELL", "platform_type_derived": "short",
          "rna_type_derived": "scRNA"}
    assert sel("rna", **sc) and sel("sc-rna", **sc) and not sel("short-rna", **sc)
    assert sel("short-rna", **{**sc, "LibrarySource": "TRANSCRIPTOMIC", "rna_type_derived": "bulk_RNA"})
    assert sel("rna", platform="DNBSEQ", **{**sc, "Platform": "DNBSEQ"}) and not sel("rna", platform="DNBSEQ", **{**sc, "Platform": "ILLUMINA"})
    assert sel("rna", platform="short", **sc) and not sel("rna", platform="long", **sc)
    for n in ("skim", "deep", "short-wgs", "long-wgs"):
        assert n not in td["presets"]
    with pytest.raises(UsageError):
        typedict.with_platform([], " , ", td)
    assert typedict.matcher(typedict.with_platform([], "ILLUMINA,DNBSEQ", td))({"Platform": "DNBSEQ"})


def test_list_types_prints_all_presets(capsys):
    from organise_sra.cli.main import main
    assert main(["download", "--list-types"]) == 0
    out = capsys.readouterr().out
    for n in ("wgs", "shallow-wgs", "deep-wgs", "short-rna", "long-rna", "sc-rna"):
        assert n in out
    assert "NOT IN" not in out and "IN [" not in out        # 默认不打印底层条件
    lines = [x for x in out.splitlines() if x.strip()]
    assert all(len(x) <= 100 for x in lines)
    assert main(["download", "--list-types", "-v"]) == 0
    assert "NOT IN" in capsys.readouterr().out


def test_list_types_in_empty_dir(tmp_path, monkeypatch):
    from organise_sra.cli.main import main
    monkeypatch.chdir(tmp_path)
    assert main(["download", "--list-types"]) == 0
    assert list(tmp_path.iterdir()) == []


def test_list_types_width_alignment():
    from organise_sra.acquire.plan import _fit, _wid
    assert _wid("名称") == 4 and _wid("ab") == 2
    assert _wid(_fit("说明" * 40, 20)) <= 20
    assert _fit("short", 20) == "short"


def test_every_preset_is_valid():
    from organise_sra.catalog import typedict
    from organise_sra.catalog.classify import CATEGORY_ORDER
    td = typedict.load()
    for name, p in td["presets"].items():
        for col, vals in p.items():
            if col == "category_derived":
                assert set(vals) <= set(CATEGORY_ORDER), name
            if col == "LibraryStrategy":
                assert set(vals) <= set(td["vocab"]["library_strategy"]), name
            if col == "LibrarySource":
                assert set(vals) <= set(td["vocab"]["library_source"]), name


def test_user_dict_deep_merge_and_null(tmp_path):
    from organise_sra.catalog import typedict
    from organise_sra.catalog.classify import long_type
    f = tmp_path / "mine.json"
    f.write_text('{"long_read": {"models": {"Revio SPRQ": "HiFi", "vega": null}}, "presets": {"wgs": null, '
                 '"mine": {"LibraryStrategy": ["WGS"]}}}')
    td = typedict.load(str(f))
    assert "Revio SPRQ" in td["long_read"]["models"]
    assert "vega" not in td["long_read"]["models"] and "revio" in td["long_read"]["models"]
    assert "wgs" not in td["presets"] and "mine" in td["presets"] and "rna" in td["presets"]
    row = {"LibraryStrategy": "WGS", "LibrarySource": "GENOMIC", "Platform": "PACBIO_SMRT", "Model": "Revio"}
    assert long_type(row, td)[0] == "HiFi"
    row["Model"] = "Vega"
    assert long_type(row, td)[0] == "PacBio_unknown"


def test_bad_dict_is_rejected(tmp_path):
    from organise_sra.catalog import typedict
    f = tmp_path / "bad.json"
    f.write_text('{"long_read": {"modles": {}, "models": {"x": "HIFI"}}, "presets": {"p": {"Colour": ["a"]}}, "zzz": 1}')
    with pytest.raises(UsageError) as e:
        typedict.load(str(f))
    msg = str(e.value)
    assert "modles" in msg and "HIFI" in msg and "Colour" in msg and "zzz" in msg


def test_max_run_gb_excludes_big_runs():
    rows = [{"Run": "R1", "category_derived": "RNA-Seq", "size_MB": 3000},
            {"Run": "R2", "category_derived": "RNA-Seq", "size_MB": 500},
            {"Run": "R3", "category_derived": "RNA-Seq", "size_MB": 0}]
    pl, sm = longread.plan_typed({"P": rows}, None, None, "skip", run_cap=1024)
    why = {r["Run"]: (r["selected"], r["reason"]) for r in pl}
    assert why == {"R1": ("no", "over_run_cap"), "R2": ("yes", "selected"), "R3": ("no", "size_zero")}
    assert sm[0]["selected"] == 1


def test_report_format_writes_tsv_csv(tmp_path):
    from organise_sra.core.io.sheets import write_report
    sheets = {"A": (["x", "y"], [{"x": "1", "y": "a\tb"}, {"x": "2", "y": None}]), "B": (["k"], [["v"]])}
    out = write_report(tmp_path / "rep", sheets, "all")
    names = sorted(p.name for p in out)
    assert names == ["rep.xlsx", "rep_A.csv", "rep_A.tsv", "rep_B.csv", "rep_B.tsv"]
    assert (tmp_path / "rep_A.tsv").read_text(encoding="utf-8") == 'x\ty\n1\t"a\tb"\n2\t\n'
    assert [p.name for p in write_report(tmp_path / "one", {"S": (["c"], [["1"]])}, "tsv")] == ["one.tsv"]
