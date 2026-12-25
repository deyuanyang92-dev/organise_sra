import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from conftest import FIX, TAXON, fake_eutils, load_step


def esearch_json(count, ids=(), webenv="WE", qk="1"):
    return json.dumps({"esearchresult": {"count": str(count), "webenv": webenv, "querykey": qk,
                                         "idlist": list(ids)}})


RUNINFO = (FIX / "runinfo.csv").read_text(encoding="utf-8-sig")


def test_parse_runinfo_quirks():
    from organise_sra.ncbi.parse import parse_runinfo
    rows = parse_runinfo((FIX / "runinfo.csv").read_text(encoding="utf-8"))
    assert [r["Run"] for r in rows] == ["SRR1", "SRR2", "SRR3"]
    assert "Run" in rows[0]                                  # BOM stripped from first header


def test_identity_env_overrides_config(tmp_path, monkeypatch):
    from organise_sra.ncbi.eutils import load_identity
    cfg = tmp_path / "ncbi.json"
    cfg.write_text('{"email": "a@x", "api_key": "K1"}')
    monkeypatch.delenv("NCBI_EMAIL", raising=False)
    monkeypatch.setenv("NCBI_API_KEY", "K2")
    assert load_identity(config=cfg) == ("a@x", "K2")
    assert load_identity("b@y", "K3", config=cfg) == ("b@y", "K3")      # 命令行参数最优先
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(cfg))
    assert load_identity() == ("a@x", "K2")


def test_resolve_taxid_ambiguous():
    from organise_sra.ncbi.eutils import EutilsError, resolve_taxid
    eu, _ = fake_eutils([("esearch", esearch_json(2, ["111", "222"])),
                         ("efetch", "<TaxaSet><Taxon><TaxId>111</TaxId><ScientificName>X</ScientificName>"
                                    "<Lineage>A; B</Lineage></Taxon><Taxon><TaxId>222</TaxId>"
                                    "<ScientificName>X</ScientificName><Lineage>C; D</Lineage></Taxon></TaxaSet>")])
    with pytest.raises(EutilsError) as e:
        resolve_taxid(eu, "X")
    assert "111" in str(e.value) and "222" in str(e.value)


def test_resolve_taxid_numeric_passthrough():
    from organise_sra.ncbi.eutils import resolve_taxid
    eu, t = fake_eutils([])
    assert resolve_taxid(eu, "46593") == "46593"
    assert t.urls == []


def test_error_body_retried_then_fails():
    from organise_sra.ncbi.eutils import EutilsError
    eu, t = fake_eutils([("esearch", "<!DOCTYPE html><html>busy</html>")])
    with pytest.raises(EutilsError):
        eu.esearch("sra", "x")
    assert len(t.urls) == 5


def test_xml_error_body_is_failure():
    from organise_sra.ncbi.eutils import EutilsError
    eu, t = fake_eutils([("efetch", "<eFetchResult><ERROR>Empty result</ERROR></eFetchResult>")])
    with pytest.raises(EutilsError):
        eu.efetch_ids("sra", ["1"])


def run01(argv, rules):
    eu, t = fake_eutils(rules)
    rc = load_step("01_runinfo").main(argv, eutils=eu)
    return rc, t


def manifest(project):
    return json.loads((project / "state" / "manifest.json").read_text(encoding="utf-8"))


def test_step01_taxon_invariant_ok(project):
    rc, _ = run01(["--name", TAXON, "--taxid", "46593"], [("esearch", esearch_json(2)), ("efetch", RUNINFO)])
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 2 and m["runs"] == 3
    assert m["term"] == "txid46593[Organism:exp]"
    tsv = (project / "runinfo.tsv").read_text(encoding="utf-8").splitlines()
    assert len(tsv) == 4 and tsv[0].startswith("Run\t")


def test_step01_invariant_mismatch(project):
    rc, _ = run01(["--name", TAXON, "--taxid", "46593"], [("esearch", esearch_json(3)), ("efetch", RUNINFO)])
    assert rc == 1
    m = manifest(project)
    assert m["ok"] is False and any("Experiment" in p for p in m["problems"])


def test_max_experiments_guard(project):
    rc, t = run01(["--name", TAXON, "--taxid", "1"], [("esearch", esearch_json(300000))])
    assert rc == 2
    assert not any("efetch" in u for u in t.urls)


def test_runs_not_found(project, tmp_path):
    project = Path.cwd()   # 清单模式: -o 缺省为当前目录
    lst = tmp_path / "runs.txt"
    lst.write_text("SRR1\nSRR2\n\nSRR3\nSRR3\nSRR999\n")
    rc, t = run01(["--name", TAXON, "--runs", str(lst)], [("efetch", RUNINFO)])
    assert rc == 0
    assert len(t.urls) == 1 and "id=SRR1%2CSRR2%2CSRR3%2CSRR999" in t.urls[0] and "rettype=runinfo" in t.urls[0]
    nf = (project / "lists" / "runs_not_found.txt").read_text().split()
    assert nf == ["SRR999"]
    assert manifest(project)["not_found"] == 1


def test_runinfo_file_quirks(project):
    rc, t = run01(["--name", TAXON, "--runinfo-file", str(FIX / "runinfo.csv")], [])
    assert rc == 0 and t.urls == []
    m = manifest(project)
    assert m["mode"] == "runinfo" and m["runs"] == 3


def test_long_query_is_posted():
    eu, t = fake_eutils([("esearch", esearch_json(0))])
    eu.esearch("sra", " OR ".join(f"SRR{1000000 + i}[accn]" for i in range(200)))
    assert t.posts[0] is not None and len(t.urls[0]) < 2000
    assert b"SRR1000199" in t.posts[0]


def test_short_query_is_get():
    eu, t = fake_eutils([("esearch", esearch_json(0))])
    eu.esearch("sra", "txid1[Organism:exp]")
    assert t.posts[0] is None and "txid1" in t.urls[0]


def flaky(bad, good, n_bad=1):
    calls = {"n": 0}

    def body(url):
        calls["n"] += 1
        return bad if calls["n"] <= n_bad else good
    return body


def test_empty_json_body_is_retried():
    eu, t = fake_eutils([("esearch", flaky("", esearch_json(7)))])
    assert eu.esearch("sra", "x")["count"] == 7 and len(t.urls) == 2


def test_truncated_xml_is_retried():
    eu, t = fake_eutils([("efetch", flaky("<EXPERIMENT_PACKAGE_SET><EXPERIMENT_PACK", "<EXPERIMENT_PACKAGE_SET/>"))])
    pages = list(eu.efetch_history("sra", "W", "1", 1, retmode="xml"))
    assert pages == ["<EXPERIMENT_PACKAGE_SET/>"] and len(t.urls) == 2


# --- final-review fixes ---

def test_empty_runinfo_page_is_retried():
    eu, t = fake_eutils([("efetch", flaky("", RUNINFO))])
    pages = list(eu.efetch_history("sra", "W", "1", 1, rettype="runinfo", retmode="text"))
    assert pages == [RUNINFO] and len(t.urls) == 2


def test_truncated_runinfo_page_is_retried():
    cut = RUNINFO[:RUNINFO.index("SRR2") + 30]
    eu, t = fake_eutils([("efetch", flaky(cut, RUNINFO))])
    assert list(eu.efetch_history("sra", "W", "1", 1, rettype="runinfo", retmode="text")) == [RUNINFO]


def test_runs_mode_batches_in_parallel(project, tmp_path):
    from organise_sra.catalog.runinfo import ACC_BATCH
    lst = tmp_path / "runs.txt"
    lst.write_text("".join(f"SRR{i}\n" for i in range(1, ACC_BATCH * 2 + 2)))
    rc, t = run01(["--name", TAXON, "--runs", str(lst)], [("efetch", RUNINFO)])
    assert len(t.urls) == 3 and not any("esearch" in u for u in t.urls)
    assert all(len(u) < 1200 for u in t.urls)                     # 直连不超 DIRECT_MAX


def test_runs_case_and_invalid(project, tmp_path):
    project = Path.cwd()   # 清单模式: -o 缺省为当前目录
    lst = tmp_path / "runs.txt"
    lst.write_text("srr1\nSRR2,SRR3\nSRR99\n")
    rc, t = run01(["--name", TAXON, "--runs", str(lst)], [("efetch", RUNINFO)])
    assert rc == 0
    assert (project / "lists" / "runs_not_found.txt").read_text().split() == ["SRR99"]


def test_runinfo_file_without_required_columns(project, tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("Run;LibraryStrategy\nSRR1;WGS\n")
    rc, _ = run01(["--name", TAXON, "--runinfo-file", str(f)], [])
    assert rc == 1


def test_runs_not_found_cleared_in_other_modes(project, tmp_path):
    d = project
    d.mkdir(parents=True)
    (d / "lists").mkdir()
    (d / "lists" / "runs_not_found.txt").write_text("SRR_OLD\n")
    run01(["--name", TAXON, "--runinfo-file", str(FIX / "runinfo.csv")], [])
    assert not (d / "lists" / "runs_not_found.txt").exists()


def test_efetch_history_skips_a_record_the_server_cannot_return():
    def efetch(url):
        q = parse_qs(urlparse(url).query)
        start, n = int(q["retstart"][0]), int(q["retmax"][0])
        return "" if start <= 1 < start + n else RUNINFO

    eu, _ = fake_eutils([("efetch.fcgi", efetch)])
    pages = list(eu.efetch_history("sra", "W", "1", 4, rettype="runinfo", retmode="text", page=2))
    assert pages == [RUNINFO, RUNINFO] and eu.skipped == [("sra", 1)]


def test_fill_missing_refetches_experiments_a_page_dropped_by_uid(project):
    short = "\n".join(RUNINFO.splitlines()[:3]) + "\n"             # SRR1, SRR2 (SRX1)
    missing_row = RUNINFO.split("\n\n")[1]                            # SRR3 (SRX2)

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(2)
        return esearch_json(2, ["11", "22"])

    esum = json.dumps({"result": {"uids": ["11", "22"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'}}})
    rc, _ = run01(["--name", TAXON, "--taxid", "46593"],
                  [("esummary.fcgi", esum), ("id=22", missing_row), ("WebEnv", short),
                   ("esearch.fcgi", esearch_body)])
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 2 and m["runs"] == 3
    assert "SRR3" in (project / "runinfo.tsv").read_text(encoding="utf-8")
    assert not (project / "lists" / "records_skipped.txt").exists()


def test_runinfo_skips_a_record_ncbi_cannot_return(project):
    one_row = "\n".join(RUNINFO.splitlines()[:2]) + "\n"              # SRR1 (SRX1)

    def efetch_body(url):
        if "id=22" in url:
            return ""
        q = parse_qs(urlparse(url).query)
        if "retstart" in q:
            start, n = int(q["retstart"][0]), int(q["retmax"][0])
            if start <= 1 < start + n:
                return ""
        return one_row

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(2)
        return esearch_json(2, ["11", "22"])

    esum = json.dumps({"result": {"uids": ["11", "22"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'}}})
    rc, _ = run01(["--name", TAXON, "--taxid", "46593"],
                  [("esummary.fcgi", esum), ("efetch.fcgi", efetch_body),
                   ("esearch.fcgi", esearch_body)])
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 1 and m["runs"] == 1
    assert any("跳过" in p for p in m["problems"])
    assert (project / "lists" / "records_skipped.txt").read_text(encoding="utf-8").split() == ["1", "22"]


def test_project_expansion_fails_strictly_when_history_skips(project, capsys):
    one_row = "\n".join(RUNINFO.splitlines()[:2]) + "\n"

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if q.get("retmax", [""])[0] != "1":
            return ""
        return one_row if q.get("retstart", ["0"])[0] == "0" else ""

    rc, _ = run01(["--name", TAXON, "-p", "PRJNA1"],
                  [("esearch", esearch_json(2)), ("efetch.fcgi", efetch_body)])
    assert rc == 1
    assert "无法完整返回" in capsys.readouterr().out


def test_efetch_history_raises_when_every_record_fails():
    from organise_sra.ncbi.eutils import EutilsError
    eu, t = fake_eutils([("efetch.fcgi", "")])
    with pytest.raises(EutilsError):
        list(eu.efetch_history("sra", "W", "1", 2, rettype="runinfo", retmode="text"))
    assert t.urls and eu.skipped == []


def test_efetch_history_does_not_bisect_history_session_errors():
    from organise_sra.ncbi.eutils import EutilsError
    bad = "<eFetchResult><ERROR>Unable to obtain query #1</ERROR></eFetchResult>"
    eu, t = fake_eutils([("efetch.fcgi", bad)])
    with pytest.raises(EutilsError, match="Unable to obtain query"):
        list(eu.efetch_history("sra", "W", "1", 500, rettype="runinfo", retmode="text", page=500))
    assert len(t.urls) == eu.retries and eu.skipped == []


def test_stale_uid_snapshot_is_not_used_for_missing_recovery(project):
    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]
    r2 = RUNINFO.splitlines()[2].replace("SRR2,2024-01-01,10,1000000000,400,SRX1", "SRR3,2025-01-01,10,5000000000,2000,SRX2")

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(1)
        return esearch_json(2, ["11", "22"])

    def efetch_body(url):
        if "id=" in url:
            return header + "\n" + r2 + "\n"
        return header + "\n" + r1 + "\n"

    esum = json.dumps({"result": {"uids": ["11", "22"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'}}})
    rc, t = run01(["--name", TAXON, "--taxid", "46593"],
                  [("esummary.fcgi", esum), ("efetch.fcgi", efetch_body),
                   ("esearch.fcgi", esearch_body)])
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 1 and m["esearch_count"] == 1
    assert "SRR1" in (project / "runinfo.tsv").read_text(encoding="utf-8")
    assert "SRR3" not in (project / "runinfo.tsv").read_text(encoding="utf-8")
    assert not any("esummary" in u or "id=22" in u for u in t.urls)


def _partial_run_rules():
    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]
    r2 = RUNINFO.splitlines()[2].replace("SRX1", "SRX2")

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(3)
        return esearch_json(3, ["11", "22", "33"])

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if "id" in q:
            ids = q["id"][0]
            if ids == "22,33":
                return ""
            if ids == "22":
                return header + "\n" + r2 + "\n"
            if ids == "33":
                return ""
            return ""
        if q.get("retmax", [""])[0] == "1":
            start = q.get("retstart", ["0"])[0]
            return (header + "\n" + r1 + "\n") if start == "0" else ""
        return ""

    esum = json.dumps({"result": {"uids": ["11", "22", "33"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'},
                                  "33": {"uid": "33", "expxml": '<Experiment acc="SRX3"/>'}}})
    return [("esummary.fcgi", esum), ("efetch.fcgi", efetch_body), ("esearch.fcgi", esearch_body)]


def test_recovered_uid_is_removed_from_skipped_records(project):
    rc, _ = run01(["--name", TAXON, "--taxid", "46593"], _partial_run_rules())
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 2 and m["partial"] is True
    assert (project / "lists" / "records_skipped.txt").read_text(encoding="utf-8").split() == ["2", "33"]


def test_partial_snapshot_is_not_reused_incrementally(project):
    rules = _partial_run_rules()
    rc1, _ = run01(["--name", TAXON, "--taxid", "46593"], rules)
    assert rc1 == 0 and manifest(project)["incremental"] is False
    rc2, _ = run01(["--name", TAXON, "--taxid", "46593"], rules)
    assert rc2 == 0
    m = manifest(project)
    assert m["ok"] is True and m["incremental"] is False and m["partial"] is True


def test_recovery_retries_uids_omitted_by_a_successful_batch(project):
    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]
    r2 = RUNINFO.splitlines()[2].replace("SRX1", "SRX2")
    r3 = RUNINFO.splitlines()[1].replace("SRR1", "SRR3").replace("SRX1", "SRX3")

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(3)
        return esearch_json(3, ["11", "22", "33"])

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if "id" in q:
            ids = q["id"][0]
            if ids == "22,33":
                return header + "\n" + r2 + "\n"      # valid response that omits 33
            if ids == "22":
                return header + "\n" + r2 + "\n"
            if ids == "33":
                return header + "\n" + r3 + "\n"
            return ""
        if q.get("retmax", [""])[0] == "1":
            start = q.get("retstart", ["0"])[0]
            return (header + "\n" + r1 + "\n") if start == "0" else ""
        return ""

    esum = json.dumps({"result": {"uids": ["11", "22", "33"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'},
                                  "33": {"uid": "33", "expxml": '<Experiment acc="SRX3"/>'}}})
    rc, t = run01(["--name", TAXON, "--taxid", "46593"],
                  [("esummary.fcgi", esum), ("efetch.fcgi", efetch_body),
                   ("esearch.fcgi", esearch_body)])
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 3 and m["runs"] == 3
    assert not m.get("partial")
    assert not (project / "lists" / "records_skipped.txt").exists()
    assert any("id=33" in u for u in t.urls)
    tsv = (project / "runinfo.tsv").read_text(encoding="utf-8")
    assert all(run in tsv for run in ("SRR1", "SRR2", "SRR3"))


def test_efetch_history_propagates_rate_limit_before_bisecting():
    from urllib.error import HTTPError

    from organise_sra.ncbi.eutils import EutilsError

    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]
    r2 = RUNINFO.splitlines()[2]

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if q.get("retstart", ["0"])[0] == "0":
            return header + "\n" + r1 + "\n" + r2 + "\n"
        raise HTTPError(url, 429, "Too Many Requests", {}, None)

    eu, t = fake_eutils([("efetch.fcgi", efetch_body)])
    with pytest.raises(EutilsError, match="429"):
        list(eu.efetch_history("sra", "W", "1", 4, rettype="runinfo", retmode="text", page=2))
    assert len(t.urls) == 1 + eu.retries
    assert eu.skipped == []


def test_efetch_history_recovers_record_local_http_and_read_errors():
    from http.client import IncompleteRead
    from urllib.error import HTTPError

    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]

    for make_error in (lambda url: HTTPError(url, 500, "Internal Server Error", {}, None),
                       lambda url: IncompleteRead(b"partial")):
        def efetch_body(url, make_error=make_error):
            q = parse_qs(urlparse(url).query)
            start, n = int(q.get("retstart", ["0"])[0]), int(q.get("retmax", ["1"])[0])
            if start <= 1 < start + n:
                raise make_error(url)
            return header + "\n" + r1 + "\n"

        eu, t = fake_eutils([("efetch.fcgi", efetch_body)])
        bodies = list(eu.efetch_history("sra", "W", "1", 2, rettype="runinfo", retmode="text", page=2))
        assert len(bodies) == 1 and "SRR1" in bodies[0]
        assert eu.skipped == [("sra", 1)]
        assert len(t.urls) < 20


def test_efetch_history_keeps_remote_disconnected_fatal():
    from http.client import RemoteDisconnected

    from organise_sra.ncbi.eutils import EutilsError

    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        start = int(q.get("retstart", ["0"])[0])
        if start == 0:
            return header + "\n" + r1 + "\n"
        raise RemoteDisconnected("closed without response")

    eu, t = fake_eutils([("efetch.fcgi", efetch_body)])
    with pytest.raises(EutilsError, match="RemoteDisconnected"):
        list(eu.efetch_history("sra", "W", "1", 2, rettype="runinfo", retmode="text", page=1))
    assert eu.skipped == []
    assert len(t.urls) == 1 + eu.retries


def test_fill_missing_keeps_remote_disconnected_fatal():
    from http.client import RemoteDisconnected

    from organise_sra.catalog.runinfo import fill_missing
    from organise_sra.ncbi.eutils import EutilsError
    from organise_sra.ncbi.parse import parse_runinfo

    header = RUNINFO.splitlines()[0]
    rows = parse_runinfo(header + "\n" + RUNINFO.splitlines()[1] + "\n")

    def esummary_body(url):
        raise RemoteDisconnected("closed without response")

    eu, t = fake_eutils([("esummary.fcgi", esummary_body)])
    with pytest.raises(EutilsError, match="RemoteDisconnected"):
        fill_missing(eu, ["11", "22"], rows)
    assert eu.skipped == []


def test_fill_missing_propagates_rate_limit_before_bisecting():
    from urllib.error import HTTPError

    from organise_sra.catalog.runinfo import fill_missing
    from organise_sra.ncbi.eutils import EutilsError
    from organise_sra.ncbi.parse import parse_runinfo

    header = RUNINFO.splitlines()[0]
    rows = parse_runinfo(header + "\n" + RUNINFO.splitlines()[1] + "\n")
    esum = json.dumps({"result": {"uids": ["11", "22"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'}}})

    def efetch_body(url):
        if "id=22" in url:
            raise HTTPError(url, 429, "Too Many Requests", {}, None)
        raise AssertionError(f"unexpected url {url}")

    eu, t = fake_eutils([("esummary.fcgi", esum), ("efetch.fcgi", efetch_body)])
    with pytest.raises(EutilsError, match="429"):
        fill_missing(eu, ["11", "22"], rows)
    assert len([u for u in t.urls if "id=22" in u]) == eu.retries


def test_fill_missing_propagates_json_rate_limit_body_before_bisecting():
    from organise_sra.catalog.runinfo import fill_missing
    from organise_sra.ncbi.eutils import EutilsError, _error_in
    from organise_sra.ncbi.parse import parse_runinfo

    assert "rate limit" in _error_in('{"error":"API rate limit exceeded"}', "runinfo")

    header = RUNINFO.splitlines()[0]
    rows = parse_runinfo(header + "\n" + RUNINFO.splitlines()[1] + "\n")
    esum = json.dumps({"result": {"uids": ["11", "22"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'}}})

    def efetch_body(url):
        if "id=22" in url:
            return '{"error":"API rate limit exceeded"}'
        raise AssertionError(f"unexpected url {url}")

    eu, t = fake_eutils([("esummary.fcgi", esum), ("efetch.fcgi", efetch_body)])
    with pytest.raises(EutilsError, match="rate limit"):
        fill_missing(eu, ["11", "22"], rows)
    assert eu.skipped == []


def test_uid_repair_skipped_when_history_is_complete(project):
    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]
    r2 = RUNINFO.splitlines()[2].replace("SRX1", "SRX3")
    r3 = RUNINFO.splitlines()[1].replace("SRR1", "SRR3").replace("SRX1", "SRX2")

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(2)
        return esearch_json(2, ["11", "22"])

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if "id" in q:
            return header + "\n" + r3 + "\n"
        return header + "\n" + r1 + "\n" + r2 + "\n"

    esum = json.dumps({"result": {"uids": ["11", "22"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'}}})
    rc, t = run01(["--name", TAXON, "--taxid", "46593"],
                  [("esummary.fcgi", esum), ("efetch.fcgi", efetch_body),
                   ("esearch.fcgi", esearch_body)])
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 2 and m["runs"] == 2
    assert not any("esummary" in u or "id=22" in u for u in t.urls)


def test_efetch_history_propagates_transport_error_before_bisecting():
    from urllib.error import URLError

    from organise_sra.ncbi.eutils import EutilsError

    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]
    r2 = RUNINFO.splitlines()[2]

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if q.get("retstart", ["0"])[0] == "0":
            return header + "\n" + r1 + "\n" + r2 + "\n"
        raise URLError("Name or service not known")

    eu, t = fake_eutils([("efetch.fcgi", efetch_body)])
    with pytest.raises(EutilsError, match="URLError"):
        list(eu.efetch_history("sra", "W", "1", 4, rettype="runinfo", retmode="text", page=2))
    assert len(t.urls) == 1 + eu.retries
    assert eu.skipped == []


def test_fill_missing_propagates_transport_error_from_esummary():
    from urllib.error import URLError

    from organise_sra.catalog.runinfo import fill_missing
    from organise_sra.ncbi.eutils import EutilsError
    from organise_sra.ncbi.parse import parse_runinfo

    header = RUNINFO.splitlines()[0]
    rows = parse_runinfo(header + "\n" + RUNINFO.splitlines()[1] + "\n")

    def esummary_body(url):
        raise URLError("proxy unreachable")

    eu, t = fake_eutils([("esummary.fcgi", esummary_body)])
    with pytest.raises(EutilsError, match="URLError"):
        fill_missing(eu, ["11", "22"], rows)
    assert len([u for u in t.urls if "esummary" in u]) == eu.retries


def test_fill_missing_propagates_transport_error_from_efetch():
    from urllib.error import URLError

    from organise_sra.catalog.runinfo import fill_missing
    from organise_sra.ncbi.eutils import EutilsError
    from organise_sra.ncbi.parse import parse_runinfo

    header = RUNINFO.splitlines()[0]
    rows = parse_runinfo(header + "\n" + RUNINFO.splitlines()[1] + "\n")
    esum = json.dumps({"result": {"uids": ["11", "22"],
                                  "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                  "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'}}})

    def efetch_body(url):
        if "id=22" in url:
            raise URLError("Name or service not known")
        raise AssertionError(f"unexpected url {url}")

    eu, t = fake_eutils([("esummary.fcgi", esum), ("efetch.fcgi", efetch_body)])
    with pytest.raises(EutilsError, match="URLError"):
        fill_missing(eu, ["11", "22"], rows)
    assert len([u for u in t.urls if "id=22" in u]) == eu.retries


def test_history_snapshot_uids_drive_missing_repair(project):
    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]
    r33 = r1.replace("SRR1", "SRR3").replace("SRX1", "SRX3")
    r22 = r1.replace("SRR1", "SRR2").replace("SRX1", "SRX2")

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(2)
        return esearch_json(2, ["11", "22"])

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if "id" in q:
            if q["id"][0] == "33":
                return header + "\n" + r33 + "\n"
            if q["id"][0] == "22":
                return header + "\n" + r22 + "\n"
            raise AssertionError(f"unexpected id {q['id'][0]}")
        return header + "\n" + r1 + "\n"          # valid history page omits second record

    def esummary_body(url):
        q = parse_qs(urlparse(url).query)
        if "WebEnv" in q:
            return json.dumps({"result": {"uids": ["11", "33"],
                                          "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                          "33": {"uid": "33", "expxml": '<Experiment acc="SRX3"/>'}}})
        raise AssertionError(f"stale UID snapshot used: {url}")

    rc, t = run01(["--name", TAXON, "--taxid", "46593"],
                  [("esummary.fcgi", esummary_body), ("efetch.fcgi", efetch_body),
                   ("esearch.fcgi", esearch_body)])
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 2 and m["runs"] == 2
    assert not m.get("partial")
    assert any("id=33" in u for u in t.urls)
    assert not any("id=22" in u for u in t.urls)
    tsv = (project / "runinfo.tsv").read_text(encoding="utf-8")
    assert "SRR1" in tsv and "SRR3" in tsv and "SRR2" not in tsv
    assert (project / "state" / "sra_uids.txt").read_text(encoding="utf-8").split() == ["11", "33"]


def test_incomplete_history_snapshot_does_not_apply_uid_repairs(project):
    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]
    r22 = r1.replace("SRR1", "SRR2").replace("SRX1", "SRX2")

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(3)
        return esearch_json(3, ["11", "22", "33"])

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if "id" in q:
            if q["id"][0] == "22":
                return header + "\n" + r22 + "\n"
            raise AssertionError(f"unexpected id {q['id'][0]}")
        if q.get("retstart", ["0"])[0] == "0" and q.get("retmax", ["1"])[0] == "1":
            return header + "\n" + r1 + "\n"        # history position 0 (UID 11) succeeds
        return ""                                      # positions 1 and 2 (22, 33) fail

    def esummary_body(url):
        q = parse_qs(urlparse(url).query)
        if "WebEnv" in q:
            return json.dumps({"result": {"uids": ["11", "22"],     # short of count 3
                                          "11": {"uid": "11", "expxml": '<Experiment acc="SRX1"/>'},
                                          "22": {"uid": "22", "expxml": '<Experiment acc="SRX2"/>'}}})
        raise AssertionError(f"stale UID snapshot used: {url}")

    rc, t = run01(["--name", TAXON, "--taxid", "46593"],
                  [("esummary.fcgi", esummary_body), ("efetch.fcgi", efetch_body),
                   ("esearch.fcgi", esearch_body)])
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 1 and m["partial"] is True
    assert not any("id=" in u for u in t.urls)       # no repair from an incomplete snapshot
    assert (project / "lists" / "records_skipped.txt").read_text(encoding="utf-8") == "1\t\n2\t\n"
    assert "SRR2" not in (project / "runinfo.tsv").read_text(encoding="utf-8")


def test_history_esummary_failure_does_not_map_offsets_to_stale_uids(project):
    from urllib.error import HTTPError

    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(2)
        return esearch_json(2, ["22", "11"])          # stale order, history is [11, 33]

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if "id" in q:
            raise AssertionError("no UID repair should run after ESummary failure")
        if q.get("retstart", ["0"])[0] == "0" and q.get("retmax", ["1"])[0] == "1":
            return header + "\n" + r1 + "\n"        # history position 0 (UID 11) succeeds
        return ""                                      # page and position 1 (UID 33) fail

    def esummary_body(url):
        raise HTTPError(url, 500, "Internal Server Error", {}, None)

    rc, t = run01(["--name", TAXON, "--taxid", "46593"],
                  [("esummary.fcgi", esummary_body), ("efetch.fcgi", efetch_body),
                   ("esearch.fcgi", esearch_body)])
    assert rc == 0
    m = manifest(project)
    assert m["ok"] is True and m["experiments"] == 1 and m["partial"] is True
    skipped = (project / "lists" / "records_skipped.txt").read_text(encoding="utf-8")
    assert skipped == "1\t\n"                         # position 1 skipped, UID unknown
    assert "11" not in skipped                        # UID 11 was fetched, not skipped
    assert (project / "state" / "sra_uids.txt").read_text(encoding="utf-8") == ""


def test_runinfo_propagates_transport_outage_in_esummary(project):
    from urllib.error import URLError

    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]

    def esearch_body(url):
        if "usehistory" in url:
            return esearch_json(2)
        return esearch_json(2, ["11", "22"])

    def efetch_body(url):
        if "id=" in url:
            raise AssertionError("repair should not start after esummary outage")
        return header + "\n" + r1 + "\n"

    def esummary_body(url):
        raise URLError("Name or service not known")

    rc, t = run01(["--name", TAXON, "--taxid", "46593"],
                  [("esummary.fcgi", esummary_body), ("efetch.fcgi", efetch_body),
                   ("esearch.fcgi", esearch_body)])
    assert rc == 1
    assert len([u for u in t.urls if "esummary" in u]) == 5
    assert not any("id=22" in u for u in t.urls)


def test_efetch_history_propagates_503_outage_before_bisecting():
    from urllib.error import HTTPError

    from organise_sra.ncbi.eutils import EutilsError

    header = RUNINFO.splitlines()[0]
    r1 = RUNINFO.splitlines()[1]

    def efetch_body(url):
        q = parse_qs(urlparse(url).query)
        if q.get("retstart", ["0"])[0] == "0":
            return header + "\n" + r1 + "\n"
        raise HTTPError(url, 503, "Service Unavailable", {}, None)

    eu, t = fake_eutils([("efetch.fcgi", efetch_body)])
    with pytest.raises(EutilsError, match="503"):
        list(eu.efetch_history("sra", "W", "1", 4, rettype="runinfo", retmode="text", page=2))
    assert len(t.urls) == 1 + eu.retries
    assert eu.skipped == []


def test_fill_missing_propagates_503_outage_from_esummary():
    from urllib.error import HTTPError

    from organise_sra.catalog.runinfo import fill_missing
    from organise_sra.ncbi.eutils import EutilsError
    from organise_sra.ncbi.parse import parse_runinfo

    header = RUNINFO.splitlines()[0]
    rows = parse_runinfo(header + "\n" + RUNINFO.splitlines()[1] + "\n")

    def esummary_body(url):
        raise HTTPError(url, 503, "Service Unavailable", {}, None)

    eu, t = fake_eutils([("esummary.fcgi", esummary_body)])
    with pytest.raises(EutilsError, match="503"):
        fill_missing(eu, ["11", "22"], rows)
    assert len([u for u in t.urls if "esummary" in u]) == eu.retries


def test_history_esummary_uses_one_based_retstart_for_multiple_pages():
    all_uids = ["11", "22", "33"]

    def esummary_body(url):
        q = parse_qs(urlparse(url).query)
        start, n = int(q["retstart"][0]), int(q["retmax"][0])
        page = all_uids[start - 1:start - 1 + n]
        res = {"uids": page}
        for u in page:
            res[u] = {"uid": u, "expxml": f'<Experiment acc="SRX{u[-1]}"/>'}
        return json.dumps({"result": res})

    eu, t = fake_eutils([("esummary.fcgi", esummary_body)])
    uids, exp = eu.sra_history_experiments("W", "1", 3, batch=2)
    assert uids == all_uids
    assert exp == {"11": "SRX1", "22": "SRX2", "33": "SRX3"}
    starts = [int(parse_qs(urlparse(u).query)["retstart"][0])
              for u in t.urls if "esummary.fcgi" in u]
    assert sorted(starts) == [1, 3]


def test_scope_all_skipped_warning_survives_summary_line_cap(project, capsys):
    rc, _ = run01(["--name", TAXON, "--taxon", "Polynoidae", "--taxid", "46593", "--scope", "all"], _partial_run_rules())
    out = capsys.readouterr().out
    assert rc == 0
    assert "scope=all:" in out
    assert "警告:" in out and "跳过" in out
