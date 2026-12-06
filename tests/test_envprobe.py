"""环境体检 (envprobe)、doctor、download 前的能力摘要与配置摘要. 全部离线: 工具定位与 --version 都用假实现."""
import json
import subprocess
import time
from argparse import Namespace

import pytest
from conftest import REAL_PREFLIGHT

from organise_sra.acquire import doctor, envprobe, summary
from organise_sra.cli.commands import download
from organise_sra.core import paths, procs, tool_env
from organise_sra.core.args import namespace_for

ALL = {t: f"/fake/bin/{t}" for t in ("aria2c", "curl", "wget", "prefetch", "fasterq-dump", "pigz", "gzip")}


@pytest.fixture
def fakes(monkeypatch):
    """locate 返回 state['paths'] (没列出的工具 = None), tool_version 计数."""
    st = {"paths": dict(ALL), "calls": []}

    def locate(hint=None):
        return {t: st["paths"].get(t) for t in envprobe.all_tools()}

    def version(exe, timeout=5):
        st["calls"].append(exe)
        return True, "1.0"

    monkeypatch.setattr(envprobe, "locate", locate)
    monkeypatch.setattr(envprobe, "tool_version", version)
    monkeypatch.setattr(envprobe, "ascp_key", lambda: None)
    return st


def test_probe_caches_and_reuses(fakes):
    a = envprobe.probe()
    assert a["fresh"] and a["tools"]["curl"]["ready"] and not a["tools"]["axel"]["ready"]
    assert a["tools"]["axel"]["hint"].startswith("mamba install")
    n = len(fakes["calls"])
    b = envprobe.probe()
    assert not b["fresh"] and len(fakes["calls"]) == n               # TTL 内不重测
    assert json.loads(envprobe.cache_path().read_text())["schema"] == 1


def test_fingerprint_change_reprobes(fakes):
    envprobe.probe()
    fakes["paths"]["axel"] = "/fake/bin/axel"                         # 装了新工具
    c = envprobe.probe()
    assert c["fresh"] and c["tools"]["axel"]["ready"]


def test_ttl_expiry_and_refresh(fakes):
    t0 = time.time()
    envprobe.probe(now=t0)
    assert not envprobe.probe(now=t0 + 3600)["fresh"]
    assert envprobe.probe(now=t0 + envprobe.TTL_HOURS * 3600 + 1)["fresh"]
    assert envprobe.probe(refresh=True)["fresh"]


def test_version_timeout_does_not_crash(monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("x", 5)
    monkeypatch.setattr(procs, "capture", boom)
    assert envprobe.tool_version("/fake/bin/curl") == (False, "")


def test_version_number_extracted(monkeypatch):
    out = subprocess.CompletedProcess([], 0, "/x/prefetch : 3.4.1\n", "")
    monkeypatch.setattr(procs, "capture", lambda *a, **k: out)
    assert envprobe.tool_version("/fake/bin/prefetch") == (True, "3.4.1")


def test_legacy_ascp_probe_migrated_once(fakes):
    legacy = envprobe.cache_dir() / "ascp_probe.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(json.dumps({"time": time.time(), "ok": True, "key": "k"}))
    assert envprobe.read_ascp_probe("k", 6) is True
    assert json.loads(envprobe.cache_path().read_text())["ascp_probe"]["ok"] is True
    assert legacy.exists()                                            # 旧文件保留
    assert envprobe.read_ascp_probe("other-key", 6) is None           # 私钥变了 -> 作废


def test_ascp_probe_survives_tool_reprobe(fakes):
    envprobe.write_ascp_probe(True, "k")
    envprobe.probe(refresh=True)
    assert envprobe.read_ascp_probe("k", 6) is True


def test_capability_lines(fakes):
    lines = envprobe.capability_lines(envprobe.probe())
    assert len(lines) <= 6 and any("缺失" in x and "axel" in x for x in lines)
    assert any("无多连接加速" not in x for x in lines)                  # aria2c 在, 不应报无加速
    fakes["paths"].pop("aria2c")
    envprobe.probe(refresh=True)
    assert any("无多连接加速" in x for x in envprobe.capability_lines(envprobe.probe()))


# --- doctor -------------------------------------------------------------------------------------
def test_doctor_exits_0_without_kingfisher_but_tools_alias_exits_1(fakes, capsys):
    """kingfisher 是可选后端: doctor 有 curl/wget/urllib 即退出 0 (--json 同); 旧 tools 别名仍要求 kingfisher -> 1."""
    from organise_sra.cli.main import main as cli_main
    assert doctor.main(["--no-probe"]) == 0
    out = capsys.readouterr().out
    assert all(t in out for t in ("aria2c", "axel", "sracat-rs", "kingfisher")) and "\x1b" not in out
    assert doctor.main(["--no-probe", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["methods_ok"] is not None
    assert cli_main(["tools", "--no-probe", "--no-log"]) == 1
    assert cli_main(["doctor", "--no-probe", "--no-log"]) == 0


def test_doctor_config_only_non_default_keys(fakes, tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"download": {"jobs": 8, "source": "auto"}}))
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(cfg))
    monkeypatch.setenv("NCBI_API_KEY", "SECRETKEY123")
    doctor.main([])
    out = capsys.readouterr().out
    assert str(cfg) in out and "download.jobs = 8" in out and "download.source" not in out
    assert "api_key: 已配置" in out and "SECRETKEY123" not in out
    doctor.main(["--all-config"])
    out = capsys.readouterr().out
    assert "download.source = 'auto'" in out and "download.retries" in out and "SECRETKEY123" not in out


# --- download 前的摘要 ---------------------------------------------------------------------------
def args(**kw):
    a = namespace_for(download.add_arguments, "download")
    for k, v in kw.items():
        setattr(a, k, v)
    return a


def test_preflight_capability_once_then_config_each_time(fakes, capsys):
    a = args()
    REAL_PREFLIGHT(a, ["SRR1", "SRR2"], ["SRR1"], 1, "fastq")
    first = capsys.readouterr().out
    REAL_PREFLIGHT(a, ["SRR1", "SRR2"], ["SRR1"], 1, "fastq")
    second = capsys.readouterr().out
    assert "环境体检" in first and "环境体检" not in second           # 缓存有效不再打印能力摘要
    for out in (first, second):
        assert "目标   : 2 run" in out and "数据源" in out and "并发   : -j" in out and "\x1b" not in out


def test_preflight_quiet_prints_nothing(fakes, capsys):
    paths.set_quiet(True)
    try:
        REAL_PREFLIGHT(args(), ["SRR1"], ["SRR1"], 0, "fastq")
    finally:
        paths.set_quiet(False)
    assert capsys.readouterr().out == ""


def test_config_summary_hides_api_key(fakes, monkeypatch):
    monkeypatch.setenv("NCBI_API_KEY", "SECRETKEY123")
    text = "\n".join(summary.config_lines(args(), ["SRR1"], ["SRR1"], 0, envprobe.probe(), "fastq"))
    assert "API key 已配置" in text and "SECRETKEY123" not in text


def test_source_chain_skip_reasons(fakes):
    fakes["paths"].pop("fasterq-dump")
    fakes["paths"].pop("prefetch")
    use, skip = summary.source_chain(args(), envprobe.probe())
    assert use == ["ena-fastq"] and {s for s, _ in skip} == {"aws-http", "ena-sra", "sra-tools"}
    assert dict(skip)["sra-tools"] == "无 fasterq-dump、无 prefetch"
    use, _ = summary.source_chain(Namespace(**{**vars(args()), "formats": ["sra"]}), envprobe.probe())
    assert "aws-http" in use                                          # 只要 .sra 时不需要 fasterq-dump


def test_engine_chain_skip(fakes):
    use, skip = summary.engine_chain(args(), envprobe.probe())
    assert use == ["aria2c", "curl", "wget"] and skip == ["axel"]


def test_check_env_exits_zero_without_target(fakes, capsys):
    assert download.main(["--check-env"]) == 0
    assert "环境体检" in capsys.readouterr().out


def test_find_kingfisher_matches_doctor_lookup(monkeypatch, tmp_path):
    """doctor (tool_env.find_tool) 与 download (kingfisher.find_kingfisher) 必须给出同一个 kingfisher, 含 envs/srabench."""
    import os
    import shutil

    from organise_sra.acquire.backends import kingfisher
    from organise_sra.core import config
    base = tmp_path / "conda"
    exe = base / "envs" / "srabench" / "bin" / "kingfisher"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.delenv("KINGFISHER", raising=False)
    monkeypatch.setattr(shutil, "which", lambda n: None)
    monkeypatch.setattr(config, "tool_path", lambda n: None)
    monkeypatch.setattr(tool_env, "conda_bases", lambda: [base])
    assert tool_env.find_tool("kingfisher") == str(exe)
    assert kingfisher.find_kingfisher() == tool_env.find_tool("kingfisher") == str(exe)
    monkeypatch.setenv("KINGFISHER", str(exe))
    assert kingfisher.find_kingfisher() == tool_env.find_tool("kingfisher")
    assert os.access(kingfisher.find_kingfisher(), os.X_OK)


def test_doctor_kingfisher_consistent_with_fake_path_and_srabench(monkeypatch, tmp_path, capsys):
    """假 PATH (无 kingfisher) + srabench 环境: 真实 locate/probe/doctor/find_kingfisher/check 对 kingfisher 口径一致."""
    import shutil

    from organise_sra.acquire.backends import kingfisher
    from organise_sra.core import config
    base = tmp_path / "conda"
    bindir = base / "envs" / "srabench" / "bin"
    bindir.mkdir(parents=True)
    for n in ("kingfisher", "prefetch", "fasterq-dump", "aria2c"):
        exe = bindir / n
        exe.write_text("#!/bin/sh\necho \"$0 1.2.3\"\n")
        exe.chmod(0o755)
    empty = tmp_path / "emptybin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("KINGFISHER", raising=False)
    monkeypatch.delenv("CONDA_PREFIX", raising=False)
    monkeypatch.setattr(config, "tool_path", lambda n: None)
    monkeypatch.setattr(tool_env, "conda_bases", lambda: [base])
    monkeypatch.setattr(envprobe, "ascp_key", lambda: None)
    monkeypatch.setattr(shutil, "which", lambda n, path=None, **k: None)
    monkeypatch.setenv("ORGANISE_SRA_CACHE", str(tmp_path / "cache"))
    kf = str(bindir / "kingfisher")
    assert envprobe.locate()["kingfisher"] == kf
    info = envprobe.probe(refresh=True)
    assert info["tools"]["kingfisher"]["ready"] and info["tools"]["kingfisher"]["path"] == kf
    doctor.main([])
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if " kingfisher " in x)
    assert line.lstrip().startswith("✓") and kf in line
    assert kingfisher.find_kingfisher() == kf
    chk = kingfisher.check(kf, probe=False)
    for p in ("prefetch", "fasterq-dump", "aria2c"):
        assert chk["programs"][p] == str(bindir / p) == info["tools"][p]["path"]


def test_doctor_found_but_not_runnable_not_reported_as_missing(monkeypatch, capsys, fakes):
    """路径有但 --version 失败/超时: 显示 '已找到但无法运行' 而不是 '未找到'."""
    fakes["paths"]["kingfisher"] = "/fake/bin/kingfisher"
    monkeypatch.setattr(envprobe, "tool_version", lambda exe, timeout=5: (False, ""))
    doctor.main([])
    line = next(x for x in capsys.readouterr().out.splitlines() if " kingfisher " in x)
    assert "已找到但无法运行" in line and "/fake/bin/kingfisher" in line and "未找到" not in line


def test_probe_timeout_is_15_and_passed_to_capture(monkeypatch):
    """kingfisher 冷启动 --version 约 6 秒: 默认超时必须 >= 15, 且真的传给 procs.capture."""
    assert envprobe.PROBE_TIMEOUT == 15
    seen = {}

    def run(*a, **k):
        seen["timeout"] = k.get("timeout")
        return subprocess.CompletedProcess([], 0, "0.5.0\n", "")
    monkeypatch.setattr(procs, "capture", run)
    assert envprobe.tool_version("/fake/bin/kingfisher") == (True, "0.5.0")
    assert seen["timeout"] == envprobe.PROBE_TIMEOUT


def test_unrunnable_message_shows_actual_timeout(monkeypatch, capsys, fakes):
    fakes["paths"]["kingfisher"] = "/fake/bin/kingfisher"
    monkeypatch.setattr(envprobe, "tool_version", lambda exe, timeout=5: (False, ""))
    doctor.main([])
    line = next(x for x in capsys.readouterr().out.splitlines() if " kingfisher " in x)
    assert f"超时 {envprobe.PROBE_TIMEOUT}s" in line


def test_ascp_hint_single_parentheses(monkeypatch, capsys, fakes):
    """doctor 的 ascp 缺失行: 提示外面只有一层括号."""
    fakes["paths"]["ascp"] = None
    doctor.main([])
    line = next(x for x in capsys.readouterr().out.splitlines() if " ascp " in x and "未找到" in x)
    assert "((" not in line and "))" not in line and "ascli config ascp install" in line
