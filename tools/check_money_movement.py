"""INV-10 checker: no code path can move money or place trades.

import-linter can only forbid root-level external packages, but the Plaid SDK that we need for
read-only data also contains Transfer, Payment Initiation, Wallet and Auth endpoints. This
checker closes that gap. It fails on any of:

1. a denylisted distribution anywhere in uv.lock (direct or transitive);
2. an import of a denylisted module path (``import``, ``from ... import``, and
   ``importlib.import_module`` / ``__import__`` with a literal string);
3. a reference to a denylisted attribute or function name (e.g. ``client.transfer_create``);
4. a denylisted Plaid product requested via ``Products("...")`` or a ``*products=`` argument;
5. in a module that imports ``plaid``, a money-movement sub-client attribute of the
   Fern-generated client (``client.transfer.create(...)``, ``getattr(client, "wallet")``).

Rule data lives in tools/money_movement_denylist.toml. There is deliberately no inline
suppression comment: exemptions are made by editing that file in a reviewed PR.

Usage: python tools/check_money_movement.py [--root DIR] [PATH ...]
Exit status 0 when clean, 1 when a violation is found.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DENYLIST_PATH = REPO_ROOT / "tools" / "money_movement_denylist.toml"
DEFAULT_SCAN_DIRS = ("backend", "tools")
SKIP_DIRS = frozenset({".venv", "__pycache__", ".git", "node_modules", "build", "dist"})
IMPORT_FUNCS = frozenset({"import_module", "__import__"})


@dataclass(frozen=True)
class Rule:
    pattern: str
    reason: str


@dataclass(frozen=True)
class Denylist:
    distributions: tuple[Rule, ...]
    import_roots: tuple[Rule, ...]
    modules: tuple[Rule, ...]
    names: tuple[Rule, ...]
    plaid_products: tuple[Rule, ...]
    plaid_client_attributes: tuple[Rule, ...] = ()

    @classmethod
    def load(cls, path: Path = DENYLIST_PATH) -> Denylist:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        dists = data.get("distributions", [])
        return cls(
            distributions=tuple(Rule(_normalise(d["name"]), d["reason"]) for d in dists),
            import_roots=tuple(Rule(i, d["reason"]) for d in dists for i in d.get("imports", [])),
            modules=tuple(Rule(m["pattern"], m["reason"]) for m in data.get("modules", [])),
            names=tuple(Rule(n["pattern"], n["reason"]) for n in data.get("names", [])),
            plaid_products=tuple(
                Rule(p["name"], p["reason"]) for p in data.get("plaid_products", [])
            ),
            plaid_client_attributes=tuple(
                Rule(a["name"], a["reason"]) for a in data.get("plaid_client_attributes", [])
            ),
        )


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str
    detail: str
    reason: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: INV-10 [{self.rule}] {self.detail} ({self.reason})"


def _normalise(name: str) -> str:
    """PEP 503 name normalisation, keeping fnmatch wildcards."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _match(value: str, rules: tuple[Rule, ...]) -> Rule | None:
    for rule in rules:
        if fnmatch.fnmatchcase(value, rule.pattern):
            return rule
    return None


def check_lockfile(lock_path: Path, denylist: Denylist) -> list[Violation]:
    if not lock_path.exists():
        return []
    text = lock_path.read_text(encoding="utf-8")
    lock = tomllib.loads(text)
    lines = text.splitlines()
    found: list[Violation] = []
    for package in lock.get("package", []):
        name = _normalise(package["name"])
        rule = _match(name, denylist.distributions)
        if rule is None:
            continue
        line = next(
            (i for i, ln in enumerate(lines, 1) if ln.strip() == f'name = "{package["name"]}"'),
            1,
        )
        found.append(
            Violation(lock_path.name, line, "distribution", f"locked package {name}", rule.reason)
        )
    return found


class _Visitor(ast.NodeVisitor):
    def __init__(self, path: str, denylist: Denylist, *, uses_plaid: bool = False) -> None:
        self.path = path
        self.denylist = denylist
        self.uses_plaid = uses_plaid
        self.found: list[Violation] = []

    def _check_plaid_attribute(self, node: ast.AST, name: str) -> None:
        if not self.uses_plaid:
            return
        rule = _match(name, self.denylist.plaid_client_attributes)
        if rule is not None:
            self._add(node, "plaid-client", f"uses the Plaid {name} sub-client", rule.reason)

    def _add(self, node: ast.AST, rule: str, detail: str, reason: str) -> None:
        self.found.append(Violation(self.path, getattr(node, "lineno", 1), rule, detail, reason))

    def _check_module(self, node: ast.AST, module: str) -> None:
        root = module.split(".", 1)[0]
        root_rule = _match(root, self.denylist.import_roots)
        if root_rule is not None:
            self._add(node, "import", f"imports {module}", root_rule.reason)
            return
        # Check the module and every parent, so `plaid.model.transfer_create_request.X`
        # matches `plaid.model.transfer*` however deep the import goes.
        parts = module.split(".")
        for i in range(len(parts), 0, -1):
            rule = _match(".".join(parts[:i]), self.denylist.modules)
            if rule is not None:
                self._add(node, "module", f"imports {module}", rule.reason)
                return

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._check_module(node, alias.name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and node.level == 0:
            self._check_module(node, node.module)
            for alias in node.names:
                if alias.name != "*":
                    self._check_module(node, f"{node.module}.{alias.name}")
        for alias in node.names:
            self._check_name(node, alias.name)
        self.generic_visit(node)

    def _check_name(self, node: ast.AST, name: str) -> None:
        rule = _match(name, self.denylist.names)
        if rule is not None:
            self._add(node, "name", f"references {name}", rule.reason)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self._check_name(node, node.attr)
        self._check_plaid_attribute(node, node.attr)
        if _callee_name(node.value) == "Products":
            self._check_product(node, node)
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        self._check_name(node, node.id)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._check_name(node, node.name)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._check_name(node, node.name)
        self.generic_visit(node)

    def _check_product(self, node: ast.AST, value: ast.AST) -> None:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            rule = _match(value.value, self.denylist.plaid_products)
            if rule is not None:
                self._add(
                    node, "plaid-product", f'requests Plaid product "{value.value}"', rule.reason
                )
        elif isinstance(value, ast.Call) and _callee_name(value) == "Products" and value.args:
            self._check_product(node, value.args[0])
        elif isinstance(value, ast.Attribute) and _callee_name(value.value) == "Products":
            rule = _match(value.attr.lower(), self.denylist.plaid_products)
            if rule is not None:
                self._add(node, "plaid-product", f"requests Products.{value.attr}", rule.reason)

    def visit_Call(self, node: ast.Call) -> None:
        callee = _callee_name(node.func)
        if callee in IMPORT_FUNCS and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                self._check_module(node, first.value)
        if callee == "Products" and node.args:
            self._check_product(node, node.args[0])
        if callee == "getattr" and len(node.args) >= 2:  # noqa: PLR2004 - getattr(obj, name)
            name = node.args[1]
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                self._check_plaid_attribute(node, name.value)
        for kw in node.keywords:
            if kw.arg and kw.arg.endswith("products"):
                items = (
                    kw.value.elts
                    if isinstance(kw.value, ast.List | ast.Tuple | ast.Set)
                    else [kw.value]
                )
                for item in items:
                    # Products("x") and Products.X items are caught by their own visitors.
                    if isinstance(item, ast.Constant):
                        self._check_product(item, item)
        self.generic_visit(node)


def _callee_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _imports_plaid(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            a.name.split(".", 1)[0] == "plaid" for a in node.names
        ):
            return True
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and (node.module or "").split(".", 1)[0] == "plaid"
        ):
            return True
    return False


def check_source(source: str, path: str, denylist: Denylist) -> list[Violation]:
    tree = ast.parse(source, filename=path)
    visitor = _Visitor(path, denylist, uses_plaid=_imports_plaid(tree))
    visitor.visit(tree)
    return visitor.found


def iter_python_files(paths: list[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_file() and path.suffix == ".py":
            files.append(path)
        elif path.is_dir():
            files.extend(
                p for p in sorted(path.rglob("*.py")) if not SKIP_DIRS.intersection(p.parts)
            )
    return files


def run(root: Path, paths: list[Path] | None = None) -> list[Violation]:
    denylist = Denylist.load()
    targets = paths or [root / d for d in DEFAULT_SCAN_DIRS]
    found = check_lockfile(root / "uv.lock", denylist)
    for file in iter_python_files(targets):
        rel = file.relative_to(root) if file.is_relative_to(root) else file
        found.extend(check_source(file.read_text(encoding="utf-8"), str(rel), denylist))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="INV-10 checker: no code path can move money or place trades."
    )
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args(argv)
    violations = run(args.root.resolve(), [p.resolve() for p in args.paths] or None)
    for v in violations:
        print(v)
    if violations:
        print(
            f"\n{len(violations)} INV-10 violation(s). DollarGuru never moves money or places "
            "trades. To change a rule, edit tools/money_movement_denylist.toml in a reviewed PR.",
            file=sys.stderr,
        )
        return 1
    print("INV-10 check passed: no money-movement code, imports, products or dependencies.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
