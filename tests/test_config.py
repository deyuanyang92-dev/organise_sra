"""config 子命令、tools 段、iseq 后端、auto 回退链 (全部离线; 外部程序用假脚本)."""
import argparse
import io
import json
import re
import stat
import sys
from pathlib import Path

import pytest
from conftest import TAXON

from organise_sra.acquire import choose as choose_mod
from organise_sra.acquire import engine
from organise_sra.acquire.backends import iseq as iseq_mod
from organise_sra.acquire.backends import kingfisher
from organise_sra.cli.commands import download
from organise_sra.cli.main import main
from organise_sra.cli.parser import build_parser
from organise_sra.core import config, tool_env
from organise_sra.core.exceptions import UsageError


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    p = tmp_path / "cfg" / "config.json"
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(p))
    return p


def fake_exe(path, body="exit 0\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def run(capsys, *argv):
    rc = main(["config", *argv])
    out = capsys.readouterr()
    return rc, out.out + out.err


# ---------- config 子命令 ----------
def test_path_and_show_without_file(cfg, capsys):
    assert run(capsys, "path") == (0, str(cfg) + "\n")
    rc, out = run(capsys, "show")
    assert rc == 0 and "不存在" in out and "[default]" in out and "[config]" not in out.split("[tools]")[0]
    assert "API key: 未设" in out


def test_set_unset_roundtrip_and_aliases(cfg, capsys):
    assert run(capsys, "set", "download.threads", "8")[0] == 0
    assert run(capsys, "set", "jobs", "6")[0] == 0                       # download. 前缀可省
    assert run(capsys, "set", "output_format", "fastq.gz")[0] == 0         # 别名 -> formats
    assert run(capsys, "set", "download_threads", "5")[0] == 0             # 别名 -> connections
    assert run(capsys, "set", "output_directory", "/data/sra")[0] == 0     # 别名 -> outdir
    assert run(capsys, "set", "download_methods", "aws-http,prefetch")[0] == 0
    assert run(capsys, "set", "max_rate", "50M")[0] == 0
    assert run(capsys, "set", "min_free_gb", "100")[0] == 0
    disk = json.loads(cfg.read_text())                                   # 写回的是 v2 结构
    assert disk["version"] == 2 and disk["download"] == {
        "threads": 8, "jobs": 6, "formats": ["fastq.gz"], "outdir": "/data/sra", "min_free_gb": 100.0}
    assert disk["native"] == {"connections": 5, "max_rate": "50M"} and disk["kingfisher"] == {"methods": ["aws-http", "prefetch"]}
    rc, out = run(capsys, "show")
    assert re.search(r"jobs\s+6\s+\[config\]", out) and re.search(r"retries\s+1\s+\[default\]", out)
    assert run(capsys, "unset", "jobs")[0] == 0
    assert "jobs" not in json.loads(cfg.read_text())["download"]
    assert "本来就没设置" in run(capsys, "unset", "jobs")[1]
    assert not list(cfg.parent.glob("*.tmp"))                              # 原子写: 不留临时文件


@pytest.mark.parametrize("argv", [
    ["set", "download.threads", "0"], ["set", "threads", "abc"], ["set", "source", "nope"],
    ["set", "formats", "docx"], ["set", "nokey", "1"], ["set", "weird.jobs", "1"],
    ["set", "tools.nokey", "/bin/sh"], ["set", "tools.kingfisher", "/nonexistent/kf"],
    ["set", "tools.ascp_key", "/nonexistent/key"], ["unset", "tools.nokey"],
])
def test_invalid_input_exits_2_and_writes_nothing(cfg, capsys, argv):
    assert run(capsys, *argv)[0] == 2
    assert not cfg.exists()


def test_reset_noninteractive_needs_yes(cfg, capsys):
    run(capsys, "set", "jobs", "3")
    assert run(capsys, "reset")[0] == 2 and cfg.exists()


def test_tool_must_be_executable_but_key_is_a_file(cfg, capsys, tmp_path):
    f = tmp_path / "plain.txt"
    f.write_text("x")
    assert run(capsys, "set", "tools.kingfisher", str(f))[0] == 2          # 存在但不可执行
    assert run(capsys, "set", "tools.ascp_key", str(f))[0] == 0            # key 是文件, 不要求可执行
    exe = fake_exe(tmp_path / "bin" / "iseq")
    assert run(capsys, "set", "tools.iseq", exe)[0] == 0
    disk = json.loads(cfg.read_text())
    assert disk["tools"] == {"ascp_key": str(f)} and disk["iseq"] == {"bin": exe}      # tools.iseq 在 v2 里是 iseq.bin
    assert run(capsys, "unset", "tools.iseq")[0] == 0


def test_init_does_not_overwrite_without_force(cfg, capsys, tmp_path, monkeypatch):
    exe = fake_exe(tmp_path / "bin" / "prefetch")
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + ":/usr/bin:/bin")
    assert run(capsys, "init")[0] == 0
    assert json.loads(cfg.read_text()) == {"version": 2}
    run(capsys, "set", "jobs", "3")
    rc, out = run(capsys, "init", "--detect-tools")
    assert rc == 1 and "未覆盖" in out and json.loads(cfg.read_text())["download"] == {"jobs": 3}
    assert run(capsys, "init", "--detect-tools", "--force")[0] == 0
    assert json.loads(cfg.read_text())["tools"]["prefetch"] == exe and "download" not in json.loads(cfg.read_text())


def test_reset_yes_and_tty_prompt(cfg, capsys, monkeypatch):
    run(capsys, "set", "jobs", "3")
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert run(capsys, "reset")[0] == 1 and cfg.exists()                    # 答 n: 不删
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert run(capsys, "reset")[0] == 0 and not cfg.exists()
    run(capsys, "set", "jobs", "3")
    assert run(capsys, "reset", "--yes")[0] == 0 and not cfg.exists()


def test_bad_config_file_rejected(cfg, capsys, tmp_path):
    cfg.parent.mkdir(parents=True)
    for text in ("{bad json", '{"tools": {"nokey": "x"}}', '{"tools": {"kingfisher": 3}}', '{"other": {}}',
                 '{"download": {"jobs": 0}}'):
        cfg.write_text(text)
        assert run(capsys, "show")[0] == 2, text


def test_show_marks_invalid_configured_tool(cfg, capsys, tmp_path):
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"tools": {"kingfisher": str(tmp_path / "gone")}}))
    rc, out = run(capsys, "show")
    assert rc == 0 and "无效" in out


def test_show_ncbi_key_read_only(cfg, capsys, monkeypatch):
    monkeypatch.setenv("NCBI_API_KEY", "SECRETKEY123")
    rc, out = run(capsys, "show")
    assert "已设" in out and "SECRETKEY123" not in out


def test_every_config_option_has_help():
    top = build_parser()
    sub = next(a for a in top._actions if isinstance(a, argparse._SubParsersAction)).choices["config"]
    acts = next(a for a in sub._actions if isinstance(a, argparse._SubParsersAction))
    assert set(acts.choices) == {"path", "show", "init", "get", "set", "unset", "migrate", "reset"}
    for p in acts.choices.values():
        assert all(a.help for a in p._actions)


def test_formats_consistent_with_download():
    assert config.FORMATS == download.FORMATS


# ---------- 优先级: 命令行 > config > 内置 ----------
def test_cli_overrides_config(cfg, capsys):
    run(capsys, "set", "jobs", "9")
    run(capsys, "set", "threads", "7")
    run(capsys, "set", "max_rate", "10M")
    run(capsys, "set", "formats", "fastq.gz")
    p = argparse.ArgumentParser()
    download.add_arguments(p)
    a = p.parse_args([])
    assert (a.jobs, a.threads, a.max_rate, a.formats) == (9, 7, "10M", ["fastq.gz"])
    a = p.parse_args(["-j", "2", "-t", "3", "--max-rate", "1M"])
    assert (a.jobs, a.threads, a.max_rate) == (2, 3, "1M")


# ---------- tools 解析 ----------
def test_find_tool_prefers_config_over_path(cfg, tmp_path, monkeypatch):
    on_path = fake_exe(tmp_path / "pathbin" / "iseq")
    mine = fake_exe(tmp_path / "mine" / "iseq")
    monkeypatch.setenv("PATH", str(Path(on_path).parent) + ":/usr/bin:/bin")
    assert tool_env.find_tool("iseq", None) == on_path
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"tools": {"iseq": mine}}))
    assert tool_env.find_tool("iseq", None) == mine
    env = tool_env.subprocess_env("/x/other/curl")
    assert env["PATH"].split(":")[:2] == ["/x/other", str(Path(mine).parent)]    # 配置过的工具目录进子进程 PATH
    cfg.write_text(json.dumps({"tools": {"fasterq_dump": mine}}))
    assert tool_env.find_tool("fasterq-dump", None) == mine                     # 连字符名映射到下划线键


def test_configured_tool_removed_is_usage_error(cfg, tmp_path):
    exe = fake_exe(tmp_path / "k" / "kingfisher")
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"tools": {"kingfisher": exe}}))
    assert kingfisher.find_kingfisher() == exe
    Path(exe).unlink()
    with pytest.raises(UsageError, match="不存在"):
        kingfisher.find_kingfisher()


def test_kingfisher_child_env_has_configured_ascp_dir(cfg, tmp_path):
    kf = fake_exe(tmp_path / "kfenv" / "bin" / "kingfisher")
    ascp = fake_exe(tmp_path / "aspera" / "ascp")
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"tools": {"ascp": ascp}}))
    parts = kingfisher.child_env(kf)["PATH"].split(":")
    assert parts[0] == str(Path(kf).parent) and str(Path(ascp).parent) in parts[:3]


def test_ascp_key_from_config_reaches_kingfisher(cfg, tmp_path, project, monkeypatch):
    from test_download import fake_kf
    kf = fake_kf(tmp_path)
    key = tmp_path / "k.pem"
    key.write_text("k")
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"tools": {"ascp_key": str(key)}}))
    project = Path.cwd()
    monkeypatch.setattr(kingfisher, "ascp_key", lambda: None)
    assert download.main(["--name", TAXON, "-r", "SRR1", "--kingfisher-bin", kf, "-m", "ena-ascp", "aws-http",
                          "--dry-run"]) == 0
    assert f"--ascp-ssh-key {key}" in (project / "download_status.tsv").read_text()


# ---------- iseq ----------
def ns_iseq(**kw):
    d = dict(threads=4, formats=["fastq.gz"], backend="iseq", source="auto", downloader="auto", methods=None,
             kingfisher_bin=None)
    d.update(kw)
    return argparse.Namespace(**d)


def test_iseq_command_assembly():
    # 注意: -g (输出 fastq.gz) 是默认加的; 未对照真实 iseq 验证, 仅按其文档的 -i/-o/-t/-g 参数组装
    cmd = iseq_mod.iseq_cmd("/b/iseq", "SRR1", ns_iseq(), Path("/o"), ["-p", "8"])
    assert cmd == ["/b/iseq", "-i", "SRR1", "-o", "/o", "-t", "4", "-g", "-p", "8"]
    assert "-g" not in iseq_mod.iseq_cmd("/b/iseq", "SRR1", ns_iseq(formats=["fastq"]), Path("/o"))


def test_iseq_rejects_sra_and_dry_run(tmp_path):
    a = ns_iseq(formats=["sra"])
    out = iseq_mod.run_iseq("SRR1", a, {"iseq": "/b/iseq"}, tmp_path, io.StringIO())
    assert out.missing and not out.ok and "-f sra" in out.why
    out = iseq_mod.run_iseq("SRR1", ns_iseq(), {"iseq": "/b/iseq"}, tmp_path, io.StringIO(), dry=True)
    assert out.ok and out.why.startswith("/b/iseq -i SRR1")


def test_choose_iseq_conflicts_and_hint():
    t = dict.fromkeys(tool_env.TOOLS)
    with pytest.raises(UsageError, match="config set tools.iseq"):
        choose_mod.choose(ns_iseq(), t, None)
    t["iseq"] = "/b/iseq"
    assert choose_mod.choose(ns_iseq(), t, None)[0] == "iseq"
    with pytest.raises(UsageError, match="不能与"):
        choose_mod.choose(ns_iseq(source="aws-http"), t, None)
    with pytest.raises(UsageError, match="config set tools.kingfisher"):
        choose_mod.choose(ns_iseq(backend="kingfisher"), t, None)


FAKE_ISEQ = f"""#!{sys.executable}
import gzip, os, sys
a = sys.argv[1:]
run, out = a[a.index("-i") + 1], a[a.index("-o") + 1]
open(os.path.join(os.path.dirname(out.rstrip("/")) or ".", "iseq_args.txt"), "w").write(" ".join(a))
for i in (1, 2):
    with gzip.open(os.path.join(out, run + "_" + str(i) + ".fastq.gz"), "wt") as f:
        f.write("@r\\nACGT\\n+\\nIIII\\n")
"""


def test_download_with_fake_iseq_end_to_end(cfg, project, tmp_path):
    exe = tmp_path / "iseqbin" / "iseq"
    exe.parent.mkdir()
    exe.write_text(FAKE_ISEQ)
    exe.chmod(0o755)
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"tools": {"iseq": str(exe)}}))
    project = Path.cwd()
    assert download.main(["--name", TAXON, "-r", "SRR1", "--backend", "iseq", "--min-free-gb", "0",
                          "--no-check"]) == 0
    st = (project / "download_status.tsv").read_text()
    assert "SRR1\tdone\tiseq" in st
    assert (project / "fastq" / "SRR1_1.fastq.gz").exists()
    args = (project / "iseq_args.txt").read_text()
    assert args.startswith("-i SRR1 -o ") and args.endswith("-t 8 -g")


# ---------- auto 回退: 原生失败 -> kingfisher / iseq / sra-tools ----------
def test_fallbacks_only_in_auto_mode():
    t = dict.fromkeys(tool_env.TOOLS)
    t.update(iseq="/b/iseq", prefetch="/b/p", **{"fasterq-dump": "/b/f"})
    a = ns_iseq(backend="auto")
    assert choose_mod.fallbacks(a, t, "/b/kf", "curl") == ["kingfisher", "iseq", "sra-tools"]
    assert choose_mod.fallbacks(a, t, None, "curl") == ["iseq", "sra-tools"]
    assert choose_mod.fallbacks(a, t, "/b/kf", "kingfisher") == ["iseq", "sra-tools"]
    for k, v in (("backend", "curl"), ("source", "aws-http"), ("downloader", "wget")):
        assert choose_mod.fallbacks(ns_iseq(**{**dict(backend="auto"), k: v}), t, "/b/kf", "curl") == []


def test_auto_order_native_first():
    assert choose_mod.AUTO_ORDER.index("wget") < choose_mod.AUTO_ORDER.index("kingfisher") \
        < choose_mod.AUTO_ORDER.index("iseq") < choose_mod.AUTO_ORDER.index("sra-tools")


def test_download_one_falls_back_in_order(monkeypatch, tmp_path):
    calls = []

    def fake(run, a, kf, env, fq, history):
        calls.append(a.backend_name)
        ok = a.backend_name == "iseq"
        return {"Run": run, "status": "done" if ok else "failed", "note": "" if ok else f"{a.backend_name} 坏了"}

    monkeypatch.setattr(engine, "_download_one", fake)
    a = argparse.Namespace(backend_name="curl", fallbacks=["kingfisher", "iseq", "sra-tools"], dry_run=False,
                           check_only=False, partial=None)
    ev = []
    row = engine.download_one("SRR1", a, None, {}, tmp_path, lambda *x: ev.append(x[1:3]))
    assert calls == ["curl", "kingfisher", "iseq"] and a.backend_name == "curl"      # 共享的 a 不被改
    assert row["status"] == "done" and "回退 iseq 成功" in row["note"] and "curl: curl 坏了" in row["note"]
    assert ev == [("fallback_backend", "kingfisher"), ("fallback_backend", "iseq")]
    calls.clear()
    a.fallbacks = ["kingfisher"]
    row = engine.download_one("SRR1", a, None, {}, tmp_path, lambda *x: None)
    assert row["status"] == "failed" and "kingfisher: kingfisher 坏了" in row["note"]
    calls.clear()
    a.dry_run = True                                                                # dry-run 不回退
    engine.download_one("SRR1", a, None, {}, tmp_path, lambda *x: None)
    assert calls == ["curl"]
