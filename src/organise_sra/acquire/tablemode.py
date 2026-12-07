"""download 的 "表模式": 对已盘点的项目目录 (table.tsv) 现场筛选再下载, 与 select 共用 selection 引擎.

触发: 没有 -r/-p/--runs/--runinfo-file/--long-read, 已知项目 (目录 / -o / --name / --taxon / --taxid), 且给了 --taxon/--taxid
或任一筛选条件 (--type --top --platform --max-gb ...). 流程 (终端标 [1/3 盘点] [2/3 筛选] [3/3 下载]):
  1. 目录里没有 table.tsv 且给了 --taxon: 先跑 inventory (透传 --worms 与 NCBI 身份); 已有目录则跳过
  2. 给了筛选条件: 调 select 步骤写 lists/selected_<tag>.tsv 和 run_list_<tag>.txt (tag 缺省自动生成); 没给: 用 run_list_default.txt
  3. --dry-run 只打印 物种 | BioProject | 类型 | 样本 | Run 预览; 否则确认总量 (--yes / --confirm-gb) 后交给下载流程
--max-gb 在表模式表示单个样本的上限; 旧的 BioProject 模式里它是 --max-project-gb 的别名 (已弃用, 会打印提示).
"""
import copy

from ..core import layout
from ..core.exceptions import UsageError
from ..core.io.intable import read_ids
from ..core.io.tsv import num, read_tsv
from ..core.paths import data_dir, outdir_of
from ..curate import select as select_step
from ..curate import selection
from . import longread, request


def sel_ns(a):
    """download 的参数副本, max_gb 换成 --max-gb (单样本上限), 可直接交给 selection / select 步骤."""
    s = copy.copy(a)
    s.max_gb = a.max_gb_flag
    s.export_runs = None                          # 导出由 download 自己做, 不让 select 步骤重复写
    s.top_default_all = True                      # download 不给 --top 时不限量 (select 默认仍是 3)
    return s


def table_mode(a):
    if a.runs or a.run_identifiers or a.bioprojects or a.runinfo_file or a.long_read:
        return False
    if not (a.outdir or a.name or a.taxon or a.taxid):
        return False
    return bool(a.taxon or a.taxid or selection.given(sel_ns(a)))


def resolve(a):
    """幂等: 定下是否表模式, 并按模式解释 --max-gb (网络模式 = 旧的项目上限别名, 打印弃用提示)."""
    if getattr(a, "table_mode", None) is not None:
        return
    a.table_mode = table_mode(a)
    if a.max_gb_flag is None or a.table_mode:
        return
    if a.max_gb is not None:
        raise UsageError("--max-gb 与 --max-project-gb 不能同时给 (旧模式下 --max-gb 就是 --max-project-gb)")
    a.max_gb = a.max_gb_flag
    print("[06_download] 提示: 这里 --max-gb 按每个 BioProject 计量, 该写法已弃用, 请改用 --max-project-gb; "
          "在已盘点的目录里 (download <目录> --max-gb N) 它表示单个样本的上限")


def check(a):
    """表模式的参数检查 (只看参数)."""
    for opt, val in (("--long-read", a.long_read), ("--max-run-gb", a.max_run_gb), ("--max-project-gb", a.max_gb),
                     ("--over-limit", a.over_limit), ("--include-unknown", a.include_unknown),
                     ("--runinfo-file", a.runinfo_file)):
        if val not in (None, False):
            raise UsageError(f"{opt} 只用于 -p / --runs 的 BioProject 模式, 不能和已盘点目录的现场筛选 (--type --top ...) 同用")
    if a.confirm_gb <= 0:
        raise UsageError(f"--confirm-gb 须为正数, 收到 {a.confirm_gb:g}")
    selection.params(sel_ns(a))


def ensure_inventory(a, run):
    """cli 在建日志前调用: 表模式且无 table.tsv 时先盘点. -> 退出码 (0 = 可继续)."""
    if not a.table_mode:
        return 0
    d = outdir_of(a)
    if (d / "table.tsv").exists():
        if a.taxon or a.taxid:
            print(f"[1/3 盘点] {d} 已有盘点结果, 跳过 (要刷新请单独运行 organise-sra inventory)")
        return 0
    if not (a.taxon or a.taxid):
        raise UsageError(f"{d} 里没有 table.tsv: 先运行 organise-sra inventory <类群名>, 或用 download --taxon <类群名> ... 自动盘点")
    argv = ["inventory"] + (["--taxon", a.taxon] if a.taxon else ["--taxid", str(a.taxid)]) + ["-o", str(d)]
    for flag, val in (("--query", a.query), ("--name", a.name), ("--email", a.email), ("--api-key", a.api_key),
                      ("--ncbi-proxy", a.ncbi_proxy)):
        if val:
            argv += [flag, str(val)]
    if getattr(a, "scope", "organism") == "all":
        argv += ["--scope", "all"] + (["--include-metagenome"] if getattr(a, "include_metagenome", False) else [])
    if a.worms:
        argv.append("--worms")
    print(f"[1/3 盘点] organise-sra {' '.join(argv)}")
    rc = run(argv)
    if rc:
        print(f"[1/3 盘点] 失败 (exit {rc}), 未筛选也未下载; 修复后重跑同一命令即可")
    return rc


def _default_rows(table, runs):
    want = set(runs)
    return [{"ScientificName": r.get("ScientificName", ""), "BioProject": r.get("BioProject", ""),
             "category_derived": r.get("category_derived", ""), "sample_key_derived": r.get("sample_key_derived") or r.get("Run", ""),
             "runs": r.get("Run", ""), "total_Gb": num(r.get("bases")) / 1e9} for r in table if r.get("Run") in want]


def _compressed_mib(d, runs, gb):
    """待下载总量 (MiB) 与依据: 表里有 size_MB (压缩体积) 就按它, 否则按碱基估算 (--confirm-gb 按压缩 GiB 比较)."""
    try:
        cols, rows = read_tsv(d / "table.tsv")
    except OSError:
        cols, rows = [], []
    if "size_MB" in cols:
        want = set(runs)
        return sum(num(r.get("size_MB")) for r in rows if r.get("Run") in want), "按 size_MB 压缩体积"
    return gb * 1e9 / 2 ** 20, "按碱基估算"


def run_selection(a):
    """download.run 调用: 筛选 (或取默认清单), 预览 / 确认. -> None = 继续下载 (a.tag 已指向 run 清单), 否则退出码."""
    d = data_dir(a)
    sa = sel_ns(a)
    if selection.given(sa):
        p = selection.params(sa)
        sa.tag = a.tag or selection.auto_tag(p)
        print(f"[2/3 筛选] {selection.condition_text(p)}")
        select_step.run(sa)
        a.tag = sa.tag
        if not layout.at(d, f"run_list_{a.tag}.txt").exists():
            print("[2/3 筛选] 没有选中任何 run (放宽 --type / --min-gb / --layout, 或检查盘点结果); 未下载")
            return 1
        sel = read_tsv(layout.at(d, f"selected_{a.tag}.tsv"))[1]
        confirm = True
    else:
        a.tag = a.tag or "default"
        path = layout.at(d, f"run_list_{a.tag}.txt")
        if not path.exists():
            print(f"[2/3 筛选] 找不到 run 清单 {path}: 先运行 organise-sra select, 或给筛选条件 (--type --top ...)")
            return 1
        print(f"[2/3 筛选] 未给筛选条件, 使用盘点时的清单 {path}")
        sel = _default_rows(read_tsv(d / "table.tsv")[1], read_ids(path, None, None).runs)
        confirm = False
    gb = sum(num(x.get("total_Gb")) for x in sel)
    run_list = [x for x in layout.at(d, f"run_list_{a.tag}.txt").read_text().split() if not x.startswith("#")]
    mib, basis = _compressed_mib(d, run_list, gb)
    if a.dry_run:
        longread.export_plan(a, d, run_list)
        print("[3/3 下载] --dry-run: 只预览, 不下载数据")
        for line in selection.preview_lines(sel):
            print(line)
        print(f"合计 {len(sel)} 行, 约 {gb:.1f} Gb (碱基); 下载量 {mib / 1024:.1f} GiB ({basis})")
        return 0
    if confirm:
        longread.confirm_long_read(a, mib)
    print(f"[3/3 下载] run_list_{a.tag}.txt, 约 {gb:.1f} Gb (碱基), 下载量 {mib / 1024:.1f} GiB ({basis})")
    a.type = a.platform = a.max_gb = None                 # 筛选已完成, 后面走普通清单下载
    return None


def prepare(a):
    """cli 与 engine.run 共用 (幂等): 展开 TARGET, 判定表模式并解释 --max-gb."""
    request.resolve_backend_flags(a)
    request.apply_target(a)
    resolve(a)
    if not a.table_mode and getattr(a, "top", None):
        raise UsageError(f"--top {a.top} 只用于已盘点目录 / --taxon 的现场筛选; Run / 项目清单模式默认不限量, 要限量请用 --max-project-gb / --max-run-gb")


def validate(a):
    """只看参数的校验: 表模式走 check, 其余走 longread.check_long_read."""
    if getattr(a, "table_mode", False):
        return check(a)
    return longread.check_long_read(a)
