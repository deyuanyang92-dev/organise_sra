"""P0: table.tsv 必需列契约、文件 TARGET、inventory --type 不串扰."""
import argparse

import pytest
from test_select import COLS, r

from organise_sra.cli import main as cli
from organise_sra.core.exceptions import DataError
from organise_sra.core.io.tsv import read_tsv, write_tsv
from organise_sra.curate import contract, pipeline

TAX = {"family": "F", "genus": "G", "species": "G s", "id_level_derived": "species"}


def _rows():
    rows = [r("R1", 2, cat="shallow_WGS"), r("R2", 3, cat="RNA-Seq", sample="S2"),
            r("R3", 1, cat="RNA-Seq", sample="S3", rna="scRNA"), r("R4", 4, cat="long_read_WGS", sample="S4", lt="HiFi")]
    return [dict(x, **TAX) for x in rows]


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "X_sra"
    d.mkdir()
    write_tsv(d / "table.tsv", COLS + list(TAX), _rows())
    return d


REPORT = {k: ["report", k] for k in ("brief", "dist", "result", "genome")}      # 1.0: 报告命令收进 report


@pytest.mark.parametrize("cmd", ["brief", "dist", "result", "select"])
def test_missing_required_column_names_it(proj, cmd, capsys):
    cols, rows = read_tsv(proj / "table.tsv")
    cut = contract.REQUIRED[cmd][-1]
    write_tsv(proj / "table.tsv", [c for c in cols if c != cut], [{k: v for k, v in x.items() if k != cut} for x in rows])
    assert cli.main([*REPORT.get(cmd, [cmd]), str(proj), "-q", "--no-log"]) == 1
    err = capsys.readouterr().err
    assert cut in err and "table" in err


def test_missing_table_is_dataerror(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "E_sra").mkdir()
    assert cli.main(["report", "brief", "E_sra", "--no-log", "-q"]) == 1


def test_contract_constants_cover_all_l2_cmds():
    assert set(contract.REQUIRED) == {"brief", "dist", "result", "select", "genome"}
    with pytest.raises(DataError):
        contract.check_columns("brief", ["Run"], "x.tsv")


@pytest.mark.parametrize("cmd", ["brief", "dist", "result", "select"])
def test_file_target_reads_table_and_does_not_mkdir_file(proj, tmp_path, cmd):
    f = proj / "table.tsv"
    assert cli.main([*REPORT.get(cmd, [cmd]), str(f), "-q"]) == 0
    assert f.is_file()                               # 文件没被当目录
    assert not (tmp_path / "table_sra").exists()     # 无幽灵目录
    assert (tmp_path / "run.log").exists()            # 输出落在当前目录


def test_file_target_with_outdir(proj, tmp_path):
    assert cli.main(["report", "brief", str(proj / "table.tsv"), "-o", str(tmp_path / "out"), "-q", "--no-log"]) == 0
    assert (tmp_path / "out" / "brief.tsv").exists()


def test_nonexistent_target_no_ghost_dir(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for cmd in ("brief", "dist", "result", "select", "worms", "clean"):
        assert cli.main([*REPORT.get(cmd, [cmd]), "nope_sra", "-q"]) == 1
    assert not (tmp_path / "nope_sra").exists() and not list(tmp_path.iterdir())
    assert "找不到" in capsys.readouterr().err


def test_file_target_rejected_for_dir_only_cmds(proj, capsys):
    assert cli.main(["clean", str(proj / "table.tsv"), "-q"]) == 2
    assert "需要项目目录" in capsys.readouterr().err


def test_brief_result_types_share_select_vocabulary(proj):
    from organise_sra.curate.reports.brief import brief_rows
    from organise_sra.curate.reports.result import result_rows
    t = read_tsv(proj / "table.tsv")[1]
    got = lambda *ty: sorted(x["accession"] for x in brief_rows(t, list(ty))[1])  # noqa: E731
    assert got("RNA") == ["R2", "R3"] and got("bulk_RNA") == ["R2"] and got("scRNA") == ["R3"]
    assert got("HiFi") == ["R4"] and got("long-read") == ["R4"] and got("WGS") == ["R1"]
    assert got("long_read_WGS") == ["R4"]                       # category_derived 原值仍可用
    assert [x["Run"] for x in result_rows(t, ["hifi"])] == ["R4"]
    with pytest.raises(Exception, match="RNA-Seq"):
        brief_rows(t, ["RNA-Seq"])
    with pytest.raises(Exception, match="未知数据类型"):
        brief_rows(t, ["nonsense"])


def test_inventory_type_does_not_leak_into_brief_dist(monkeypatch):
    seen = {}

    def fake_step(name, ns, out, argv=()):
        seen[name] = getattr(ns, "type", "UNSET")
        return 0
    monkeypatch.setattr(pipeline, "run_step", fake_step)
    ns = argparse.Namespace(cmd="inventory", type="RNA", worms=False, clean=False)
    assert cli._dispatch(ns, ".", []) == 0
    assert seen["select"] == "RNA" and seen["brief"] is None and seen["dist"] is None
