"""类型字典: 加载、深合并用户覆盖、校验. 长读长定义、--type 预设、SRA 词表都在 typedict.json, 判错时改它, 不改代码."""
import json
import re
import sys
from pathlib import Path

from .core.exceptions import UsageError

HERE = Path(__file__).resolve().parent
PRESET_COLUMNS = ["category_derived", "long_type_derived", "rna_type_derived", "platform_type_derived", "LibraryStrategy", "LibrarySource",
                  "assay_type_derived", "LibrarySelection", "Platform", "Model", "LibraryLayout"]
LONG_TYPES = {"HiFi", "CLR", "PacBio_unknown", "ONT", "short_read", "other_strategy"}
RULE_STEPS = {"file", "model", "text", "bytes_per_base"}
TOP_KEYS = {"aliases", "vocab", "platforms", "metagenomic_sources", "long_read", "single_cell", "spatial_rna", "methylation", "rad_seq", "presets"}
SC_KEYS = {"strategies", "sources", "order", "text_fields", "patterns", "attribute_columns", "ignore_pattern"}
SC_STEPS = {"source", "text", "attribute"}
RNA_TYPES = {"spatial_RNA", "scRNA", "long_RNA", "bulk_RNA", "non_RNA"}
ASSAY_TYPES = {"methylation", "RAD-seq"}
TEXT_BLOCK_KEYS = {
    "spatial_rna": {"strategies", "text_fields", "patterns"},
    "methylation": {"strategies", "text_sources", "text_strategies", "text_fields", "patterns"},
    "rad_seq": {"sources", "exclude_strategies", "strategies", "text_fields", "patterns", "selection_strategies", "selections"},
}
LONG_KEYS = {"strategies", "sources", "exclude_selections", "ont_platforms", "pacbio_platforms", "short_models",
             "patterns", "text_fields", "models", "bytes_per_base", "order"}
_CACHE = {}  # type: dict


def merge(base, over):
    """深合并: over 的字典按键合并, 其他类型整体替换, None 删除该键. 返回新对象."""
    out = dict(base)
    for k, v in over.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = v
    return out


def _strip(d):
    return {k: _strip(v) if isinstance(v, dict) else v for k, v in d.items() if k != "_doc"}


def validate(d):
    """字典自洽检查; 有问题抛 UsageError (列出全部)."""
    bad = []
    bad += [f"未知顶层键 {k!r}" for k in d if k not in TOP_KEYS]
    lr = d.get("long_read", {})
    bad += [f"long_read 未知键 {k!r}" for k in lr if k not in LONG_KEYS]
    for k, v in lr.get("models", {}).items():
        if v not in LONG_TYPES:
            bad.append(f"long_read.models[{k!r}]={v!r} 不是 {sorted(LONG_TYPES)}")
    for step in lr.get("order", []):
        if step not in RULE_STEPS:
            bad.append(f"long_read.order 含未知步骤 {step!r}")
    for grp, pats in lr.get("patterns", {}).items():
        if grp not in ("file", "text"):
            bad.append(f"long_read.patterns 未知组 {grp!r}")
            continue
        for side, rx in pats.items():
            if side not in ("HiFi", "CLR"):
                bad.append(f"long_read.patterns.{grp} 未知类型 {side!r}")
            try:
                re.compile(expand(rx))
            except re.error as e:
                bad.append(f"long_read.patterns.{grp}.{side} 正则无效: {e}")
    sc = d.get("single_cell", {})
    bad += [f"single_cell 未知键 {k!r}" for k in sc if k not in SC_KEYS]
    bad += [f"single_cell.order 含未知步骤 {s!r}" for s in sc.get("order", []) if s not in SC_STEPS]
    for rx in sc.get("patterns", []) + ([sc["ignore_pattern"]] if sc.get("ignore_pattern") else []):
        try:
            re.compile(rx)
        except re.error as e:
            bad.append(f"single_cell 正则无效 {rx!r}: {e}")
    for blk, keys in TEXT_BLOCK_KEYS.items():
        b = d.get(blk, {})
        bad += [f"{blk} 未知键 {k!r}" for k in b if k not in keys]
        for rx in b.get("patterns", []):
            try:
                re.compile(rx)
            except re.error as e:
                bad.append(f"{blk} 正则无效 {rx!r}: {e}")
    for r in lr.get("bytes_per_base", []):
        if r.get("type") not in LONG_TYPES or not ({"min", "max"} & set(r)) or "model" not in r:
            bad.append(f"long_read.bytes_per_base 条目无效: {r}")
    for al, tgt in d.get("aliases", {}).items():
        if tgt not in d.get("presets", {}):
            bad.append(f"别名 {al!r} 指向不存在的预设 {tgt!r}")
    for name, p in d.get("presets", {}).items():
        cols = [k for k in p if k != "desc"]
        if not cols:
            bad.append(f"预设 {name!r} 没有条件")
        for c in cols:
            if _col(c) not in PRESET_COLUMNS:
                bad.append(f"预设 {name!r} 的列 {c!r} 不在 {PRESET_COLUMNS}")
            elif not isinstance(p[c], list) or not p[c]:
                bad.append(f"预设 {name!r}.{c} 须为非空列表")
        for t in p.get("rna_type_derived", []) + p.get("not_rna_type_derived", []):
            if t not in RNA_TYPES:
                bad.append(f"预设 {name!r} 的 rna_type_derived {t!r} 不在 {sorted(RNA_TYPES)}")
        for t in p.get("assay_type_derived", []) + p.get("not_assay_type_derived", []):
            if t not in ASSAY_TYPES:
                bad.append(f"预设 {name!r} 的 assay_type_derived {t!r} 不在 {sorted(ASSAY_TYPES)}")
        for t in p.get("long_type_derived", []):
            if t not in LONG_TYPES:
                bad.append(f"预设 {name!r} 的 long_type_derived {t!r} 不存在")
    if bad:
        raise UsageError("类型字典有误:\n  " + "\n  ".join(bad))


def _col(c):
    """预设键 -> 列名: not_X 表示 "列 X 的值不在列表内"."""
    return c[4:] if c.startswith("not_") else c


def expand(rx):
    return rx.replace("{B}", r"(?:^|[^a-z0-9])").replace("{E}", r"(?:[^a-z0-9]|$)")


def load(path=None):
    """打包字典 (+ 用户覆盖文件深合并), 校验后返回 (去掉 _doc). 结果按路径缓存."""
    key = str(path or "")
    if key not in _CACHE:
        d = _strip(json.loads((HERE / "typedict.json").read_text(encoding="utf-8")))
        if path:
            p = Path(path)
            if not p.exists():
                raise UsageError(f"找不到类型字典 {p}")
            try:
                over = json.loads(p.read_text(encoding="utf-8"))
            except ValueError as e:
                raise UsageError(f"类型字典 {p} 不是合法 JSON: {e}") from e
            d = merge(d, _strip(over))
        validate(d)
        _CACHE[key] = d
    return _CACHE[key]


def compiled(d):
    """long_read 的正则编译好 -> {"file": {"HiFi": re, "CLR": re}, "text": {...}}."""
    return {g: {s: re.compile(expand(rx)) for s, rx in p.items()} for g, p in d["long_read"]["patterns"].items()}


def resolve_presets(spec, d):
    """--type 的逗号分隔值 -> [(名, {列: [值]})]. 先查预设, 再查 category_derived 名, 再查 SRA 策略词; 否则 UsageError."""
    from .classify import CATEGORY_ORDER
    def nm(s):          # 不分大小写, '-' 与 '_' 等价
        return s.lower().replace("-", "_")
    presets = {nm(k): (k, v) for k, v in d["presets"].items()}
    cats = {nm(c): c for c in CATEGORY_ORDER}
    aliases = {nm(a): t for a, t in d.get("aliases", {}).items()}
    strat = {nm(s): s for s in d["vocab"]["library_strategy"]}
    out = []
    for tok in (x.strip() for x in spec.split(",")):
        if not tok:
            continue
        t = nm(tok)
        if t == "rna_seq":      # 与 select / brief 一致: RNA-Seq 含单细胞/空间, 有歧义
            raise UsageError("--type RNA-Seq 有歧义 (含单细胞/空间转录组); 全部转录组用 rna, 常规转录组用 bulk_RNA 或 short-rna")
        t = nm(aliases[t]) if t in aliases else t
        if t in presets:
            name, p = presets[t]
            out.append((name, {c: v for c, v in p.items() if c != "desc"}))
        elif t in cats:
            out.append((cats[t], {"category_derived": [cats[t]]}))
        elif t in strat:
            out.append((strat[t], {"LibraryStrategy": [strat[t]]}))
        else:
            raise UsageError(f"--type 不认识 {tok!r}; 预设: " + ", ".join(sorted(d["presets"]))
                             + "; 也可写 category_derived 名或 SRA LibraryStrategy 词")
    if not out:
        raise UsageError("--type 为空")
    return out


def matcher(resolved):
    """resolve_presets 的结果 -> 行判定函数 (预设间 OR, 列间 AND, 值大小写不敏感)."""
    conds = [{c: {x.lower() for x in v} for c, v in cond.items()} for _, cond in resolved]

    def ok(r, c, vs):
        got = str(r.get(_col(c)) or "").lower() in vs
        return not got if c.startswith("not_") else got
    return lambda r: any(all(ok(r, c, vs) for c, vs in cond.items()) for cond in conds)


def with_platform(resolved, spec, d):
    """--platform (short / long / 平台名, 逗号分隔) 与每个预设 AND. resolved 为空时只按平台选."""
    groups = {"short", "long", "other"}
    toks = [t.strip() for t in spec.split(",") if t.strip()]
    if not toks:
        raise UsageError("--platform 为空")
    cond = {}
    if any(t.lower() in groups for t in toks):
        cond["platform_type_derived"] = [t.lower() for t in toks if t.lower() in groups]
    known = {x.upper() for x in d["vocab"].get("platforms", {})}
    for t in toks:
        if t.lower() not in groups and t.upper() not in known:
            print(f"[警告] --platform {t!r} 不在 SRA 平台词表 {sorted(known)} 内, 可能拼错 (仍按原值匹配 RunInfo.Platform)",
                  file=sys.stderr)
    if any(t.lower() not in groups for t in toks):
        cond["Platform"] = [t.upper() for t in toks if t.lower() not in groups]
    if len(cond) == 2:
        raise UsageError("--platform 不能同时混用类别 (short/long) 与具体平台名")
    out = [(n, {**c, **cond}) for n, c in resolved] or [("platform", cond)]
    return out


def describe(resolved):
    """生效规则摘要, 每个预设一行."""
    return [f"{n}: " + " AND ".join(f"{_col(c)} {'NOT IN' if c.startswith('not_') else 'IN'} {v}" for c, v in cond.items())
            for n, cond in resolved]


def list_types(d):
    """--list-types 的表格行 (名称, 说明, 条件)."""
    rows = [("名称", "说明", "条件")]
    for n, p in d["presets"].items():
        rows.append((n, p.get("desc", ""), describe([(n, {c: v for c, v in p.items() if c != "desc"})])[0].split(": ", 1)[1]))
    return rows


def needs_long_type(resolved):
    return any("long_type_derived" in cond for _, cond in resolved)


def needs_assay_type(resolved):
    return any(_col(c) == "assay_type_derived" for _, cond in resolved for c in cond)


def needs_rna_type(resolved):
    return any(_col(c) == "rna_type_derived" for _, cond in resolved for c in cond)
