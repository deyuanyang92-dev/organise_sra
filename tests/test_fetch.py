"""fetch: 只取 RunInfo 写一个文件 / stdout, 不建项目目录、不写 run.log (acceptance 7)."""
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from conftest import fake_eutils

from organise_sra.catalog import runinfo_file
from organise_sra.cli import main as cli
from organise_sra.core.args import parse_strict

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


def test_fetch_partial_preserves_skip_report_and_manifest(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    lines = FIX.read_text(encoding="utf-8-sig").splitlines()
    header, r1 = lines[0], lines[1]

    def esearch_body(url):
        if "usehistory" in parse_qs(urlparse(url).query):
            return json.dumps({"esearchresult": {"count": "2", "webenv": "WE", "querykey": "1", "idlist": []}})
        return json.dumps({"esearchresult": {"count": "2", "webenv": "", "querykey": "", "idlist": ["11", "22"]}})

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if "id=22" in url:
            return ""
        if "retstart" in q:
            start, n = int(q["retstart"][0]), int(q["retmax"][0])
            return header + "\n" + r1 + "\n" if start <= 0 < start + n else ""
        return header + "\n" + r1 + "\n"

    esum = json.dumps({"result": {"uids": ["11", "22"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'}}})
    eu, _ = fake_eutils([("esearch.fcgi", esearch_body), ("esummary.fcgi", esum),
                         ("efetch.fcgi", efetch_body)])
    a = parse_strict(["--taxon", "Polynoidae", "--taxid", "46593", "--out", "out.tsv"],
                     runinfo_file.add_arguments, "fetch")
    assert runinfo_file.run(a, eutils=eu) == 0
    assert "SRR1" in (tmp_path / "out.tsv").read_text(encoding="utf-8")
    assert "SRR2" not in (tmp_path / "out.tsv").read_text(encoding="utf-8")
    skipped = tmp_path / "out.tsv.records_skipped.txt"
    manifest = tmp_path / "out.tsv.manifest.json"
    assert skipped.read_text(encoding="utf-8").split() == ["1", "22"]
    m = json.loads(manifest.read_text(encoding="utf-8"))
    assert m["partial"] is True and m["experiments"] == 1
    captured = capsys.readouterr().out
    assert "out.tsv.records_skipped.txt" in captured and "out.tsv.manifest.json" in captured


def test_fetch_state_dir_refreshes_output_sidecars(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    stage = {"partial": True}

    def fake_run(ns, eutils=None, skipped_path=None):
        st = Path(ns.outdir)
        st.mkdir(parents=True, exist_ok=True)
        (st / "runinfo.tsv").write_text("Run\nSRR1\n", encoding="utf-8")
        (st / "state").mkdir(exist_ok=True)
        m = {"partial": stage["partial"], "experiments": 1 if stage["partial"] else 2}
        (st / "state" / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        if stage["partial"]:
            if skipped_path is not None:
                Path(skipped_path).write_text("1\t22\n", encoding="utf-8")
            else:
                (st / "lists").mkdir(exist_ok=True)
                (st / "lists" / "records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
        else:
            (st / "lists" / "records_skipped.txt").unlink(missing_ok=True)
        return 0

    monkeypatch.setattr(runinfo_file.runinfo, "run", fake_run)
    out = tmp_path / "out.tsv"
    skipped = out.with_name(out.name + ".records_skipped.txt")
    manifest = out.with_name(out.name + ".manifest.json")
    assert runinfo_file.main(["--taxon", "Polynoidae", "--taxid", "46593", "--out", str(out)]) == 0
    assert skipped.read_text(encoding="utf-8").split() == ["1", "22"]
    assert json.loads(manifest.read_text(encoding="utf-8"))["partial"] is True

    # Re-running with a state directory and complete data must clear the stale sidecars.
    stage["partial"] = False
    assert runinfo_file.main(["--taxon", "Polynoidae", "--taxid", "46593", "--out", str(out), "--state-dir", "cache"]) == 0
    assert not skipped.exists() and not manifest.exists()

    # A partial state-dir run must publish its state-side provenance next to the output again.
    stage["partial"] = True
    assert runinfo_file.main(["--taxon", "Polynoidae", "--taxid", "46593", "--out", str(out), "--state-dir", "cache"]) == 0
    assert skipped.read_text(encoding="utf-8").split() == ["1", "22"]
    assert json.loads(manifest.read_text(encoding="utf-8"))["partial"] is True
    capsys.readouterr()


def test_fetch_reimport_preserves_partial_sidecars(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    partial = tmp_path / "partial.csv"
    partial.write_text(FIX.read_text(encoding="utf-8-sig"), encoding="utf-8")
    (tmp_path / "partial.csv.manifest.json").write_text(json.dumps({
        "partial": True,
        "experiments": 1,
        "problems": ["1 条记录 NCBI 无法返回, 已跳过 (见 partial.csv.records_skipped.txt)"],
    }), encoding="utf-8")
    (tmp_path / "partial.csv.records_skipped.txt").write_text("1\t22\n", encoding="utf-8")
    published = tmp_path / "published.csv"
    assert cli.main(["fetch", "--runinfo-file", str(partial), "--out", str(published), "--format", "csv"]) == 0
    assert published.read_text(encoding="utf-8").splitlines()[1].startswith("SRR1")
    assert (tmp_path / "published.csv.records_skipped.txt").read_text(encoding="utf-8").split() == ["1", "22"]
    m = json.loads((tmp_path / "published.csv.manifest.json").read_text(encoding="utf-8"))
    assert m["partial"] is True and "已跳过" in " ".join(m["problems"])
    capsys.readouterr()


def test_fetch_reimport_keeps_partial_marker_without_skip_sidecar(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    partial = tmp_path / "partial.csv"
    partial.write_text(FIX.read_text(encoding="utf-8-sig"), encoding="utf-8")
    (tmp_path / "partial.csv.manifest.json").write_text(json.dumps({"partial": True}), encoding="utf-8")
    published = tmp_path / "published.csv"
    assert cli.main(["fetch", "--runinfo-file", str(partial), "--out", str(published), "--format", "csv"]) == 0
    m = json.loads((tmp_path / "published.csv.manifest.json").read_text(encoding="utf-8"))
    assert m["partial"] is True and "partial" in " ".join(m["problems"])
    capsys.readouterr()


def r_header(p):
    return p.read_text(encoding="utf-8").splitlines()[0].split("\t")[0]


def test_fetch_over_project_runinfo_invalidates_annotations(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "Proj_sra"
    d.mkdir()
    (d / "runinfo.tsv").write_text("Run\nSRR1\n", encoding="utf-8")
    (d / "annotate.tsv").write_text("Run\nSRR1\n", encoding="utf-8")
    (d / "state").mkdir()
    (d / "state" / "manifest.json").write_text(json.dumps({"date": "2026-12-01", "incremental": True}), encoding="utf-8")
    (d / "state" / "runs_changed.txt").write_text("SRR9\n", encoding="utf-8")
    (d / "state" / "sra_uids.txt").write_text("11\n22\n", encoding="utf-8")
    complete = {"partial": False, "date": "2026-12-24", "incremental": True}

    def fake_run(ns, eutils=None, skipped_path=None):
        st = Path(ns.outdir)
        st.mkdir(parents=True, exist_ok=True)
        (st / "runinfo.tsv").write_text("Run\nSRR1\nSRR2\n", encoding="utf-8")
        (st / "state").mkdir(exist_ok=True)
        (st / "state" / "manifest.json").write_text(json.dumps(complete), encoding="utf-8")
        (st / "state" / "sra_uids.txt").write_text("11\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(runinfo_file.runinfo, "run", fake_run)
    assert runinfo_file.main(["--taxon", "Polynoidae", "--taxid", "46593",
                              "--out", str(d / "runinfo.tsv"), "--state-dir", "cache"]) == 0
    capsys.readouterr()
    assert json.loads((d / "state" / "manifest.json").read_text(encoding="utf-8")) == complete
    changed = (d / "state" / "runs_changed.txt").read_text(encoding="utf-8").split()
    assert changed == ["SRR9", "SRR1", "SRR2"]
    assert (d / "state" / "sra_uids.txt").read_text(encoding="utf-8").split() == ["11"]
