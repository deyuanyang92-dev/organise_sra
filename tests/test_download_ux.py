"""download 的 kingfisher 同名参数 (-f/-t/-m/-o/--download-threads) 与 TARGET 位置参数."""
import pytest

from organise_sra.cli.commands import download
from organise_sra.core.args import parse_strict
from organise_sra.core.exceptions import UsageError


def parse(*argv):
    return parse_strict(list(argv), download.add_arguments, "download")


def test_defaults():
    a = parse("SRR1")
    assert a.formats == ["fastq.gz"]
    assert a.methods is None or a.methods == ["auto"]


def test_formats_multi_and_hidden_alias():
    assert parse("SRR1", "-f", "fastq.gz", "sra").formats == ["fastq.gz", "sra"]
    assert parse("SRR1", "--output-format", "fastq").formats == ["fastq"]
    assert parse("SRR1", "--formats", "sra").formats == ["sra"]


def test_download_threads_and_connections_alias():
    assert parse("SRR1", "--download-threads", "6").connections == 6
    assert parse("SRR1", "--connections", "5").connections == 5


def test_methods_alias_and_auto():
    assert parse("SRR1", "-m", "auto").methods == ["auto"]
    assert parse("SRR1", "--download-methods", "aws-http", "prefetch").methods == ["aws-http", "prefetch"]
    assert parse("SRR1", "--methods", "prefetch").methods == ["prefetch"]


def test_output_directory_alias():
    assert parse("SRR1", "--output-directory", "x").outdir == "x"


def test_bad_format_rejected():
    with pytest.raises(UsageError):
        parse("SRR1", "-f", "bogus")
