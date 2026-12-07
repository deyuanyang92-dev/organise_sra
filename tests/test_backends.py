"""download --backend: aria2 / wget / sra-tools 后端 (全部离线: 假 ENA 响应 + 假 aria2c/wget/prefetch/fasterq-dump)."""
import argparse
import gzip
import hashlib
import json
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import TAXON

from organise_sra.acquire import choose as choose_mod
from organise_sra.acquire import engine
from organise_sra.acquire.backends import base, native
from organise_sra.acquire.backends import kingfisher as kf_mod
from organise_sra.acquire.sources import ena
from organise_sra.cli.commands import download
from organise_sra.core import tool_env
from organise_sra.core.exceptions import UsageError

RUN = "SRR100"
GZ1 = gzip.compress(b"@r\nACGT\n+\nIIII\n" * 50)
GZ2 = gzip.compress(b"@r\nTTTT\n+\nIIII\n" * 50)
FILES = {f"{RUN}_1.fastq.gz": GZ1, f"{RUN}_2.fastq.gz": GZ2}


def ena_tsv(run=RUN, files=FILES):
    if not files:
        return "run_accession\tfastq_ftp\tfastq_md5\tfastq_bytes\n"
    urls = ";".join(f"ftp.sra.ebi.ac.uk/vol1/fastq/{n}" for n in files)
    md5 = ";".join(hashlib.md5(b).hexdigest() for b in files.values())
    size = ";".join(str(len(b)) for b in files.values())
    return f"run_accession\tfastq_ftp\tfastq_md5\tfastq_bytes\n{run}\t{urls}\t{md5}\t{size}\n"


# 假下载器: 内容取自 $FAKE_DIR/<文件名>; FAKE_MODE=partial 时只写一半 (aria2 另写 .aria2) 并退出 1; corrupt 时写同长度坏内容
FAKE_DL = """#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
exe = os.path.basename(sys.argv[0])
d = a[a.index("-d") + 1] if "-d" in a else a[a.index("-P") + 1]
url = a[-1]
name = a[a.index("-o") + 1] if "-o" in a else url.rsplit("/", 1)[1]
open(os.path.join(os.environ["FAKE_DIR"], "calls.txt"), "a").write(exe + " " + " ".join(a) + "\\n")
data = open(os.path.join(os.environ["FAKE_DIR"], "src", name), "rb").read()
dst = os.path.join(d, name)
have = os.path.getsize(dst) if os.path.exists(dst) else 0
mode = os.environ.get("FAKE_MODE", "")
if mode == "corrupt":
    open(dst, "wb").write(b"x" * len(data)); sys.exit(0)
if mode == "partial":
    if have == 0:
        open(dst, "wb").write(data[: len(data) // 2])
        open(dst + ".aria2", "wb").write(b"ctl")
    sys.exit(1)
with open(dst, "ab" if have < len(data) else "wb") as f:      # -c: 从已有长度续写
    f.write(data[have:] if have < len(data) else data)
if os.path.exists(dst + ".aria2"):
    os.remove(dst + ".aria2")
"""
FAKE_PREFETCH = """#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
open(os.path.join(os.environ["FAKE_DIR"], "calls.txt"), "a").write("prefetch " + " ".join(a) + "\\n")
out, run = a[a.index("-O") + 1], a[-1]
os.makedirs(os.path.join(out, run), exist_ok=True)
open(os.path.join(out, run, run + ".sra"), "wb").write(b"sra")
"""
FAKE_FQD = """#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
open(os.path.join(os.environ["FAKE_DIR"], "calls.txt"), "a").write("fasterq-dump " + " ".join(a) + "\\n")
out, run = a[a.index("-O") + 1], os.path.basename(a[-1])[:-4]
for i in (1, 2):
    open(os.path.join(out, f"{run}_{i}.fastq"), "w").write("@r\\nACGT\\n+\\nIIII\\n")
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """PATH 里放假 aria2c / wget / prefetch / fasterq-dump; ENA 响应由 fake.ena 设置."""
    b = tmp_path / "fakebin"
    (tmp_path / "fakedir" / "src").mkdir(parents=True)
    b.mkdir()
    for n, body in (("aria2c", FAKE_DL), ("wget", FAKE_DL), ("prefetch", FAKE_PREFETCH), ("fasterq-dump", FAKE_FQD)):
        (b / n).write_text(body)
        (b / n).chmod(0o755 | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{b}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_DIR", str(tmp_path / "fakedir"))
    monkeypatch.setattr(native, "RETRY_WAIT", 0)
    for n, data in FILES.items():
        (tmp_path / "fakedir" / "src" / n).write_bytes(data)

    class F:
        calls = tmp_path / "fakedir" / "calls.txt"
        ena = ena_tsv()
        queries = []

        def lines(self):
            return self.calls.read_text().splitlines() if self.calls.exists() else []
    f = F()
    monkeypatch.setattr(ena, "http_text", lambda url, timeout=60: (f.queries.append(url), f.ena)[1])
    return f


def go(project, extra, run=RUN):
    return download.main(["--name", TAXON, "-r", run, "--min-free-gb", "0", *extra])


def fq(project):
    return Path.cwd() / "fastq"      # -r 模式输出目录 = 当前目录 (project fixture 已 chdir 到临时目录)


# ---- 单元: ENA 解析 / 选择 ----------------------------------------------------------------------------

def test_ena_files_https_md5_bytes():
    got = ena.ena_files(RUN, lambda url: ena_tsv())
    assert [g[0] for g in got] == [f"https://ftp.sra.ebi.ac.uk/vol1/fastq/{n}" for n in FILES]
    assert [g[2] for g in got] == [len(GZ1), len(GZ2)]
    assert got[0][1] == hashlib.md5(GZ1).hexdigest()
    assert ena.ena_files(RUN, lambda url: ena_tsv(files={})) == []
    assert "accession=SRR100" in ena.ENA_API.format(run=RUN)


@pytest.mark.parametrize("message, attempts", [
    ("HTTP Error 404: Not Found", 1),
    ("OSError: [Errno 28] No space left on device", 1),
    ("curl: (22) The requested URL returned error: 401", 1),
    ("aria2 errorCode=24 status=403", 1),
    ("curl: (56) CONNECT tunnel failed, response 407", 1),
    ("curl: (22) The requested URL returned error: 500", native.FILE_TRIES),
])
def test_fetch_file_retries_only_transient_errors(tmp_path, monkeypatch, message, attempts):
    calls, waits = [], []
    monkeypatch.setattr(native, "sleep", waits.append)

    def fail(cmd, stdout, **kwargs):
        calls.append(cmd)
        stdout.write(message + "\n")
        return SimpleNamespace(returncode=1)

    dest = tmp_path / "test.sra"
    options = SimpleNamespace(no_md5=False, connections=1)
    with (tmp_path / "run.log").open("w+") as log:
        ok, why, _ = native.fetch_file("curl", "curl", "https://example.test/test.sra", dest, options, log, fail)
    assert not ok and message in why
    assert len(calls) == attempts and len(waits) == attempts - 1


def tools(**have):
    t = dict.fromkeys(tool_env.TOOLS)
    t.update({k.replace("_", "-"): "/x/" + k for k in have})
    return t


def ns(backend="auto", methods=None, kb=None):
    return argparse.Namespace(backend=backend, methods=methods, kingfisher_bin=kb)


def test_auto_order_aria2_kingfisher_wget_sratools():
    allt = tools(aria2c=1, wget=1, prefetch=1, fasterq_dump=1)
    assert choose_mod.choose(ns(), allt, "/kf")[0] == "aria2"
    assert choose_mod.choose(ns(), tools(wget=1, prefetch=1, fasterq_dump=1), "/kf")[0] == "wget"      # 原生下载在前, kingfisher 作回退
    assert choose_mod.choose(ns(), tools(prefetch=1, fasterq_dump=1), "/kf")[0] == "kingfisher"
    assert choose_mod.choose(ns(), tools(wget=1, prefetch=1, fasterq_dump=1), None)[0] == "wget"
    assert choose_mod.choose(ns(), tools(prefetch=1, fasterq_dump=1), None)[0] == "sra-tools"
    assert choose_mod.choose(ns(methods=["aws-http"]), allt, "/kf")[0] == "kingfisher"     # -m 让 kingfisher 优先
    assert choose_mod.choose(ns(), tools(), None)[0] == "urllib"      # 什么工具都没装: 纯标准库兜底, 不再报错
    with pytest.raises(UsageError, match="aria2c"):
        choose_mod.choose(ns("aria2"), tools(wget=1), None)


def test_find_tool_looks_in_conda_env(tmp_path, monkeypatch):
    b = tmp_path / "conda" / "envs" / "srabench" / "bin"
    b.mkdir(parents=True)
    (b / "aria2c").write_text("#!/bin/sh\n")
    (b / "aria2c").chmod(0o755)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(tool_env, "conda_bases", lambda: [tmp_path / "conda"])
    assert tool_env.find_tool("aria2c") == str(b / "aria2c")
    assert tool_env.find_tool("no-such-tool-xyz") is None


def test_prepare_file_cases(tmp_path):
    p = tmp_path / "a.fastq.gz"
    md5 = hashlib.md5(GZ1).hexdigest()
    ok = lambda f: True  # noqa: E731
    assert native.prepare_file(p, md5, len(GZ1), False, ok) == "fresh"
    p.write_bytes(GZ1[:10])
    assert native.prepare_file(p, md5, len(GZ1), False, ok) == "resume" and p.exists()     # 未达 bytes: 保留
    p.write_bytes(GZ1)
    (tmp_path / "a.fastq.gz.aria2").write_bytes(b"c")
    assert native.prepare_file(p, md5, len(GZ1), False, ok) == "resume"                    # 有 .aria2: 保留
    (tmp_path / "a.fastq.gz.aria2").unlink()
    assert native.prepare_file(p, md5, len(GZ1), False, ok) == "done"
    p.write_bytes(b"x" * len(GZ1))
    assert native.prepare_file(p, md5, len(GZ1), False, ok) == "fresh" and not p.exists()  # 已满但 md5 坏: 删
    p.write_bytes(GZ1 + b"extra")
    assert native.prepare_file(p, md5, len(GZ1), False, ok) == "fresh" and not p.exists()  # 超长: 删
    p.write_bytes(b"y" * len(GZ1))
    assert native.prepare_file(p, md5, len(GZ1), True, lambda f: False) == "fresh"        # --no-md5 退回 gzip 检查


# ---- 整条流程 -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("name,exe", [("aria2", "aria2c"), ("wget", "wget")])
def test_ena_backend_downloads_and_verifies(project, fake, name, exe, capsys):
    assert go(project, ["--backend", name]) == 0
    assert {p.name for p in fq(project).glob("*.fastq.gz")} == set(FILES)
    assert (fq(project) / f"{RUN}_1.fastq.gz").read_bytes() == GZ1
    calls = fake.lines()
    assert len(calls) == 2 and all(c.startswith(exe + " ") for c in calls)
    assert "https://ftp.sra.ebi.ac.uk/vol1/fastq/SRR100_1.fastq.gz" in calls[0]
    if name == "aria2":
        assert all(f in calls[0] for f in ("-c", "-x 4", "-s 4", "--auto-file-renaming=false"))
    else:
        assert " -c " in " " + calls[0] + " "
    assert f"下载后端: {name}" in capsys.readouterr().out
    done = json.loads((fq(project) / ".done" / f"{RUN}.json").read_text())
    assert done["method"] == f"ena-{name}"


def test_interrupt_then_resume_keeps_leftovers(project, fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "partial")
    assert go(project, ["--backend", "aria2", "--source", "ena-fastq", "--retries", "0"]) == 1
    part = fq(project) / f"{RUN}_1.fastq.gz"
    assert part.stat().st_size == len(GZ1) // 2 and (fq(project) / f"{RUN}_1.fastq.gz.aria2").exists()
    monkeypatch.delenv("FAKE_MODE")
    assert go(project, ["--backend", "aria2"]) == 0                  # 重跑: 残留保留, 在其上续传
    assert part.read_bytes() == GZ1
    assert not list(fq(project).glob("*.aria2"))
    assert "resume" in (fq(project) / "logs" / f"{RUN}.log").read_text()


def test_full_size_corrupt_file_deleted_then_redownloaded(project, fake):
    fq(project).mkdir(parents=True)
    bad = fq(project) / f"{RUN}_1.fastq.gz"
    bad.write_bytes(b"x" * len(GZ1))                                  # 大小对但内容坏, -c 会直接跳过
    (fq(project) / f"{RUN}_2.fastq.gz").write_bytes(GZ2)
    assert go(project, ["--backend", "wget"]) == 0
    assert bad.read_bytes() == GZ1
    assert len(fake.lines()) == 1                                     # 只重下坏的那个, 好的不动


def test_md5_mismatch_after_download_fails_and_removes(project, fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "corrupt")
    assert go(project, ["--backend", "aria2", "--source", "ena-fastq", "--retries", "1"]) == 1
    assert not list(fq(project).glob("*.fastq.gz"))                   # 坏文件已删
    assert len(fake.lines()) == 2                                     # 试了 2 次 (首个文件每次都坏)
    assert "md5 不符" in (Path("download_status.tsv")).read_text()


def test_sra_tools_backend(project, fake):
    assert go(project, ["--backend", "sra-tools"]) == 0
    calls = fake.lines()
    assert "prefetch --max-size u" in calls[0] and calls[0].endswith(RUN)
    assert "fasterq-dump --split-3" in calls[1]
    assert {p.name for p in fq(project).glob("*.fastq.gz")} == set(FILES)
    assert not list(fq(project).glob("*.fastq"))
    assert not (fq(project) / ".sra" / RUN).exists()                  # .sra 已清理


def test_auto_falls_back_to_sra_tools_when_ena_lacks_run(project, fake, capsys):
    fake.ena = ena_tsv(files={})
    assert go(project, []) == 0                                       # auto -> aria2 -> ENA 无 -> sra-tools
    out = capsys.readouterr().out
    assert "下载后端: aria2" in out and "回退 sra-tools" in out
    assert {p.name for p in fq(project).glob("*.fastq.gz")} == set(FILES)
    assert "fallback" in (Path("state") / "download_history.tsv").read_text()


def test_ena_lacks_run_without_sratools_reports_error(project, fake, monkeypatch, tmp_path):
    fake.ena = ena_tsv(files={})
    (tmp_path / "fakebin" / "prefetch").unlink()
    assert go(project, []) == 1
    assert "ENA 没有" in (Path("download_status.tsv")).read_text()
    assert "无法回退" in (Path("download_status.tsv")).read_text()


def test_explicit_ena_backend_never_falls_back(project, fake):
    fake.ena = ena_tsv(files={})
    assert go(project, ["--backend", "wget", "--source", "ena-fastq"]) == 1      # 单个数据源不走回退链
    assert not any(c.startswith(("prefetch", "fasterq-dump")) for c in fake.lines())


def test_methods_ignored_for_other_backends(project, fake, capsys):
    assert go(project, ["--backend", "aria2", "-m", "aws-http"]) == 0
    assert "忽略 -m aws-http" in capsys.readouterr().err


def test_missing_tool_for_explicit_backend(project, fake, tmp_path, capsys):
    (tmp_path / "fakebin" / "aria2c").unlink()
    assert go(project, ["--backend", "aria2"]) == 1
    assert "找不到 aria2c" in capsys.readouterr().out


def test_dry_run_prints_ena_commands(project, fake):
    assert go(project, ["--backend", "aria2", "--dry-run"]) == 0
    assert not list(fq(project).glob("*.fastq.gz"))
    note = (Path("download_status.tsv")).read_text()
    assert "--auto-file-renaming=false" in note and "SRR100_2.fastq.gz" in note


def test_force_clears_leftovers(project, fake):
    fq(project).mkdir(parents=True)
    (fq(project) / f"{RUN}_1.fastq.gz").write_bytes(GZ1[:7])
    (fq(project) / f"{RUN}_1.fastq.gz.aria2").write_bytes(b"c")
    assert go(project, ["--backend", "aria2", "--force"]) == 0
    assert (fq(project) / f"{RUN}_1.fastq.gz").read_bytes() == GZ1


# ---- 并行 / 可调参数 (2026-12-05) -----------------------------------------------------------------------

def multi(fake, tmp_path, monkeypatch, runs, broken=()):
    """让 fake ENA 按查询里的 run 返回各自的文件; broken 里的 run 在 ENA 有记录但假下载器找不到源文件 (下载失败)."""
    import re as _re
    from urllib.parse import unquote
    src_dir = tmp_path / "fakedir" / "src"
    for r in runs:
        for i in (1, 2):
            if r not in broken:
                (src_dir / f"{r}_{i}.fastq.gz").write_bytes(GZ1 if i == 1 else GZ2)
    def http(url, timeout=60):
        fake.queries.append(url)
        want = _re.findall(r'run_accession="?([A-Z0-9]+)', unquote(url)) or [_re.search(r"accession=(\w+)", url).group(1)]
        out = ["run_accession\tfastq_ftp\tfastq_md5\tfastq_bytes"]
        for r in want:
            n = {f"{r}_1.fastq.gz": GZ1, f"{r}_2.fastq.gz": GZ2}
            out.append(ena_tsv(r, n).splitlines()[1])
        return "\n".join(out) + "\n"
    monkeypatch.setattr(ena, "http_text", http)


RUNS8 = [f"SRR1{i:02d}" for i in range(1, 9)]


def test_jobs4_parallel_no_race_one_batch_query(project, fake, tmp_path, monkeypatch):
    multi(fake, tmp_path, monkeypatch, RUNS8)
    fake.queries.clear()
    rc = download.main(["--name", TAXON, "-r", *RUNS8, "--min-free-gb", "0", "--backend", "aria2", "-j", "4"])
    assert rc == 0
    assert len(fake.queries) == 1 and "search" in fake.queries[0]            # 8 个 run 只打一次 ENA, worker 里不再查
    d = fq(project)
    assert len(list(d.glob("*.fastq.gz"))) == 16
    for r in RUNS8:                                                          # 每个 .done 都是完整 JSON, 没有残留临时文件
        assert json.loads((d / ".done" / f"{r}.json").read_text())["run"] == r
    assert not list((d / ".done").glob("*.tmp")) and not (d / ".tmp").exists()
    hist = [x.split("\t") for x in (Path.cwd() / "state" / "download_history.tsv").read_text().splitlines()[1:]]
    assert all(len(h) == 6 for h in hist)  # 加锁后行不交错
    for run in RUNS8:
        assert [h[2] for h in hist if h[1] == run] == ["tool", "tool", "done"]
    st = (Path.cwd() / "download_status.tsv").read_text().splitlines()
    assert len(st) == 9 and all("\tdone\t" in x for x in st[1:])


def test_one_failure_does_not_sink_the_rest(project, fake, tmp_path, monkeypatch):
    multi(fake, tmp_path, monkeypatch, RUNS8, broken={"SRR103"})
    rc = download.main(["--name", TAXON, "-r", *RUNS8, "--min-free-gb", "0", "--backend", "aria2", "-j", "4",
                        "--retries", "0"])
    assert rc == 1
    assert (Path.cwd() / "failed_runs.txt").read_text() == "SRR103\n"
    assert len(list(fq(project).glob("*.fastq.gz"))) == 14
    assert not (fq(project) / ".done" / "SRR103.json").exists()


def test_run_pool_exception_isolated_and_interrupt():
    def work(r):
        if r == "B":
            raise RuntimeError("boom")
        return {"Run": r, "status": "done"}
    rows, intr = engine.run_pool(["A", "B", "C"], work, 3)
    assert [r["status"] for r in rows] == ["done", "failed", "done"] and not intr and "boom" in rows[1]["note"]

    from organise_sra.core import procs

    def stopping(r):                       # 第 1 个 run 完成时收到 Ctrl-C: 其余不再派发
        procs.STOP.set()
        return {"Run": r, "status": "done"}
    rows, intr = engine.run_pool(["A", "B", "C"], stopping, 1)
    assert intr and [r["status"] for r in rows] == ["done", "interrupted", "interrupted"]


def test_split_args_shlex_safe():
    assert base.split_args(["--a 'b c' d", '--e="f g"', "x"]) == ["--a", "b c", "d", "--e=f g", "x"]
    # 不经 shell 执行: 命令替换、分号、重定向都只是普通字符
    assert base.split_args(["--x=$(touch /tmp/pwn); y > z"]) == ["--x=$(touch", "/tmp/pwn);", "y", ">", "z"]
    with pytest.raises(UsageError):
        base.split_args(["--a 'unclosed"])
    assert base.split_args(None) == [] and base.split_args([]) == []


def test_threads_connections_backend_args_in_commands(project, fake):
    assert go(project, ["--backend", "aria2", "--connections", "6", "--backend-args=--max-overall-download-limit=1M",
                        "--backend-args=--header='X-A: a b'"]) == 0
    c = fake.lines()[0]
    assert "-x 6 -s 6" in c and "--max-overall-download-limit=1M" in c and "--header=X-A: a b" in c
    cmd = native.ena_cmd("aria2", "https://h/x_1.fastq.gz", Path("/q"), 99, ["--header=X-A: a b"])
    assert cmd[cmd.index("-x") + 1] == "16" and "--header=X-A: a b" in cmd and cmd[-1].endswith("x_1.fastq.gz")
    assert native.ena_cmd("wget", "https://h/x", Path("/q"), 4, ["--limit-rate=1m"])[:4] == ["wget", "-c", "-nv", "--limit-rate=1m"]


def test_sratools_threads_and_fasterq_args(project, fake):
    assert go(project, ["--backend", "sra-tools", "-t", "3", "--fasterq-args=--mem 1G", "--backend-args=--verify yes"]) == 0
    pre, fqd = [c for c in fake.lines() if c.startswith(("prefetch", "fasterq-dump"))]
    assert "--verify yes" in pre and "--max-size u" in pre
    assert "-e 3" in fqd and "--mem 1G" in fqd and f".sra/{RUN}/.tmp" in fqd       # 每个 run 独立的 -t 目录
    assert not (fq(project) / ".sra").exists()


def test_kingfisher_cmd_threads_and_extra():
    a = argparse.Namespace(methods=["ena-ftp"], formats=["fastq.gz"], threads=40, no_md5=False, ascp_key=None)
    cmd = kf_mod.kingfisher_cmd("/kf", "SRR1", a, Path("/q"), False, ["--allow-paid"])
    assert cmd[cmd.index("--download-threads") + 1] == "16" and cmd[cmd.index("-t") + 1] == "40"
    assert cmd[-1] == "--allow-paid" and "--check-md5sums" in cmd and "--hide-download-progress" in cmd


def test_old_option_names_removed():
    for old in ("--extraction-threads", "--kingfisher-args"):
        with pytest.raises(UsageError):
            download.main(["--name", TAXON, "-r", "SRR1", old, "1"])


# ---- ENA URL 复用: 同一批 run 只查一次 ----------------------------------------------------------------

def test_ena_lookup_one_request_fills_both_caches():
    a = argparse.Namespace()
    urls = []

    def fetch(u):
        urls.append(u)
        return ena_tsv()
    assert [x[0] for x in ena.ena_lookup(RUN, a, "fastq", fetch)] == [f"https://ftp.sra.ebi.ac.uk/vol1/fastq/{n}" for n in FILES]
    assert ena.ena_lookup(RUN, a, "sra", fetch) == [] and ena.ena_lookup(RUN, a, "fastq", fetch)
    assert len(urls) == 1 and RUN in a.ena_cache and RUN in a.ena_sra_cache


def test_ena_lookup_error_not_cached():
    a = argparse.Namespace(ena_cache={}, ena_sra_cache={})

    def bad(u):
        raise OSError("boom")
    with pytest.raises(OSError):
        ena.ena_lookup(RUN, a, "fastq", bad)
    assert a.ena_cache == {} and ena.ena_lookup(RUN, a, "fastq", lambda u: ena_tsv())


def test_batch_fails_each_run_queried_once_across_retries(project, fake, monkeypatch):
    """批量查询失败 -> 逐条回退; 即使下载失败重试, 同一 run 的 filereport 也只请求一次."""
    def http(url, timeout=60):
        fake.queries.append(url)
        if "portal/api/search" in url:
            raise OSError("batch down")
        return fake.ena
    monkeypatch.setattr(ena, "http_text", http)
    monkeypatch.setenv("FAKE_MODE", "partial")
    assert go(project, ["--backend", "aria2", "--source", "ena-fastq", "--retries", "2"]) == 1
    singles = [q for q in fake.queries if "portal/api/filereport" in q]
    assert len(singles) == 1 and len([q for q in fake.queries if "portal/api/search" in q]) == 1


# ---- 序 2: 源间容错 + 逐源失败原因 ------------------------------------------------------------------------
def test_bad_md5_on_first_source_switches_to_next_and_succeeds(project, fake, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "corrupt")                        # ena-fastq 下到的文件 md5 不符
    assert go(project, ["--retries", "0"]) == 0                       # 换到后面的源 (sra-tools) 成功
    assert {p.name for p in fq(project).glob("*.fastq.gz")} == set(FILES)
    assert not any(p.read_bytes().startswith(b"x") for p in fq(project).glob("*.fastq.gz"))   # 坏文件已清理
    text = Path("download_status.tsv").read_text()
    assert "done" in text and "md5 不符" in text                      # note 里留着换源原因
    assert "回退 " in capsys.readouterr().out


def test_all_sources_fail_keeps_each_reason_and_counts_one_failure(project, fake, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_MODE", "corrupt")
    (tmp_path / "fakebin" / "prefetch").unlink()                      # sra-tools 也不可用
    # --max-consecutive-failures 2: 若一个 run 内逐源计数就会误熔断 (退出码 4); 正确是 1 个 run = 1 次失败 -> 退出码 1
    assert go(project, ["--retries", "0", "--max-consecutive-failures", "2"]) == 1
    import csv
    row = next(csv.DictReader(open("download_status.tsv", encoding="utf-8"), delimiter="\t"))
    assert row["status"] == "failed"
    sf = row["source_failures"]
    assert "ena-fastq: " in sf and "md5 不符" in sf                    # 第一个源: 下到了但 md5 不符
    assert "ena-sra: " in sf and "sra-tools: " in sf and "未装 sra-tools" in sf   # 其余源各自的原因
    assert Path("failed_runs.txt").read_text() == RUN + "\n"
    assert not list(fq(project).glob("*.fastq.gz"))
