"""输入源: 互斥/严格校验、清单读取、BioProject 展开 (NCBI 优先, ENA 兜底)."""
import json
from pathlib import Path

from conftest import FIX, TAXON, fake_eutils

from organise_sra.catalog import runinfo as step
from organise_sra.cli import main as cli
from organise_sra.core.io.intable import Ids, read_ids

ENA = (FIX / "ena" / "PRJEB53560.ena.tsv").read_text(encoding="utf-8")
RUNINFO53559 = (FIX / "runinfo_PRJEB53559.csv").read_text(encoding="utf-8")


def esearch_json(count, ids=()):
    return json.dumps({"esearchresult": {"count": str(count), "webenv": "WE", "querykey": "1", "idlist": list(ids)}})


def run_cli(argv, rules, monkeypatch):
    eu, t = fake_eutils(rules)
    monkeypatch.setattr(step, "Eutils", lambda *a, **k: eu)
    return cli.main(argv), t


def test_query_alone_exit2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["inventory", "--query", "WGS[Strategy]"]) == 2
    assert "--query" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_source_mutex_exit2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    lst = tmp_path / "p.txt"
    lst.write_text("SRR1\n")
    assert cli.main(["inventory", "--taxon", "X", "--runs", str(lst)]) == 2
    err = capsys.readouterr().err
    assert "--taxon" in err and "--runs" in err
    assert cli.main(["inventory", "--runinfo-file", "x.csv", "-p", "PRJEB1"]) == 2
    err = capsys.readouterr().err
    assert "--runinfo-file" in err and "-p" in err


def test_intable_projects_headerless(tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("PRJEB64071\nPRJEB77886\n")
    assert read_ids(f) == Ids(runs=[], projects=["PRJEB64071", "PRJEB77886"], invalid=[])


def test_intable_projects_column(tmp_path):
    f = tmp_path / "p.tsv"
    f.write_text("species\tbioproject\nA b\tPRJEB64071\n")
    assert read_ids(f, column="bioproject").projects == ["PRJEB64071"]
    assert read_ids(f).projects == ["PRJEB64071"]            # 自动识别列


def test_intable_invalid_exit2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    f = tmp_path / "bad.txt"
    f.write_text("SRR1\nfoo\n")
    assert read_ids(f).invalid == ["foo"]
    assert cli.main(["download", "--runs", str(f), "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert "foo" in err and "FOO" not in err        # acceptance §3.3: 区分大小写回显原始输入
    assert cli.main(["download", "-r", "Bar_x", "--dry-run"]) == 2           # -r 路径同样回显原话
    assert "Bar_x" in capsys.readouterr().err


def test_expand_umbrella_via_ena(project, monkeypatch):
    project = Path.cwd()   # 清单模式: -o 缺省为当前目录
    rules = [("PRJEB53560%5BBioProject%5D", esearch_json(0)), ("filereport", ENA), ("efetch", RUNINFO53559)]
    rc, t = run_cli(["inventory", "--only", "runinfo", "--name", TAXON, "-p", "PRJEB53560"], rules, monkeypatch)
    assert rc == 0
    rows = [ln.split("\t") for ln in (project / "runinfo.tsv").read_text(encoding="utf-8").splitlines()]
    h = rows[0]
    assert len(rows) == 5
    assert {r[h.index("input_bioproject")] for r in rows[1:]} == {"PRJEB53560"}
    assert {r[h.index("BioProject")] for r in rows[1:]} == {"PRJEB53559"}


def test_expand_empty_project_listed(project, monkeypatch):
    project = Path.cwd()   # 清单模式: -o 缺省为当前目录
    empty = "run_accession\tstudy_accession\n"
    rules = [("esearch", esearch_json(0)), ("filereport", empty)]
    rc, _ = run_cli(["inventory", "--only", "runinfo", "--name", TAXON, "-p", "PRJEB0000"], rules, monkeypatch)
    assert rc == 0
    assert (project / "lists" / "projects_empty.txt").read_text().split() == ["PRJEB0000"]


def test_max_runs_guard(project, monkeypatch, capsys):
    rules = [("esearch", esearch_json(6)), ("efetch", RUNINFO53559)]
    rc, _ = run_cli(["inventory", "--only", "runinfo", "--name", TAXON, "-p", "PRJEB1", "--max-runs", "5"], rules, monkeypatch)
    assert rc == 1
    assert "--max-runs" in capsys.readouterr().err


def test_srp_filtered_by_study(project, monkeypatch):
    from organise_sra.catalog.source import expand_projects
    eu, t = fake_eutils([("esearch", esearch_json(4)), ("efetch", RUNINFO53559)])
    rows, by, empty = expand_projects(eu, ["ERP1"])
    assert len(rows) == 4 and empty == [] and "ERP1" in t.urls[0] and "%5BBioProject" not in t.urls[0]
    eu, _ = fake_eutils([("esearch", esearch_json(4)), ("efetch", RUNINFO53559), ("filereport", "run_accession\n")])
    assert expand_projects(eu, ["ERP2"])[2] == ["ERP2"]          # SRAStudy 不符的行被丢弃
