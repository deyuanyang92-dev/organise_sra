"""download 的输出格式判断 (-f): 后端选择与各后端共用."""


def formats_of(a):
    return set(getattr(a, "formats", None) or ["fastq.gz"])


def sra_only(a):
    """-f 只要 .sra (没有 fastq / fastq.gz): 只走 .sra 数据源, 不转换."""
    f = formats_of(a)
    return "sra" in f and not ({"fastq", "fastq.gz"} & f)


def plain_fastq(a):
    """-f 要 fastq 而不要 fastq.gz: 下载或转换后解压."""
    f = formats_of(a)
    return "fastq" in f and "fastq.gz" not in f
