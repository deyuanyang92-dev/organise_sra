import pytest
from conftest import FIX, TAXON

from organise_sra import __version__
from organise_sra.cli import main as cli
from organise_sra.core.exceptions import UsageError
from organise_sra.curate import pipeline


def test_inventory_runs_seven_steps_offline(project, monkeypatch):
    """--runinfo-file 模式下调度顺序: runinfo annotate taxonomy table select brief dist."""
    seen = []
    monkeypatch.setattr(pipeline, "run_step", lambda name, ns, out, argv=(): seen.append((name, ns.name, ns.runinfo_file)) or 0)
    assert cli.main(["inventory", "--name", TAXON, "--runinfo-file", str(FIX / "runinfo.csv")]) == 0
    assert [n for n, _, _ in seen] == ["runinfo", "annotate", "taxonomy", "table", "select", "brief", "dist"]
    assert all(t == TAXON and f == str(FIX / "runinfo.csv") for _, t, f in seen)


def test_inventory_stops_at_failed_step(project, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(pipeline, "run_step", lambda name, ns, out, argv=(): seen.append(name) or (1 if name == "annotate" else 0))
    assert cli.main(["inventory", "--taxon", TAXON]) == 1
    assert seen == ["runinfo", "annotate"]
    assert f"organise-sra inventory --only annotate -o {TAXON}_sra" in capsys.readouterr().out


def test_real_step_runs(project):
    assert cli.main(["inventory", "--only", "runinfo", "--name", TAXON, "--runinfo-file", str(FIX / "runinfo.csv")]) == 0
    assert (project / "runinfo.tsv").exists()


def test_outdir_option(tmp_path):
    out = tmp_path / "x" / "y"
    assert cli.main(["inventory", "--only", "runinfo", "--name", TAXON, "--runinfo-file", str(FIX / "runinfo.csv"), "-o", str(out)]) == 0
    assert (out / "runinfo.tsv").exists() and (out / "state" / "manifest.json").exists()


@pytest.mark.parametrize("argv", [["nope", TAXON], ["all", TAXON], ["01", TAXON]])
def test_unknown_command(argv, capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(argv) == UsageError.exit_code
    assert "invalid choice" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_help_and_version(capsys):
    assert cli.main([]) == 0 and "organise-sra inventory" in capsys.readouterr().out
    assert cli.main(["--version"]) == 0 and f"organise-sra {__version__}" in capsys.readouterr().out
