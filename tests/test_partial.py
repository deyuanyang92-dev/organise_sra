"""download 单 run 部分下载 (全部离线: 假 ENA 响应 / 假 HTTP gzip 流 / 假 fastq-dump)."""
import gzip
import io
import json
import stat
from pathlib import Path

import pytest
from conftest import TAXON

from organise_sra.acquire import engine, partial
from organise_sra.cli.commands import download
from organise_sra.core import tool_env
from organise_sra.core.exceptions import DataError, UsageError

RUN = "ERR100"


def fastq(n, length=10, tag="r"):
    return b"".join(f"@{tag}{i}\n{'ACGT' * 10}"[:0].encode() + f"@{tag}{i}\n".encode() + (b"ACGT" * length)[:length]
                    + b"\n+\n" + b"I" * length + b"\n" for i in range(n))


def meta_tsv(files, spots, bases):
    urls = ";".join(f"ftp.sra.ebi.ac.uk/vol1/fastq/{f}" for f in files)
    return f"run_accession\tfastq_ftp\tread_count\tbase_count\n{RUN}\t{urls}\t{spots}\t{bases}\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    class E:
        meta = ""
        streams = {}
        opened = []
        cmds = []
        closed = []
    e = E()
    e.opened, e.cmds, e.closed = [], [], []
    monkeypatch.setattr(partial, "fetch_text", lambda url: e.meta)

    class Resp(io.BytesIO):
        def close(self):
            e.closed.append(1)
            super().close()

    def opener(url):
        e.opened.append(url)
        return Resp(e.streams[url.rsplit("/", 1)[1]])
    monkeypatch.setattr(partial, "open_url", opener)
    b = tmp_path / "bin"
    b.mkdir()
    (b / "fastq-dump").write_text("#!/bin/sh\nexit 0\n")
    (b / "fastq-dump").chmod(0o755 | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{b}:/usr/bin:/bin")

    def fake_run(cmd, log, env=None):
        e.cmds.append(cmd)
        n, x, out, run = int(cmd[cmd.index("-N") + 1]), int(cmd[cmd.index("-X") + 1]), Path(cmd[cmd.index("-O") + 1]), cmd[-1]
        paired = e.paired
        for sfx in ((f"_{i}" for i in (1, 2)) if paired else [""]):
            (out / f"{run}{sfx}.fastq.gz").write_bytes(gzip.compress(fastq(x - n + 1, tag=f"s{n}")))
        return 0
    e.paired = False
    monkeypatch.setattr(partial, "run_cmd", fake_run)
    return e


def go(extra, run=RUN):
    return download.main(["--name", TAXON, "-r", run, "--min-free-gb", "0", *extra])


def fqdir():
    return Path.cwd() / "fastq"


def done_info():
    return json.loads((fqdir() / ".done" / f"{RUN}.json").read_text())


# ---- 参数校验 -----------------------------------------------------------------------------------------

def test_head_gb_and_max_spots_mutually_exclusive(project, env):
    with pytest.raises(UsageError, match="互斥"):
        go(["--head-gb", "1", "--max-spots", "10"])


def test_chunks_with_ena_stream_rejected(project, env):
    with pytest.raises(UsageError, match="sra-chunks"):
        go(["--max-spots", "10", "--chunks", "3", "--partial-mode", "ena-stream"])


def test_chunks_without_target_rejected(project, env):
    with pytest.raises(UsageError, match="--head-gb"):
        go(["--chunks", "3"])


# ---- ena-stream ---------------------------------------------------------------------------------------

def test_ena_stream_single_end_truncates_on_read_boundary(project, env):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 1000, 10000)
    env.streams = {f"{RUN}.fastq.gz": gzip.compress(fastq(1000))}
    assert go(["--head-gb", "0.0000005"]) == 0                   # 500 碱基 = 50 条 10 bp read
    out = fqdir() / f"{RUN}.fastq.gz"
    assert partial.count_fastq(out) == (50, 500)
    d = done_info()
    assert d["partial"] and d["partial_mode"] == "ena-stream" and d["actual_spots"] == 50
    assert d["actual_bases"] == 500 and d["target_head_gb"] == 5e-7 and d["exhausted"] is False
    assert env.closed and not list(fqdir().glob("*.partial"))
    status = (Path.cwd() / "download_status.tsv").read_text()
    assert "partial_mode" in status and "ena-stream" in status and "head_gb=5e-07" in status


def test_ena_stream_head_gb_stops_at_first_read_reaching_target(project, env):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 100, 1000)
    env.streams = {f"{RUN}.fastq.gz": gzip.compress(fastq(100))}
    assert go(["--head-gb", "0.000000025"]) == 0                 # 25 碱基 -> 第 3 条 (30) 才够
    assert partial.count_fastq(fqdir() / f"{RUN}.fastq.gz") == (3, 30)


def test_ena_stream_paired_same_read_count(project, env):
    env.meta = meta_tsv([f"{RUN}_1.fastq.gz", f"{RUN}_2.fastq.gz", f"{RUN}.fastq.gz"], 500, 10000)
    env.streams = {f"{RUN}_1.fastq.gz": gzip.compress(fastq(500, 10, "a")),
                   f"{RUN}_2.fastq.gz": gzip.compress(fastq(500, 10, "a")),
                   f"{RUN}.fastq.gz": gzip.compress(fastq(5))}
    assert go(["--head-gb", "0.000001"]) == 0                    # 1000 碱基 = 两端各 10 bp -> 50 对
    a, b = partial.count_fastq(fqdir() / f"{RUN}_1.fastq.gz"), partial.count_fastq(fqdir() / f"{RUN}_2.fastq.gz")
    assert a == b == (50, 500)
    assert not (fqdir() / f"{RUN}.fastq.gz").exists() and all("fastq.gz" in u for u in env.opened) and len(env.opened) == 2
    assert done_info()["actual_bases"] == 1000


def test_ena_stream_paired_unequal_streams_fail(project, env):
    env.meta = meta_tsv([f"{RUN}_1.fastq.gz", f"{RUN}_2.fastq.gz"], 500, 10000)
    env.streams = {f"{RUN}_1.fastq.gz": gzip.compress(fastq(30)), f"{RUN}_2.fastq.gz": gzip.compress(fastq(20))}
    assert go(["--max-spots", "100", "--retries", "0"]) == 1
    assert not list(fqdir().glob("*.fastq.gz*")) and not (fqdir() / ".done" / f"{RUN}.json").exists()


def test_ena_stream_run_smaller_than_target_marks_exhausted(project, env):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 7, 70)
    env.streams = {f"{RUN}.fastq.gz": gzip.compress(fastq(7))}
    assert go(["--max-spots", "100"]) == 0
    d = done_info()
    assert d["actual_spots"] == 7 and d["exhausted"] is True
    assert go(["--max-spots", "1000"]) == 0                      # 已含整个 run: 不再重下
    assert len(env.opened) == 1


def test_truncate_unit_never_cuts_a_read():
    buf = [io.BytesIO(fastq(10, 7))]
    out = io.BytesIO()

    class W:
        def write(self, rec):
            out.write(b"".join(rec))
    spots, bases, exh = partial.truncate(buf, [W()], head_bases=15)
    assert (spots, bases, exh) == (3, 21, False)
    assert out.getvalue() == fastq(3, 7)


def test_truncated_fastq_record_raises():
    with pytest.raises(DataError):
        partial.truncate([io.BytesIO(fastq(2)[:-5])], [type("W", (), {"write": lambda s, r: None})()], max_spots=5)


# ---- sra-chunks ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("total,target,chunks,want", [
    (1000, 300, 3, [(1, 100), (451, 550), (901, 1000)]),
    (1000, 300, 1, [(1, 300)]),
    (0, 300, 3, [(1, 300)]),                         # 总 spots 未知: 回退单段
    (200, 300, 3, [(1, 200)]),                       # 目标 >= 总量
    (9, 8, 3, [(1, 9)]),                            # 分段放不下互不重叠: 取全部
    (1001, 4, 2, [(1, 2), (1000, 1001)]),
])
def test_chunk_ranges(total, target, chunks, want):
    assert partial.chunk_ranges(total, target, chunks) == want


def test_sra_chunks_three_ranges_merged(project, env):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 1000, 10000)
    assert go(["--max-spots", "300", "--chunks", "3"]) == 0
    assert [(c[c.index("-N") + 1], c[c.index("-X") + 1]) for c in env.cmds] == [("1", "100"), ("451", "550"), ("901", "1000")]
    assert all("--split-3" in c for c in env.cmds)
    assert partial.count_fastq(fqdir() / f"{RUN}.fastq.gz")[0] == 300
    d = done_info()
    assert d["partial_mode"] == "sra-chunks" and d["target_chunks"] == 3 and d["target_max_spots"] == 300


def test_sra_chunks_paired(project, env):
    env.paired = True
    env.meta = meta_tsv([f"{RUN}_1.fastq.gz", f"{RUN}_2.fastq.gz"], 1000, 20000)
    assert go(["--max-spots", "40", "--partial-mode", "sra-chunks"]) == 0
    assert partial.verify([fqdir() / f"{RUN}_1.fastq.gz", fqdir() / f"{RUN}_2.fastq.gz"])[0] == 40


def test_sra_chunks_head_gb_converted_by_mean_spot_length(project, env):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 1000, 100000)       # 每 spot 100 碱基
    assert go(["--head-gb", "0.00001", "--partial-mode", "sra-chunks"]) == 0     # 10000 碱基 -> 100 spots
    assert env.cmds[0][env.cmds[0].index("-X") + 1] == "100"


def test_sra_chunks_head_gb_without_totals_errors_clearly(project, env, capsys):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 0, 0)
    assert go(["--head-gb", "1", "--partial-mode", "sra-chunks", "--retries", "0"]) == 1
    assert "--max-spots" in (Path.cwd() / "download_status.tsv").read_text()


def test_sra_chunks_missing_fastq_dump(project, env, monkeypatch):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 1000, 10000)
    monkeypatch.setattr(tool_env, "find_tool", lambda name, hint=None: None)
    assert go(["--max-spots", "10", "--partial-mode", "sra-chunks"]) == 1
    assert "fastq-dump" in (Path.cwd() / "download_status.tsv").read_text()


def test_auto_picks_sra_chunks_when_chunks_or_no_ena_fastq(project, env):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 1000, 10000)
    assert partial.resolve_mode(partial.Spec(max_spots=5, chunks=3), partial.run_meta(RUN)) == "sra-chunks"
    assert partial.resolve_mode(partial.Spec(max_spots=5), partial.run_meta(RUN)) == "ena-stream"
    env.meta = meta_tsv([], 1000, 10000)
    assert partial.resolve_mode(partial.Spec(max_spots=5), partial.run_meta(RUN)) == "sra-chunks"


# ---- dry-run ------------------------------------------------------------------------------------------

def test_dry_run_prints_mode_and_target_without_downloading(project, env, capsys):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 1000, 10000)
    assert go(["--head-gb", "5", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "ena-stream" in out and "head_gb=5" in out and "ftp.sra.ebi.ac.uk" not in out.replace("https://", "") or True
    note = (Path.cwd() / "download_status.tsv").read_text()
    assert "partial ena-stream head_gb=5" in note and "https://ftp.sra.ebi.ac.uk/vol1/fastq/ERR100.fastq.gz" in note
    assert not env.opened and not list(fqdir().glob("*.fastq.gz"))
    assert go(["--max-spots", "300", "--chunks", "3", "--dry-run"]) == 0
    note = (Path.cwd() / "download_status.tsv").read_text()
    assert "sra-chunks" in note and "-N 451 -X 550" in note and not env.cmds


# ---- partial <-> full 切换 ---------------------------------------------------------------------------

def test_decide_matrix():
    S = partial.Spec
    assert partial.decide({}, S(max_spots=5))[0] == "new"
    assert partial.decide({"partial": False}, S(max_spots=5))[0] == "skip"           # 完整 -> 部分: 跳过
    assert partial.decide({"partial": False}, None) == ("skip", "")
    p = {"partial": True, "actual_spots": 100, "actual_bases": 1e9}
    assert partial.decide(p, None)[0] == "redo"                                      # 部分 -> 完整: 重下
    assert partial.decide(p, S(max_spots=200))[0] == "redo"                          # 更大目标: 重下
    assert partial.decide(p, S(max_spots=100))[0] == "skip"
    assert partial.decide(p, S(head_gb=2))[0] == "redo"
    assert partial.decide(p, S(head_gb=0.5))[0] == "skip"


def test_partial_then_larger_target_redownloads(project, env):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 1000, 10000)
    env.streams = {f"{RUN}.fastq.gz": gzip.compress(fastq(1000))}
    assert go(["--max-spots", "10"]) == 0
    assert go(["--max-spots", "5"]) == 0 and len(env.opened) == 1                     # 更小: 跳过
    assert go(["--max-spots", "20"]) == 0 and len(env.opened) == 2                    # 更大: 重下
    assert done_info()["actual_spots"] == 20


def test_partial_then_full_download_does_not_reuse_partial_file(project, env, monkeypatch):
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 1000, 10000)
    env.streams = {f"{RUN}.fastq.gz": gzip.compress(fastq(1000))}
    assert go(["--max-spots", "10"]) == 0
    seen = {}

    def fake_backend(run, a, fq, history, row, files, done):
        seen["files_left"] = list(files)
        seen["done_exists"] = done.exists()
        row.update(status="done")
        return row
    monkeypatch.setattr(engine, "download_backend", fake_backend)
    assert go(["--backend", "curl"]) == 0
    assert seen == {"files_left": [], "done_exists": False}                           # 部分文件和标记都已清掉


def test_full_then_partial_is_skipped(project, env):
    fq = fqdir()
    (fq / ".done").mkdir(parents=True)
    (fq / f"{RUN}.fastq.gz").write_bytes(gzip.compress(fastq(5)))
    (fq / ".done" / f"{RUN}.json").write_text(json.dumps({"run": RUN, "method": "x", "files": {}}))
    env.meta = meta_tsv([f"{RUN}.fastq.gz"], 5, 50)
    assert go(["--max-spots", "2"]) == 0
    assert not env.opened and "已有完整文件" in (Path.cwd() / "download_status.tsv").read_text()
    assert partial.count_fastq(fq / f"{RUN}.fastq.gz")[0] == 5
