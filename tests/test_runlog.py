"""run.log: header, per-step block, request lines, redaction, output file records."""
import re
from pathlib import Path

from organise_sra import runlog
from organise_sra.cli import main as cli


def test_redact_argv():
    assert runlog.redact_argv(["all", "X", "--api-key", "SECRET", "--email=a@b.c"]) == [
        "all", "X", "--api-key", "***", "--email=***"]


def test_log_written_for_clean(project):
    d = Path.cwd() / "out"
    d.mkdir()
    (d / "table.tsv").write_text("Run\nSRR1\n", encoding="utf-8")
    assert cli.main(["clean", "--name", "T", "-o", str(d), "--api-key", "SECRET123"]) == 0
    log = (d / "run.log").read_text(encoding="utf-8")
    assert f"command : organise-sra clean --name T -o {d} --api-key ***" in log
    assert "SECRET123" not in log
    assert "### step: clean" in log
    assert "table.tsv  (" in log                       # file present before the step
    assert re.search(r"finished  exit code 0", log)
    assert "| [clean]" in log                          # stdout tee
    assert "parameters (final values" in log


def test_log_records_requests(tmp_path):
    runlog.start(tmp_path, ["x"], "0")
    runlog.request("NCBI", "esearch.fcgi", {"db": "sra", "api_key": "K", "email": "e@x", "tool": "t"}, 123)
    runlog.request("NCBI", "efetch.fcgi", {"db": "sra"}, None, "HTTP 408", 2)
    runlog.finish(0)
    log = (tmp_path / "run.log").read_text(encoding="utf-8")
    assert "esearch.fcgi db=sra -> 123 B" in log
    assert "FAILED (attempt 2): HTTP 408" in log
    assert "api_key" not in log and "e@x" not in log
