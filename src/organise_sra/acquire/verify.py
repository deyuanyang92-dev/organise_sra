"""下载结果的文件核对: 某 run 的输出文件、gzip 完整性、与 .done 的一致性."""
import gzip
import re
import shutil

from ..core import procs


def run_files(d, run, formats):
    """d 中属于该 run 的输出文件 (SRR1 不会匹配 SRR10...)."""
    sfx = tuple("." + f for f in formats)
    return sorted(p for p in d.glob(f"{run}[._]*") if p.is_file() and p.name.endswith(sfx)
                  and re.match(rf"^{run}(_[1-9]\d*|_f1|_r2)?\.", p.name))


def gz_ok(p):
    """gzip 完整性: 优先 pigz/gzip -t, 否则 Python 流式解压."""
    for tool in ("pigz", "gzip"):
        if shutil.which(tool):
            return procs.capture([tool, "-t", str(p)], text=False).returncode == 0
    try:
        with gzip.open(p, "rb") as f:
            while f.read(1 << 24):
                pass
        return True
    except (OSError, EOFError):
        return False


def check_files(files):
    """-> (完整?, 原因). 规则: 非空; .gz 能完整解压; 有 _1 必须有 _2 (反之亦然)."""
    if not files:
        return False, "无文件"
    names = {p.name for p in files}
    for p in files:
        m = re.search(r"_([12])\.(fast[aq](\.gz)?)$", p.name)
        if m and p.name.replace(f"_{m.group(1)}.", f"_{3 - int(m.group(1))}.") not in names:
            return False, f"{p.name} 缺配对文件"
        if p.stat().st_size == 0:
            return False, f"{p.name} 为空"
        if p.name.endswith(".gz") and not gz_ok(p):
            return False, f"{p.name} gzip 不完整"
    return True, ""


def gb(files):
    return round(sum(p.stat().st_size for p in files) / 1e9, 3)
