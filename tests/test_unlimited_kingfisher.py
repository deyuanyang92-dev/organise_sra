"""0.7.2: 默认不限量 (download) / select --all / --kingfisher / kingfisher_env 别名 / conda info --base 回退 / doctor 解析."""
import os
import stat

import pytest
from test_select import COLS, r

from organise_sra.acquire import doctor, request
from organise_sra.acquire.backends import kingfisher
from organise_sra.cli import main as cli
from organise_sra.cli.commands import config as configcmd
from organise_sra.cli.commands import download
from organise_sra.core import config, network, tool_env
from organise_sra.core.args import namespace_for
from organise_sra.core.exceptions import UsageError
from organise_sra.core.io.tsv import write_list, write_tsv
from organise_sra.curate import selection


def P(**kw):
    kw.setdefault("seed", None)
    return selection.params(namespace_for(selection.add_selection_options, "select", **kw))


def test_select_default_top3_all_is_unlimited():
    assert P()["top"] == 3
    assert P(all=True)["top"] == selection.UNLIMITED
    assert P(top=0)["top"] == selection.UNLIMITED
    assert selection.auto_tag(P(all=True)).endswith("_all")
    assert selection.auto_tag(P()).endswith("_top3")


def test_all_with_nonzero_top_rejected():
    with pytest.raises(UsageError):
        P(all=True, top=3)


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "X_sra"
    d.mkdir()
    rows = [r(f"R{i}", i, cat="shallow_WGS", sample=f"S{i}") for i in range(1, 6)]
    tax = {"family": "F", "genus": "G", "species": "G s", "id_level_derived": "species"}
    write_tsv(d / "table.tsv", COLS + list(tax), [dict(x, **tax) for x in rows])
    write_list(d / "lists" / "run_list_default.txt", [f"R{i}" for i in range(1, 6)])
    return d


def test_download_table_mode_defaults_unlimited(proj, capsys):
    assert cli.main(["download", str(proj), "--type", "shallow-wgs", "--dry-run", "--no-log"]) == 0
    assert "不限量" in capsys.readouterr().out
    assert len((proj / "lists" / "run_list_shallow-wgs_all.txt").read_text().split()) == 5


def test_download_explicit_top_limits(proj):
    assert cli.main(["download", str(proj), "--type", "shallow-wgs", "--top", "2", "--dry-run", "--no-log"]) == 0
    assert len((proj / "lists" / "run_list_shallow-wgs_top2.txt").read_text().split()) == 2


def test_select_step_still_default_top3(proj):
    assert cli.main(["select", str(proj), "--type", "shallow-wgs", "--no-log"]) == 0
    assert len((proj / "lists" / "run_list_shallow-wgs_top3.txt").read_text().split()) == 3


def test_network_mode_top_rejected(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "1.txt").write_text("SRR1\n")
    assert cli.main(["download", "1.txt", "--top", "2", "--dry-run", "--no-log"]) == 2
    assert "--max-project-gb" in capsys.readouterr().err


def test_kingfisher_env_alias(tmp_path, monkeypatch):
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(tmp_path / "c.json"))
    assert config.ALIASES["kingfisher_env"] == "conda_env"
    assert configcmd.split_key("kingfisher_env") == ("download", "conda_env")
    assert configcmd.split_key("tools.kingfisher_env") == ("download", "conda_env")
    assert cli.main(["config", "set", "kingfisher_env", "kf"]) == 0
    assert config.load_download()["conda_env"] == "kf"


def _fake_kf_env(base, name="kfenv"):
    b = base / "envs" / name / "bin"
    b.mkdir(parents=True)
    exe = b / "kingfisher"
    exe.write_text("#!/bin/sh\necho kingfisher\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe


def test_env_prefix_falls_back_to_conda_info_base(tmp_path, monkeypatch):
    base = tmp_path / "weird_base"
    exe = _fake_kf_env(base)
    fake = tmp_path / "bin" / "conda"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\necho {base}\n")
    fake.chmod(0o755)
    monkeypatch.setenv("CONDA_EXE", str(fake))
    monkeypatch.undo()          # 取消 conftest 对 conda_info_base 的替换后重设环境
    monkeypatch.setenv("CONDA_EXE", str(fake))
    monkeypatch.setattr(tool_env, "conda_bases", lambda: [])
    tool_env._INFO_BASE.clear()
    try:
        assert tool_env.env_prefix("kfenv") == base / "envs" / "kfenv"
        assert kingfisher.find_kingfisher(None, "kfenv") == str(exe)
    finally:
        tool_env._INFO_BASE.clear()


def test_conda_info_base_failure_is_safe(tmp_path, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("CONDA_EXE", str(tmp_path / "nope"))
    monkeypatch.setenv("PATH", str(tmp_path))
    tool_env._INFO_BASE.clear()
    try:
        assert tool_env.conda_info_base() is None
    finally:
        tool_env._INFO_BASE.clear()


def test_child_env_puts_env_bin_first_and_sets_conda_prefix(tmp_path, monkeypatch):
    exe = _fake_kf_env(tmp_path)
    monkeypatch.setattr(network, "_preflight", lambda: None)
    proxy_env = network.child_env({"PATH": "/usr/bin:/bin", "http_proxy": "http://127.0.0.1:7892", "all_proxy": "socks5://127.0.0.1:1"})
    assert "all_proxy" not in proxy_env
    env = kingfisher.child_env(str(exe))
    assert env["PATH"].split(os.pathsep)[0] == str(exe.parent)
    assert env["CONDA_PREFIX"] == str(exe.parent.parent)


def _ns(**kw):
    return namespace_for(download.add_arguments, "download", **kw)


def test_kingfisher_flag_sets_backend():
    a = _ns(use_kingfisher=True)
    request.resolve_backend_flags(a)
    assert a.backend == "kingfisher"


@pytest.mark.parametrize("kw", [{"backend": "aria2"}, {"source": "aws-http"}, {"downloader": "curl"}])
def test_kingfisher_flag_conflicts(kw):
    with pytest.raises(UsageError):
        request.resolve_backend_flags(_ns(use_kingfisher=True, **kw))


def test_kingfisher_missing_is_error_with_hint(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "/nonexistent")
    (tmp_path / "1.txt").write_text("SRR1\n")
    rc = cli.main(["download", "1.txt", "--kingfisher", "--dry-run", "--no-log"])
    out = capsys.readouterr()
    assert rc != 0 and "config set conda_env" in (out.out + out.err)


def test_doctor_resolution_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(tmp_path / "c.json"))
    assert doctor.resolution_lines()[0] == "默认下载后端: auto [default]"
    exe = _fake_kf_env(tmp_path / "base")
    assert cli.main(["config", "set", "backend", "kingfisher"]) == 0
    assert doctor.resolution_lines()[0] == "默认下载后端: kingfisher [config]"
    lines = doctor.resolution_lines(str(exe.parent.parent))
    text = "\n".join(lines)
    assert "conda_env:" in text and "bin/kingfisher" in text and "可执行" in text


def test_doctor_auto_env_and_single_kingfisher(tmp_path, monkeypatch):
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(tmp_path / "c.json"))
    exe = _fake_kf_env(tmp_path / "base")
    monkeypatch.setattr(doctor.kingfisher, "find_kingfisher", lambda *a, **k: str(exe))
    text = "\n".join(doctor.resolution_lines())
    assert f"自动查找 → {exe.parent.parent.name} ({exe.parent.parent})" in text
