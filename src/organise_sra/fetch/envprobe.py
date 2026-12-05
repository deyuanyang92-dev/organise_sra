"""下载环境体检: 统一探测外部工具 (路径、版本、可用性), 结果缓存到 <缓存目录>/env_probe.json.

触发: download 与 doctor. 缓存不存在、指纹 (各工具路径 + 修改时间 + 大小 + ascp 私钥) 变化、或超过
TTL_HOURS 小时才重测; 其余时候直接读缓存. 探测并行, 每个工具 15 秒超时 (PROBE_TIMEOUT), 超时记不可用, 不抛异常.
ascp 的真实下载探测结果 (原 ascp_probe.json) 也存在这个文件的 ascp_probe 段; 读到旧文件且新文件没有该段时迁移一次, 旧文件保留.
"""
import hashlib
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCHEMA = 1
TTL_HOURS = 6
PROBE_TIMEOUT = 15      # kingfisher 冷启动 --version 实测约 6 秒 (5 秒会误判不可用)
EXTRA_TOOLS = ("ascp", "sracat-rs", "kingfisher")
ENGINES = ("aria2c", "axel", "curl", "wget")
HINTS = {
    "aria2c": "aria2", "axel": "axel", "prefetch": "sra-tools", "fasterq-dump": "sra-tools",
    "sracat-rs": "sracat-rs", "kingfisher": "kingfisher", "iseq": "iseq", "pigz": "pigz",
}
ASCP_HINT = "ascli config ascp install 或 mamba install -c hcc aspera-cli"


def cache_dir():
    return Path(os.environ.get("ORGANISE_SRA_CACHE") or Path.home() / ".cache" / "organise_sra")


def cache_path():
    return cache_dir() / "env_probe.json"


def hint_for(name):
    if name == "ascp":
        return ASCP_HINT
    pkg = HINTS.get(name)
    return f"mamba install -c bioconda -c conda-forge {pkg}" if pkg else ""


def _load():
    try:
        data = json.loads(cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("schema") == SCHEMA else {}


def _save(data):
    p = cache_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def all_tools():
    from . import backends  # 惰性导入: backends -> kingfisher -> 本模块, 避免循环
    return tuple(dict.fromkeys((*backends.TOOLS, *EXTRA_TOOLS)))


def locate(hint=None):
    """-> {工具名: 路径或 None}. 复用 backends.find_tool (config.json > PATH > conda 环境); ascp 另查 ~/.aspera."""
    from . import backends
    out = {}
    for t in all_tools():
        p = backends.find_tool(t, hint)
        if not p and t == "ascp":
            for d in ("~/.aspera/sdk", "~/.aspera/connect/bin"):
                c = Path(d).expanduser() / "ascp"
                if c.is_file() and os.access(c, os.X_OK):
                    p = str(c)
                    break
        out[t] = p
    return out


def ascp_key():
    from . import kingfisher  # 惰性导入: kingfisher 也引用本模块
    return kingfisher.ascp_key()


def fingerprint(paths, key):
    rows = []
    for t in sorted(paths):
        p = paths[t]
        try:
            st = os.stat(p) if p else None
        except OSError:
            st = None
        rows.append([t, p, st.st_mtime_ns if st else 0, st.st_size if st else 0])
    rows.append(["ascp_key", key])
    return hashlib.sha1(json.dumps(rows).encode()).hexdigest()


def tool_version(exe, timeout=PROBE_TIMEOUT):
    """-> (ready, 版本首行). 超时 / 无法执行 -> (False, "")."""
    from . import backends
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=timeout,
                           env=backends.env_for(exe))
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    lines = [x.strip() for x in (r.stdout + r.stderr).splitlines() if x.strip()]
    m = re.search(r"\d+(?:\.\d+)+", " ".join(lines))          # 各工具 --version 格式不一, 只留版本号
    return True, (m.group(0) if m else (lines[0][:40] if lines else ""))


def _probe_tools(paths):
    found = {t: p for t, p in paths.items() if p}
    res = {}
    if found:
        with ThreadPoolExecutor(max_workers=len(found)) as ex:
            futs = {t: ex.submit(tool_version, p) for t, p in found.items()}
            res = {t: f.result() for t, f in futs.items()}
    out = {}
    for t, p in paths.items():
        ok, ver = res.get(t, (False, ""))
        out[t] = {"path": p, "version": ver or None, "ready": bool(p and ok), "hint": "" if p and ok else hint_for(t)}
    return out


def probe(hint=None, refresh=False, now=None):
    """-> {"tools": {...}, "ascp_key", "ascp_probe", "time", "fresh": bool}; fresh=True 表示这次真的重测了."""
    now = time.time() if now is None else now
    paths = locate(hint)
    key = ascp_key()
    fp = fingerprint(paths, key)
    old = _load()
    if not refresh and old.get("fingerprint") == fp and now - old.get("time", 0) < TTL_HOURS * 3600 \
            and isinstance(old.get("tools"), dict):
        return {**old, "fresh": False}
    info = {"schema": SCHEMA, "time": now, "ttl_hours": TTL_HOURS, "fingerprint": fp, "ascp_key": key,
            "tools": _probe_tools(paths)}
    if isinstance(old.get("ascp_probe"), dict):
        info["ascp_probe"] = old["ascp_probe"]          # 重测工具不丢 ascp 真实下载结果
    _save(info)
    return {**info, "fresh": True}


# --- ascp 真实下载探测结果 (原 ascp_probe.json) -------------------------------------------------
def read_ascp_probe(key, hours, now=None):
    """-> True/False (缓存有效) 或 None (无缓存 / 过期 / 私钥变了). 无新段时迁移旧 ascp_probe.json 一次."""
    now = time.time() if now is None else now
    data = _load()
    c = data.get("ascp_probe")
    if not isinstance(c, dict):
        legacy = cache_dir() / "ascp_probe.json"
        try:
            c = json.loads(legacy.read_text())
            c = {"time": c["time"], "ok": bool(c["ok"]), "key": c.get("key")}
        except (OSError, ValueError, KeyError, TypeError):
            return None
        data = {**(data or {"schema": SCHEMA, "tools": {}, "time": 0}), "ascp_probe": c}
        _save(data)                                      # 旧文件保留, 回退版本时仍可读
    try:
        if now - c["time"] < hours * 3600 and c.get("key") == key:
            return bool(c["ok"])
    except (KeyError, TypeError):
        pass
    return None


def write_ascp_probe(ok, key, now=None):
    data = _load() or {"schema": SCHEMA, "tools": {}, "time": 0}
    data["ascp_probe"] = {"time": time.time() if now is None else now, "ok": bool(ok), "key": key}
    _save(data)


# --- 文本输出 -------------------------------------------------------------------------------------
def capability_lines(info):
    """首次 / 指纹变化时打印的能力摘要 (<= 6 行)."""
    t = info["tools"]
    ok = [f"{n} {v['version']}".strip() if v.get("version") else n for n, v in t.items() if v["ready"]]
    miss = [n for n, v in t.items() if not v["ready"]]
    lines = [f"环境体检 (缓存 {cache_path()}, {TTL_HOURS}h)", "  可用: " + (" | ".join(ok) or "无")]
    if miss:
        lines.append("  缺失: " + " ".join(miss))
    eff = []
    if not (t["aria2c"]["ready"] or t["axel"]["ready"]):
        eff.append("无多连接加速")
    if not t["ascp"]["ready"]:
        eff.append("无 ascp")
    if not (t["prefetch"]["ready"] and t["fasterq-dump"]["ready"]):
        eff.append("无 .sra 解包")
    if eff:
        lines.append("  影响: " + ", ".join(eff))
    pk = sorted({HINTS[n] for n in miss if n in HINTS})
    if pk:
        lines.append("  安装: mamba install -c bioconda -c conda-forge " + " ".join(pk))
    return lines


def tool_lines(info):
    """doctor: 每个工具一行."""
    out = []
    for n, v in info["tools"].items():
        if v["ready"]:
            out.append(f"  ✓ {n:<13} {v['path']}  {v.get('version') or ''}".rstrip())
        else:
            if v.get("path"):          # 找到了但 --version 超时 / 无法执行: 不能说"未找到" (会让人以为查找路径不一致)
                out.append(f"  ✗ {n:<13} 已找到但无法运行 (--version 失败或超时 {PROBE_TIMEOUT}s)  {v['path']}")
            else:
                out.append(f"  ✗ {n:<13} 未找到" + (f"  ({v['hint']})" if v["hint"] else ""))
    return out


def ascp_line(info):
    p = info.get("ascp_probe")
    key = info.get("ascp_key")
    if not info["tools"]["ascp"]["ready"]:
        return "ascp: 未安装"
    state = "未测" if not p else ("试下载成功" if p.get("ok") else "试下载失败")
    return f"ascp: 私钥 {key or '未找到'}; {state} (用 organise-sra tools --reprobe 重测)"

