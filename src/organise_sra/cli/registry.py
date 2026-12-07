"""命令注册表: 静态导入全部命令模块 (不用 importlib), 11 个命令; 旧命令名给出迁移提示."""
from ..acquire import doctor
from ..catalog import runinfo_file
from ..curate import clean, select, stats
from ..curate.taxa import command as taxa
from ..taxonomy import worms
from .commands import config, download, inventory, report

# (名称, 模块); 顺序即帮助里的顺序
COMMANDS = [
    ("inventory", inventory), ("select", select), ("report", report), ("stats", stats), ("download", download), ("fetch", runinfo_file),
    ("taxa", taxa), ("worms", worms), ("config", config), ("doctor", doctor), ("clean", clean),
]
MODULES = dict(COMMANDS)
HELPS = {
    "inventory": "盘点一个类群的 SRA: runinfo→annotate→taxonomy→table→select→brief→dist (不下载; --only/--from 选步骤)",
    "select": "按条件挑选 run 写下载清单",
    "report": "从 table.tsv 出报告: brief (精简表) | dist (分布) | result (交付表) | genome (全基因组)",
    "stats": "一条命令看类群 SRA 的数据类型分布 (样本 / run / Gb / 下载量), 可按科/目等汇总; 类群名或 RunInfo 现取现算",
    "download": "下载 SRA 数据 (run / 项目 / 样本 / 清单), 零配置, 可断点续跑",
    "fetch": "只取 RunInfo 写到一个文件, 不建项目目录、不写 run.log",
    "taxa": "Run / BioProject / TaxID / 用户的表 (--table) -> 完整分类阶元 (本地 taxdump -> 缓存 -> NCBI)",
    "worms": "按学名核对 WoRMS",
    "config": "查看 / 修改用户级配置 config.json (默认参数与外部工具路径): path show init set unset reset",
    "doctor": "环境体检: 下载用到的外部工具 (路径 / 版本 / 可用性) 与配置回显",
    "clean": "删可再生的中间文件",
}
GROUPS = [
    ("获取与建表", ["inventory", "fetch", "taxa", "worms"]),
    ("筛选与报告", ["select", "report", "stats"]),
    ("下载", ["download"]),
    ("配置与维护", ["config", "doctor", "clean"]),
]

# 0.x 的旧命令名 -> 迁移提示 (识别到即退出码 2)
OLD_NAMES = {
    **{n: f"organise-sra inventory --only {n} ...   (--from {n} 从该步跑到末尾)" for n in ("runinfo", "annotate", "taxonomy", "table")},
    **{n: f"organise-sra report {n} ..." for n in ("brief", "dist", "result", "genome")},
    "lineage": "organise-sra taxa --table 文件 [--column 列] [--sheet 表] [-o 目录]   (输出列与旧 lineage 完全一致)",
    "tools": "organise-sra doctor",
}


def old_name_hint(argv):
    """argv 的命令词是旧命令名时返回迁移提示, 否则 None."""
    cmd = next((t for t in argv if not t.startswith("-")), None)
    if cmd in OLD_NAMES:
        return f"命令 {cmd} 已在 0.7.3 移除. 改用: {OLD_NAMES[cmd]}"
    return None
