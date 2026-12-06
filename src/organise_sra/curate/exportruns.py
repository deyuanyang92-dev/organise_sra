"""--export-runs: 把选中的 run 号导出成纯清单 (一行一个, 无表头, 去重保序).

路径 = 写文件; "-" = 只把 run 号写到标准输出, 其余日志、摘要、提示全部转到标准error输出 (cli.main 负责重定向),
所以 `> list.txt` 与 `| organise-sra download -` 拿到的是干净清单.
"""
import sys
from pathlib import Path

HELP = "把选中的 run 号导出成纯清单 (一行一个, 无表头, 去重保序); 给 - 则只输出到标准输出, 日志全部转到标准错误, 可接管道"


def add_option(p):
    p.add_argument("--export-runs", metavar="PATH|-", help=HELP)


def emit(a, runs):
    """按 a.export_runs 导出; 没给选项则什么也不做. -> 写到的目的地或 None."""
    dest = getattr(a, "export_runs", None)
    if not dest:
        return None
    text = "".join(r + "\n" for r in dict.fromkeys(runs))
    if dest == "-":
        out = getattr(a, "stdout_real", None) or sys.stdout
        out.write(text)
        out.flush()
        return dest
    path = Path(dest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(f"run 清单 ({len(set(runs))} 个) -> {path}")
    return dest
