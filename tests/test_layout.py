"""输出目录分层 (design v2 6) 与项目自动识别 (acceptance Phase 8)."""
from conftest import FIX, TAXON, fake_eutils

from organise_sra.catalog import annotate
from organise_sra.catalog import taxonomy_step as taxonomy
from organise_sra.cli import main as cli
from organise_sra.core import project


def _inventory(tmp_path, monkeypatch, runinfo=None, extra=()):
    xml = (FIX / "golden" / "sra_pkg.xml").read_text(encoding="utf-8")
    tax = (FIX / "golden" / "taxonomy.xml").read_text(encoding="utf-8")
    eu, _ = fake_eutils([("db=sra", xml), ("db=taxonomy", tax), ("efetch", xml)])
    monkeypatch.setattr(annotate, "Eutils", lambda *a, **k: eu)
    monkeypatch.setattr(taxonomy, "Eutils", lambda *a, **k: eu)
    monkeypatch.setenv("ORGANISE_SRA_TODAY", "2026-01-01")
    out = tmp_path / "out"
    ri = runinfo or str(FIX / "golden" / "runinfo.csv")
    rc = cli.main(["inventory", "--name", TAXON, "--runinfo-file", ri, "--outdir", str(out), *extra])
    assert rc == 0
    return out


def _names(d):
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def test_layout_paths(tmp_path, monkeypatch):
    out = _inventory(tmp_path, monkeypatch)
    assert len(list((out / "reports").glob("*.xlsx"))) == 3
    assert not list(out.glob("*.xlsx"))
    assert len(_names(out / "lists")) == 2
    assert _names(out / "state") == ["manifest.json", "runs_new.txt", "table.stamp.json"]
    for n in ("runinfo.tsv", "annotate.tsv", "taxonomy.tsv", "table.tsv", "run.log"):
        assert (out / n).exists()


def test_empty_lists_not_written(tmp_path, monkeypatch):
    out = _inventory(tmp_path, monkeypatch)
    for n in ("runs_not_found.txt", "annotate_missing.txt", "taxonomy_missing.txt", "projects_empty.txt"):
        assert not (out / "lists" / n).exists() and not (out / n).exists()


def test_project_autodetect(tmp_path, monkeypatch):
    # 1. cwd 有 runinfo.tsv
    a = tmp_path / "a"
    a.mkdir()
    (a / "runinfo.tsv").write_text("Run\n")
    assert project.detect(str(a)) == a
    # 2. 唯一的 *_sra 子目录
    b = tmp_path / "b"
    (b / "X_sra").mkdir(parents=True)
    assert project.detect(str(b)) == b / "X_sra"
    # 3. 两个 *_sra -> 退出码 2 并列出目录
    (b / "Y_sra").mkdir()
    monkeypatch.chdir(b)
    rc = cli.main(["inventory", "--only", "table"])
    assert rc == 2
