"""下载类型预设与通用限量选择回归测试。"""

import pytest
from test_longread import _cli, _fake_ncbi, _plan_rows

from organise_sra.acquire import longread
from organise_sra.core.exceptions import UsageError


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
    assert p["ERR11673232"][4:] == ["no", "cap_full"]  # 9406 + 11657 > 20 GiB
    assert p["ERR11679386"][2:] == ["Hi-C", "36650", "no", "type"]
    assert (out / "lists" / "run_list_typed.txt").read_text().split() == ["ERR11673233"]


def test_type_without_cap_selects_all_of_type(tmp_path, monkeypatch):
    rc, out = _typed(tmp_path, monkeypatch, "--type", "hi-c")
    assert rc == 0
    p = _typed_plan(out)
    assert p["ERR11679386"][4:] == ["yes", "selected"]  # 36650 MiB, 无上限
    assert (out / "lists" / "run_list_typed.txt").read_text().split() == ["ERR11679386"]


def test_max_gb_alone_is_all_types(tmp_path, monkeypatch):
    rc, out = _typed(tmp_path, monkeypatch, "--max-gb", "20")
    assert rc == 0
    p = _typed_plan(out)
    assert p["ERR11679386"][4:] == ["no", "run_over_limit"]  # 单个 run 大于上限: 跳过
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
    assert typedict.resolve_presets("ATAC-seq", td)[0][1] == {"LibraryStrategy": ["ATAC-seq"]}  # SRA 词表兜底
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

    wgs0 = {
        "LibraryStrategy": "WGS",
        "LibrarySource": "GENOMIC",
        "category_derived": "",
        "platform_type_derived": "short",
    }
    assert sel("wgs", **wgs0)
    assert not sel("wgs", **{**wgs0, "platform_type_derived": "long"})
    assert not sel("wgs", **{**wgs0, "LibrarySource": "METAGENOMIC"})
    assert sel("shallow-wgs", **{**wgs0, "category_derived": "shallow_WGS"}) and not sel("shallow-wgs", **wgs0)
    assert sel("deep-wgs", **{**wgs0, "category_derived": "deep_WGS"})
    sc = {
        "LibraryStrategy": "RNA-Seq",
        "LibrarySource": "TRANSCRIPTOMIC SINGLE CELL",
        "platform_type_derived": "short",
        "rna_type_derived": "scRNA",
    }
    assert sel("rna", **sc) and sel("sc-rna", **sc) and not sel("short-rna", **sc)
    assert sel("short-rna", **{**sc, "LibrarySource": "TRANSCRIPTOMIC", "rna_type_derived": "bulk_RNA"})
    assert sel("rna", platform="DNBSEQ", **{**sc, "Platform": "DNBSEQ"}) and not sel(
        "rna", platform="DNBSEQ", **{**sc, "Platform": "ILLUMINA"}
    )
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
    assert "NOT IN" not in out and "IN [" not in out  # 默认不打印底层条件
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
    f.write_text(
        '{"long_read": {"models": {"Revio SPRQ": "HiFi", "vega": null}}, "presets": {"wgs": null, '
        '"mine": {"LibraryStrategy": ["WGS"]}}}'
    )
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
    f.write_text(
        '{"long_read": {"modles": {}, "models": {"x": "HIFI"}}, "presets": {"p": {"Colour": ["a"]}}, "zzz": 1}'
    )
    with pytest.raises(UsageError) as e:
        typedict.load(str(f))
    msg = str(e.value)
    assert "modles" in msg and "HIFI" in msg and "Colour" in msg and "zzz" in msg


def test_max_run_gb_excludes_big_runs():
    rows = [
        {"Run": "R1", "category_derived": "RNA-Seq", "size_MB": 3000},
        {"Run": "R2", "category_derived": "RNA-Seq", "size_MB": 500},
        {"Run": "R3", "category_derived": "RNA-Seq", "size_MB": 0},
    ]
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
