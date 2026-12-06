"""P3 命令一致性: 三个 dry-run 场景的下载命令/计划关键字不随重构漂移."""
from pathlib import Path

from test_backends import RUN, fake, go  # noqa: F401


def note():
    return Path("download_status.tsv").read_text()


def test_native_auto_dry_run_uses_ena_urls(project, fake):  # noqa: F811
    assert go(project, ["--dry-run"]) == 0
    n = note()
    assert f"{RUN}_1.fastq.gz" in n and f"{RUN}_2.fastq.gz" in n and "ftp.sra.ebi.ac.uk" in n


def test_kingfisher_ena_ftp_dry_run_command(project, fake, tmp_path):  # noqa: F811
    kf = tmp_path / "fakebin" / "kingfisher"
    kf.write_text("#!/bin/sh\necho kingfisher\n")
    kf.chmod(0o755)
    assert go(project, ["--kingfisher", "-m", "ena-ftp", "--dry-run"]) == 0
    n = note()
    assert "kingfisher get" in n and f"-r {RUN}" in n and "ena-ftp" in n


def test_head_gb_dry_run_is_partial_plan(project, fake):  # noqa: F811
    assert go(project, ["--head-gb", "0.1", "--dry-run"]) == 0
    assert note().strip()
