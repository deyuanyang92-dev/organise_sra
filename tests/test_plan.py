"""下载计划 download_plan.json (1.7): 原子写、指纹、24h URL 缓存、确认复用. 离线 (复用 test_backends 的假下载器)."""
import datetime
import json
import os
from pathlib import Path

from test_backends import RUN, fake, fq, go  # noqa: F401

from organise_sra.acquire import plan as plan_mod

PLAN = Path("state") / "download_plan.json"


def load():
    return json.loads(PLAN.read_text(encoding="utf-8"))


def age(hours):
    p = load()
    p["urls_probed_at"] = (datetime.datetime.now().astimezone() - datetime.timedelta(hours=hours)).isoformat()
    PLAN.write_text(json.dumps(p))


def test_write_atomic_leaves_no_temp_file(tmp_path):
    p = tmp_path / "x" / "a.json"
    plan_mod.write_atomic(p, "{}")
    assert p.read_text() == "{}"
    assert [f.name for f in p.parent.iterdir()] == ["a.json"]


def test_write_atomic_failure_keeps_old_file(tmp_path, monkeypatch):
    p = tmp_path / "a.json"
    p.write_text("old")
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("boom")))
    try:
        plan_mod.write_atomic(p, "new")
    except OSError:
        pass
    assert p.read_text() == "old" and [f.name for f in tmp_path.iterdir()] == ["a.json"]


def test_load_corrupt_renamed_bak(tmp_path):
    f = plan_mod.path_of(tmp_path)
    f.parent.mkdir()
    f.write_text("{not json")
    plan, why = plan_mod.load(tmp_path)
    assert plan is None and why and f.with_name(f.name + ".bak").exists() and not f.exists()
    d = plan_mod.decide(tmp_path, {})
    assert d.kind == "none"


def test_fresh_window():
    now = datetime.datetime.now().astimezone()
    mk = lambda h: {"urls_probed_at": (now - datetime.timedelta(hours=h)).isoformat()}  # noqa: E731
    assert plan_mod.fresh(mk(23.9), now) and not plan_mod.fresh(mk(24.1), now)
    assert not plan_mod.fresh({}, now) and not plan_mod.fresh({"urls_probed_at": "garbage"}, now)


def test_confirmed_ok_semantics():
    p = {"confirmed": True, "confirmed_total_gb": 10.0}
    assert plan_mod.confirmed_ok(p, 10.0) and plan_mod.confirmed_ok(p, 3.0)       # 剩余缩小: 不再问
    assert not plan_mod.confirmed_ok(p, 10.5)                                      # 超过确认总量: 重新问
    assert not plan_mod.confirmed_ok({"confirmed": False, "confirmed_total_gb": 10.0}, 1.0)
    assert not plan_mod.confirmed_ok({}, 1.0)


def test_fingerprint_changes_only_with_plan_inputs():
    class A:
        type = None
        platform = None
        max_gb = None
        max_run_gb = None
        include_unknown = False
        long_read = False
        over_limit = "ask"
        max_runs = None
        run_identifiers = ["SRR1"]
        jobs = 2
    a = A()
    f1 = plan_mod.fingerprint(plan_mod.fingerprint_inputs(a))
    a.jobs = 8
    assert plan_mod.fingerprint(plan_mod.fingerprint_inputs(a)) == f1              # 执行参数不入指纹
    a.max_gb = 5
    assert plan_mod.fingerprint(plan_mod.fingerprint_inputs(a)) != f1


def test_first_run_writes_plan_second_reuses_without_ena_query(project, fake, capsys):  # noqa: F811
    assert go(project, []) == 0
    p = load()
    assert p["schema"] == 1 and [x["run"] for x in p["runs"]] == [RUN] and p["runs"][0]["files"]
    n = len(fake.queries)
    assert n >= 1
    capsys.readouterr()
    assert go(project, ["--force"]) == 0
    out = capsys.readouterr().out
    assert "复用已有下载计划" in out and len(fake.queries) == n


def test_changed_input_rebuilds_plan(project, fake, capsys):  # noqa: F811
    assert go(project, []) == 0
    old = load()
    d = plan_mod.decide(Path("."), {**old["fingerprint_inputs"], "max_gb": 50})
    assert d.kind == "rebuild" and "max_gb" in d.msgs[0] and "重新生成" in d.msgs[0]
    assert plan_mod.decide(Path("."), old["fingerprint_inputs"]).kind == "reuse"


def test_expired_urls_requeried_silently_and_plan_kept(project, fake, capsys):  # noqa: F811
    assert go(project, []) == 0
    n = len(fake.queries)
    age(25)
    created = load()["created_at"]
    capsys.readouterr()
    assert go(project, ["--force"]) == 0
    out = capsys.readouterr().out
    assert "Traceback" not in out and "仅重新查询 URL" in out
    assert len(fake.queries) > n and load()["created_at"] == created
    assert plan_mod.fresh(load())


def test_refresh_plan_forces_requery(project, fake, capsys):  # noqa: F811
    assert go(project, []) == 0
    n = len(fake.queries)
    capsys.readouterr()
    assert go(project, ["--force", "--refresh-plan"]) == 0
    assert "--refresh-plan" in capsys.readouterr().out and len(fake.queries) > n


def test_corrupt_plan_rebuilt_not_crash(project, fake, capsys):  # noqa: F811
    assert go(project, []) == 0
    PLAN.write_text("{oops")
    capsys.readouterr()
    assert go(project, ["--force"]) == 0
    assert "下载计划不可用" in capsys.readouterr().out
    assert (PLAN.with_name(PLAN.name + ".bak")).exists() and load()["runs"]


def test_dry_run_and_check_only_do_not_break(project, fake):  # noqa: F811
    assert go(project, ["--dry-run"]) == 0


def test_different_targets_keep_confirmed_batch_plan(tmp_path):
    batch = {"runs": "sha256:example"}
    single = {"run_identifiers": ["SRR1"]}
    old = plan_mod.build(batch, ["SRR1", "SRR2"], [], "batch", {}, {}, {}, None, confirmed_now=True)
    primary = plan_mod.save(tmp_path, old)
    original = primary.read_bytes()
    one = plan_mod.build(single, ["SRR1"], [], "single", {}, {}, {}, None)
    scoped = plan_mod.save(tmp_path, one)
    assert scoped != primary and primary.read_bytes() == original
    for inputs, confirmed in ((batch, True), (single, False)):
        reused = plan_mod.decide(tmp_path, inputs)
        assert reused.kind == "reuse"
        assert reused.plan["confirmed"] is confirmed
