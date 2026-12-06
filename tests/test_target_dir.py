"""项目目录位置参数 (brief/dist/result/worms/clean/download) 与 download 表模式: 盘点 -> 筛选 -> 下载 (离线, 只用 --dry-run)."""
import pytest
from test_select import COLS, r

from organise_sra.acquire import tablemode
from organise_sra.cli import main as cli
from organise_sra.cli.parser import build_parser
from organise_sra.core.exceptions import UsageError
from organise_sra.core.io.tsv import read_tsv, write_list, write_tsv
from organise_sra.curate import selection


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "X_sra"
    d.mkdir()
    rows = [r("R1", 2, cat="shallow_WGS"), r("R2", 3, cat="shallow_WGS", sample="S2"), r("R3", 1, cat="deep_WGS", sample="S3")]
    tax = {"family": "F", "genus": "G", "species": "G s", "id_level_derived": "species"}     # L2 报表命令的必需列 (contract.REQUIRED)
    write_tsv(d / "table.tsv", COLS + list(tax), [dict(x, **tax) for x in rows])
    write_list(d / "lists" / "run_list_default.txt", ["R1", "R2", "R3"])
    return d


@pytest.mark.parametrize("cmd,out", [("brief", "brief.tsv"), ("dist", "dist.tsv"), ("result", None), ("clean", None)])
def test_report_commands_take_dir_positional(proj, cmd, out):
    argv = ["report", cmd] if cmd != "clean" else [cmd]
    assert cli.main([*argv, str(proj), "-q", "--no-log"]) == 0
    if out:
        assert (proj / out).exists()
    if cmd == "clean":
        assert not (proj / "table.tsv").exists()


def test_worms_and_select_parse_dir_positional():
    ns = build_parser().parse_args(["worms", "X_sra"])
    assert ns.project_dir == "X_sra"


def test_download_dir_dry_run_selects_with_auto_tag_and_previews(proj, capsys):
    assert cli.main(["download", str(proj), "--type", "Shallow-WGS", "--top", "1", "--dry-run", "--no-log"]) == 0
    out = capsys.readouterr().out
    assert "[2/3 筛选]" in out and "[3/3 下载]" in out and "物种 | BioProject | 类型 | 样本 | Run | Gb" in out
    assert (proj / "lists" / "run_list_shallow-wgs_top1.txt").read_text().split() == ["R2"]      # 最大样本; 不下载任何数据
    assert not (proj / "fastq").exists()


def test_download_without_confirmation_in_non_tty_needs_yes(proj, capsys):
    assert cli.main(["download", str(proj), "--type", "shallow-wgs", "--top", "1", "--no-log"]) == 3      # NotConfirmed
    assert "--yes" in capsys.readouterr().err


def test_download_taxon_runs_inventory_first_and_passes_worms(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    real, calls = cli.main, []

    def fake(argv):
        calls.append(list(argv))
        d = tmp_path / argv[argv.index("-o") + 1]
        d.mkdir(parents=True, exist_ok=True)
        write_tsv(d / "table.tsv", COLS, [r("SRR1", 2, cat="shallow_WGS")])
        write_list(d / "lists" / "run_list_default.txt", ["SRR1"])
        return 0
    monkeypatch.setattr(cli, "main", fake)
    assert real(["download", "--taxon", "Foo", "--type", "shallow-wgs", "--top", "1", "--dry-run", "--no-log"]) == 0
    assert calls[0][:3] == ["inventory", "--taxon", "Foo"] and "--worms" not in calls[0]
    assert calls[0][calls[0].index("-o") + 1] == "Foo_sra"
    out = capsys.readouterr().out
    assert out.index("[1/3 盘点]") < out.index("[2/3 筛选]") < out.index("[3/3 下载]")
    calls.clear()
    real(["download", "--taxon", "Bar", "--worms", "--dry-run", "--no-log"])      # 筛选阶段缺 worms.tsv 会失败, 这里只看透传
    assert "--worms" in calls[0] and calls[0][2] == "Bar"
    calls.clear()
    assert real(["download", "--taxon", "Foo", "--dry-run", "--no-log"]) == 0          # 目录已有: 跳过盘点, 用默认清单预览
    out = capsys.readouterr().out
    assert not calls and "跳过" in out and "盘点时的清单" in out


def test_download_dir_without_table_and_taxon_is_usage_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Y_sra").mkdir()
    with pytest.raises(UsageError):
        ns = build_parser().parse_args(["download", "Y_sra", "--type", "hifi", "--top", "3", "--dry-run"])
        tablemode.prepare(ns)
        tablemode.validate(ns)
        tablemode.ensure_inventory(ns, lambda argv: 0)


def test_max_gb_is_per_sample_in_table_mode_and_deprecated_alias_elsewhere(proj, capsys):
    ns = build_parser().parse_args(["download", str(proj), "--max-gb", "5"])
    tablemode.prepare(ns)
    assert ns.table_mode and ns.max_gb is None and ns.max_gb_flag == 5
    ns = build_parser().parse_args(["download", "-p", "PRJNA1", "--max-gb", "5"])
    tablemode.prepare(ns)
    assert not ns.table_mode and ns.max_gb == 5 and "--max-project-gb" in capsys.readouterr().out
    ns = build_parser().parse_args(["download", "-p", "PRJNA1", "--max-gb", "5", "--max-project-gb", "6"])
    with pytest.raises(UsageError):
        tablemode.prepare(ns)
    ns = build_parser().parse_args(["download", str(proj), "--top", "2", "--max-project-gb", "6"])
    tablemode.prepare(ns)
    with pytest.raises(UsageError):
        tablemode.validate(ns)


def test_default_list_notice_without_conditions(proj, capsys, monkeypatch):
    ns = build_parser().parse_args(["download", "-o", str(proj)])
    tablemode.prepare(ns)
    assert not ns.table_mode and ns.tag is None


def test_selected_hint_not_printed_for_download(proj, capsys):
    cli.main(["download", str(proj), "--type", "shallow-wgs", "--top", "1", "--dry-run", "--no-log"])
    assert "下载: organise-sra download" not in capsys.readouterr().out
    assert selection.auto_tag  # 引擎保持导出
    assert read_tsv(proj / "lists" / "selected_shallow-wgs_top1.tsv")[1]
