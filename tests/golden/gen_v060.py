"""Generate the 0.6.0 golden baseline (tests/golden/v060/) -- run ONCE, never regenerate.

Usage:  python3 tests/golden/gen_v060.py <0.6.0 worktree> [--fixtures-only]
        (worktree = git worktree of commit 437165f; this script patches nothing in it)
Dates are pinned in-process by patching organise_sra.<mod>.TODAY (value-bound in 0.6.0).
"""
import argparse
import hashlib
import importlib
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
FIXED_DATE = "2026-01-01"
TAXON = "_test_sra"
BASE = REPO / "tests" / "fixtures"
GOLD_FIX = BASE / "golden"
OUT = HERE / "v060"


def make_fixtures(base_dir):
    """Self-consistent fixtures: 3 runs SRR1-3 in runinfo.csv, sra_pkg.xml copied 3x, taxonomy first TaxId=46593."""
    GOLD_FIX.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(base_dir / "runinfo.csv", GOLD_FIX / "runinfo.csv")
    base = (base_dir / "sra_pkg.xml").read_text(encoding="utf-8")
    m = re.search(r"<EXPERIMENT_PACKAGE>.*?</EXPERIMENT_PACKAGE>", base, re.S)
    pk = m.group(0)
    old = re.search(r'<RUN [^>]*accession="([^"]+)"', pk).group(1)
    body = "".join(pk.replace(old, r) for r in ("SRR1", "SRR2", "SRR3"))
    (GOLD_FIX / "sra_pkg.xml").write_text(base[: m.start()] + body + base[m.end():], encoding="utf-8")
    t = (base_dir / "taxonomy.xml").read_text(encoding="utf-8")
    first = re.findall(r"<TaxId>(\d+)</TaxId>", t)[0]
    (GOLD_FIX / "taxonomy.xml").write_text(t.replace(f"<TaxId>{first}</TaxId>", "<TaxId>46593</TaxId>", 1), encoding="utf-8")


def generate(wt, out):
    sys.path[:0] = [str(wt / "src"), str(wt / "tests")]
    os.environ["ORGANISE_SRA_CACHE"] = tempfile.mkdtemp()
    import conftest  # 0.6.0's conftest: fake_eutils

    import organise_sra
    assert organise_sra.__version__ == "0.6.0", organise_sra.__version__
    xml = (GOLD_FIX / "sra_pkg.xml").read_text(encoding="utf-8")
    tax = (GOLD_FIX / "taxonomy.xml").read_text(encoding="utf-8")
    eu, _ = conftest.fake_eutils([("db=sra", xml), ("db=taxonomy", tax), ("efetch", xml)])
    from organise_sra import annotate, cli, taxonomy
    patches = [mock.patch.object(annotate, "Eutils", lambda *a, **k: eu),
               mock.patch.object(taxonomy, "Eutils", lambda *a, **k: eu)]
    for mod in ("paths", "runinfo", "table", "brief", "dist", "result", "genome"):
        patches.append(mock.patch.object(importlib.import_module(f"organise_sra.{mod}"), "TODAY", FIXED_DATE))
    tmp = Path(tempfile.mkdtemp())
    cwd = os.getcwd()
    os.chdir(tmp)
    try:
        for p in patches:
            p.start()
        rc = cli.main(["all", TAXON, "--runinfo", str(GOLD_FIX / "runinfo.csv")])
    finally:
        mock.patch.stopall()
        os.chdir(cwd)
    assert rc == 0, rc
    src = tmp / f"{TAXON}_sra"
    if out.exists():
        raise SystemExit(f"{out} exists: the baseline is generated once, never regenerated")
    for p in sorted(src.rglob("*")):
        if p.is_file():
            dst = out / p.relative_to(src)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dst)
    files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    print(len(files), "files")
    for f in files:
        print(hashlib.md5((out / f).read_bytes()).hexdigest(), (out / f).stat().st_size, f)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("worktree")
    ap.add_argument("--fixtures-only", action="store_true")
    ap.add_argument("--verify", action="store_true", help="regenerate into a temp dir and compare with tests/golden/v060 (0.6.0 vs itself)")
    a = ap.parse_args()
    wt = Path(a.worktree).resolve()
    make_fixtures(wt / "tests" / "fixtures")
    if a.verify:
        sys.path.insert(0, str(HERE))
        tmp_out = Path(tempfile.mkdtemp()) / "out"
        generate(wt, tmp_out)
        import compare
        d = compare.compare(tmp_out, {}, allow_empty=True)
        print("DIFFS:", len(d))
        for x in d:
            print(" ", x)
        raise SystemExit(1 if d else 0)
    if not a.fixtures_only:
        generate(wt, OUT)
