"""用户级默认配置 ~/.config/organise_sra/config.json (环境变量 ORGANISE_SRA_CONFIG 可指定别的路径).

优先级: 命令行显式参数 > config.json > 代码内置 DEFAULTS. 文件不存在时静默忽略; 存在但语法错误、
有未知段或未知键、值类型 / 取值不对时抛 UsageError (退出码 2), 不静默忽略.
格式 (三个段都可省略; ncbi 段由 `config set ncbi.email / ncbi.api_key` 写入, 优先级见 ncbi/eutils.py:load_identity):
  {"ncbi": {"email": "you@example.org", "api_key": "..."},
   "download": {"source": "auto", "downloader": "aria2", "jobs": 8, "max_rate": "50M", "min_free_gb": 100,
                "outdir": "/data/sra", "formats": ["fastq.gz"]},
   "tools": {"kingfisher": "/path/to/envs/kingfisher/bin/kingfisher", "iseq": "/path/to/envs/iseq/bin/iseq",
             "aria2c": "", "prefetch": "", "fasterq_dump": "", "ascp": "", "ascp_key": ""}}
tools 里某项为空或没写: 运行时从 PATH / conda 环境自动找. 写了路径则必须存在且可执行 (ascp_key 是文件), 否则报 UsageError.
用 `organise-sra config` 子命令读写, 不必手改 JSON.
"""
import json
import os
import re
from pathlib import Path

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
    "backend_args": (list, None), "fasterq_args": (list, None),
    "outdir": (str, None), "formats": (list, None),
}
LIST_KEYS = ("backend_args", "fasterq_args")      # 命令行用 action=append: 命令行给了就整体替换配置里的值
POSITIVE_KEYS = ("jobs", "threads", "connections")  # 必须 >= 1
NCBI_KEYS = ("email", "api_key")
LEGACY_KEYS = NCBI_KEYS                              # 旧用法: ORGANISE_SRA_CONFIG 指向 ncbi.json 时顶层直接写 email / api_key
TOOL_KEYS = ("kingfisher", "iseq", "aria2c", "prefetch", "fasterq_dump", "ascp", "ascp_key")
FILE_TOOLS = ("ascp_key",)                         # 这些是文件 (不要求可执行)
# 命令行名 -> 配置键 (config set / unset 接受的别名; 文件里只认规范键名)
ALIASES = {"download_threads": "connections", "download_methods": "methods", "output_format": "formats",
           "output_directory": "outdir", "kingfisher_env": "conda_env"}


def path():
    return Path(os.environ.get(ENV) or "~/.config/organise_sra/config.json").expanduser()


def _check(key, val, p):
    typ, choices = DOWNLOAD_KEYS[key]
    if typ is float and isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if typ is int and isinstance(val, int) and not isinstance(val, bool):
        pass
    elif typ is str and key == "max_rate" and isinstance(val, (int, float)) and not isinstance(val, bool):
        val = str(val)
    elif typ is list and isinstance(val, str) and key in (*LIST_KEYS, "formats"):
        val = [val]
    elif not isinstance(val, typ) or isinstance(val, bool):
        raise UsageError(f"{p}: download.{key} 应为 {typ.__name__}, 实际 {val!r}")
    if typ is list and not all(isinstance(x, str) for x in val):
        raise UsageError(f"{p}: download.{key} 应为字符串列表, 实际 {val!r}")
    if choices and val not in choices:
        raise UsageError(f"{p}: download.{key}={val!r} 不在 {choices} 中")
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
    """整份配置 (已解析的 JSON) -> {"download": {...}, "tools": {...}, "ncbi": {...}}; 不合法抛 UsageError.
    不检查 tools 路径是否存在. 顶层的 email / api_key (旧 ncbi.json 写法) 并入 ncbi 段 (ncbi 段里已有的优先)."""
    if not isinstance(data, dict):
        raise UsageError(f"配置文件 {p} 顶层应为对象 {{...}}")
    unknown = sorted(set(data) - {"download", "tools", "ncbi", *LEGACY_KEYS})
    if unknown:
        raise UsageError(f"配置文件 {p} 有未知段 {unknown} (目前支持 \"download\"、\"tools\"、\"ncbi\")")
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
    return {"download": {k: _check(k, v, p) for k, v in sec.items()}, "tools": dict(tools), "ncbi": ncbi}


def read():
    """-> 校验过的 {"download": {...}, "tools": {...}}; 文件不存在返回两个空段."""
    p = path()
    if not p.is_file():
        return {"download": {}, "tools": {}, "ncbi": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError) as e:
        raise UsageError(f"配置文件 {p} 无法解析: {e}") from e
    return validate(data, p)


def load_download():
    """-> download 段的 {参数 dest: 值}; 文件不存在返回 {}."""
    out = read()["download"]
    if "download_threads" in out:                 # --download-threads 是 --connections 的主名, 配置里两种写法都认
        out["connections"] = out.pop("download_threads")
    return out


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


def save(data):
    """校验后原子写入 (同目录临时文件 + os.replace)."""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    ok = validate(data, p)
    out = {k: v for k, v in data.items() if k not in (*LEGACY_KEYS, "ncbi")}
    if ok["ncbi"]:                                                              # 空 ncbi 段不写; 旧顶层键并入此段
        out["ncbi"] = ok["ncbi"]
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if out.get("ncbi", {}).get("api_key"):
        os.chmod(tmp, 0o600)                                                    # 含 API key: 仅本人可读
    os.replace(tmp, p)
    return p
