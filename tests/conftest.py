"""sra 模块测试公共件: 假 HTTP 传输、按文件名加载步骤脚本、临时输出目录."""
import importlib
import ipaddress
import os
import socket
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"
sys.path.insert(0, str(HERE.parent / "src"))       # 未安装时也能跑测试

TAXON = "_test_sra"


STEP = {"01_runinfo": "catalog.runinfo", "02_annotate": "catalog.annotate", "03_taxonomy": "catalog.taxonomy_step",
        "04_table": "catalog.table", "05_select": "curate.select"}


def load_step(name):
    return importlib.import_module(f"organise_sra.{STEP[name]}")


class FakeTransport:
    """rules: [(url 子串, 响应体或 callable(url)->str)], 按顺序取第一个匹配; 记录全部请求."""

    def __init__(self, rules):
        self.rules = rules
        self.urls = []
        self.posts = []

    def __call__(self, url, data=None):
        self.urls.append(url)
        self.posts.append(data)
        url = url + ("?" + data.decode() if data else "")
        for key, body in self.rules:
            if key in url:
                return body(url) if callable(body) else body
        raise AssertionError(f"unexpected url {url}")


def fake_eutils(rules):
    from organise_sra.ncbi.eutils import Eutils
    t = FakeTransport(rules)
    return Eutils(transport=t, sleep=lambda s: None), t


import organise_sra.acquire.backends.kingfisher as _tools  # noqa: E402

REAL_PROBE_ASCP = _tools.probe_ascp
import organise_sra.acquire.summary as _summary  # noqa: E402

REAL_PREFLIGHT = _summary.preflight


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, tmp_path_factory, monkeypatch):
    """测试不读写用户的 ~/.cache/organise_sra, 不做真实 ascp 试下载."""
    monkeypatch.setenv("ORGANISE_SRA_CACHE", str(tmp_path / "_cache"))
    monkeypatch.delenv("ORGANISE_SRA_TAXDUMP", raising=False)      # 测试不读用户的 taxdump
    config = tmp_path_factory.mktemp("offline-config") / "config.json"
    config.write_text('{"version": 2, "network": {"proxy": "direct"}}')
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(config))      # 环回和模拟传输显式允许直连
    monkeypatch.delenv("TAXONKIT_DB", raising=False)
    monkeypatch.setattr(_tools, "probe_ascp", lambda *a, **k: False)
    monkeypatch.setattr(_summary, "preflight", lambda *a, **k: None)     # 体检 / 配置摘要有专门测试 (test_envprobe.py), 其余测试不跑
    import organise_sra.core.tool_env as _bk
    monkeypatch.setattr(_bk, "conda_bases", lambda: [])        # 不去用户真实 conda 环境里找 aria2c / prefetch
    monkeypatch.setattr(_bk, "conda_info_base", lambda: None)   # 也不调真实 conda info --base


@pytest.fixture
def project(tmp_path, monkeypatch):
    """在临时目录运行; 步骤默认输出到 ./<taxon>_sra."""
    monkeypatch.chdir(tmp_path)
    return tmp_path / f"{TAXON}_sra"


@pytest.fixture(autouse=True)
def _offline_network(monkeypatch):
    """Allow fixture servers on loopback and fail on external network access."""
    from organise_sra.core import debug, network

    connect = socket.socket.connect
    resolve = socket.getaddrinfo

    def local(host):
        if host in (None, "", "localhost"):
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def guarded_connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and not local(address[0]):
            pytest.fail(f"unexpected external connection to {address!r}")
        return connect(sock, address)

    def guarded_resolve(host, *args, **kwargs):
        if not local(host):
            pytest.fail(f"unexpected external DNS lookup for {host!r}")
        return resolve(host, *args, **kwargs)

    for name in list(os.environ):
        if name.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_resolve)
    network.configure("direct")
    debug.enable(False)
    yield
    network.configure("direct")
    debug.enable(False)
