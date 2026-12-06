"""P5 锁定测试: inventory --only / --from, report 种类, 旧命令名提示, 命令注册表."""
import pytest
from conftest import FIX, TAXON

from organise_sra.cli import main as cli
from organise_sra.curate import pipeline


def _seen(monkeypatch):
    seen = []
    monkeypatch.setattr(pipeline, "run_step", lambda name, ns, out, argv=(): seen.append(name) or 0)
    return seen


def _inv(*extra):
    return ["inventory", "--name", TAXON, "--runinfo-file", str(FIX / "runinfo.csv"), *extra]


@pytest.mark.parametrize("extra,want", [
    (["--only", "table"], ["table"]),
    (["--only", "brief,table"], ["table", "brief"]),                    # 按流水线顺序, 与书写顺序无关
    (["--from", "select"], ["select", "brief", "dist"]),
    (["--from", "runinfo"], ["runinfo", "annotate", "taxonomy", "table", "select", "brief", "dist"]),
    ([], ["runinfo", "annotate", "taxonomy", "table", "select", "brief", "dist"]),
    (["--only", "brief", "--worms"], ["worms", "brief"]),               # --worms: worms 先于第一个读它的步骤
    (["--only", "runinfo", "--worms"], ["runinfo"]),
])
def test_inventory_step_selection(project, monkeypatch, extra, want):
    seen = _seen(monkeypatch)
    assert cli.main(_inv(*extra)) == 0
    assert seen == want


@pytest.mark.parametrize("extra", [["--only", "nope"], ["--only", ""], ["--from", "worms"],
                                   ["--only", "table", "--from", "table"]])
def test_inventory_bad_step_selection_exit2_no_files(project, monkeypatch, extra, capsys):
    seen = _seen(monkeypatch)
    assert cli.main(_inv(*extra)) == 2
    err = capsys.readouterr().err
    assert seen == [] and ("步骤" in err or "同时" in err)
    assert not (project / "run.log").exists()


def test_only_without_runinfo_needs_no_input_source(project, monkeypatch):
    """--only table --name T 不要求输入源 (项目目录已有 runinfo 等); 全流程仍要求."""
    seen = _seen(monkeypatch)
    assert cli.main(["inventory", "--name", TAXON, "--only", "table"]) == 0 and seen == ["table"]
    assert cli.main(["inventory", "--name", TAXON]) == 2


def test_report_requires_kind(capsys):
    assert cli.main(["report"]) == 2


@pytest.mark.parametrize("kind", ["brief", "dist", "result", "genome"])
def test_report_kind_help(kind, capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["report", kind, "-h"]) == 0
    assert "usage:" in capsys.readouterr().out and list(tmp_path.iterdir()) == []


def test_report_kind_runs_under_its_own_name(project, monkeypatch):
    """report brief 记录的步骤名是 brief (run.log / 摘要), 不是 report."""
    from organise_sra.core import runlog
    names = []
    real = runlog.Step.__init__
    monkeypatch.setattr(runlog.Step, "__init__", lambda self, name, *a, **k: (names.append(name), real(self, name, *a, **k))[1])
    cli.main(["report", "brief", "--name", TAXON, "-q"])
    assert names[:1] == ["brief"]
