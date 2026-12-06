"""架构闸口 (纯 ast, 不 import 被测模块). P1 起: core 层无上行依赖、零第三方、无动态导入、旧路径垫片同一性."""
import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "organise_sra"
PKG = "organise_sra"
SHIMS = {  # 旧路径 -> 新路径 (P6 删除)
    "steps.runinfo": "catalog.runinfo",
    "steps.annotate": "catalog.annotate",
    "steps.taxonomy": "catalog.taxonomy_step",
    "steps.table": "catalog.table",
    "classify": "catalog.classify",
    "typedict": "catalog.typedict",
    "source": "catalog.source",
    "taxa.cache": "taxonomy.cache",
    "taxa.dump": "taxonomy.dump",
    "taxa.lineage": "taxonomy.lineage",
    "taxa.options": "taxonomy.options",
    "wormsmap": "taxonomy.wormsmap",
    "reports.worms": "taxonomy.worms",
    "selection": "curate.selection",
    "contract": "curate.contract",
    "exportruns": "curate.exportruns",
    "clean": "curate.clean",
    "steps.select": "curate.select",
    "reports.brief": "curate.reports.brief",
    "reports.dist": "curate.reports.dist",
    "reports.result": "curate.reports.result",
    "reports.genome": "curate.reports.genome",
    "taxa.command": "curate.taxa.command",
    "taxa.inputs": "curate.taxa.inputs",
    "taxa.table_mode": "curate.taxa.table_mode",
    "exceptions": "core.exceptions", "layout": "core.layout", "project": "core.project", "runlog": "core.runlog",
    "progress": "core.progress", "paths": "core.paths", "config": "core.config", "tool_env": "core.tool_env",
    "io.tsv": "core.io.tsv", "io.xlsx": "core.io.xlsx", "io.intable": "core.io.intable",
    "io.sheets": "core.io.sheets",
}
DYNAMIC_WHITELIST = set()      # P5 起命令注册表静态导入, 全部代码禁用 importlib / __import__
STDLIB = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else None


def py_files():
    return [p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts]


def modname(p):
    parts = list(p.relative_to(SRC.parent).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(p):
    """-> [(绝对模块名, lineno)] 含相对导入解析; 'from . import x' 记 pkg.x."""
    pkg = modname(p) if p.name == "__init__.py" else modname(p).rsplit(".", 1)[0]
    out = []
    for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            out += [(a.name, n.lineno) for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                parts = pkg.split(".")
                parts = parts[:len(parts) - (n.level - 1)]
                base = ".".join(parts + ([n.module] if n.module else []))
            out.append((base, n.lineno))
            out += [(f"{base}.{a.name}", n.lineno) for a in n.names]
    return out


def test_core_has_no_upward_imports():
    bad = []
    for p in py_files():
        if modname(p).startswith(f"{PKG}.core"):
            bad += [f"{p.relative_to(SRC)}:{ln} -> {m}" for m, ln in imports(p)
                    if m.startswith(PKG + ".") and not m.startswith(f"{PKG}.core") and m != PKG]
    assert bad == []


def test_zero_third_party():
    if STDLIB is None:
        return
    bad = []
    for p in py_files():
        for m, ln in imports(p):
            top = m.split(".")[0]
            if top != PKG and top not in STDLIB:
                bad.append(f"{p.relative_to(SRC)}:{ln} -> {m}")
    assert bad == []


def test_no_dynamic_import():
    bad = []
    for p in py_files():
        rel = p.relative_to(SRC).as_posix()
        if rel in DYNAMIC_WHITELIST:
            continue
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Name) and n.id == "__import__":
                bad.append(f"{rel}:{n.lineno}")
            if isinstance(n, ast.Attribute) and n.attr == "import_module":
                bad.append(f"{rel}:{n.lineno}")
            if isinstance(n, (ast.Import, ast.ImportFrom)) and (
                    getattr(n, "module", None) == "importlib" or any(a.name == "importlib" for a in getattr(n, "names", []))):
                bad.append(f"{rel}:{n.lineno}")
    assert bad == []


def test_src_does_not_import_shim_paths():
    old = {f"{PKG}.{k}" for k in SHIMS}
    bad = []
    for p in py_files():
        if p.relative_to(SRC).as_posix() in {f"{k.replace('.', '/')}.py" for k in SHIMS}:
            continue                                         # 垫片文件自己
        bad += [f"{p.relative_to(SRC)}:{ln} -> {m}" for m, ln in imports(p) if m in old]
    assert bad == []


def test_shims_are_same_module_object():
    import importlib
    for old, new in SHIMS.items():
        a = importlib.import_module(f"{PKG}.{old}")
        b = importlib.import_module(f"{PKG}.{new}")
        assert a is b, old


LAYER = {"core": 0, "ncbi": 1, "taxonomy": 2, "catalog": 3, "curate": 4, "acquire": 5, "cli": 6}
TOP_LEVEL_LAYER = {"__main__": 6, "__init__": 0}     # 顶层单文件模块; 旧路径垫片不在此列


def layer_of(mod):
    parts = mod.split(".")
    if parts[0] != PKG or len(parts) < 2:
        return None
    return LAYER.get(parts[1], TOP_LEVEL_LAYER.get(parts[1]))


def shim_files():
    return {SRC / f"{k.replace('.', '/')}.py" for k in SHIMS}


def test_layers_import_only_downward():
    """规则 1: 一层只 import 更低层 (同层允许; 同层环由下一条查). 强制 L0–L5; cli 在 P5 后加."""
    bad = []
    for p in py_files():
        if p in shim_files():
            continue
        me = layer_of(modname(p))
        if me is None or me > 5:
            continue
        for m, ln in imports(p):
            lo = layer_of(m)
            if lo is not None and lo > me:
                bad.append(f"{p.relative_to(SRC)}:{ln} (L{me}) -> {m} (L{lo})")
    assert bad == [], "\n".join(bad)


def _lower_files():
    for p in py_files():
        if p in shim_files():
            continue
        me = layer_of(modname(p))
        if me is not None and me <= 5:
            yield p


def test_no_module_cycles_in_l0_l4():
    """规则 1b: L0–L5 的模块级 import 图无环 (Tarjan SCC)."""
    mods = {modname(p): p for p in _lower_files()}
    g = {}
    for name, p in mods.items():
        deps = set()
        for m, _ in imports(p):
            while m and m not in mods and "." in m:
                m = m.rsplit(".", 1)[0]
            if m in mods and m != name:
                deps.add(m)
        g[name] = deps
    idx, low, stack, on, sccs, n = {}, {}, [], set(), [], [0]

    def strong(v):
        idx[v] = low[v] = n[0]
        n[0] += 1
        stack.append(v)
        on.add(v)
        for w in g[v]:
            if w not in idx:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], idx[w])
        if low[v] == idx[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                sccs.append(sorted(comp))
    for v in g:
        if v not in idx:
            strong(v)
    assert sccs == [], sccs


def test_no_lazy_imports_in_l0_l4():
    """规则 2: L0–L5 不在函数体内 import (导入全部在模块顶部)."""
    bad = []
    for p in _lower_files():
        for fn in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for n in ast.walk(fn):
                    if isinstance(n, (ast.Import, ast.ImportFrom)):
                        bad.append(f"{p.relative_to(SRC)}:{n.lineno}")
    assert sorted(set(bad)) == [], bad


def test_no_noqa_f401_reexports():
    """规则 4: 不靠 noqa F401 做再导出."""
    bad = [f"{p.relative_to(SRC)}:{i}" for p in py_files() if p not in shim_files()
           for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if "noqa" in ln and "F401" in ln]
    assert bad == [], bad


def test_module_size_limits():
    """规则 8: 单文件 ≤450 行 (engine ≤500)."""
    exempt = {}
    bad = []
    for p in py_files():
        rel = p.relative_to(SRC).as_posix()
        limit = exempt.get(rel, 500 if rel == "acquire/engine.py" else 450)
        n = len(p.read_text(encoding="utf-8").splitlines())
        if n > limit:
            bad.append(f"{rel}: {n} > {limit}")
    assert bad == [], bad


def test_sample_cols_contract():
    from organise_sra.catalog.classify import LINEAGE, SAMPLE_COLS
    for c in ("ScientificName", "category_derived", "BioSample", "n_runs", "total_Gb"):
        assert c in SAMPLE_COLS, c
    assert "family" in LINEAGE


def test_package_data_resolves():
    from importlib import resources
    for f in ("rules.json", "typedict.json"):
        assert resources.files("organise_sra.catalog").joinpath(f).is_file(), f


# ---- P4 规则 6 / 7 / 10 / 11 ----
SPAWNERS = {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
URLLIB_OK = {"ncbi/eutils.py", "taxonomy/worms.py", "taxonomy/dump.py", "acquire/sources/ena.py", "acquire/partial.py"}


def test_subprocess_only_via_procs():
    """规则 6: 起子进程只经 core/procs.py (subprocess.PIPE/STDOUT/DEVNULL 常量和异常类可以用)."""
    bad = []
    for p in py_files():
        rel = p.relative_to(SRC).as_posix()
        if rel == "core/procs.py":
            continue
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "subprocess" and n.attr in SPAWNERS:
                bad.append(f"{rel}:{n.lineno} subprocess.{n.attr}")
            if isinstance(n, ast.ImportFrom) and n.module == "subprocess" and any(a.name in SPAWNERS for a in n.names):
                bad.append(f"{rel}:{n.lineno} from subprocess import ...")
    assert bad == [], bad


def test_urllib_request_only_in_allowed_modules():
    """规则 7: urllib.request 只在 ncbi/eutils、taxonomy/worms、taxonomy/dump、acquire/sources/ena、acquire/partial 导入."""
    bad = [f"{p.relative_to(SRC).as_posix()}:{ln}" for p in py_files() for m, ln in imports(p)
           if m.startswith("urllib.request") and p.relative_to(SRC).as_posix() not in URLLIB_OK]
    assert bad == [], bad


def test_backends_registry_and_protocol():
    """规则 10: REGISTRY 恰为 native / kingfisher / iseq; backends/ 下每个后端一个文件, 实现完整协议."""
    import inspect
    sys.path.insert(0, str(SRC.parent))
    from organise_sra.acquire import registry
    from organise_sra.acquire.backends import base
    assert set(registry.REGISTRY) == {"native", "kingfisher", "iseq"}
    for name, be in registry.REGISTRY.items():
        assert be.name == name
        for meth in ("capabilities", "probe", "check", "fetch", "dry_run_cmd"):
            assert callable(getattr(be, meth, None)), f"{name}.{meth}"
        assert isinstance(be.capabilities(), base.Capabilities)
        assert inspect.getmodule(type(be)).__name__.endswith(f"backends.{name}")
    files = {p.stem for p in (SRC / "acquire" / "backends").glob("*.py")} - {"__init__", "base"}
    assert files == set(registry.REGISTRY)


def test_config_choices_match_cli():
    """规则 11 (D9): config 的 source / downloader / backend 取值 = 命令行 choices (后者来自 choose / sources / transports)."""
    sys.path.insert(0, str(SRC.parent))
    from organise_sra.acquire import choose
    from organise_sra.acquire.sources.base import SOURCES
    from organise_sra.core import config
    assert config.SOURCES == ["auto", *[s for s in SOURCES if s != "auto"]] or config.SOURCES == list(SOURCES)
    assert config.DOWNLOADERS == ["auto", *choose.ENGINES]
    assert config.BACKENDS == ["auto", *choose.BACKENDS]


def test_command_registry_is_static_and_has_ten_commands():
    """规则 9: cli/registry.py 的 COMMANDS 恰 10 个命令, 模块全部静态导入; 命令名不含 0.x 旧名."""
    tree = ast.parse((SRC / "cli" / "registry.py").read_text(encoding="utf-8"))
    cmds = next(n.value for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "COMMANDS")
    names = [e.elts[0].value for e in cmds.elts]
    assert names == ["inventory", "select", "report", "download", "fetch", "taxa", "worms", "config", "doctor", "clean"]
    old = {"runinfo", "annotate", "taxonomy", "table", "brief", "dist", "result", "genome", "lineage", "tools"}
    assert not old & set(names)
    assert not any(isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "import_module" for n in ast.walk(tree))
