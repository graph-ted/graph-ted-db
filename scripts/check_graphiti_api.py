"""Report use of Graphiti outside its documented public modules (REQ-230).

Static analysis only: this script never imports Graphiti or the scanned code.
See scripts/graphiti_api_guard.md for the allowlist, modes and upgrade steps.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = Path(__file__).resolve().with_name("graphiti_api_allowlist.json")
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist"}

# A value is (kind, name). Kinds: obj, str, item-obj, item-str.
Value = tuple[str, str]


def is_graphiti(name: str) -> bool:
    return name == "graphiti_core" or name.startswith("graphiti_core.")


def valid_module_name(name: str) -> bool:
    return is_graphiti(name) and all(part.isidentifier() for part in name.split("."))


def graphiti_objects(values) -> set[str]:
    return {name for kind, name in values if kind == "obj" and is_graphiti(name)}


def strings(values) -> set[str]:
    return {name for kind, name in values if kind == "str"}


def objects(values) -> set[str]:
    return {name for kind, name in values if kind == "obj"}


@dataclass(frozen=True, order=True)
class Finding:
    file: str
    line: int
    category: str
    detail: str
    column: int = 0

    def text(self) -> str:
        return f"{self.file}:{self.line}: [{self.category}] {self.detail}"


FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def flatten(target):
    if isinstance(target, (ast.Tuple, ast.List)):
        for child in target.elts:
            yield from flatten(child)
    elif isinstance(target, ast.Starred):
        yield from flatten(target.value)
    else:
        yield target


class Scanner:
    def __init__(self, config: dict):
        self.allowed = set(config["allowed_modules"])
        self.modules = set(config["known_modules"]) | self.allowed

    def is_module(self, path: str) -> bool:
        return path in self.modules

    def scan_source(self, source: str, filename: str = "<source>") -> list[Finding]:
        try:
            tree = ast.parse(source, filename=filename)
        except (SyntaxError, ValueError) as exc:
            return [Finding(filename, getattr(exc, "lineno", None) or 1, "scan-error",
                                "could not parse Python source")]
        return FileScan(self, tree, filename).run()


class FileScan:
    def __init__(self, scanner: Scanner, tree: ast.AST, filename: str):
        self.s = scanner
        self.tree = tree
        self.filename = filename
        self.owner: dict[ast.AST, ast.AST] = {}
        self.declared: dict[ast.AST, set[str]] = defaultdict(set)
        self.globals: dict[ast.AST, set[str]] = defaultdict(set)
        self.nonlocals: dict[ast.AST, set[str]] = defaultdict(set)
        self.env: dict[tuple[ast.AST, str], set[Value]] = defaultdict(set)
        self.findings: set[Finding] = set()
        self.nodes: list[ast.AST] = []
        self._build(tree, tree)

    def _build(self, node: ast.AST, scope: ast.AST):
        self.owner[node] = scope
        self.nodes.append(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self.declared[scope].add(node.name)
        if isinstance(node, ast.Global):
            self.globals[scope].update(node.names)
        elif isinstance(node, ast.Nonlocal):
            self.nonlocals[scope].update(node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            self.declared[scope].add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name != "*":
                    self.declared[scope].add(a.asname or a.name.split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            self.declared[scope].add(node.name)

        for field, value in ast.iter_fields(node):
            children = value if isinstance(value, list) else [value]
            for child in children:
                if not isinstance(child, ast.AST):
                    continue
                child_scope = scope
                if isinstance(node, (*FUNC_TYPES, ast.ClassDef)) and field == "body":
                    child_scope = node
                if isinstance(node, FUNC_TYPES) and field == "args":
                    self._build_args(child, scope, node)
                    continue
                self._build(child, child_scope)

    def _build_args(self, args: ast.arguments, outer: ast.AST, func: ast.AST):
        self.owner[args] = outer
        for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
            if a is None:
                continue
            self.declared[func].add(a.arg)
            self.owner[a] = func
            if a.annotation is not None:
                self._build(a.annotation, outer)
        for child in [*args.defaults, *[d for d in args.kw_defaults if d is not None]]:
            self._build(child, outer)

    def key(self, node: ast.AST, name: str) -> tuple[ast.AST, str]:
        scope = self.owner.get(node, self.tree)
        first = True
        while True:
            if name in self.globals[scope]:
                return self.tree, name
            if name in self.nonlocals[scope]:
                pass
            elif name in self.declared[scope] and (
                    first or not isinstance(scope, ast.ClassDef)):
                return scope, name
            if scope is self.tree:
                return self.tree, name
            scope = self.owner.get(scope, self.tree)
            first = False

    def bind(self, node: ast.AST, name: str, values) -> bool:
        k = self.key(node, name)
        before = len(self.env[k])
        self.env[k].update(values)
        return len(self.env[k]) != before

    def resolve(self, node) -> set[Value]:
        if node is None:
            return set()
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str) and is_graphiti(node.value):
                return {("str", node.value)}
            return set()
        if isinstance(node, ast.Name):
            k = self.key(node, node.id)
            if self.env.get(k):
                return set(self.env[k])
            if node.id not in self.declared[k[0]] and node.id in {
                    "getattr", "setattr", "delattr", "__import__", "vars", "object",
                    "type", "list", "tuple", "set"}:
                return {("obj", node.id)}
            return set()
        if isinstance(node, ast.Attribute):
            return {("obj", name + "." + node.attr)
                    for name in objects(self.resolve(node.value))}
        if isinstance(node, ast.Subscript):
            if "sys.modules" in objects(self.resolve(node.value)):
                return {("obj", name) for name in strings(self.resolve(node.slice))
                        if valid_module_name(name)}
            return set()
        if isinstance(node, ast.IfExp):
            return self.resolve(node.body) | self.resolve(node.orelse)
        if isinstance(node, ast.BoolOp):
            out: set[Value] = set()
            for v in node.values:
                out |= self.resolve(v)
            return out
        if isinstance(node, ast.NamedExpr):
            return self.resolve(node.value)
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            out = set()
            for e in node.elts:
                if isinstance(e, ast.Starred):
                    out |= {v for v in self.resolve(e.value) if v[0].startswith("item-")}
                else:
                    for kind, name in self.resolve(e):
                        if kind in {"obj", "str"}:
                            out.add(("item-" + kind, name))
            return out
        if isinstance(node, ast.Call):
            return self.resolve_call(node)
        return set()

    @staticmethod
    def arg(node: ast.Call, index: int, *keywords: str):
        if len(node.args) > index:
            return node.args[index]
        for kw in node.keywords:
            if kw.arg in keywords:
                return kw.value
        return None

    @staticmethod
    def call_name(node: ast.Call) -> str:
        if isinstance(node.func, ast.Name):
            return node.func.id
        if isinstance(node.func, ast.Attribute):
            return node.func.attr
        return ""

    def dynamic_imports(self, node: ast.Call) -> set[str]:
        funcs = objects(self.resolve(node.func))
        if funcs & {"importlib.import_module", "importlib.__import__", "__import__",
                    "builtins.__import__", "sys.modules.get"}:
            return {s for s in strings(self.resolve(self.arg(node, 0, "name", "key")))
                    if valid_module_name(s)}
        return set()

    def resolve_call(self, node: ast.Call) -> set[Value]:
        dynamic = self.dynamic_imports(node)
        if dynamic:
            funcs = objects(self.resolve(node.func))
            if (funcs & {"__import__", "builtins.__import__", "importlib.__import__"}
                    and not self.arg(node, 3, "fromlist")):
                return {("obj", "graphiti_core")}
            return {("obj", name) for name in dynamic}
        funcs = objects(self.resolve(node.func))
        if funcs & {"getattr", "builtins.getattr"}:
            target = graphiti_objects(self.resolve(self.arg(node, 0)))
            attr = self.arg(node, 1)
            if isinstance(attr, ast.Constant) and isinstance(attr.value, str):
                return {("obj", name + "." + attr.value) for name in target}
        if funcs & {"list", "tuple", "set"} and node.args:
            return {v for v in self.resolve(node.args[0]) if v[0].startswith("item-")}
        return set()

    def elements(self, node) -> set[Value]:
        return {(kind[5:], name) for kind, name in self.resolve(node)
                if kind.startswith("item-")}

    def import_bindings(self, node):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    yield a.asname, {("obj", a.name)}
                else:
                    root = a.name.split(".")[0]
                    yield root, {("obj", root)}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                if a.name != "*":
                    yield a.asname or a.name, {("obj", node.module + "." + a.name)}

    def assignments(self) -> bool:
        changed = False
        for node in self.nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for name, vals in self.import_bindings(node):
                    changed |= self.bind(node, name, vals)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    changed |= self.assign(target, node.value)
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                changed |= self.assign(node.target, node.value)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                if isinstance(node.target, ast.Name):
                    changed |= self.bind(node.target, node.target.id, self.elements(node.iter))
            elif isinstance(node, ast.If):
                for var in self.selected_modules(node.test):
                    changed |= self.bind(node.test, var, {("obj", "graphiti_core")})
        return changed

    def assign(self, target, value) -> bool:
        if isinstance(target, ast.Name):
            return self.bind(target, target.id, self.resolve(value))
        if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)):
            changed = False
            if len(target.elts) == len(value.elts):
                for t, v in zip(target.elts, value.elts):
                    changed |= self.assign(t, v)
            return changed
        return False

    def selected_modules(self, test) -> set[str]:
        """Find checks such as mod.__name__.startswith('graphiti_core')."""
        found: set[str] = set()
        conditions = test.values if isinstance(test, ast.BoolOp) and isinstance(
            test.op, ast.And) else [test]
        for c in conditions:
            if (isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                    and c.func.attr == "startswith" and c.args):
                arg = c.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                        and is_graphiti(arg.value):
                    found |= self.name_sources(c.func.value, set())
        return found

    def name_sources(self, expr, seen: set[str]) -> set[str]:
        found: set[str] = set()
        if isinstance(expr, ast.Attribute) and expr.attr == "__name__" \
                and isinstance(expr.value, ast.Name):
            found.add(expr.value.id)
        elif isinstance(expr, ast.Call) and self.call_name(expr) == "getattr" \
                and len(expr.args) >= 2 and isinstance(expr.args[0], ast.Name) \
                and isinstance(expr.args[1], ast.Constant) \
                and expr.args[1].value == "__name__":
            found.add(expr.args[0].id)
        elif isinstance(expr, ast.BoolOp):
            for v in expr.values:
                found |= self.name_sources(v, seen)
        elif isinstance(expr, ast.Name) and expr.id not in seen:
            seen.add(expr.id)
            k = self.key(expr, expr.id)
            for n in self.nodes:
                if isinstance(n, ast.Assign):
                    for t in n.targets:
                        if isinstance(t, ast.Name) and self.key(t, t.id) == k:
                            found |= self.name_sources(n.value, seen)
        return found

    def add(self, node, category: str, detail: str):
        self.findings.add(Finding(self.filename, node.lineno, category, detail,
                                  getattr(node, "col_offset", 0)))

    def check_module(self, node, name: str):
        if is_graphiti(name) and name not in self.s.allowed:
            self.add(node, "internal-import", f"{name} is not in the public allowlist")

    def container_base(self, node):
        """Strip subscripts and __dict__/vars() wrappers from a mutated object."""
        while True:
            if isinstance(node, ast.Subscript):
                if "sys.modules" in objects(self.resolve(node.value)):
                    return node
                node = node.value
            elif isinstance(node, ast.Attribute) and node.attr == "__dict__":
                node = node.value
            elif isinstance(node, ast.Call) and objects(self.resolve(node.func)) & {
                    "vars", "builtins.vars"} and node.args:
                node = node.args[0]
            else:
                return node

    def check_write(self, node, target):
        for t in flatten(target):
            if isinstance(t, ast.Attribute):
                base = self.container_base(t.value)
                for name in graphiti_objects(self.resolve(base)):
                    self.add(node, "runtime-patch", f"changes {name}.{t.attr}")
            elif isinstance(t, ast.Subscript):
                if "sys.modules" in objects(self.resolve(t.value)):
                    for name in strings(self.resolve(t.slice)):
                        if is_graphiti(name):
                            self.add(node, "runtime-patch", f"changes sys.modules[{name!r}]")
                    continue
                base = self.container_base(t)
                for name in graphiti_objects(self.resolve(base)):
                    self.add(node, "runtime-patch", f"changes an item in {name}")

    def check_call(self, node: ast.Call):
        for name in self.dynamic_imports(node):
            self.check_module(node, name)
        funcs = objects(self.resolve(node.func))
        short = self.call_name(node)
        first = self.arg(node, 0, "obj", "object", "target", "name")
        first_values = self.resolve(first)
        targets = graphiti_objects(first_values)

        getter = bool(funcs & {"getattr", "builtins.getattr"})
        setter = bool(funcs & {"setattr", "builtins.setattr", "delattr", "builtins.delattr"})
        mocking = any(
            f in {"unittest.mock.patch", "mock.patch"}
            or f.startswith(("unittest.mock.patch.", "mock.patch."))
            for f in funcs
        )
        if isinstance(node.func, ast.Attribute):
            receiver = ast.unparse(node.func.value)
            if short in {"setattr", "delattr"} and (
                    receiver == "monkeypatch" or receiver.endswith("monkeypatch")):
                mocking = True
            if short in {"__setattr__", "__delattr__", "__setitem__", "__delitem__"}:
                if funcs & {"object.__setattr__", "object.__delattr__", "type.__setattr__",
                            "type.__delattr__", "dict.__setitem__", "dict.__delitem__"}:
                    setter = True
                else:
                    base = self.container_base(node.func.value)
                    for name in graphiti_objects(self.resolve(base)):
                        self.add(node, "runtime-patch", f"{short} changes {name}")

        if mocking:
            for name in targets | {s for s in strings(first_values) if is_graphiti(s)}:
                self.add(node, "runtime-patch", f"test or mock patch changes {name}")
            return

        attr = self.arg(node, 1, "name", "attribute")
        attr_text = repr(attr.value) if isinstance(attr, ast.Constant) else (
            ast.unparse(attr) if attr is not None else "?")
        if getter:
            for name in targets:
                if self.s.is_module(name):
                    self.add(node, "reflection", f"getattr on {name}, {attr_text}")
        if setter:
            for name in targets:
                self.add(node, "runtime-patch", f"{short or 'setattr'} on {name}, {attr_text}")

        if isinstance(node.func, ast.Attribute) and short in {
                "append", "extend", "insert", "remove", "pop", "clear", "update",
                "setdefault", "add", "discard", "popitem"}:
            recv = node.func.value
            if isinstance(recv, (ast.Attribute, ast.Subscript, ast.Call)):
                base = self.container_base(recv)
                for name in graphiti_objects(self.resolve(base)):
                    self.add(node, "runtime-patch", f"{short}() changes {ast.unparse(recv)}")

    def run(self) -> list[Finding]:
        for _ in range(20):
            if not self.assignments():
                break

        for node in self.nodes:
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.check_module(node, a.name)
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                if is_graphiti(node.module):
                    for a in node.names:
                        child = node.module + "." + a.name
                        path = child if child in self.s.modules else node.module
                        self.check_module(node, path)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    self.check_write(node, t)
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                if isinstance(node, ast.AugAssign) or node.value is not None:
                    self.check_write(node, node.target)
            elif isinstance(node, ast.Delete):
                for t in node.targets:
                    self.check_write(node, t)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                self.check_write(node, node.target)
            elif isinstance(node, ast.Call):
                self.check_call(node)
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
                if "sys.modules" in objects(self.resolve(node.value)):
                    for name in graphiti_objects(self.resolve(node)):
                        self.check_module(node, name)
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                for name in graphiti_objects(self.resolve(node)):
                    if not self.s.is_module(name) or name in self.s.allowed:
                        continue
                    base_modules = [b for b in graphiti_objects(self.resolve(node.value))
                                    if self.s.is_module(b)]
                    if any(b in self.s.allowed for b in base_modules):
                        self.check_module(node, name)

        return sorted(self.findings)


def load_config(path: Path) -> dict:
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("configuration must be an object")
    if config.get("mode") not in {"report", "enforce"}:
        raise ValueError("configuration mode must be 'report' or 'enforce'")
    allowed = config.get("allowed_modules")
    known = config.get("known_modules")
    if not isinstance(allowed, dict) or "graphiti_core" not in allowed:
        raise ValueError("allowed_modules must be an object containing graphiti_core")
    if not isinstance(known, list) or not all(isinstance(x, str) for x in known):
        raise ValueError("known_modules must be a list of module names")
    if not all(isinstance(x, str) and valid_module_name(x) for x in [*allowed, *known]):
        raise ValueError("configuration contains an invalid Graphiti module name")
    return config


def python_files(root: Path) -> list[Path]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "--others",
             "--exclude-standard", "-z"],
            check=False, capture_output=True,
        )
    except OSError:
        proc = None
    if proc is not None and proc.returncode == 0:
        names = proc.stdout.decode("utf-8", errors="surrogateescape").split("\0")
        return sorted({root / n for n in names
                       if n.endswith((".py", ".pyi")) and (root / n).is_file()})
    found = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for f in fn:
            if f.endswith((".py", ".pyi")):
                found.append(Path(dp) / f)
    return sorted(found)


def scan_repository(root: Path, config: dict) -> tuple[list[Finding], int]:
    scanner = Scanner(config)
    files = python_files(root)
    findings: list[Finding] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        try:
            source = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            findings.append(Finding(rel, 1, "scan-error", "could not read Python source"))
            continue
        findings.extend(scanner.scan_source(source, rel))
    return sorted(findings), len(files)


def is_test(path: str) -> bool:
    parts = Path(path).parts
    return any(p in {"tests", "test"} for p in parts[:-1]) or \
        parts[-1].startswith("test_") or parts[-1] == "conftest.py"


def summary(findings: list[Finding], scanned: int, mode: str, version: str) -> str:
    cats = Counter(f.category for f in findings)
    files = Counter(f.file for f in findings)
    tests = sum(1 for f in findings if is_test(f.file))
    lines = [
        f"Graphiti API guard: {mode} mode; allowlist for graphiti-core {version}.",
        (f"Scanned {scanned} Python files; {len(findings)} findings in {len(files)} files "
         f"({len(findings) - tests} outside tests, {tests} in tests)."),
    ]
    for cat in sorted(cats):
        lines.append(f"  {cat}: {cats[cat]}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root to scan")
    parser.add_argument("--config", type=Path, default=None, help="allowlist JSON file")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--mode", choices=("report", "enforce"), help="override configured mode")
    modes.add_argument("--enforce", action="store_const", dest="mode", const="enforce",
                       help="exit with status 1 when there are findings")
    parser.add_argument("--json", action="store_true", help="print findings as JSON")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    config_path = args.config if args.config is not None else DEFAULT_CONFIG
    try:
        config = load_config(config_path)
        if not root.is_dir():
            raise ValueError("root is not a directory")
    except (OSError, ValueError) as exc:
        print(f"Graphiti API guard configuration error: {exc}", file=sys.stderr)
        return 2

    mode = args.mode or config["mode"]
    findings, scanned = scan_repository(root, config)
    text = summary(findings, scanned, mode, str(config.get("graphiti_core_version", "unknown")))
    if args.json:
        print(json.dumps({"mode": mode, "scanned_files": scanned,
                          "findings": [asdict(f) for f in findings]}, indent=2))
    else:
        for f in findings:
            print(f.text())
        print(text)

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        fence = chr(96) * 3
        with open(step_summary, "a", encoding="utf-8") as out:
            out.write("## Graphiti API guard\n\n" + fence + "text\n" + text + "\n" + fence + "\n\n")
            if findings:
                out.write("| File | Findings |\n|---|---:|\n")
                for file, count in sorted(Counter(f.file for f in findings).items()):
                    safe = file.replace("&", "&amp;").replace("|", "&#124;").replace("\n", " ")
                    safe = safe.replace("<", "&lt;").replace(">", "&gt;")
                    out.write("| <code>" + safe + "</code> | " + str(count) + " |\n")

    return 1 if mode == "enforce" and findings else 0


if __name__ == "__main__":
    sys.exit(main())
