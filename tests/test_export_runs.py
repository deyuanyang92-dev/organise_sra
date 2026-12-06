"""--export-runs (select / download), download - (标准输入), 失败清单只有 failed_runs.txt, 表模式确认量依据."""
import io

import pytest
from test_select import COLS, r

from organise_sra.cli import main as cli
from organise_sra.core.exceptions import UsageError
from organise_sra.core.io.tsv import write_list, write_tsv


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "X_sra"
    d.mkdir()
    rows = [r("R1", 2, cat="shallow_WGS"), r("R2", 3, cat="shallow_WGS", sample="S2"), r("R3", 1, cat="deep_WGS", sample="S3")]
    write_tsv(d / "table.tsv", COLS, rows)
    write_list(d / "lists" / "run_list_default.txt", ["R1", "R2", "R3"])
    return d


def test_select_export_runs_file_is_plain_list(proj, tmp_path):
    out = tmp_path / "plain.txt"
    assert cli.main(["select", str(proj), "--type", "shallow-wgs", "--top", "3", "--export-runs", str(out), "--no-log"]) == 0
    lines = out.read_text().splitlines()
    assert sorted(lines) == ["R1", "R2"] and len(set(lines)) == len(lines)
    assert not any(x.startswith(("#", "Run")) for x in lines)                      # 无表头


def test_select_export_runs_dash_stdout_is_clean(proj, capsys):
    assert cli.main(["select", str(proj), "--type", "shallow-wgs", "--top", "3", "--export-runs", "-", "--no-log"]) == 0
    cap = capsys.readouterr()
    assert sorted(cap.out.split()) == ["R1", "R2"]
    assert cap.out == "".join(x + "\n" for x in cap.out.split())                   # stdout 里只有 run 号
    assert "[05_select]" in cap.err                                                 # 摘要在 stderr


def test_download_dash_reads_stdin(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("organise_sra.acquire.sources.ena.http_text", lambda url: "")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO("SRR1\n# c\nSRR2\nSRR1\n"))
    assert cli.main(["download", "-", "--dry-run", "--no-log", "--no-live"]) in (0, 1)
    assert (tmp_path / "lists" / "run_list_stdin.txt").read_text().split() == ["SRR1", "SRR2", "SRR1"]      # 注释行已去掉
    assert (tmp_path / "lists" / "run_list_plan.txt").read_text().split() == ["SRR1", "SRR2"]     # dry-run 落纯清单
    assert not list(tmp_path.glob("*_sra"))                                                   # 不建半截项目


def test_download_dash_empty_stdin_is_usage_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["download", "-", "--dry-run", "--no-log"]) == UsageError.exit_code
    assert not list(tmp_path.iterdir())


def test_download_export_runs_dry_run_file(tmp_path, monkeypatch):
    monkeypatch.setattr("organise_sra.acquire.sources.ena.http_text", lambda url: "")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["download", "-r", "SRR5", "SRR6", "SRR5", "--dry-run", "--export-runs", "out.txt", "--no-log", "--no-live"]) in (0, 1)
    assert (tmp_path / "out.txt").read_text().split() == ["SRR5", "SRR6"]
    assert not (tmp_path / "lists" / "run_list_plan.txt").exists()


def test_table_mode_dry_run_writes_plain_list(proj, capsys):
    assert cli.main(["download", str(proj), "--type", "shallow-wgs", "--top", "1", "--dry-run", "--no-log"]) == 0
    assert (proj / "lists" / "run_list_plan.txt").read_text().split() == ["R2"]
    assert "按碱基估算" in capsys.readouterr().out                                       # r() 表没有 size_MB 列


def test_top_level_help_has_four_groups(capsys):
    assert cli.main(["-h"]) == 0
    out = capsys.readouterr().out
    pos = [out.index(t) for t in ("获取与建表:", "筛选与报告:", "下载:", "配置与维护:", "分步重跑:")]
    assert pos == sorted(pos) and "inventory --only STEP" in out
