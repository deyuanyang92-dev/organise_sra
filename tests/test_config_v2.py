"""config.json schema v2: v1 内存迁移、写回安全 (备份 / 0600 / 不碰 ncbi.json)、取值不收紧 (全部离线)."""
import json
import os
import stat
from types import SimpleNamespace

import pytest

from organise_sra.acquire import choose
from organise_sra.cli.main import main
from organise_sra.core import config
from organise_sra.core.exceptions import UsageError

# 0.7.2 (b6251a1) config.py 的键集合, 固化为常量: 迁移表漏掉任何一个即失败
V1_DOWNLOAD_KEYS = {"source", "downloader", "backend", "conda_env", "kingfisher_bin", "methods", "jobs", "threads",
                    "connections", "retries", "max_rate", "min_free_gb", "backend_args", "fasterq_args", "outdir",
                    "formats"}
V2_ONLY_KEYS = {"sources", "benchmark_at", "min_speed", "min_speed_time"}      # 0.7.4 起新增, 只存在于 v2 (v1 文件里没有)
V1_TOOL_KEYS = {"kingfisher", "iseq", "aria2c", "prefetch", "fasterq_dump", "ascp", "ascp_key"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ORGANISE_SRA_CONFIG", raising=False)
    for k in ("NCBI_EMAIL", "NCBI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / "home" / ".config" / "organise_sra").mkdir(parents=True)
    return tmp_path / "home"


@pytest.fixture
def cfg(home, monkeypatch):
    p = home / "cfg" / "config.json"
    p.parent.mkdir()
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(p))
    return p


def _exe(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def v1_full(tmp_path):
    """覆盖全部 16 个 download 键和 7 个 tools 键的 v1 文件 (无 version, 顶层 email / api_key, 宽松取值)."""
    key = tmp_path / "ascp.key"
    key.write_text("k")
    return {
        "email": "old@example.org", "api_key": "KEY0123456789",
        "download": {"source": "auto", "downloader": "auto", "backend": "aria2", "conda_env": "kf",
                     "kingfisher_bin": _exe(tmp_path / "b" / "kingfisher"), "methods": ["aws-http", "anything"],
                     "jobs": 8, "threads": 6, "connections": 33, "retries": 2, "max_rate": 50, "min_free_gb": 100,
                     "backend_args": "--a 'b c'", "fasterq_args": ["--x"], "outdir": "/data", "formats": ["fastq.gz"]},
        "tools": {"kingfisher": _exe(tmp_path / "t" / "kingfisher"), "iseq": _exe(tmp_path / "t" / "iseq"),
                  "aria2c": _exe(tmp_path / "t" / "aria2c"), "prefetch": _exe(tmp_path / "t" / "prefetch"),
                  "fasterq_dump": _exe(tmp_path / "t" / "fasterq-dump"), "ascp": _exe(tmp_path / "t" / "ascp"),
                  "ascp_key": str(key)}}


def test_migration_table_covers_every_v1_key():
    assert set(config.DOWNLOAD_KEYS) == V1_DOWNLOAD_KEYS | V2_ONLY_KEYS and set(config.TOOL_KEYS) == V1_TOOL_KEYS
    assert set(config.V2_PATHS) == V1_DOWNLOAD_KEYS | V2_ONLY_KEYS       # 每个 download 键都有 v2 位置
    for flat in V1_DOWNLOAD_KEYS | V2_ONLY_KEYS:
        assert config.v2_path(flat).split(".")[0] in config.V2_SECTIONS


def test_v1_file_reads_with_v1_rules_and_never_writes(cfg, tmp_path):
    data = v1_full(tmp_path)
    cfg.write_text(json.dumps(data))
    before = (cfg.read_bytes(), cfg.stat().st_mtime_ns)
    got = config.read()
    assert got["download"]["connections"] == 33 and got["download"]["max_rate"] == "50"      # v1 不收紧
    assert got["download"]["methods"] == ["aws-http", "anything"]
    assert got["download"]["backend_args"] == ["--a 'b c'"] and got["ncbi"]["email"] == "old@example.org"
    assert config.file_version() == 1
    assert (cfg.read_bytes(), cfg.stat().st_mtime_ns) == before and not cfg.with_name("config.json.bak").exists()


def test_migrate_v1_maps_every_key_and_keeps_effective_values(tmp_path):
    data = v1_full(tmp_path)
    v2 = config.migrate_v1(data)
    assert v2["version"] == 2 and "email" not in v2 and "api_key" not in v2           # 根级不留重复键
    assert v2["ncbi"] == {"email": "old@example.org", "api_key": "KEY0123456789"}
    assert v2["download"]["backend"] == "native" and v2["native"]["transport"] == "aria2"
    assert v2["native"]["connections"] == 33 and v2["kingfisher"]["bin"] == data["download"]["kingfisher_bin"]
    assert v2["kingfisher"]["methods"] == ["aws-http", "anything"] and v2["iseq"] == {"bin": data["tools"]["iseq"]}
    assert v2["tools"]["kingfisher"] == data["tools"]["kingfisher"] and "iseq" not in v2["tools"]
    back = config.validate(v2, "x")                                                  # v2 读回 = 迁移前的生效值
    ref = config.validate(data, "x")
    assert back["tools"] == ref["tools"] and back["ncbi"] == ref["ncbi"]
    diff = {k for k in ref["download"] if back["download"].get(k) != ref["download"][k]}
    assert diff <= {"backend", "downloader"}                                         # 仅 backend 别名换了写法


def fake_tools():
    return {k: "/bin/x" for k in ("aria2c", "axel", "curl", "wget", "prefetch", "fasterq-dump", "iseq", "kingfisher")}


@pytest.mark.parametrize("v1", [{"backend": "aria2"}, {"backend": "curl"}, {"backend": "urllib"},
                                {"backend": "sra-tools"}, {"backend": "kingfisher"}, {"backend": "iseq"},
                                {"backend": "curl", "downloader": "curl"}, {"source": "sra-tools"},
                                {"downloader": "wget"}, {"backend": "auto"}, {"backend": "aria2", "downloader": "auto"}])
def test_backend_choice_same_before_and_after_migration(v1):
    ref = config.validate({"download": v1}, "x")["download"]
    back = config.validate(config.migrate_v1({"download": v1}), "x")["download"]

    def pick(d):
        ns = SimpleNamespace(backend=d.get("backend", "auto"), source=d.get("source", "auto"),
                             downloader=d.get("downloader", "auto"), methods=None, kingfisher_bin=None)
        return choose.choose(ns, fake_tools(), "/bin/kf")[0]
    assert pick(ref) == pick(back)


def test_v2_validation_unknown_section_warns_unknown_key_errors(tmp_path, capsys):
    ok = config.validate({"version": 2, "future": {"x": 1}, "download": {"jobs": 3}}, tmp_path / "c.json")
    assert ok["download"] == {"jobs": 3} and "未知段" in capsys.readouterr().err
    with pytest.raises(UsageError, match="未知键"):
        config.validate({"version": 2, "native": {"nope": 1}}, "c.json")
    with pytest.raises(UsageError, match="version"):
        config.validate({"version": 3}, "c.json")
    with pytest.raises(UsageError):
        config.validate({"version": 2, "download": {"jobs": 0}}, "c.json")           # v2 文件走校验


def test_show_marks_v1_migration_and_uses_v2_paths(cfg, tmp_path, capsys):
    cfg.write_text(json.dumps({"download": {"jobs": 3, "downloader": "curl"}}))
    assert main(["config", "show"]) == 0
    out = capsys.readouterr().out
    assert "格式: v1" in out and "来自 v1 迁移" in out and "native.transport" in out and "kingfisher.bin" in out
    assert "version" not in cfg.read_text()                                          # show 不写盘
    cfg.write_text(json.dumps({"version": 2, "download": {"jobs": 3}}))
    main(["config", "show"])
    assert "格式: v2" in capsys.readouterr().out


def test_set_with_v2_paths(cfg, capsys):
    assert main(["config", "set", "native.transport", "aria2"]) == 0
    assert main(["config", "set", "kingfisher.methods", "aws-http"]) == 0
    assert main(["config", "set", "native.connections", "5"]) == 0
    d = json.loads(cfg.read_text())
    assert d["native"] == {"transport": "aria2", "connections": 5} and d["kingfisher"] == {"methods": ["aws-http"]}
    assert config.load_download()["downloader"] == "aria2"


# ---- 3.5 写回安全: 每条一个测试 ----------------------------------------------------------------------------


def test_writeback_backs_up_original_bytes_once(cfg, tmp_path):
    raw = json.dumps(v1_full(tmp_path), indent=5)                                    # 刻意用与重新序列化不同的格式
    cfg.write_text(raw)
    assert main(["config", "set", "jobs", "2"]) == 0
    bak = cfg.with_name("config.json.bak")
    assert bak.read_bytes() == raw.encode()                                          # 原始字节, 不是重新序列化
    first = cfg.read_text()
    assert main(["config", "set", "jobs", "3"]) == 0 and bak.read_bytes() == raw.encode()   # 第二次不覆盖 .bak
    assert cfg.read_text() != first


def test_writeback_is_atomic_and_mode_0600(cfg, tmp_path):
    cfg.write_text(json.dumps(v1_full(tmp_path)))
    assert main(["config", "migrate"]) == 0
    for f in (cfg, cfg.with_name("config.json.bak")):
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert not list(cfg.parent.glob("*.tmp"))
    d = json.loads(cfg.read_text())
    assert d["version"] == 2 and "email" not in d and "api_key" not in d and d["ncbi"]["email"] == "old@example.org"


@pytest.mark.parametrize("argv", [["migrate"], ["set", "jobs", "2"], ["unset", "jobs"], ["init", "--force"],
                                  ["reset", "--yes"]])
def test_refuses_to_write_ncbi_json(home, monkeypatch, argv, capsys):
    legacy = home / ".config" / "organise_sra" / "ncbi.json"
    legacy.write_text(json.dumps({"email": "a@b.co", "download": {"jobs": 1}}))
    before = legacy.read_bytes()
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(legacy))
    link = home / "link.json"
    link.symlink_to(legacy)                                                          # 经 resolve 后相同也拒绝
    for target in (legacy, link):
        monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(target))
        assert main(["config", *argv]) == 2
        assert "ncbi.json" in capsys.readouterr().err
        assert legacy.read_bytes() == before and not (legacy.parent / "ncbi.json.bak").exists()


def test_writeback_never_embeds_ncbi_json_or_env_values(cfg, home, monkeypatch):
    (home / ".config" / "organise_sra" / "ncbi.json").write_text(json.dumps({"email": "legacy@x.org", "api_key": "LEGACYKEY1"}))
    monkeypatch.setenv("NCBI_EMAIL", "env@x.org")
    monkeypatch.setenv("NCBI_API_KEY", "ENVKEY12345")
    cfg.write_text(json.dumps({"download": {"jobs": 4}}))
    assert main(["config", "migrate"]) == 0 and main(["config", "set", "jobs", "5"]) == 0
    text = cfg.read_text()
    assert "legacy@x.org" not in text and "env@x.org" not in text and "KEY" not in text and "ncbi" not in json.loads(text)


def test_migrate_warns_for_vendor_0_1_0_when_env_set_with_top_level_identity(cfg, capsys):
    cfg.write_text(json.dumps({"email": "a@b.co", "api_key": "K123456789"}))
    assert main(["config", "migrate"]) == 0
    err = capsys.readouterr().err
    assert "vendor 0.1.0" in err and "ncbi.json" in err
    cfg.write_text(json.dumps({"download": {"jobs": 1}}))                             # 没有顶层身份键: 不警告
    cfg.with_name("config.json.bak").unlink()
    main(["config", "migrate"])
    assert "vendor" not in capsys.readouterr().err


def test_migrate_noop_cases(cfg, capsys):
    assert main(["config", "migrate"]) == 0 and "无需迁移" in capsys.readouterr().out and not cfg.exists()
    cfg.write_text(json.dumps({"version": 2}))
    assert main(["config", "migrate"]) == 0 and "已是 v2" in capsys.readouterr().out


def test_reset_backs_up_then_deletes(cfg):
    cfg.write_text(json.dumps({"download": {"jobs": 1}}))
    assert main(["config", "reset", "--yes"]) == 0
    assert not cfg.exists() and json.loads(cfg.with_name("config.json.bak").read_text()) == {"download": {"jobs": 1}}


def test_identity_reads_v2_ncbi_section(cfg):
    from organise_sra.ncbi.eutils import identity_sources
    cfg.write_text(json.dumps({"version": 2, "ncbi": {"email": "v2@x.org"}}))
    assert identity_sources()["email"][0] == "v2@x.org"
    assert os.environ["ORGANISE_SRA_CONFIG"]
