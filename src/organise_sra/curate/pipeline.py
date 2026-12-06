"""inventory 流水线调度: 步骤表、run_step、run_inventory. 只依赖下层; 命令行层 (cli) 调用本模块."""
import argparse

from ..catalog import annotate, runinfo, table
from ..catalog import taxonomy_step as taxonomy
from ..core import runlog
from ..core.exceptions import UsageError
from ..taxonomy import worms
from . import clean, select
from .reports import brief, dist

INVENTORY_STEPS = ["runinfo", "annotate", "taxonomy", "table", "select", "brief", "dist"]
STEP = {"runinfo": runinfo, "annotate": annotate, "taxonomy": taxonomy, "table": table, "select": select,
        "brief": brief, "dist": dist, "worms": worms, "clean": clean}
WORMS_BEFORE = ("table", "brief", "dist")      # --worms 时 worms 读 taxonomy.tsv, 须先于这些步骤


def run_step(name, ns, out, argv=()):
    with runlog.Step(name, list(argv), out):
        return STEP[name].run(ns)


def plan_steps(ns):
    """--only / --from 选出的步骤 (按流水线顺序); 默认全部. 名称不对或两者同用 -> UsageError."""
    only, frm = getattr(ns, "only", None), getattr(ns, "from_step", None)
    if only is not None and frm is not None:
        raise UsageError("--only 与 --from 不能同时使用")
    allowed = ",".join(INVENTORY_STEPS)
    if only is not None:
        names = [s.strip() for s in only.split(",") if s.strip()]
        bad = [n for n in names if n not in INVENTORY_STEPS]
        if bad or not names:
            raise UsageError(f"--only 的步骤名无效: {','.join(bad) or only!r}; 可选: {allowed}")
        return [n for n in INVENTORY_STEPS if n in names]
    if frm is not None:
        if frm not in INVENTORY_STEPS:
            raise UsageError(f"--from 的步骤名无效: {frm}; 可选: {allowed}")
        return INVENTORY_STEPS[INVENTORY_STEPS.index(frm):]
    return list(INVENTORY_STEPS)


def run_inventory(ns, out, argv):
    worms_done = not getattr(ns, "worms", False)
    for name in plan_steps(ns):
        if not worms_done and name in WORMS_BEFORE:
            worms_done = True
            rc = run_step("worms", ns, out, argv)
            if rc:
                print(f"[worms] 失败 (exit {rc}); 修复后可单独重跑: organise-sra worms -o {out}")
                return rc
        # select 的 --type 不属于 brief / dist: 给它们 ns 拷贝并清空 type (否则 inventory --type RNA 得到空 brief)
        sub = argparse.Namespace(**{**vars(ns), "type": None}) if name in ("brief", "dist") else ns
        rc = run_step(name, sub, out, argv)
        if rc:
            print(f"[{name}] 失败 (exit {rc}); 修复后可单独重跑: organise-sra inventory --only {name} -o {out}")
            return rc
    if ns.clean:
        return run_step("clean", argparse.Namespace(**vars(ns), dry_run=False), out, argv)
    return 0
