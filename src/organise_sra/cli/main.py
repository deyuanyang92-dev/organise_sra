"""organise-sra 命令行入口.

  organise-sra all Polynoidae                        # 类群名: 01–05 全流程
  organise-sra all 我的项目 --runs list.txt           # SRR/ERR/DRR 列表
  organise-sra all 我的项目 --runinfo SraRunInfo.csv  # 网页导出的 RunInfo
  organise-sra brief Polynoidae --add BioProject,Platform   # 精简表: 科 属 种 数据类型 登录号 (all 已自动生成)
  organise-sra dist Polynoidae                       # 科×属×种×数据类型 分布 (样本数/run 数/登录号)
  organise-sra result Nereididae -o temp/Nereididae --report-dir result --worms   # one deliverable table: family genus species category_derived Run Gb
  organise-sra clean Polynoidae                      # 删可再生的中间文件 (all --clean 跑完自动清)
  organise-sra worms Polynoidae                      # 按学名核对 WoRMS 科/属/种, 标出与 NCBI 不一致
  organise-sra select Polynoidae --type RNA-Seq --top 1 --tag rna   # 只换筛选条件
  organise-sra download Polynoidae                   # 用 kingfisher 下载 run_list_default.txt, 可断点续跑
  organise-sra download 我的项目 --runs list.txt      # 任意 run 列表 (也可 -r SRR.. / -p PRJNA..)
  organise-sra lineage samples.xlsx --column Run     # 给表/清单补物种名与门–种阶元
  organise-sra genome Nereididae                     # 整理全基因组组装可用数据 (HiFi/ONT/Hi-C/WGS/RNA), 按物种
  organise-sra tools --conda-env kingfisher          # 检查下载软件与可用方法
  organise-sra <步骤> -h                              # 各步骤参数

步骤: runinfo(01) annotate(02) taxonomy(03) table(04) select(05); 每步只读上一步的 TSV、只写自己的,
失败的步骤修复后可单独重跑. all = 01–05 + brief + dist (不下载); download(06) 单独运行, 调用 kingfisher get;
lineage = 只跑 runinfo+taxonomy, 把阶元写回用户自己的表.
"""
import importlib
import sys

from .. import __version__, runlog
from ..exceptions import OrganiseSraError, UsageError

STEPS = [("runinfo", "steps.runinfo"), ("annotate", "steps.annotate"), ("taxonomy", "steps.taxonomy"),
         ("table", "steps.table"), ("select", "steps.select")]
EXTRA = [("download", "fetch.download"), ("lineage", "reports.lineage"), ("tools", "fetch.kingfisher"),
         ("genome", "reports.genome"), ("brief", "reports.brief"), ("dist", "reports.dist"), ("clean", "clean"),
         ("worms", "reports.worms"), ("result", "reports.result")]   # 不在 all 里 (brief/dist 由 all 在末尾调用)
FINAL = ["brief", "dist"]          # all 跑完 05 后生成的最终结果
ALIAS = {f"{i:02d}": name for i, (name, _) in enumerate(STEPS + EXTRA, start=1)}


def _outdir(argv):
    """Output dir of a pipeline command (None for commands without the common taxon/-o arguments)."""
    import argparse
    from pathlib import Path
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("taxon")
    p.add_argument("-o", "--outdir")
    try:
        a, _ = p.parse_known_args(argv)
    except SystemExit:
        return None
    return Path(a.outdir or f"{a.taxon}_sra")


def run_step(name, argv):
    mod = importlib.import_module(f"..{dict(STEPS + EXTRA)[name]}", __package__)
    with runlog.Step(name, argv, _outdir(argv)):
        return mod.main(argv)


def main(argv=None):
    """命令行入口: 步骤抛 OrganiseSraError, 在这里转成退出码."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        return _logged(argv)
    except OrganiseSraError as e:
        print(e, file=sys.stderr)
        return e.exit_code


def _logged(argv):
    out = _outdir(argv[1:]) if len(argv) > 1 and argv[0] not in ("tools", "lineage") else None
    if out is None:
        return _main(argv)
    runlog.start(out, argv, __version__)
    rc = 1
    try:
        rc = _main(argv)
        return rc
    except OrganiseSraError as e:
        rc = e.exit_code
        runlog.info(f"exit: {rc}: {e}")
        raise
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 1
        runlog.info(f"exit: {e.code}")
        raise
    finally:
        runlog.finish(rc)


def _main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if argv[0] in ("-V", "--version"):
        print(f"organise-sra {__version__}")
        return 0
    cmd, rest = ALIAS.get(argv[0], argv[0]), argv[1:]
    if cmd == "all":
        if not rest or rest[0].startswith("-"):
            raise UsageError("用法: organise-sra all <类群名或项目名> [选项]")
        clean = "--clean" in rest
        rest = [x for x in rest if x != "--clean"]
        for name in [n for n, _ in STEPS] + FINAL:
            rc = run_step(name, rest)
            if rc:
                print(f"[{name}] 失败 (exit {rc}); 修复后可单独重跑: organise-sra {name} {rest[0]}")
                return rc
        if clean:
            return run_step("clean", rest)
        return 0
    if cmd not in dict(STEPS + EXTRA):
        raise UsageError(f"未知命令 {argv[0]}; 可用: all, " + ", ".join(n for n, _ in STEPS + EXTRA))
    return run_step(cmd, rest)
