"""Node name check: every node type name is a literal, unique, and agreed on.

A node's type name (`manifest.name`, e.g. `tamtree.http_request`) is stored in
every saved flow that uses it, so it must be readable in the source and belong
to exactly one node. This reads the source with `ast` (nothing is imported) and
fails when, among the node classes in `packages/` and `plugins/` (a class that
subclasses `Node` or `ProgrammaticNode`, or whose `manifest` is a
`NodeManifest`):

- a `manifest.name` is not a string literal in the source;
- two classes declare the same `manifest.name` (the registry would let the
  second silently replace the first);
- a class declares a `name` attribute: the registry keys nodes by
  `manifest.name`, and refuses a node whose `name` differs from it, so a
  second spelling can only drift;
- a method's name is a near miss of a node hook (`execute`, `describe_target`,
  `resume`, `poll`): a misspelled hook is never called, and nothing else
  reports it;
- a class that `tamtree_nodes` exports in `__all__` and whose name ends in
  `Node` is not in `UTILITY_NODES` or `CONNECTOR_NODES`, so it would never be
  registered.

Exceptions go in `scripts/node_names_allow.txt` as `rule:subject  reason`. The
list only shrinks: an entry that no longer matches fails the check.

Run from the repository root: `python3 scripts/check_node_names.py`.
"""

from __future__ import annotations

import ast
import sys
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ROOTS = (Path("packages"), Path("plugins"))
ALLOW_FILE = Path("scripts/node_names_allow.txt")
NODES_INIT = Path("packages/nodes/tamtree_nodes/__init__.py")
CONNECTORS_INIT = Path("packages/nodes/tamtree_nodes/connectors/__init__.py")

HOOKS = ("execute", "describe_target", "resume", "poll")
MANIFEST_BUILDERS = {"NodeManifest", "node_manifest"}
NODE_BASES = {"Node", "ProgrammaticNode"}


@dataclass
class NodeClass:
    path: Path
    line: int
    name: str
    manifest_name: str | None  # None: not a literal
    name_attr: str | None
    methods: list[tuple[str, int]]

    @property
    def where(self) -> str:
        return f"{self.path}:{self.line} {self.name}"


def is_test_path(path: Path) -> bool:
    return "tests" in path.parts or path.name.startswith("test_") or path.name == "conftest.py"


def source_files() -> Iterator[Path]:
    for root in ROOTS:
        for path in sorted(root.rglob("*.py")):
            if ".venv" in path.parts or "node_modules" in path.parts or is_test_path(path):
                continue
            yield path


def call_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def literal_name(call: ast.Call) -> tuple[bool, str | None]:
    """(found, value) for a `name=` keyword or a `{"name": ...}` argument."""
    for keyword in call.keywords:
        if keyword.arg == "name":
            value = keyword.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return True, value.value
            return True, None
    for arg in call.args:
        if isinstance(arg, ast.Dict):
            for key, value in zip(arg.keys, arg.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "name":
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        return True, value.value
                    return True, None
    return False, None


class Module:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        self.functions = {
            node.name: node for node in self.tree.body if isinstance(node, ast.FunctionDef)
        }

    def builds_node_manifest(self, call: ast.Call, depth: int = 0) -> bool:
        name = call_name(call.func)
        if name in MANIFEST_BUILDERS:
            return True
        if name == "model_validate" and call_name(getattr(call.func, "value", call)) == (
            "NodeManifest"
        ):
            return True
        helper = self.functions.get(name or "")
        if helper is None or depth > 2:
            return False
        returns = helper.returns
        if isinstance(returns, ast.Name) and returns.id == "NodeManifest":
            return True
        return any(
            isinstance(node, ast.Call) and self.builds_node_manifest(node, depth + 1)
            for node in ast.walk(helper)
        )

    def manifest_name(self, call: ast.Call, depth: int = 0) -> str | None:
        found, value = literal_name(call)
        if found:
            return value
        helper = self.functions.get(call_name(call.func) or "")
        if helper is None or depth > 2:
            return None
        for node in ast.walk(helper):
            if isinstance(node, ast.Call):
                found, value = literal_name(node)
                if found:
                    return value
        return None

    def node_classes(self) -> Iterator[NodeClass]:
        for cls in ast.walk(self.tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            manifest: ast.expr | None = None
            annotated_node = False
            name_attr: str | None = None
            for stmt in cls.body:
                target, value, annotation = assignment(stmt)
                if target == "manifest":
                    manifest = value
                    annotated_node = annotation is not None and "NodeManifest" in ast.unparse(
                        annotation
                    )
                elif target == "name":
                    name_attr = ast.unparse(value) if value is not None else "<annotation>"
            if manifest is None:
                continue
            is_call = isinstance(manifest, ast.Call)
            subclasses_node = any(call_name(base) in NODE_BASES for base in cls.bases)
            if not (
                annotated_node
                or subclasses_node
                or (is_call and self.builds_node_manifest(manifest))
            ):
                continue
            yield NodeClass(
                path=self.path,
                line=cls.lineno,
                name=cls.name,
                manifest_name=self.manifest_name(manifest) if is_call else None,
                name_attr=name_attr,
                methods=[
                    (stmt.name, stmt.lineno)
                    for stmt in cls.body
                    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
                ],
            )


def assignment(stmt: ast.stmt) -> tuple[str | None, ast.expr | None, ast.expr | None]:
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return stmt.target.id, stmt.value, stmt.annotation
    if (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
    ):
        return stmt.targets[0].id, stmt.value, None
    return None, None, None


def edit_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def near_miss(method: str) -> str | None:
    bare = method.lstrip("_")
    for hook in HOOKS:
        if method != hook and bare != hook and 0 < edit_distance(method, hook) <= 2:
            return hook
    return None


def list_names(path: Path, variable: str) -> set[str]:
    """Class names instantiated in a module-level list literal."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for stmt in tree.body:
        target, value, _ = assignment(stmt)
        if target == variable and isinstance(value, ast.List):
            return {
                call_name(element.func) or ""
                for element in value.elts
                if isinstance(element, ast.Call)
            }
    return set()


def exported(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for stmt in tree.body:
        target, value, _ = assignment(stmt)
        if target == "__all__" and isinstance(value, ast.List | ast.Tuple):
            return [e.value for e in value.elts if isinstance(e, ast.Constant)]
    return []


def findings(nodes: list[NodeClass]) -> dict[str, str]:
    """allow-list key -> message."""
    found: dict[str, str] = {}
    by_name: dict[str, list[NodeClass]] = defaultdict(list)
    for node in nodes:
        if node.manifest_name is None:
            found[f"literal:{node.name}"] = f"{node.where}: manifest.name is not a string literal"
            continue
        by_name[node.manifest_name].append(node)
        if node.name_attr is not None:
            found[f"name-attr:{node.name}"] = (
                f"{node.where}: declares name = {node.name_attr}; remove it, a node's "
                "name is its manifest.name"
            )
        for method, line in node.methods:
            hook = near_miss(method)
            if hook:
                found[f"near-miss:{node.name}.{method}"] = (
                    f"{node.path}:{line} {node.name}.{method} looks like the hook {hook!r}; "
                    "a misspelled hook is never called"
                )
    for manifest_name, owners in by_name.items():
        if len(owners) > 1:
            found[f"duplicate:{manifest_name}"] = f"{manifest_name!r} is declared by " + ", ".join(
                owner.where for owner in owners
            )
    registered = list_names(NODES_INIT, "UTILITY_NODES") | list_names(
        CONNECTORS_INIT, "CONNECTOR_NODES"
    )
    for name in exported(NODES_INIT):
        if name.endswith("Node") and name not in registered:
            found[f"unregistered:{name}"] = (
                f"{NODES_INIT}: {name} is exported but not in UTILITY_NODES or CONNECTOR_NODES"
            )
    return found


def read_allow_list() -> dict[str, str]:
    entries: dict[str, str] = {}
    if ALLOW_FILE.exists():
        for raw in ALLOW_FILE.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                key, _, reason = line.partition(" ")
                entries[key] = reason.strip()
    return entries


def main() -> int:
    nodes = [node for path in source_files() for node in Module(path).node_classes()]
    found = findings(nodes)
    allowed = read_allow_list()
    errors = [message for key, message in sorted(found.items()) if key not in allowed]
    errors += [f"{ALLOW_FILE}: {key} has no reason" for key, why in allowed.items() if not why]
    errors += [
        f"{ALLOW_FILE}: stale entry {key} matches nothing, remove it"
        for key in sorted(set(allowed) - set(found))
    ]
    if errors:
        print("node name check failed:")
        for error in errors:
            print(f"  {error}")
        return 1
    print(f"node name check passed ({len(nodes)} node classes).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
