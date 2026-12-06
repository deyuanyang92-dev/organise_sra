"""架构闸口 (纯 ast, 不 import 被测模块). P1 起: core 层无上行依赖、零第三方、无动态导入、旧路径垫片同一性."""
import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "organise_sra"
PKG = "organise_sra"
SHIMS = {  # 旧路径 -> 新路径 (P6 删除)
    "exceptions": "core.exceptions", "layout": "core.layout", "project": "core.project", "runlog": "core.runlog",
    "progress": "core.progress", "paths": "core.paths", "config": "core.config", "tool_env": "core.tool_env",
    "io.tsv": "core.io.tsv", "io.xlsx": "core.io.xlsx", "io.intable": "core.io.intable",
    "io.sheets": "core.io.sheets", "fetch.procs": "core.procs",
}
DYNAMIC_WHITELIST = {"cli/parser.py"}      # P5 前 command_module 仍用 importlib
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
