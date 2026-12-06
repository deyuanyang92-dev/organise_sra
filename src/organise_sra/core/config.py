"""用户级默认配置 ~/.config/organise_sra/config.json (环境变量 ORGANISE_SRA_CONFIG 可指定别的路径).

优先级: 命令行显式参数 > config.json > 代码内置 DEFAULTS. 文件不存在时静默忽略; 存在但语法错误、
有未知键、值类型 / 取值不对时抛 UsageError (退出码 2), 不静默忽略.

格式 v2 (带 "version": 2; 各段都可省略; 未知段只警告, 未知键报错):
  {"version": 2,
   "ncbi": {"email": "you@example.org", "api_key": "..."},
   "download": {"backend": "auto", "jobs": 8, "threads": 8, "retries": 1, "min_free_gb": 100,
                "outdir": "/data/sra", "formats": ["fastq.gz"], "backend_args": []},
   "native": {"source": "auto", "sources": ["ena-fastq", "aws-http", "sra-tools"], "benchmark_at": "2026-12-06T21:00:00",
              "transport": "aria2", "connections": 4, "max_rate": "50M", "fasterq_args": []},
   "kingfisher": {"conda_env": "kingfisher", "bin": "/path/to/kingfisher", "methods": ["aws-http"]},
   "iseq": {"bin": "/path/to/iseq"},
   "tools": {"aria2c": "", "prefetch": "", "fasterq_dump": "", "ascp": "", "ascp_key": "", "kingfisher": ""}}
v1 (0.7.x, 没有 version; 全部键放 download / tools 两段, 顶层可有 email / api_key) 照旧按 v1 规则读取,
在内存里迁成 v2 (读取绝不改写磁盘); 只有 config migrate / set / unset / init --force / reset 才写回, 写回前
把原文件字节备份成 config.json.bak (仅当它不存在), 新文件权限 0600, 绝不写 ncbi.json.
运行时内部仍用扁平键 (download.* 与命令行 dest 同名); v2 的段结构只是文件格式, 对照表见 V2_PATHS.
tools 里某项为空或没写: 运行时从 PATH / conda 环境自动找. 写了路径则必须存在且可执行 (ascp_key 是文件), 否则报 UsageError.
用 `organise-sra config` 子命令读写, 不必手改 JSON.
"""
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

from . import speed
from .exceptions import UsageError

ENV = "ORGANISE_SRA_CONFIG"
SOURCES = ["auto", "ena-fastq", "aws-http", "ena-sra", "sra-tools"]
DOWNLOADERS = ["auto", "aria2", "axel", "curl", "wget", "urllib"]
BACKENDS = ["auto", "native", "aria2", "axel", "curl", "wget", "urllib", "sra-tools", "kingfisher", "iseq"]
FORMATS = ["sra", "fastq", "fastq.gz", "fasta", "fasta.gz"]                # 与 download.FORMATS 一致 (有测试核对)
# download 段: 键 -> (类型, 允许的取值或 None). 键名与命令行参数的 dest 相同.
DOWNLOAD_KEYS = {
    "source": (str, SOURCES), "downloader": (str, DOWNLOADERS), "backend": (str, BACKENDS),
    "conda_env": (str, None), "kingfisher_bin": (str, None), "methods": (list, None),
    "jobs": (int, None), "threads": (int, None), "connections": (int, None), "retries": (int, None),
    "max_rate": (str, None), "min_free_gb": (float, None),
    "min_speed": (str, None), "min_speed_time": (int, None),
    "backend_args": (list, None), "fasterq_args": (list, None),
    "outdir": (str, None), "formats": (list, None),
    "sources": (list, None), "benchmark_at": (str, None),
}
LIST_KEYS = ("backend_args", "fasterq_args")      # 命令行用 action=append: 命令行给了就整体替换配置里的值
POSITIVE_KEYS = ("jobs", "threads", "connections", "min_speed_time")  # 必须 >= 1
NCBI_KEYS = ("email", "api_key")
LEGACY_KEYS = NCBI_KEYS                              # 旧用法: ORGANISE_SRA_CONFIG 指向 ncbi.json 时顶层直接写 email / api_key
TOOL_KEYS = ("kingfisher", "iseq", "aria2c", "prefetch", "fasterq_dump", "ascp", "ascp_key")
FILE_TOOLS = ("ascp_key",)                         # 这些是文件 (不要求可执行)
# 命令行名 -> 配置键 (config set / unset 接受的别名; 文件里只认规范键名)
ALIASES = {"download_threads": "connections", "download_methods": "methods", "output_format": "formats",
           "output_directory": "outdir", "kingfisher_env": "conda_env"}


VERSION = 2
V2_SECTIONS = ("ncbi", "download", "native", "kingfisher", "iseq", "tools", "network")
PROXY_CHOICES = ("auto", "direct", "env")
NETWORK_DEFAULTS = {"proxy": "auto", "ipv4_only": "auto"}


def check_proxy(value, p=None):
    where = f"{p}: " if p else ""
    if not isinstance(value, str):
        raise UsageError(f"{where}network.proxy 应为字符串")
    if value in PROXY_CHOICES:
        return value
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        port = None
        parsed = None
    if parsed is None or parsed.scheme not in ("http", "https") or not parsed.hostname or port is None:
        raise UsageError(f"{where}network.proxy 应为 auto、direct、env 或 http(s)://host:port")
    return value


def check_ipv4(value, p=None):
    if isinstance(value, bool) or value == "auto":
        return value
    if value in ("true", "false"):
        return value == "true"
    raise UsageError(f"{f'{p}: ' if p else ''}network.ipv4_only 应为 auto、true 或 false")


# v2 文件里的位置 (段, 键) <-> 内部扁平键 (download.* 与命令行 dest 同名). 每个 download 键一个不漏 (模块尾有断言).
V2_PATHS = {
    "backend": ("download", "backend"), "jobs": ("download", "jobs"), "threads": ("download", "threads"),
    "min_speed": ("download", "min_speed"), "min_speed_time": ("download", "min_speed_time"),
    "retries": ("download", "retries"), "min_free_gb": ("download", "min_free_gb"), "outdir": ("download", "outdir"),
    "formats": ("download", "formats"), "backend_args": ("download", "backend_args"),
    "source": ("native", "source"), "downloader": ("native", "transport"), "connections": ("native", "connections"),
    "max_rate": ("native", "max_rate"), "fasterq_args": ("native", "fasterq_args"),
    "sources": ("native", "sources"), "benchmark_at": ("native", "benchmark_at"),
    "conda_env": ("kingfisher", "conda_env"), "kingfisher_bin": ("kingfisher", "bin"),
    "methods": ("kingfisher", "methods"),
}
V2_TOOL_PATHS = {"iseq": ("iseq", "bin")}            # tools.iseq 在 v2 里是 iseq.bin; 其余 tools 键原位
V2_FLAT = {v: k for k, v in V2_PATHS.items()}
TRANSPORT_BACKENDS = ("aria2", "axel", "curl", "wget", "urllib")   # v1 backend 取这些值 = 原生下载 + 该引擎
_warned: set = set()


def path():
    return Path(os.environ.get(ENV) or "~/.config/organise_sra/config.json").expanduser()


def ncbi_json_path():
    """旧 ncbi.json: 只读兜底, 本模块任何写操作都不得碰它."""
    return Path.home() / ".config" / "organise_sra" / "ncbi.json"


def v2_path(flat_key):
    """内部键 -> 'native.transport' 这样的 v2 路径 (download 段键 -> 'download.<键>'; tools -> 'tools.<键>')."""
    sec, key = V2_PATHS.get(flat_key) or V2_TOOL_PATHS.get(flat_key) or ("tools", flat_key)
    return f"{sec}.{key}"


def _check(key, val, p):
    typ, choices = DOWNLOAD_KEYS[key]
    if typ is float and isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if typ is int and isinstance(val, int) and not isinstance(val, bool):
        pass
    elif typ is str and key in ("max_rate", "min_speed") and isinstance(val, (int, float)) and not isinstance(val, bool):
        val = str(val)
    elif typ is list and isinstance(val, str) and key in (*LIST_KEYS, "formats", "sources"):
        val = [val]
    elif not isinstance(val, typ) or isinstance(val, bool):
        raise UsageError(f"{p}: download.{key} 应为 {typ.__name__}, 实际 {val!r}")
    if typ is list and not all(isinstance(x, str) for x in val):
        raise UsageError(f"{p}: download.{key} 应为字符串列表, 实际 {val!r}")
    if choices and val not in choices:
        raise UsageError(f"{p}: download.{key}={val!r} 不在 {choices} 中")
    if key == "min_speed" and val != "":
        speed.parse(val, f"{p}: download.min_speed")
    if key == "sources" and not (val and set(val) <= set(SOURCES) - {"auto"} and len(set(val)) == len(val)):
        raise UsageError(f"{p}: native.sources={val!r} 应为 {[s for s in SOURCES if s != 'auto']} 的无重复非空子集 (按回退顺序)")
    if key == "formats" and not (val and set(val) <= set(FORMATS)):
        raise UsageError(f"{p}: download.formats={val!r} 应为 {FORMATS} 中的一个或多个")
    if typ is int and val < 0:
        raise UsageError(f"{p}: download.{key} 不能为负数")
    if key in POSITIVE_KEYS and val < 1:
        raise UsageError(f"{p}: download.{key} 应 >= 1")
    return val


def check_tool(key, val, p=None):
    """tools.<key> 的值: 空 = 未配置 (自动找); 否则文件必须存在, 程序还必须可执行. -> 展开 ~ 后的路径或 ""."""
    where = f"{p}: " if p else ""
    if not isinstance(val, str):
        raise UsageError(f"{where}tools.{key} 应为字符串路径, 实际 {val!r}")
    if not val.strip():
        return ""
    f = Path(val).expanduser()
    if not f.is_file():
        raise UsageError(f"{where}tools.{key}={val!r} 不存在 (清空用 organise-sra config unset tools.{key})")
    if key not in FILE_TOOLS and not os.access(f, os.X_OK):
        raise UsageError(f"{where}tools.{key}={val!r} 不可执行")
    return str(f)


def check_ncbi(key, val, p=None):
    """ncbi.<key> 的值 -> 去空白后的字符串; 不合法抛 UsageError."""
    where = f"{p}: " if p else ""
    if not isinstance(val, str):
        raise UsageError(f"{where}ncbi.{key} 应为字符串, 实际 {val!r}")
    val = val.strip()
    if not val:
        raise UsageError(f"{where}ncbi.{key} 不能为空; 要清除用 organise-sra config unset ncbi.{key}")
    if key == "email" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", val):
        raise UsageError(f"{where}ncbi.email={val!r} 不像邮箱地址 (应为 name@domain)")
    if key == "api_key" and re.search(r"\s", val):
        raise UsageError(f"{where}ncbi.api_key 不能含空白字符")
    return val


def validate(data, p):
    """整份配置 (已解析的 JSON) -> 内部形式 {"download": {扁平键}, "tools": {...}, "ncbi": {...}}; 不合法抛 UsageError.
    有 "version" 按 v2 读, 没有按 v1 读 (v1 规则不收紧, 见 validate_v1)."""
    if isinstance(data, dict) and "version" in data:
        return validate_v2(data, p)
    return validate_v1(data, p)


def validate_v1(data, p):
    """v1 (0.7.x) 文件 / 内部形式 -> 内部形式. 不检查 tools 路径是否存在.
    顶层的 email / api_key (旧 ncbi.json 写法) 并入 ncbi 段 (ncbi 段里已有的优先)."""
    if not isinstance(data, dict):
        raise UsageError(f"配置文件 {p} 顶层应为对象 {{...}}")
    unknown = sorted(set(data) - {"download", "tools", "ncbi", "network", *LEGACY_KEYS})
    if unknown:
        raise UsageError(f"配置文件 {p} 有未知段 {unknown} (目前支持 \"download\"、\"tools\"、\"ncbi\"、\"network\")")
    ncbi = data.get("ncbi", {})
    if not isinstance(ncbi, dict):
        raise UsageError(f"{p}: ncbi 应为对象")
    bad = sorted(set(ncbi) - set(NCBI_KEYS))
    if bad:
        raise UsageError(f"{p}: ncbi 有未知键 {bad}; 可用: {', '.join(NCBI_KEYS)}")
    ncbi = {k: check_ncbi(k, v, p) for k, v in {**{k: data[k] for k in LEGACY_KEYS if k in data}, **ncbi}.items()}
    sec = data.get("download", {})
    if not isinstance(sec, dict):
        raise UsageError(f"{p}: download 应为对象")
    bad = sorted(set(sec) - set(DOWNLOAD_KEYS))
    if bad:
        raise UsageError(f"{p}: download 有未知键 {bad}; 可用: {', '.join(DOWNLOAD_KEYS)}")
    tools = data.get("tools", {})
    if not isinstance(tools, dict):
        raise UsageError(f"{p}: tools 应为对象")
    bad = sorted(set(tools) - set(TOOL_KEYS))
    if bad:
        raise UsageError(f"{p}: tools 有未知键 {bad}; 可用: {', '.join(TOOL_KEYS)}")
    for k, v in tools.items():
        if not isinstance(v, str):
            raise UsageError(f"{p}: tools.{k} 应为字符串路径, 实际 {v!r}")
    network = data.get("network", {})
    if not isinstance(network, dict) or set(network) - NETWORK_DEFAULTS.keys():
        raise UsageError(f"{p}: network 只支持 proxy、ipv4_only 键")
    net = {"proxy": check_proxy(network["proxy"], p)} if "proxy" in network else {}
    if "ipv4_only" in network:
        net["ipv4_only"] = check_ipv4(network["ipv4_only"], p)
    return {"download": {k: _check(k, v, p) for k, v in sec.items()}, "tools": dict(tools), "ncbi": ncbi, "network": net}


def _section(data, name, p):
    sec = data.get(name, {})
    if not isinstance(sec, dict):
        raise UsageError(f"{p}: {name} 应为对象")
    return sec


def validate_v2(data, p):
    """v2 文件 -> 内部形式. 未知段只警告 (老 / 新版本互相读文件不崩), 未知键报错."""
    if data["version"] != VERSION or isinstance(data["version"], bool):
        raise UsageError(f"配置文件 {p} 的 version={data['version']!r} 不支持 (本程序读写 version {VERSION})")
    for name in sorted(set(data) - {"version", *V2_SECTIONS}):
        if (str(p), name) not in _warned:
            _warned.add((str(p), name))
            print(f"[config] 警告: {p} 有未知段 {name!r}, 已忽略", file=sys.stderr)
    ncbi = _section(data, "ncbi", p)
    bad = sorted(set(ncbi) - set(NCBI_KEYS))
    if bad:
        raise UsageError(f"{p}: ncbi 有未知键 {bad}; 可用: {', '.join(NCBI_KEYS)}")
    flat, tools = {}, {}
    for sec in ("download", "native", "kingfisher"):
        body = _section(data, sec, p)
        known = {k[1]: f for f, k in V2_PATHS.items() if k[0] == sec}
        bad = sorted(set(body) - set(known))
        if bad:
            raise UsageError(f"{p}: {sec} 有未知键 {bad}; 可用: {', '.join(known)}")
        flat.update({known[k]: v for k, v in body.items()})
    iseq = _section(data, "iseq", p)
    bad = sorted(set(iseq) - {"bin"})
    if bad:
        raise UsageError(f"{p}: iseq 有未知键 {bad}; 可用: bin")
    tools_sec = _section(data, "tools", p)
    bad = sorted(set(tools_sec) - set(TOOL_KEYS))
    if bad:
        raise UsageError(f"{p}: tools 有未知键 {bad}; 可用: {', '.join(TOOL_KEYS)}")
    tools.update(tools_sec)
    if "bin" in iseq:
        tools["iseq"] = iseq["bin"]
    network = _section(data, "network", p)
    bad = sorted(set(network) - NETWORK_DEFAULTS.keys())
    if bad:
        raise UsageError(f"{p}: network 有未知键 {bad}; 可用: proxy、ipv4_only")
    if flat.get("backend") == "native" and flat.get("source") == "sra-tools" and flat.get("downloader", "auto") == "auto":
        flat["backend"] = "sra-tools"                 # v1 backend=sra-tools 的 v2 写法; 运行时 native 会挑 HTTPS 引擎, 须还原
    return validate_v1({"ncbi": ncbi, "download": flat, "tools": tools, "network": network}, p)


def to_v2(data):
    """内部形式 (或 validate_v1 的结果) -> v2 字典 (只含有值的段; 根级不留 email / api_key)."""
    dl, tools, ncbi = dict(data["download"]), dict(data["tools"]), data.get("ncbi", {})
    b = dl.get("backend")
    if b in TRANSPORT_BACKENDS or b == "sra-tools":    # v1 的 backend 别名 -> native + 对应引擎 / 数据源 (显式设置的优先)
        key, val = ("downloader", b) if b in TRANSPORT_BACKENDS else ("source", "sra-tools")
        dl["backend"] = "native"
        if dl.get(key, "auto") == "auto":
            dl[key] = val
    out = {"version": VERSION}
    if ncbi:
        out["ncbi"] = dict(ncbi)
    if data.get("network"):
        out["network"] = dict(data["network"])
    for flat, val in dl.items():
        sec, key = V2_PATHS[flat]
        out.setdefault(sec, {})[key] = val
    for k, v in tools.items():
        sec, key = V2_TOOL_PATHS.get(k, ("tools", k))
        out.setdefault(sec, {})[key] = v
    return {k: out[k] for k in ("version", *V2_SECTIONS) if k in out}


def migrate_v1(data, p="config.json"):
    """v1 文件内容 (已解析 JSON) -> v2 字典; 按 v1 规则校验, 不改磁盘."""
    return to_v2(validate_v1(data, p))


def file_version():
    """磁盘上配置文件的版本: 没有文件 None; 没有 version 的是 1."""
    p = path()
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    return data.get("version", 1) if isinstance(data, dict) else None


def read():
    """-> 校验过的 {"download": {...}, "tools": {...}, "ncbi": {...}} (内部扁平形式); 文件不存在返回三个空段."""
    p = path()
    if not p.is_file():
        return {"download": {}, "tools": {}, "ncbi": {}, "network": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError) as e:
        raise UsageError(f"配置文件 {p} 无法解析: {e}") from e
    return validate(data, p)


def load_download():
    """-> download 段的 {参数 dest: 值}; 文件不存在返回 {}."""
    return read()["download"]


def load_tools():
    """-> tools 段里非空的 {键: 路径字符串} (不检查路径是否存在)."""
    return {k: v for k, v in read()["tools"].items() if v.strip()}


def tool_path(name):
    """程序 name (如 kingfisher / fasterq-dump / ascp_key) 在 config.json 里配置的路径; 没配返回 None;
    配了但不存在 / 不可执行抛 UsageError. name 不在 TOOL_KEYS 里 (curl、wget ...) 一律返回 None."""
    key = name.replace("-", "_")
    if key not in TOOL_KEYS:
        return None
    val = load_tools().get(key)
    return check_tool(key, val, path()) or None if val else None


def tool_dirs():
    """已配置且存在的工具所在目录 (子进程 PATH 前置用; 不报错, 无效项跳过)."""
    out = []
    try:
        tools = load_tools()
    except UsageError:
        return out
    for k, v in tools.items():
        f = Path(v).expanduser()
        if k not in FILE_TOOLS and f.is_file() and str(f.parent) not in out:
            out.append(str(f.parent))
    return out


def backup(p):
    """写回前把原文件字节原样复制成 <文件>.bak; 已有 .bak 不覆盖 (保证总能回到最初的版本). -> .bak 路径或 None."""
    bak = p.with_name(p.name + ".bak")
    if not p.is_file() or bak.exists():
        return None
    bak.write_bytes(p.read_bytes())
    os.chmod(bak, 0o600)
    return bak


def guard_write(p):
    """配置路径经 resolve 后等于 ncbi.json 时一律拒绝写 (ncbi.json 永不被覆盖或删除)."""
    if p.resolve() == ncbi_json_path().resolve():
        raise UsageError(f"{p} 是旧 ncbi.json, 本程序只读不写它; 请改用 config.json "
                         f"(取消 {ENV} 或把它指向别的文件)")


def save(data):
    """校验后写成 v2: 先备份原文件, 再同目录临时文件 + os.replace; 权限 0600. 内容只来自 data 自身."""
    p = path()
    guard_write(p)
    ok = validate_v1(data, p)
    out = to_v2(ok)
    p.parent.mkdir(parents=True, exist_ok=True)
    backup(p)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return p


assert set(V2_PATHS) == set(DOWNLOAD_KEYS), "V2_PATHS 须覆盖全部 download 键"
