"""inventory 流水线调度: 步骤表、run_step、run_inventory. 只依赖下层; 命令行层 (cli) 调用本模块."""
import argparse

from ..catalog import annotate, runinfo, table
from ..catalog import taxonomy_step as taxonomy
from ..core import runlog
from ..taxonomy import worms
from . import clean, select
from .reports import brief, dist

INVENTORY_STEPS = ["runinfo", "annotate", "taxonomy", "table", "select", "brief", "dist"]
STEP = {"runinfo": runinfo, "annotate": annotate, "taxonomy": taxonomy, "table": table, "select": select,
        "brief": brief, "dist": dist, "worms": worms, "clean": clean}


def run_step(name, ns, out, argv=()):
    with runlog.Step(name, list(argv), out):
        return STEP[name].run(ns)


def run_inventory(ns, out, argv):
    for name in INVENTORY_STEPS:
        if name == "table" and getattr(ns, "worms", False):     # worms 读 taxonomy.tsv, 须先于 brief / dist
            rc = run_step("worms", ns, out, argv)
            if rc:
                print(f"[worms] 失败 (exit {rc}); 修复后可单独重跑: organise-sra worms -o {out}")
                return rc
        # select 的 --type 不属于 brief / dist: 给它们 ns 拷贝并清空 type (否则 inventory --type RNA 得到空 brief)
        sub = argparse.Namespace(**{**vars(ns), "type": None}) if name in ("brief", "dist") else ns
        rc = run_step(name, sub, out, argv)
        if rc:
            print(f"[{name}] 失败 (exit {rc}); 修复后可单独重跑: organise-sra {name} -o {out}")
            return rc
    if ns.clean:
        return run_step("clean", argparse.Namespace(**vars(ns), dry_run=False), out, argv)
    return 0
