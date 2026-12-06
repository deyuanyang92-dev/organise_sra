"""organise-sra config: 查看 / 修改用户级配置 ~/.config/organise_sra/config.json (ORGANISE_SRA_CONFIG 可换路径).

  organise-sra config path                       # 配置文件位置
  organise-sra config show                       # 生效的配置 (每项标 default / config 来源) 与工具解析结果
  organise-sra config init --detect-tools        # 生成配置文件, 并把自动找到的下载工具路径填进去
  organise-sra config set tools.kingfisher /path/to/kingfisher
  organise-sra config set ncbi.email you@example.org   # NCBI 联系邮箱; ncbi.api_key 同理 (写入文件权限 0600); email / api_key 可省 ncbi. 前缀
  organise-sra config get ncbi.api_key [--reveal]      # 读一项; api_key 默认脱敏; 未设则退出码 1
  organise-sra config set download.threads 8     # download. 前缀可省; 别名 download_threads output_format ...
  organise-sra config unset tools.kingfisher
  organise-sra config set native.transport aria2       # v2 写法 <段>.<键>: native / kingfisher / iseq 段也可直接用
  organise-sra config migrate                    # v1 (0.7.x) 配置写回成 v2; 原文件先备份成 config.json.bak
  organise-sra config reset --yes               # 删除配置文件 (先备份成 .bak), 回到内置默认
优先级: 命令行参数 > config.json > 内置默认. 写入前校验, 值不合法退出码 2. 写回一律为 v2, 且不碰 ncbi.json.
"""
import argparse
import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

from ...core import config, debug
from ...core.args import StrictParser, subparser
from ...core.exceptions import UsageError
from ...core.tool_env import DOWNLOAD_DEFAULTS, ascp_key, find_tool
from ...ncbi.eutils import identity_sources, mask_key

ACTIONS = ["path", "show", "init", "get", "set", "unset", "migrate", "reset"]
# --detect-tools 与 show 里解析 tools 用的程序名 (配置键 -> 可执行文件名)
PROGRAMS = {"kingfisher": "kingfisher", "iseq": "iseq", "aria2c": "aria2c", "prefetch": "prefetch",
            "fasterq_dump": "fasterq-dump", "ascp": "ascp"}


def add_arguments(p):
    sub = p.add_subparsers(dest="action", metavar="动作", parser_class=StrictParser)
    sub.required = True
    subparser(sub, "path", "打印配置文件路径")
    subparser(sub, "show", "显示生效的配置 (含来源) 与工具解析结果; [ncbi] 段显示邮箱、脱敏 API key 及其来源")
    i = subparser(sub, "init", "生成配置文件 (已存在则不覆盖)")
    i.add_argument("--detect-tools", action="store_true", help="把 PATH / conda 环境里找到的下载工具路径写进 tools 段")
    i.add_argument("--force", action="store_true", help="文件已存在时也覆盖")
    g = subparser(sub, "get", "读一项的生效值 (含环境变量 / 旧 ncbi.json 来源); 未设退出码 1")
    g.add_argument("key", help="同 set")
    g.add_argument("--reveal", action="store_true", help="api_key 显示明文 (默认脱敏)")
    s = subparser(sub, "set", "设置一项: set <键> <值>")
    s.add_argument("key", help="ncbi.email / ncbi.api_key / tools.<名> / download.<键>; download. 前缀可省, 别名: "
                   + ", ".join(config.ALIASES))
    s.add_argument("value", help="值; 列表用逗号 / 空格分隔 (backend_args 按 shell 规则拆分)")
    u = subparser(sub, "unset", "删除一项 (回到默认 / 自动查找)")
    u.add_argument("key", help="同 set")
    subparser(sub, "migrate", "把 v1 (0.7.x) 配置写回成 v2 (写前备份成 config.json.bak)")
    r = subparser(sub, "reset", "删除整个配置文件")
    r.add_argument("--yes", action="store_true", help="不询问直接删除 (非交互环境必须加)")


def split_key(key):
    """'tools.kingfisher' / 'download.threads' / 'threads' / 'download_threads' -> (段, 规范键)."""
    sec, _, name = key.partition(".")
    if not name:
        sec, name = ("ncbi", key) if key.replace("-", "_") in config.NCBI_KEYS else ("download", key)
    if sec not in config.V2_SECTIONS:
        raise UsageError(f"未知配置段 {sec!r}; 键应写成 ncbi.<键>、tools.<名>、download.<键>、"
                         "native.<键>、kingfisher.<键> 或 iseq.bin")
    name = name.replace("-", "_")
    if sec in ("native", "kingfisher", "iseq"):               # v2 路径 -> 内部键 (download.* 扁平名仍照旧可用)
        flat = config.V2_FLAT.get((sec, name)) or ("iseq" if (sec, name) == ("iseq", "bin") else None)
        if flat is None:
            raise UsageError(f"未知 {sec} 键 {name!r}")
        return ("tools", flat) if flat == "iseq" else ("download", flat)
    if sec == "tools" and name == "kingfisher_env":          # tools.kingfisher_env = download.conda_env 的别名
        sec = "download"
    if sec == "network":
        if name not in config.NETWORK_DEFAULTS:
            raise UsageError("未知 network 键; 可用: proxy、ipv4_only")
    elif sec == "ncbi":
        if name not in config.NCBI_KEYS:
            raise UsageError(f"未知 ncbi 键 {name!r}; 可用: {', '.join(config.NCBI_KEYS)}")
    elif sec == "download":
        name = config.ALIASES.get(name, name)
        if name not in config.DOWNLOAD_KEYS:
            raise UsageError(f"未知 download 键 {name!r}; 可用: {', '.join(config.DOWNLOAD_KEYS)}")
    elif name not in config.TOOL_KEYS:
        raise UsageError(f"未知 tools 键 {name!r}; 可用: {', '.join(config.TOOL_KEYS)}")
    return sec, name


def convert(name, text):
    """命令行文本 -> download.<name> 期望类型的值 (类型 / 取值的最终校验在 config.save)."""
    typ = config.DOWNLOAD_KEYS[name][0]
    try:
        if typ is int:
            return int(text)
        if typ is float:
            return float(text)
    except ValueError:
        raise UsageError(f"download.{name} 应为 {typ.__name__}, 实际 {text!r}") from None
    if typ is list:
        return shlex.split(text) if name in config.LIST_KEYS else [x for x in re.split(r"[,\s]+", text) if x]
    return text


def run(a):
    return {"path": do_path, "show": do_show, "init": do_init, "get": do_get, "set": do_set, "unset": do_unset,
            "migrate": do_migrate, "reset": do_reset}[a.action](a)


def do_path(a):
    print(config.path())
    return 0


def builtin_defaults():
    """内置默认 (不含 config.json): 直接读 tool_env.DOWNLOAD_DEFAULTS (与 download 解析器的默认值一致, 有测试核对)."""
    return {k: DOWNLOAD_DEFAULTS.get(k) for k in config.DOWNLOAD_KEYS}


def resolve_tool(key):
    """-> (路径或 '', 来源, 状态). 顺序同运行时: config -> PATH -> conda 环境."""
    val = config.read()["tools"].get(key, "").strip()
    if val:
        try:
            config.check_tool(key, val)
        except UsageError as e:
            return val, "config", "无效: " + str(e).split(": ", 1)[-1]
        return str(Path(val).expanduser()), "config", "ok"
    if key == "ascp_key":
        k = ascp_key()
        return (k or ""), ("auto" if k else ""), ("ok" if k else "未找到")
    prog = PROGRAMS[key]
    p = shutil.which(prog)
    if p:
        return p, "PATH", "ok"
    p = find_tool(prog, None)
    return (p or ""), ("conda" if p else ""), ("ok" if p else "未找到")


def ncbi_lines():
    """[ncbi] 段的显示行: 邮箱明文, API key 脱敏, 都标来源 (只读生效值; 写入用 config set ncbi.*)."""
    ids = identity_sources()
    (email, esrc), (key, ksrc) = ids["email"], ids["api_key"]
    return [f"  {'email':<15} {email or '-':<40} [{esrc}]",
            f"  {'api_key':<15} {mask_key(key) if key else '-':<40} [{ksrc}]" + ("  API key: 已设" if key else "  API key: 未设")]


def do_get(a):
    sec, name = split_key(a.key)
    if sec == "network":
        value = config.read()[sec].get(name, config.NETWORK_DEFAULTS[name])
        print(json.dumps(debug.sanitize(value) if name == "proxy" else value, ensure_ascii=False))
        return 0
    if sec != "ncbi":
        data = config.read()
        if name not in data[sec]:
            print(f"[config] {sec}.{name} 未设", file=sys.stderr)
            return 1
        print(json.dumps(data[sec][name], ensure_ascii=False))
        return 0
    val, src = identity_sources()[name]
    if not val:
        print(f"[config] ncbi.{name} 未设", file=sys.stderr)
        return 1
    print(val if (name == "email" or a.reveal) else mask_key(val))
    print(f"[来源] {src}", file=sys.stderr)
    return 0


def do_show(a):
    p = config.path()
    data = config.read()
    ver = config.file_version()
    print(f"配置文件: {p} ({'存在' if p.is_file() else '不存在, 全部用内置默认'})")
    migrated = ver == 1
    print("格式: " + ("v2" if ver in (2, None) else "v1 (0.7.x); 下列按 v2 结构显示, 标「来自 v1 迁移」的项在文件里仍是 v1 写法; "
                                                     "organise-sra config migrate 可写回 v2 (磁盘文件现在未改)"))
    print("[download / native / kingfisher]  (命令行参数优先于这里; 键名为 v2 路径)")
    dflt = builtin_defaults()
    for k in sorted(config.DOWNLOAD_KEYS, key=lambda x: config.v2_path(x)):
        if k in data["download"]:
            val, src = data["download"][k], "config" + (" 来自 v1 迁移" if migrated else "")
        else:
            val, src = dflt.get(k), "default"
        print(f"  {config.v2_path(k):<24} {json.dumps(val, ensure_ascii=False):<28} [{src}]")
    print("[tools / iseq]  (空 = 运行时从 PATH / conda 环境自动找)")
    for k in config.TOOL_KEYS:
        path, src, status = resolve_tool(k)
        print(f"  {config.v2_path(k):<24} {path or '-':<40} [{src or '-'}{' 来自 v1 迁移' if migrated and src == 'config' else ''}] {status}")
    print("[network]")
    for key, default in config.NETWORK_DEFAULTS.items():
        value = data["network"].get(key, default)
        origin = "config" if key in data["network"] else "default"
        print(f"  {key} = {debug.sanitize(value)} [{origin}]")
    print("[ncbi]  (优先级: 命令行 > 环境变量 NCBI_EMAIL / NCBI_API_KEY > 本文件 ncbi 段 > 旧 ncbi.json)")
    for line in ncbi_lines():
        print(line)
    return 0


def detect_tools():
    out = {}
    for k in config.TOOL_KEYS:
        path, src, status = resolve_tool(k)
        if path and status == "ok" and src != "config":
            out[k] = path
    return out


def do_init(a):
    p = config.path()
    if p.exists() and not a.force:
        print(f"[config] {p} 已存在, 未覆盖 (要重写加 --force; 修改单项用 config set)", file=sys.stderr)
        return 1
    data = {"download": {}, "tools": detect_tools() if a.detect_tools else {}}
    config.save(data)
    found = len(data["tools"])
    print(f"[config] 已生成 {p}" + (f"; 自动找到 {found} 个工具" if a.detect_tools else "; 各项留空, 运行时自动查找"))
    return 0


def do_set(a):
    sec, name = split_key(a.key)
    data = config.read()
    if sec == "network":
        val = (config.check_proxy if name == "proxy" else config.check_ipv4)(a.value)
    elif sec == "ncbi":
        val = config.check_ncbi(name, a.value)
    elif sec == "tools":
        val = config.check_tool(shown := name, a.value)
        if not val:
            raise UsageError(f"tools.{shown} 不能设为空; 要清空用 organise-sra config unset tools.{shown}")
    else:
        val = convert(name, a.value)
    data[sec][name] = val
    p = config.save(data)
    echo = mask_key(val) if (sec, name) == ("ncbi", "api_key") else val
    print(f"[config] {sec}.{name} = {json.dumps(echo, ensure_ascii=False)}  ({p})")
    return 0


def do_unset(a):
    sec, name = split_key(a.key)
    data = config.read()
    if name not in data[sec]:
        print(f"[config] {sec}.{name} 本来就没设置")
        return 0
    del data[sec][name]
    config.save(data)
    print(f"[config] 已删除 {sec}.{name}")
    return 0


def do_migrate(a):
    p = config.path()
    config.guard_write(p)
    ver = config.file_version()
    if ver is None:
        print(f"[config] {p} 不存在或无法读取, 无需迁移")
        return 0
    if ver == config.VERSION:
        print(f"[config] {p} 已是 v2, 无需迁移")
        return 0
    raw = json.loads(p.read_text(encoding="utf-8"))
    data = config.read()
    if os.environ.get(config.ENV) and any(k in raw for k in config.LEGACY_KEYS):
        print(f"[config] 警告: {config.ENV} 已设置且 {p} 顶层有 email / api_key; 写回后它们只在 ncbi 段, "
              "vendor 0.1.0 副本 (把该变量当 ncbi.json) 会读不到身份; 它请继续使用 ncbi.json (本工具只读不改)", file=sys.stderr)
    config.save(data)
    print(f"[config] 已迁移 {p} 为 v2; 已备份到 {p.name}.bak; 回到 0.7.x 时用它恢复")
    return 0


def do_reset(a):
    p = config.path()
    config.guard_write(p)
    if not p.is_file():
        print(f"[config] {p} 不存在, 无需重置")
        return 0
    if not a.yes:
        if not sys.stdin.isatty():
            raise UsageError("reset 会删除配置文件; 非交互环境请加 --yes")
        if input(f"删除 {p}? [y/N] ").strip().lower() not in ("y", "yes"):
            print("[config] 已取消")
            return 1
    config.backup(p)
    p.unlink()
    print(f"[config] 已删除 {p} (备份 {p.name}.bak)")
    return 0


def main(argv):
    p = StrictParser(prog="organise-sra config", description=__doc__.split("\n")[0],
                     formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(p)
    return run(p.parse_args(argv))
