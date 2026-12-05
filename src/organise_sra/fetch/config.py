"""用户级默认配置 ~/.config/organise_sra/config.json (环境变量 ORGANISE_SRA_CONFIG 可指定别的路径).

优先级: 命令行显式参数 > config.json > 代码内置 DEFAULTS. 文件不存在时静默忽略; 存在但语法错误、
有未知段或未知键、值类型 / 取值不对时抛 UsageError (退出码 2), 不静默忽略.
格式:
  {"download": {"source": "auto", "downloader": "aria2", "jobs": 8, "max_rate": "50M",
                "backend_args": ["--header=X-A: b"], "min_free_gb": 100}}
"""
import json
import os
from pathlib import Path

from ..exceptions import UsageError

ENV = "ORGANISE_SRA_CONFIG"
SOURCES = ["auto", "ena-fastq", "aws-http", "ena-sra", "sra-tools"]
DOWNLOADERS = ["auto", "aria2", "axel", "curl", "wget"]
BACKENDS = ["auto", "aria2", "axel", "curl", "wget", "sra-tools", "kingfisher"]
# download 段: 键 -> (类型, 允许的取值或 None). 键名与命令行参数的 dest 相同.
DOWNLOAD_KEYS = {
    "source": (str, SOURCES), "downloader": (str, DOWNLOADERS), "backend": (str, BACKENDS),
    "conda_env": (str, None), "kingfisher_bin": (str, None), "methods": (list, None),
    "jobs": (int, None), "threads": (int, None), "connections": (int, None), "retries": (int, None),
    "max_rate": (str, None), "min_free_gb": (float, None),
    "backend_args": (list, None), "fasterq_args": (list, None),
}
LIST_KEYS = ("backend_args", "fasterq_args")      # 命令行用 action=append: 命令行给了就整体替换配置里的值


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
    elif typ is list and isinstance(val, str) and key in LIST_KEYS:
        val = [val]
    elif not isinstance(val, typ) or isinstance(val, bool):
        raise UsageError(f"{p}: download.{key} 应为 {typ.__name__}, 实际 {val!r}")
    if typ is list and not all(isinstance(x, str) for x in val):
        raise UsageError(f"{p}: download.{key} 应为字符串列表, 实际 {val!r}")
    if choices and val not in choices:
        raise UsageError(f"{p}: download.{key}={val!r} 不在 {choices} 中")
    if typ is int and val < 0:
        raise UsageError(f"{p}: download.{key} 不能为负数")
    return val


def load_download():
    """-> download 段的 {参数 dest: 值}; 文件不存在返回 {}."""
    p = path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError) as e:
        raise UsageError(f"配置文件 {p} 无法解析: {e}") from e
    if not isinstance(data, dict):
        raise UsageError(f"配置文件 {p} 顶层应为对象 {{...}}")
    unknown = sorted(set(data) - {"download"})
    if unknown:
        raise UsageError(f"配置文件 {p} 有未知段 {unknown} (目前只支持 \"download\")")
    sec = data.get("download", {})
    if not isinstance(sec, dict):
        raise UsageError(f"{p}: download 应为对象")
    bad = sorted(set(sec) - set(DOWNLOAD_KEYS))
    if bad:
        raise UsageError(f"{p}: download 有未知键 {bad}; 可用: {', '.join(DOWNLOAD_KEYS)}")
    return {k: _check(k, v, p) for k, v in sec.items()}
