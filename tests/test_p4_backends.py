"""P4 锁定测试: choose() 输入输出表、各后端 Capabilities (蓝图 2.2)、subprocess_env、--max-rate 警告、--native/--iseq 快捷开关."""
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from organise_sra.acquire import choose as ch
from organise_sra.acquire import registry, request
from organise_sra.acquire.backends.base import REGISTRY
from organise_sra.cli.commands import download
from organise_sra.core import config, network, tool_env
from organise_sra.core.args import namespace_for
from organise_sra.core.exceptions import UsageError

NAMES = ("aria2c", "axel", "curl", "wget", "prefetch", "fasterq-dump", "iseq")


def T(*present):
    return {n: (f"/b/{n}" if n in present else None) for n in NAMES}


ALL = T(*NAMES)


def A(**kw):
    d = dict(backend="auto", source="auto", downloader="auto", methods=None, kingfisher_bin=None, sra_only=False)
    d.update(kw)
    return SimpleNamespace(**d)


@pytest.mark.parametrize("kw,tools,kf,want", [
    ({}, ALL, "/kf", "aria2"),
    ({}, T("axel", "curl"), "/kf", "axel"),
    ({}, T("curl", "iseq"), None, "curl"),
    ({}, T(), None, "urllib"),
    ({}, T("iseq"), "/kf", "kingfisher"),
    ({"methods": ["ena-ftp"]}, ALL, "/kf", "kingfisher"),
    ({"kingfisher_bin": "/kf"}, ALL, "/kf", "kingfisher"),
    ({"downloader": "curl"}, ALL, "/kf", "curl"),
    ({"backend": "wget"}, ALL, "/kf", "wget"),
    ({"backend": "native"}, ALL, "/kf", "aria2"),
    ({"backend": "native"}, T(), "/kf", "urllib"),
    ({"backend": "kingfisher"}, ALL, "/kf", "kingfisher"),
    ({"backend": "iseq"}, ALL, "/kf", "iseq"),
    ({"backend": "urllib"}, T(), None, "urllib"),
])
def test_choose_table(kw, tools, kf, want):
    assert ch.choose(A(**kw), tools, kf)[0] == want


@pytest.mark.parametrize("kw", [
    {"backend": "curl", "downloader": "wget"}, {"backend": "curl", "source": "sra-tools"},
    {"backend": "sra-tools", "source": "ena-fastq"}, {"backend": "kingfisher", "source": "aws-http"},
    {"backend": "kingfisher", "downloader": "curl"}, {"backend": "iseq", "source": "aws-http"},
    {"backend": "kingfisher"}, {"backend": "iseq"},
])
def test_choose_conflicts_and_missing(kw):
    tools = T() if kw in ({"backend": "kingfisher"}, {"backend": "iseq"}) else ALL
    with pytest.raises(UsageError):
        ch.choose(A(**kw), tools, None)


def test_choose_explicit_source_skips_kingfisher_iseq_sratools():
    name, _ = ch.choose(A(source="aws-http"), T("curl", "iseq", "prefetch", "fasterq-dump"), "/kf")
    assert name == "curl"


def test_fallbacks():
    assert ch.fallbacks(A(), ALL, "/kf", "aria2")[:2] == ["kingfisher", "iseq"]
    for kw in ({"backend": "curl"}, {"source": "aws-http"}, {"downloader": "curl"}):
        assert ch.fallbacks(A(**kw), ALL, "/kf", "x") == []


CAPS = {   # 蓝图 2.2: (formats, resume, rate_limit, connections, partial, native_md5)
    "native": ({"fastq.gz", "fastq", "sra"}, True, True, True, False, False),
    "kingfisher": ({"sra", "fastq", "fastq.gz", "fasta", "fasta.gz"}, False, False, True, False, True),
    "iseq": ({"fastq.gz", "fastq"}, False, False, False, False, False),
}


@pytest.mark.parametrize("name", sorted(CAPS))
def test_capabilities_match_table(name):
    c = REGISTRY[name].capabilities()
    fm, resume, rate, conn, part, md5 = CAPS[name]
    assert (set(c.formats), c.resume, c.rate_limit, c.connections, c.partial, c.native_md5) == (fm, resume, rate, conn, part, md5)


def test_registry_is_exactly_three():
    assert registry.REGISTRY is REGISTRY
    assert set(REGISTRY) == {"native", "kingfisher", "iseq"}


def test_subprocess_env_path_and_proxy(tmp_path, monkeypatch):
    b = tmp_path / "env" / "bin"
    b.mkdir(parents=True)
    exe = b / "kingfisher"
    exe.write_text("")
    monkeypatch.setattr(network.socket, "create_connection", lambda *a, **k: nullcontext())
    network.configure("auto")
    proxy_env = network.child_env({"PATH": "/usr/bin:/bin", "http_proxy": "http://127.0.0.1:7892", "all_proxy": "socks5://127.0.0.1:1"})
    assert "all_proxy" not in proxy_env and proxy_env["https_proxy"] == "http://127.0.0.1:7892"
    network.configure("direct")
    env = tool_env.subprocess_env(str(exe))
    assert env["PATH"].split(os.pathsep)[0] == str(b)
    assert "CONDA_PREFIX" not in env or env["CONDA_PREFIX"] != str(b.parent)
    env2 = tool_env.subprocess_env(str(exe), conda_prefix=True)
    assert env2["CONDA_PREFIX"] == str(b.parent) and env2["PATH"].split(os.pathsep)[0] == str(b)


def _ns(**kw):
    return namespace_for(download.add_arguments, "download", **kw)


def test_shortcuts_mutually_exclusive_and_set_backend():
    for flag, name in (("use_native", "native"), ("use_kingfisher", "kingfisher"), ("use_iseq", "iseq")):
        a = _ns(**{flag: True})
        request.resolve_backend_flags(a)
        assert a.backend == name
    with pytest.raises(UsageError):
        request.resolve_backend_flags(_ns(use_native=True, use_iseq=True))
    with pytest.raises(UsageError):
        request.resolve_backend_flags(_ns(use_iseq=True, backend="curl"))
    with pytest.raises(UsageError):
        request.resolve_backend_flags(_ns(use_iseq=True, source="aws-http"))
    a = _ns(use_native=True, source="aws-http")           # native 可与 --source 同用
    request.resolve_backend_flags(a)
    assert a.backend == "native"


def test_config_and_cli_choices_agree():
    """规则 11 (D9): config 的 backend / downloader 取值 = 命令行 choices."""
    assert config.BACKENDS == ["auto", *ch.BACKENDS]
    assert config.DOWNLOADERS == ["auto", *ch.ENGINES]
    assert config.SOURCES == ["auto", *[s for s in config.SOURCES if s != "auto"]]


def test_max_rate_with_kingfisher_warns(tmp_path, monkeypatch, capsys):
    from organise_sra.cli import main as cli
    monkeypatch.chdir(tmp_path)
    (tmp_path / "1.txt").write_text("SRR1\n")
    from test_download import fake_kf
    kf = fake_kf(tmp_path)
    cli.main(["download", "1.txt", "--kingfisher", "--kingfisher-bin", kf, "--max-rate", "10M", "--dry-run", "--no-log"])
    out = capsys.readouterr()
    assert "忽略 --max-rate" in out.err
