"""download --source / --downloader / config.json (离线: 假 aria2c/axel/curl/wget/prefetch/fasterq-dump + 假 SDL / ENA 响应)."""
import gzip
import hashlib
import json
import stat

import pytest
from conftest import TAXON
from test_backends import FAKE_FQD, FAKE_PREFETCH, FILES, GZ1, RUN, ena_tsv, go

from organise_sra.acquire import choose as choose_mod
from organise_sra.acquire.backends import native
from organise_sra.acquire.sources import ena
from organise_sra.acquire.sources import ncbi_sdl as sources
from organise_sra.acquire.transports.base import parse_rate
from organise_sra.acquire.transports.external import engine_cmd
from organise_sra.cli.commands import download
from organise_sra.core import config, tool_env
from organise_sra.core.args import parse_strict
from organise_sra.core.exceptions import UsageError

SRA = b"SRA-CONTENT" * 100
SRA_MD5 = hashlib.md5(SRA).hexdigest()
# 通用假下载器: 目标文件按各引擎的参数形式取 (aria2 -d/-o, axel/curl -o 全路径, wget -P / -O), 内容取自 $FAKE_DIR/src/<网址末段>
FAKE_ANY = """#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
exe = os.path.basename(sys.argv[0])
url = a[-1]
base = url.rsplit("/", 1)[1]
if "-d" in a:
    dst = os.path.join(a[a.index("-d") + 1], a[a.index("-o") + 1] if "-o" in a else base)
elif "-P" in a:
    dst = os.path.join(a[a.index("-P") + 1], base)
elif "-O" in a:
    dst = a[a.index("-O") + 1]
else:
    dst = a[a.index("-o") + 1]
open(os.path.join(os.environ["FAKE_DIR"], "calls.txt"), "a").write(exe + " " + " ".join(a) + "\\n")
data = open(os.path.join(os.environ["FAKE_DIR"], "src", base), "rb").read()
if os.environ.get("FAKE_MODE") == "corrupt":
    data = b"x" * len(data)
open(dst, "wb").write(data)
"""


def sdl_json(md5=SRA_MD5, size=None, pay=False, lite_only=False):
    size = len(SRA) if size is None else size
    full = {"type": "sra", "name": RUN, "size": str(size), "md5": md5,
            "locations": [{"service": "s3", "link": f"https://sra-pub-run-odp.s3.amazonaws.com/sra/{RUN}/{RUN}", "payRequired": pay},
                          {"service": "gs", "link": "gs://x/y"}]}
    lite = {"type": "sra", "name": RUN + ".lite", "noqual": True, "size": "5", "md5": "0" * 32,
            "locations": [{"service": "s3", "link": f"https://s3.amazonaws.com/{RUN}.lite", "payRequired": True}]}
    return json.dumps({"version": "2", "result": [{"bundle": RUN, "status": 200,
                                                 "files": [lite] if lite_only else [{"type": "vdbcache", "name": "c"}, lite, full]}]})


@pytest.fixture
def chain(project, tmp_path, monkeypatch):
    """PATH: aria2c axel curl wget (都是 FAKE_ANY) + prefetch + fasterq-dump; SDL / ENA 响应由 chain.sdl / chain.ena 设置."""
    b = tmp_path / "fakebin"
    (tmp_path / "fakedir" / "src").mkdir(parents=True)
    b.mkdir()
    for n in ("aria2c", "axel", "curl", "wget"):
        (b / n).write_text(FAKE_ANY)
    (b / "prefetch").write_text(FAKE_PREFETCH)
    (b / "fasterq-dump").write_text(FAKE_FQD)
    for p in b.iterdir():
        p.chmod(0o755 | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{b}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_DIR", str(tmp_path / "fakedir"))
    monkeypatch.setattr(native, "RETRY_WAIT", 0)
    src = tmp_path / "fakedir" / "src"
    for n, data in FILES.items():
        (src / n).write_bytes(data)
    (src / RUN).write_bytes(SRA)

    class C:
        calls = tmp_path / "fakedir" / "calls.txt"
        ena = ena_tsv(files={})
        sdl = sdl_json()

        def lines(self):
            return self.calls.read_text().splitlines() if self.calls.exists() else []
    c = C()
    monkeypatch.setattr(ena, "http_text", lambda url, timeout=60: c.sdl if "locate.ncbi" in url else c.ena)
    return c


# ---- 单元: 解析 / 引擎命令 / 限速 ------------------------------------------------------------------------

def test_sdl_keeps_only_free_full_s3_https():
    link, md5, size = sources.sdl_sra(sdl_json())
    assert link == f"https://sra-pub-run-odp.s3.amazonaws.com/sra/{RUN}/{RUN}" and md5 == SRA_MD5 and size == len(SRA)
    assert sources.sdl_sra(sdl_json(pay=True)) is None             # payRequired 的 s3 链接不要
    assert sources.sdl_sra(sdl_json(lite_only=True)) is None       # noqual / lite 不要
    assert sources.sdl_sra("<html>error</html>") is None and sources.sdl_sra("") is None


def test_ena_sra_files_excludes_lite_and_misaligned_md5():
    row = {"sra_ftp": f"ftp.sra.ebi.ac.uk/vol1/srr/{RUN}.lite;ftp.sra.ebi.ac.uk/vol1/srr/{RUN}", "sra_md5": "a;b", "sra_bytes": "1;2"}
    assert sources.row_sra_files(row) == [(f"https://ftp.sra.ebi.ac.uk/vol1/srr/{RUN}", "b", 2)]
    assert sources.row_sra_files({**row, "sra_md5": "a"})[0][1:] == ("", 0)       # 长度不一致: 不信 md5 / 大小
    assert sources.row_sra_files({}) == []


def test_parse_rate():
    assert parse_rate("50M") == 50 * 1024 ** 2 and parse_rate("500K") == 500 * 1024
    assert parse_rate("1.5G") == int(1.5 * 1024 ** 3) and parse_rate("1000") == 1000
    assert parse_rate(None) is None and parse_rate("") is None
    for bad in ("fast", "0", "-5M"):
        with pytest.raises(UsageError):
            parse_rate(bad)


def test_engine_commands_and_rate_mapping(tmp_path):
    dest = tmp_path / "x.fastq.gz"
    url, rate = "https://h/p/x.fastq.gz", 50 * 1024 ** 2
    aria = engine_cmd("aria2", url, dest, 4, rate)
    assert aria[0] == "aria2c" and "-c" in aria and "-x" in aria and f"--max-download-limit={rate}" in aria and aria[-1] == url
    axel = engine_cmd("axel", url, dest, 4, rate)
    assert axel[0] == "axel" and "--max-speed" in axel and axel[axel.index("--max-speed") + 1] == str(rate)   # axel 只收整数字节
    assert axel[axel.index("-n") + 1] == "4" and axel[axel.index("-o") + 1] == str(dest)
    curl = engine_cmd("curl", url, dest, 4, rate)
    assert curl[:3] == ["curl", "-q", "-L"] and curl[curl.index("-C") + 1] == "-" and curl[curl.index("--limit-rate") + 1] == str(rate)
    wget = engine_cmd("wget", url, dest, 4, rate)
    assert "-c" in wget and f"--limit-rate={rate}" in wget and wget[-1] == url
    assert not any("limit" in x or "speed" in x for x in engine_cmd("curl", url, dest, 4, None))
    assert engine_cmd("aria2", url, dest, 99)[engine_cmd("aria2", url, dest, 99).index("-x") + 1] == "16"


# ---- choose: --backend / --source / --downloader ---------------------------------------------------------

def ns(**kw):
    import argparse
    d = {"backend": "auto", "source": "auto", "downloader": "auto", "methods": None, "kingfisher_bin": None}
    return argparse.Namespace(**{**d, **kw})


def tl(*have):
    t = dict.fromkeys(tool_env.TOOLS)
    t.update({k: "/x/" + k for k in have})
    return t


def test_choose_engine_order_and_flags():
    allt = tl("aria2c", "axel", "curl", "wget", "prefetch", "fasterq-dump")
    assert choose_mod.choose(ns(), allt, None)[0] == "aria2"
    assert choose_mod.choose(ns(), tl("axel", "curl", "wget"), None)[0] == "axel"
    assert choose_mod.choose(ns(), tl("curl", "wget"), "/kf")[0] == "curl"                # 原生下载在前, kingfisher 在 wget 之后 (作回退)
    assert choose_mod.choose(ns(), tl(), "/kf")[0] == "kingfisher"
    assert choose_mod.choose(ns(downloader="wget"), allt, "/kf")[0] == "wget"             # 显式引擎不走 kingfisher
    assert choose_mod.choose(ns(backend="curl"), allt, None)[0] == "curl"
    assert choose_mod.choose(ns(source="sra-tools"), allt, None)[0] == "sra-tools"
    with pytest.raises(UsageError, match="找不到"):
        choose_mod.choose(ns(downloader="axel"), tl("curl"), None)


def test_choose_conflicts_and_missing_fasterq():
    allt = tl("aria2c", "curl", "prefetch", "fasterq-dump")
    for kw in ({"backend": "wget", "downloader": "curl"}, {"backend": "curl", "source": "sra-tools"},
               {"backend": "sra-tools", "source": "aws-http"}, {"backend": "kingfisher", "downloader": "curl"}):
        with pytest.raises(UsageError, match="冲突|不能与"):
            choose_mod.choose(ns(**kw), allt, "/kf")
    assert choose_mod.choose(ns(backend="curl", downloader="curl"), allt, None)[0] == "curl"     # 一致不算冲突
    with pytest.raises(UsageError, match="fasterq-dump"):
        choose_mod.choose(ns(source="aws-http"), tl("curl"), None)
    assert choose_mod.choose(ns(), tl("curl"), None)[0] == "curl"                                # auto 缺 fasterq-dump 只是跳过


# ---- 回退链 (整条流水线, 假二进制) -----------------------------------------------------------------------

def calls_of(c, exe):
    return [x for x in c.lines() if x.split()[0] == exe]


def test_chain_ena_fastq_first(chain):
    chain.ena = ena_tsv()
    assert go(None, ["--downloader", "curl"]) == 0
    assert calls_of(chain, "curl") and not calls_of(chain, "fasterq-dump")


@pytest.mark.parametrize("engine", ["aria2", "axel", "curl", "wget"])
def test_chain_falls_to_aws_http_and_converts(chain, engine, capsys):
    assert go(None, ["--downloader", engine]) == 0                    # ENA 没有 -> SDL -> .sra -> fasterq-dump -> fastq.gz
    out = capsys.readouterr().out
    assert "回退 aws-http" in out and "SDL" not in out.split("回退")[0]
    assert len(calls_of(chain, {"aria2": "aria2c"}.get(engine, engine))) == 1 and "sra-pub-run-odp" in chain.lines()[0]
    assert any(x.startswith("fasterq-dump") and "--split-3" in x for x in chain.lines())
    from pathlib import Path
    fqd = Path.cwd() / "fastq"
    assert sorted(p.name for p in fqd.glob(f"{RUN}*.fastq.gz")) == [f"{RUN}_1.fastq.gz", f"{RUN}_2.fastq.gz"]
    assert not [p for p in fqd.rglob("*.sra") if p.is_file()]                              # .sra 转完即删


def test_aws_http_md5_mismatch_deletes_sra_and_fails(chain):
    chain.sdl = sdl_json(md5="0" * 32)
    assert go(None, ["--downloader", "curl", "--source", "aws-http"]) == 1
    from pathlib import Path
    assert not [p for p in (Path.cwd() / "fastq").rglob("*.sra") if p.is_file()]
    assert not any(x.startswith("fasterq-dump") for x in chain.lines())          # 校验没过不转换


def test_chain_skips_aws_when_sdl_has_none_then_ena_sra(chain, capsys):
    chain.sdl = sdl_json(pay=True)
    chain.ena = (f"run_accession\tfastq_ftp\tfastq_md5\tfastq_bytes\tsra_ftp\tsra_md5\tsra_bytes\n"
                 f"{RUN}\t\t\t\tftp.sra.ebi.ac.uk/vol1/srr/{RUN}/{RUN}\t{SRA_MD5}\t{len(SRA)}\n")
    assert go(None, ["--downloader", "wget"]) == 0
    out = capsys.readouterr().out
    assert "回退 aws-http" in out and "回退 ena-sra" in out
    assert any("ftp.sra.ebi.ac.uk/vol1/srr" in x for x in calls_of(chain, "wget"))


def test_chain_last_resort_sra_tools(chain, capsys):
    chain.sdl = sdl_json(lite_only=True)
    assert go(None, ["--downloader", "curl"]) == 0
    assert "回退 sra-tools" in capsys.readouterr().out and calls_of(chain, "prefetch")


def test_auto_skips_sra_sources_without_fasterq_dump(chain, tmp_path, capsys):
    (tmp_path / "fakebin" / "fasterq-dump").unlink()
    (tmp_path / "fakebin" / "prefetch").unlink()
    assert go(None, ["--downloader", "curl"]) == 1                    # 所有源都没有 -> 失败, 但不崩溃
    assert not calls_of(chain, "curl")


def test_explicit_aws_http_without_fasterq_dump_is_usage_error(chain, tmp_path, capsys):
    (tmp_path / "fakebin" / "fasterq-dump").unlink()
    assert go(None, ["--source", "aws-http", "--downloader", "curl"]) == 1
    assert "fasterq-dump" in capsys.readouterr().out


def test_corrupt_download_is_redownloaded_not_fallback(chain, monkeypatch):
    chain.ena = ena_tsv()
    monkeypatch.setenv("FAKE_MODE", "corrupt")
    assert go(None, ["--downloader", "axel", "--source", "ena-fastq"]) == 1   # 只指定这一个源: md5 不符就失败 (auto 链会换下一个源)
    assert not any(x.startswith(("fasterq-dump", "prefetch")) for x in chain.lines())
    from pathlib import Path
    assert not list((Path.cwd() / "fastq").glob("*.fastq.gz"))        # 坏文件已删


def test_resume_keeps_partial_and_finishes_axel(chain, monkeypatch):
    from pathlib import Path
    chain.ena = ena_tsv()
    fqd = Path.cwd() / "fastq"
    fqd.mkdir(exist_ok=True)
    (fqd / f"{RUN}_1.fastq.gz").write_bytes(GZ1[: len(GZ1) // 2])
    (fqd / f"{RUN}_1.fastq.gz.st").write_bytes(b"state")              # axel 的控制文件
    assert go(None, ["--downloader", "axel"]) == 0
    assert gzip.decompress((fqd / f"{RUN}_1.fastq.gz").read_bytes())


def test_max_rate_passed_to_engine(chain):
    chain.ena = ena_tsv()
    assert go(None, ["--downloader", "axel", "--max-rate", "2M"]) == 0
    assert all(f"--max-speed {2 * 1024 ** 2}" in x for x in calls_of(chain, "axel"))
    with pytest.raises(UsageError):
        go(None, ["--max-rate", "fast"])


# ---- config.json 三层优先级 ------------------------------------------------------------------------------

def parsed(argv):
    return parse_strict(["--name", TAXON, "-r", RUN, *argv], download.add_arguments, "download")


def write_cfg(tmp_path, monkeypatch, body):
    p = tmp_path / "cfg.json"
    p.write_text(body if isinstance(body, str) else json.dumps(body))
    monkeypatch.setenv(config.ENV, str(p))


def test_config_layers_cli_over_config_over_defaults(tmp_path, monkeypatch):
    a = parsed([])
    assert (a.jobs, a.source, a.max_rate) == (tool_env.DEFAULTS["jobs"], "auto", None)          # 内置默认
    write_cfg(tmp_path, monkeypatch, {"download": {"jobs": 9, "source": "aws-http", "max_rate": "30M", "min_free_gb": 7}})
    a = parsed([])
    assert (a.jobs, a.source, a.max_rate, a.min_free_gb) == (9, "aws-http", "30M", 7.0)         # 配置覆盖默认
    a = parsed(["-j", "2", "--source", "ena-fastq"])
    assert (a.jobs, a.source, a.max_rate) == (2, "ena-fastq", "30M")                           # 命令行覆盖配置


def test_config_list_args_cli_replaces_config(tmp_path, monkeypatch, chain):
    write_cfg(tmp_path, monkeypatch, {"download": {"backend_args": ["--a=1"], "fasterq_args": ["-x"]}})
    chain.ena = ena_tsv()
    assert go(None, ["--downloader", "aria2"]) == 0
    assert "--a=1" in calls_of(chain, "aria2c")[0]
    assert go(None, ["--downloader", "aria2", "--force", "--backend-args=--b=2"]) == 0
    assert "--b=2" in calls_of(chain, "aria2c")[-1] and "--a=1" not in calls_of(chain, "aria2c")[-1]


def test_config_missing_file_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv(config.ENV, str(tmp_path / "none.json"))
    assert config.load_download() == {}


@pytest.mark.parametrize("body,msg", [("{bad json", "无法解析"), ("[1]", "顶层"), ({"x": {}}, "未知段"),
                                      ({"download": {"jbos": 1}}, "未知键"), ({"download": {"source": "ftp"}}, "不在"),
                                      ({"download": {"jobs": "many"}}, "应为"), ({"download": {"jobs": -1}}, "负数"),
                                      ({"download": {"backend_args": [1]}}, "字符串列表")])
def test_config_errors_are_clear(tmp_path, monkeypatch, body, msg):
    write_cfg(tmp_path, monkeypatch, body)
    with pytest.raises(UsageError, match=msg):
        config.load_download()
