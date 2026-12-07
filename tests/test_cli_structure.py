"""命令行结构: 严格解析、选项一致、-h/错误不建文件、公共选项位置无关."""
import re
from pathlib import Path

import pytest

from organise_sra.cli import main as cli
from organise_sra.cli import registry
from organise_sra.cli.parser import build_parser
from organise_sra.core.args import Config

NAMES = [n for n, _ in registry.COMMANDS]
SRC = Path(__file__).resolve().parent.parent / "src" / "organise_sra"


def subparsers():
    top = build_parser()
    sub = next(a for a in top._actions if a.dest == "cmd")
    return sub.choices


def test_eleven_commands():
    """0.7.3 起 10 个命令, stats 起 11 个 (规则 9); 旧命令名全部移除."""
    assert sorted(subparsers()) == sorted(NAMES) and len(NAMES) == 11
    assert set(NAMES) == {"inventory", "select", "report", "stats", "download", "fetch", "taxa", "worms", "config", "doctor", "clean"}
    assert not set(registry.OLD_NAMES) & set(NAMES)


@pytest.mark.parametrize("old", sorted(registry.OLD_NAMES))
def test_old_command_names_exit2_with_hint(old, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main([old, "--no-such-flag"]) == 2
    err = capsys.readouterr().err
    assert f"命令 {old} 已在 0.7.3 移除" in err and "organise-sra" in err
    assert list(tmp_path.iterdir()) == []


def test_top_help_lists_exactly_eleven_commands(capsys):
    assert cli.main(["-h"]) == 0
    out = capsys.readouterr().out
    listed = [ln.split()[0] for ln in out.splitlines() if ln.startswith("  ") and ln.split()]
    assert sorted(listed) == sorted(NAMES)


def test_download_defaults_match_parser():
    """tool_env.DOWNLOAD_DEFAULTS 与 download 解析器默认值一致 (configcmd 不再靠构建解析器取默认值)."""
    from organise_sra.cli.commands import download
    from organise_sra.core import config, tool_env
    from organise_sra.core.args import namespace_for
    ns = namespace_for(download.add_arguments, "download")
    def norm(v):
        return None if v == [] else v           # append 型选项: 解析器默认 None, 配置里的空值是 []

    diff = {k: (tool_env.DOWNLOAD_DEFAULTS.get(k), getattr(ns, k, None)) for k in config.DOWNLOAD_KEYS
            if norm(tool_env.DOWNLOAD_DEFAULTS.get(k)) != norm(getattr(ns, k, None))}
    assert diff == {}


def test_core_modules_do_not_import_fetch():
    """共享核心 (config / tool_env / wormsmap / configcmd / ncbi) 不得反向依赖 fetch 或 reports (无环)."""
    core = ["core/config.py", "core/tool_env.py", "taxonomy/wormsmap.py", "cli/commands/config.py", "ncbi/eutils.py"]
    bad = [f for f in core if re.search(r"^\s*(from\s+\.+(fetch|reports)\b|import\s+organise_sra\.(fetch|reports))",
                                        (SRC / f).read_text(encoding="utf-8"), re.M)]
    assert bad == []


def test_every_option_has_help():
    missing = [f"{n} {a.option_strings}" for n, p in subparsers().items() for a in p._actions
               if a.option_strings and not a.help]
    assert missing == []


def test_same_option_same_meaning():
    seen = {}
    for n, p in subparsers().items():
        for a in p._actions:
            for s in a.option_strings:
                if s in ("-h", "--help"):
                    continue
                sig = (type(a).__name__, a.nargs, a.type, tuple(a.choices or ()), a.required)
                assert seen.setdefault(s, (sig, n))[0] == sig, f"{s}: {n} 与 {seen[s][1]} 含义不同"


@pytest.mark.parametrize("cmd", NAMES)
def test_unknown_option_exit2(cmd, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main([cmd, "--no-such-flag"]) == 2
    assert capsys.readouterr().err.strip()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("cmd", NAMES)
def test_help_creates_nothing(cmd, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main([cmd, "-h"]) == 0
    assert "usage:" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_no_abbrev(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["inventory", "--only", "runinfo", "--name", "T", "--runinfo", "x.csv"]) == 2          # --runinfo-file 的前缀
    assert "unrecognized arguments: --runinfo" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_global_option_before_subcommand():
    p = build_parser()
    before = Config.from_namespace(p.parse_args(["--no-log", "inventory", "--name", "T"]))
    after = Config.from_namespace(p.parse_args(["inventory", "--name", "T", "--no-log"]))
    assert before.no_log is True and after.no_log is True
    assert Config.from_namespace(p.parse_args(["inventory", "--name", "T"])).no_log is False


def test_no_log_writes_no_run_log(project):
    from conftest import FIX, TAXON
    assert cli.main(["--no-log", "inventory", "--only", "runinfo", "--name", TAXON, "--runinfo-file", str(FIX / "runinfo.csv")]) == 0
    assert not (project / "run.log").exists() and (project / "runinfo.tsv").exists()


def test_add_parser_only_in_factory():
    hits = [str(p.relative_to(SRC)) for p in SRC.rglob("*.py")
            for line in p.read_text(encoding="utf-8").splitlines() if "add_parser(" in line]
    assert hits == ["core/args.py"]


def test_no_parse_known_args_in_src():
    assert [p.name for p in SRC.rglob("*.py") if "parse_known_args" in p.read_text(encoding="utf-8")] == []


def test_fetch_uses_out_not_o(capsys):
    assert cli.main(["fetch", "-h"]) == 0
    text = capsys.readouterr().out
    assert len(re.findall(r"--out FILE", text)) >= 1
    assert not re.search(r"^\s+-o FILE", text, re.M)
