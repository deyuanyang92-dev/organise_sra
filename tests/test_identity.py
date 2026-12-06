"""NCBI 身份 (email / api_key): 优先级、config set/get/show、doctor、ORGANISE_SRA_CONFIG 冲突回归 (离线)."""
import json
import os
import stat

import pytest

from organise_sra.acquire import doctor
from organise_sra.cli.main import main
from organise_sra.core import config
from organise_sra.ncbi import eutils

KEY = "abcdef0123456789abcdefSECRETTAIL"


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".config" / "organise_sra").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(eutils.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(home / ".config" / "organise_sra" / "config.json"))
    for k in ("NCBI_EMAIL", "NCBI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    return home


def cmd(capsys, *argv):
    rc = main(["config", *argv])
    o = capsys.readouterr()
    return rc, o.out + o.err


def test_priority_matrix(env, monkeypatch):
    legacy = env / ".config" / "organise_sra" / "ncbi.json"
    legacy.write_text(json.dumps({"email": "old@x.org", "api_key": "OLDKEY"}))
    assert eutils.load_identity() == ("old@x.org", "OLDKEY")                       # 旧 ncbi.json 兜底
    config.save({"ncbi": {"email": "cfg@x.org"}})
    assert eutils.load_identity() == ("cfg@x.org", "OLDKEY")                       # config.json 覆盖 email, key 仍用旧文件
    monkeypatch.setenv("NCBI_EMAIL", "env@x.org")
    monkeypatch.setenv("NCBI_API_KEY", "ENVKEY")
    assert eutils.load_identity() == ("env@x.org", "ENVKEY")                       # 环境变量 > config.json
    assert eutils.load_identity("cli@x.org", "CLIKEY") == ("cli@x.org", "CLIKEY")  # 命令行最高
    assert eutils.identity_sources()["email"][1] == "环境变量 NCBI_EMAIL"


def test_organise_sra_config_pointing_to_config_json_keeps_identity(env, tmp_path, monkeypatch):
    """回归: ORGANISE_SRA_CONFIG 指向真正的 config.json 时, 身份不再丢失."""
    p = tmp_path / "elsewhere" / "config.json"
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(p))
    config.save({"ncbi": {"email": "me@x.org", "api_key": "K1"}})
    assert eutils.load_identity() == ("me@x.org", "K1")


def test_legacy_top_level_keys_in_config_file(env):
    p = config.path()
    p.write_text(json.dumps({"email": "top@x.org", "api_key": "TOPKEY"}))
    assert config.read()["ncbi"] == {"email": "top@x.org", "api_key": "TOPKEY"}
    assert eutils.load_identity() == ("top@x.org", "TOPKEY")


def test_set_get_show_mask_and_permissions(env, capsys):
    assert cmd(capsys, "set", "ncbi.email", "me@example.org")[0] == 0
    rc, out = cmd(capsys, "set", "api_key", KEY)                                  # ncbi. 前缀可省
    assert rc == 0 and KEY not in out and "abcd****TAIL" in out
    assert stat.S_IMODE(os.stat(config.path()).st_mode) == 0o600
    rc, out = cmd(capsys, "get", "ncbi.api_key")
    assert rc == 0 and KEY not in out and "abcd****TAIL" in out
    assert KEY in cmd(capsys, "get", "ncbi.api_key", "--reveal")[1]
    assert "me@example.org" in cmd(capsys, "get", "email")[1]
    rc, out = cmd(capsys, "show")
    assert "me@example.org" in out and KEY not in out and "API key: 已设" in out
    rc, out = cmd(capsys, "unset", "ncbi.api_key")
    assert rc == 0 and cmd(capsys, "get", "ncbi.api_key")[0] == 1
    rc, out = cmd(capsys, "show")
    assert "API key: 未设" in out


def test_short_key_fully_masked(env):
    assert eutils.mask_key("short") == "****" and eutils.mask_key("") == ""


def test_set_rejects_bad_values(env, capsys):
    for args in (("ncbi.email", "not-an-email"), ("ncbi.api_key", "has space"), ("ncbi.nope", "x")):
        assert cmd(capsys, "set", *args)[0] == 2
    assert not config.path().exists()


def test_doctor_shows_email_masked_key_and_source(env, monkeypatch):
    monkeypatch.setenv("NCBI_API_KEY", KEY)
    text = "\n".join(doctor.config_lines())
    assert "未配置" in text and "邮箱" in text and KEY not in text and "abcd****TAIL" in text
    config.save({"ncbi": {"email": "me@example.org"}})
    text = "\n".join(doctor.config_lines())
    assert "me@example.org" in text and "环境变量 NCBI_API_KEY" in text and "提示: 未配置邮箱" not in text


def test_config_without_ncbi_section_not_written(env):
    config.save({"download": {"jobs": 2}})
    assert "ncbi" not in json.loads(config.path().read_text())
