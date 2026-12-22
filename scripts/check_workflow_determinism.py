"""Workflow determinism check: workflow code makes no non-deterministic call.

Temporal replays workflow code against its recorded history, so the code must
make the same decisions every time it runs. Reading the clock, drawing a random
number, making a uuid, sleeping on the host or touching the network or disk
gives a different answer on replay, and the run fails at replay time, which may
be days after the change shipped. Temporal's sandbox catches some of these only
when the code runs; this catches them in `make lint`, from the source.

A workflow module is any module with a `@workflow.defn` class, plus the helper
modules in `HELPER_MODULES` (code moved out of a workflow class that still runs
inside it). In those modules every call below is an error, except inside a
class or function that is an activity (it has an `@activity.defn`), because
activities run outside the replay.

Use `workflow.now()`, `workflow.uuid4()`, `workflow.random()` and
`workflow.sleep()` instead, and do I/O in an activity.

Run from the repository root: `python3 scripts/check_workflow_determinism.py`.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOTS = (Path("packages"), Path("plugins"))

# Modules that hold workflow code but no `@workflow.defn` class of their own.
HELPER_MODULES: tuple[Path, ...] = (Path("packages/engine/tamtree_engine/workflows/_shared.py"),)

# Fully qualified calls that give a different answer on replay.
FORBIDDEN_CALLS = {
    "datetime.datetime.now": "workflow.now()",
    "datetime.datetime.utcnow": "workflow.now()",
    "datetime.datetime.today": "workflow.now()",
    "datetime.date.today": "workflow.now().date()",
    "time.time": "workflow.now()",
    "time.time_ns": "workflow.now()",
    "time.monotonic": "workflow.now()",
    "time.monotonic_ns": "workflow.now()",
    "time.perf_counter": "workflow.now()",
    "time.sleep": "workflow.sleep()",
    "asyncio.sleep": "workflow.sleep()",
    "uuid.uuid1": "workflow.uuid4()",
    "uuid.uuid4": "workflow.uuid4()",
    "os.getenv": "an activity, or a workflow input",
    "open": "an activity",
    "input": "an activity",
}

# Any call into these modules is non-deterministic or does I/O.
FORBIDDEN_MODULES = {
    "random": "workflow.random()",
    "secrets": "workflow.random() or an activity",
    "socket": "an activity",
    "subprocess": "an activity",
}

# Attribute reads that differ between hosts.
FORBIDDEN_ATTRIBUTES = {"os.environ": "an activity, or a workflow input"}


def is_test_path(path: Path) -> bool:
    return "tests" in path.parts or path.name.startswith("test_") or path.name == "conftest.py"


def decorator_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for decorator in getattr(node, "decorator_list", []):
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        names.add(ast.unparse(target))
    return names


def is_activity(node: ast.AST) -> bool:
    if "activity.defn" in decorator_names(node):
        return True
    if isinstance(node, ast.ClassDef):
        return any(
            "activity.defn" in decorator_names(child)
            for child in node.body
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
        )
    return False


def has_workflow_class(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ClassDef) and "workflow.defn" in decorator_names(node)
        for node in ast.walk(tree)
    )


def workflow_modules() -> Iterator[tuple[Path, ast.Module]]:
    helpers = set(HELPER_MODULES)
    for root in ROOTS:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            if "node_modules" in path.parts or ".venv" in path.parts or is_test_path(path):
                continue
            source = path.read_text(encoding="utf-8")
            if "workflow" not in source and path not in helpers:
                continue
            tree = ast.parse(source, filename=str(path))
            if path in helpers or has_workflow_class(tree):
                yield path, tree


def import_names(tree: ast.Module) -> dict[str, str]:
    """Local name -> fully qualified name, from every import in the module."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = alias.name
                else:
                    top = alias.name.split(".")[0]
                    names[top] = top
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def qualify(node: ast.expr, names: dict[str, str]) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    head = names.get(node.id, node.id)
    return ".".join([head, *reversed(parts)])


def problem(qualified: str, *, call: bool) -> str | None:
    if call:
        if qualified in FORBIDDEN_CALLS:
            return FORBIDDEN_CALLS[qualified]
        module = qualified.split(".")[0]
        if module in FORBIDDEN_MODULES and "." in qualified:
            return FORBIDDEN_MODULES[module]
    return FORBIDDEN_ATTRIBUTES.get(qualified)


def check(path: Path, tree: ast.Module) -> list[str]:
    names = import_names(tree)
    errors: list[str] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if is_activity(child):
                continue
            if isinstance(child, ast.Call):
                qualified = qualify(child.func, names)
                fix = qualified and problem(qualified, call=True)
                if qualified and fix:
                    errors.append(
                        f"{path}:{child.lineno}: {qualified}() in workflow code; use {fix}"
                    )
            elif isinstance(child, ast.Attribute) and isinstance(child.ctx, ast.Load):
                qualified = qualify(child, names)
                fix = qualified and problem(qualified, call=False)
                if qualified and fix:
                    errors.append(f"{path}:{child.lineno}: {qualified} in workflow code; use {fix}")
            visit(child)

    visit(tree)
    return errors


def main() -> int:
    errors: list[str] = []
    found = 0
    seen: set[Path] = set()
    for path, tree in workflow_modules():
        found += 1
        seen.add(path)
        errors.extend(check(path, tree))
    for helper in HELPER_MODULES:
        if helper not in seen:
            errors.append(f"HELPER_MODULES lists {helper}, which does not exist")
    if errors:
        print("workflow determinism check failed: workflow code would differ on replay.")
        for error in errors:
            print(f"  {error}")
        return 1
    print(f"workflow determinism check passed ({found} workflow modules).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
