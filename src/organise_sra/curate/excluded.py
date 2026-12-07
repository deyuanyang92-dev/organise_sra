"""select / 表模式 download 的一行排除统计 (selection.py 已近行数上限, 单列一个模块)."""
from ..catalog.classify import dist_type, split_empty


def exclusion_line(table, p, top_n=3):
    """一行被排除统计 (select / 表模式 download 共用): bases=0 的 run、被 --layout 丢弃的 run、未选类型前 N. 纯函数, 只看 run 级行."""
    ok, empty = split_empty(table)
    types = set(p["types"])
    unsel, n_layout = {}, 0
    want = p["layout"].upper()
    for r in ok:
        t = dist_type(r)
        if t not in types:
            unsel[t] = unsel.get(t, 0) + 1
        elif want != "ALL" and want != str(r.get("LibraryLayout") or "").strip().upper():
            n_layout += 1
    top = sorted(unsel.items(), key=lambda kv: (-kv[1], kv[0]))[:top_n]
    other = ", ".join(f"{t} {n}" for t, n in top) or "无"
    return f"排除: bases=0 {len(empty)} run | layout≠{p['layout']} {n_layout} run | 未选类型前{top_n}: {other}"
