"""fetch: 只取 RunInfo 写一个文件 / stdout, 不建项目目录、不写 run.log (acceptance 7)."""
from pathlib import Path

from organise_sra.cli import main as cli

FIX = Path(__file__).parent / "fixtures" / "runinfo.csv"


def test_fetch_writes_one_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["fetch", "--runinfo-file", str(FIX), "--out", "r.tsv"]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["r.tsv"]
    assert r_header(tmp_path / "r.tsv") == "Run"
    assert "[fetch] -> r.tsv" in capsys.readouterr().out


def test_fetch_default_out_name(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["fetch", "--runinfo-file", str(FIX)]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["runinfo_runinfo.tsv"]


def test_fetch_stdout(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["fetch", "--runinfo-file", str(FIX), "--out", "-"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].split("\t")[0] == "Run"
    assert "[fetch]" not in out and "[01_runinfo]" not in out
    assert list(tmp_path.iterdir()) == []


def test_fetch_stdout_csv(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["fetch", "--runinfo-file", str(FIX), "--out", "-", "--format", "csv"]) == 0
    assert capsys.readouterr().out.splitlines()[0].startswith("Run,")


def test_fetch_state_dir_incremental(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    st = tmp_path / "state"
    for out in ("a.tsv", "b.tsv"):
        assert cli.main(["fetch", "--runinfo-file", str(FIX), "--out", out, "--state-dir", str(st)]) == 0
    assert (st / "runinfo.tsv").exists() and (st / "state" / "manifest.json").exists()
    assert (tmp_path / "a.tsv").read_text() == (tmp_path / "b.tsv").read_text()
    assert not (st / "run.log").exists() and not list(tmp_path.glob("*_sra"))


def r_header(p):
    return p.read_text(encoding="utf-8").splitlines()[0].split("\t")[0]
