"""download_plan.json: 下载计划快照 + ENA URL 缓存 (state/download_plan.json).

同一条命令重跑时复用上次展开的 run 列表、各 run 大小与 ENA 文件 URL, 省掉 RunInfo 展开、ENA 批量查询和 [y/N].
- 指纹 (fingerprint): 输入项 (清单按内容 sha256)、--type / --platform / --max-gb / --max-run-gb / --include-unknown /
  --long-read / --over-limit / --max-runs / 部分下载规格 / type 词典内容. 执行参数 (-j、--yes、后端、--exclude ...) 不入指纹.
- URL 缓存 24 h (PLAN_URL_TTL_H): 过期只重查 URL, 计划与 confirmed 保留; 过期不报错.
- 写入用 临时文件 + os.replace (原子); 文件损坏 / schema 不识别 -> 改名 .bak 后重建.
"""
import datetime
import hashlib
import json
import os
import shutil
import tempfile
import unicodedata
from pathlib import Path

from ..core import layout

SCHEMA = 1
NAME = "download_plan.json"
PLAN_URL_TTL_H = 24
GIB = 1024 ** 3
TOL_GB = 1 / 1024                      # 1 MiB 容差

FP_FIELDS = ("type", "platform", "max_gb", "max_run_gb", "include_unknown", "long_read", "over_limit", "max_runs")


def _now():
    return datetime.datetime.now().astimezone()


def _iso(t):
    return t.isoformat(timespec="seconds")


def sha_file(path):
    """文件内容 sha256 前 16 位; 文件不存在返回 'missing'."""
    p = Path(path) if path else None
    if not p or not p.is_file():
        return "missing"
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()[:16]


def fingerprint_inputs(a):
    """影响计划内容的参数 (明文, 指纹不符时据此指出是哪一项变了)."""
    inp = {}
    for k in ("runs", "runinfo_file"):
        v = getattr(a, k, None)
        if v:
            inp[k] = f"sha256:{sha_file(v)}"
    for k in ("run_identifiers", "bioprojects"):
        v = getattr(a, k, None)
        if v:
            inp[k] = list(v)
    for k in FP_FIELDS:
        v = getattr(a, k, None)
        if isinstance(v, (list, tuple)):
            v = list(v)
        inp[k] = v
    spec = getattr(a, "partial", None)
    inp["partial"] = getattr(spec, "label", None) if spec else None
    inp["type_dict"] = f"sha256:{sha_file(getattr(a, 'type_dict', None))}" if getattr(a, "type_dict", None) else None
    return inp


def fingerprint(inputs):
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, default=str).encode()).hexdigest()[:16]


def path_of(d, fp=None):
    return layout.at(d, f"download_plan.{fp}.json" if fp else NAME)


def expanded_name(inputs):
    return f"runinfo_expanded.{fingerprint(inputs)}.tsv"


def write_atomic(path, text, create=False):
    """临时文件 + os.replace; 中途失败不留半截文件."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if create:
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def save(d, plan):
    plan["schema"] = SCHEMA
    fp = plan["fingerprint"]
    scoped = path_of(d, fp)
    text = json.dumps(plan, ensure_ascii=False, indent=1)
    if not scoped.exists():
        primary = path_of(d)
        try:
            write_atomic(primary, text, create=True)
            return primary
        except FileExistsError:
            legacy, _ = load(d)
            if legacy and legacy.get("fingerprint") == fp:
                write_atomic(primary, text)
                return primary
    write_atomic(scoped, text)
    return scoped


def load(d, fp=None):
    """-> (plan | None, 原因). 文件不存在: (None, ''); 损坏 / schema 不符: 改名 .bak, (None, 原因)."""
    p = path_of(d, fp)
    if not p.exists():
        return None, ""
    try:
        plan = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(plan, dict) or plan.get("schema") != SCHEMA or not isinstance(plan.get("runs"), list):
            raise ValueError("schema 不识别")
    except (OSError, ValueError) as e:
        try:
            os.replace(p, p.with_name(p.name + ".bak"))
        except OSError:
            pass
        return None, f"{type(e).__name__}: {e}"[:80]
    return plan, ""


class Decision:
    """kind: none (无快照/不使用) | rebuild (指纹变了等, 需重建) | reuse (完整复用) | refresh_urls (URL 过期, 只重查 URL)."""

    def __init__(self, kind, plan=None, msgs=()):
        self.kind, self.plan, self.msgs = kind, plan, list(msgs)

    @property
    def reused(self):
        return self.kind in ("reuse", "refresh_urls")


def diff_keys(old, new):
    keys = sorted(set(old) | set(new))
    return [f"{k}: {old.get(k)} -> {new.get(k)}" for k in keys if old.get(k) != new.get(k)]


def done_runs(fq, runs):
    return {r for r in runs if (Path(fq) / ".done" / f"{r}.json").exists()}


def decide(d, inputs, refresh=False, now=None):
    """-> Decision. d 是项目目录 (不建目录)."""
    now = now or _now()
    fp = fingerprint(inputs)
    plan, why = load(d, fp)
    if plan is None and not why:
        plan, why = load(d)
    msgs = []
    if why:
        msgs.append(f"下载计划不可用 ({why}), 已重建")
        return Decision("rebuild", None, msgs)
    if plan is None:
        return Decision("none")
    if refresh:
        return Decision("rebuild", None, ["--refresh-plan: 重新联网生成下载计划"])
    if plan.get("fingerprint") != fp:
        ch = "; ".join(diff_keys(plan.get("fingerprint_inputs") or {}, inputs))[:200] or "输入变化"
        return Decision("rebuild", None, [f"已有下载计划与当前参数不符 ({ch}), 重新生成独立计划"])
    if plan.get("runinfo_expanded") and not layout.at(d, plan["runinfo_expanded"]).exists() \
            and not (Path(d) / plan["runinfo_expanded"]).exists():
        return Decision("rebuild", None, ["下载计划不完整 (缺 runinfo_expanded.tsv), 已重建"])
    return Decision("reuse" if fresh(plan, now) else "refresh_urls", plan)


def fresh(plan, now=None):
    """URL 缓存是否在 24 h 内; 时间戳缺失/不可解析一律视为过期 (静默回退重查)."""
    now = now or _now()
    try:
        t = datetime.datetime.fromisoformat(plan["urls_probed_at"])
    except (KeyError, TypeError, ValueError):
        return False
    if t.tzinfo is None:
        t = t.astimezone()
    return abs((now - t).total_seconds()) <= PLAN_URL_TTL_H * 3600 and t <= now + datetime.timedelta(minutes=5)


def sizes_of(plan):
    return {x["run"]: x.get("size_bytes") or 0 for x in plan["runs"] if x.get("size_bytes")}


def ena_of(plan):
    """-> (ena_cache, ena_sra_cache), 值为 [(url, md5, bytes)]; 没有 URL 记录的 run 不在字典里 (复用时会单独查)."""
    fq, sra = {}, {}
    for x in plan["runs"]:
        if "files" in x:
            fq[x["run"]] = [tuple(f) for f in x["files"]]
        if "sra" in x:
            sra[x["run"]] = [tuple(f) for f in x["sra"]]
    return fq, sra


def build(inputs, runs, projects, src_desc, sizes, ena_cache, ena_sra_cache, expanded, prev=None, confirmed_now=False,
          probed=True, now=None):
    """组装快照 dict. prev: 复用时旧快照 (保留 confirmed / urls_probed_at)."""
    now = now or _now()
    total = sum(sizes.get(r, 0) for r in runs) / GIB
    items = []
    for r in runs:
        it = {"run": r, "size_bytes": int(sizes.get(r, 0))}
        if r in ena_cache:
            it["files"] = [list(f) for f in ena_cache[r]]
        if r in ena_sra_cache:
            it["sra"] = [list(f) for f in ena_sra_cache[r]]
        items.append(it)
    plan = {"schema": SCHEMA, "fingerprint": fingerprint(inputs), "fingerprint_inputs": inputs,
            "created_at": (prev or {}).get("created_at") or _iso(now), "urls_probed_at": (prev or {}).get("urls_probed_at"),
            "confirmed": bool((prev or {}).get("confirmed")), "confirmed_total_gb": (prev or {}).get("confirmed_total_gb"),
            "confirmed_at": (prev or {}).get("confirmed_at"), "total_gb": round(total, 3),
            "projects": list(projects), "src_desc": src_desc, "runinfo_expanded": expanded, "runs": items}
    if probed:
        plan["urls_probed_at"] = _iso(now)
    if confirmed_now:
        plan.update(confirmed=True, confirmed_total_gb=round(total, 3), confirmed_at=_iso(now))
    return plan


def remaining_gb(plan, fq, exclude=()):
    sz = sizes_of(plan)
    runs = [x["run"] for x in plan["runs"] if x["run"] not in set(exclude)]
    done = done_runs(fq, runs)
    return sum(sz.get(r, 0) for r in runs if r not in done) / GIB


def confirmed_ok(plan, remaining):
    """已确认且剩余体积没超过当时确认的总量 (1 MiB 容差) -> 免 [y/N]."""
    cg = plan.get("confirmed_total_gb")
    return bool(plan.get("confirmed")) and cg is not None and remaining <= cg + TOL_GB


def _wid(s):
    """终端显示宽度: 东亚全角/宽字符算 2 列."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def _fit(s, width):
    """按显示宽度截断到 width 列, 超出加 …"""
    if _wid(s) <= width:
        return s
    out, w = "", 0
    for c in s:
        cw = _wid(c)
        if w + cw > width - 1:
            break
        out, w = out + c, w + cw
    return out + "…"


def _pad(s, width):
    return s + " " * (width - _wid(s))


def print_types(rows, verbose=False):
    """--list-types: 默认两列 (名称 + 说明, 单行不折行); verbose 才附底层条件, 条目间空行."""
    cols = min(shutil.get_terminal_size((100, 24)).columns, 100)
    head, body = rows[0], rows[1:]
    w = max(_wid(r[0]) for r in rows)
    room = max(cols - w - 2, 20)
    if not verbose:
        for n, desc, _ in [head] + body:
            print(f"{_pad(n, w)}  {_fit(desc, room)}")
        return
    for i, (n, desc, cond) in enumerate(body):
        if i:
            print()
        print(f"{n}  {desc}\n    {cond}")
