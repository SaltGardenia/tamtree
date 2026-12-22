"""MO11: each namespace's worker registers exactly the work started in it.

Split registration turns a workflow started in the wrong namespace, or an
activity its worker lacks, from "quietly works" into "not registered" at run
time. These tests are the net, read from the code rather than from a list:

- the workflow graph: from each namespace's workflows, every child workflow and
  every `XActivities.method` they reach (through module helpers too) must be
  registered in that namespace, and the two namespaces together must cover
  everything the all-in-one worker registers;
- the call sites: every `XWorkflow.run` started outside the workflow code must
  use the client of the namespace that registers it.
"""

import ast
import re
from pathlib import Path

import pytest
from tamtree_engine import EngineSettings, RuntimeContext
from tamtree_engine.runtime import NAMESPACE_RUNS, NAMESPACE_SYSTEM
from tamtree_engine.temporal import (
    RUNS_ACTIVITIES,
    SYSTEM_ACTIVITIES,
    WORKFLOWS,
    activity_key,
    worker_activities,
    workflows_for,
)
from tamtree_kernel import PluginRegistry

_PACKAGES = Path(__file__).resolve().parents[2]
_WORKFLOW_SOURCES = [
    *sorted((_PACKAGES / "engine/tamtree_engine/workflows").glob("*.py")),
    _PACKAGES / "engine/tamtree_engine/temporal.py",
]


def _graph() -> dict[str, tuple[set[str], set[str]]]:
    """Workflow class -> (activities it reaches, child workflows it starts)."""
    classes: dict[str, ast.ClassDef] = {}
    functions: dict[str, ast.AST] = {}
    for source in _WORKFLOW_SOURCES:
        for statement in ast.parse(source.read_text()).body:
            if isinstance(statement, ast.ClassDef):
                classes[statement.name] = statement
            elif isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
                functions[statement.name] = statement
    graph: dict[str, tuple[set[str], set[str]]] = {}
    for name in (w.__name__ for w in WORKFLOWS):
        activities: set[str] = set()
        children: set[str] = set()
        seen: set[str] = set()
        stack: list[ast.AST] = [classes[name]]
        while stack:
            for node in ast.walk(stack.pop()):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id.endswith("Activities")
                ):
                    activities.add(f"{node.value.id}.{node.attr}")
                if isinstance(node, ast.Name):
                    if node.id in functions and node.id not in seen:
                        seen.add(node.id)
                        stack.append(functions[node.id])
                    elif node.id.endswith("Workflow") and node.id in classes and node.id != name:
                        children.add(node.id)
        graph[name] = (activities, children)
    return graph


_GRAPH = _graph()


@pytest.mark.parametrize("namespace", [NAMESPACE_RUNS, NAMESPACE_SYSTEM])
def test_a_namespace_registers_everything_its_workflows_reach(namespace: str) -> None:
    registered = {w.__name__ for w in workflows_for(namespace)}
    activities = RUNS_ACTIVITIES if namespace == NAMESPACE_RUNS else SYSTEM_ACTIVITIES
    for name in registered:
        reached, children = _GRAPH[name]
        assert children <= registered, f"{name} starts {children - registered} in {namespace}"
        assert reached <= activities, f"{name} calls {reached - activities} in {namespace}"


def test_the_two_namespaces_cover_the_all_in_one_worker() -> None:
    runs = {w.__name__ for w in workflows_for(NAMESPACE_RUNS)}
    system = {w.__name__ for w in workflows_for(NAMESPACE_SYSTEM)}
    assert runs.isdisjoint(system)
    assert runs | system == {w.__name__ for w in WORKFLOWS}
    everything = {
        activity_key(fn)
        for fn in worker_activities(
            RuntimeContext(registry=PluginRegistry(), settings=EngineSettings())
        )
    }
    assert everything == RUNS_ACTIVITIES | SYSTEM_ACTIVITIES


@pytest.mark.parametrize("namespace", [NAMESPACE_RUNS, NAMESPACE_SYSTEM])
def test_a_worker_binds_only_its_namespaces_activities(namespace: str) -> None:
    bound = worker_activities(
        RuntimeContext(registry=PluginRegistry(), settings=EngineSettings()), namespace=namespace
    )
    expected = RUNS_ACTIVITIES if namespace == NAMESPACE_RUNS else SYSTEM_ACTIVITIES
    assert {activity_key(fn) for fn in bound} == expected


def test_an_unknown_namespace_registers_everything() -> None:
    assert workflows_for("default") == WORKFLOWS
    assert workflows_for(None) == WORKFLOWS


# --- the call sites -------------------------------------------------------------

#: Sites whose client is not named `temporal_system`/`deps.temporal` in the lines
#: before the call, with the namespace that client is in.
_KNOWN_CLIENTS = {
    # Every `ensure_*_schedule` takes the api's tamtree-system client.
    "server/tamtree_server/runs/system_schedules.py": NAMESPACE_SYSTEM,
    # The local runner's one in-process worker registers everything.
    "engine/tamtree_engine/local.py": None,
}

_START = re.compile(r"\b([A-Z][A-Za-z]+Workflow)\.run\b")


def _call_sites() -> list[tuple[str, int, str, str | None]]:
    sites: list[tuple[str, int, str, str | None]] = []
    roots = [_PACKAGES / "server/tamtree_server", _PACKAGES / "engine/tamtree_engine"]
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            rel = str(path.relative_to(_PACKAGES))
            if path in _WORKFLOW_SOURCES:
                continue
            lines = path.read_text().splitlines()
            for number, line in enumerate(lines, start=1):
                for match in _START.finditer(line):
                    if rel in _KNOWN_CLIENTS:
                        namespace = _KNOWN_CLIENTS[rel]
                    else:
                        window = "\n".join(lines[max(0, number - 10) : number])
                        namespace = (
                            NAMESPACE_SYSTEM if "temporal_system" in window else NAMESPACE_RUNS
                        )
                    sites.append((rel, number, match.group(1), namespace))
    return sites


def test_the_scan_finds_the_call_sites() -> None:
    """Guards the guard: a regex that stopped matching would pass everything."""
    found = {workflow for _rel, _line, workflow, _ns in _call_sites()}
    assert {"PipelineWorkflow", "KbIngestWorkflow", "PromotionWorkflow"} <= found


@pytest.mark.parametrize(
    ("site", "workflow", "namespace"),
    [(f"{rel}:{line}", workflow, ns) for rel, line, workflow, ns in _call_sites() if ns],
)
def test_each_call_site_starts_its_workflow_where_it_is_registered(
    site: str, workflow: str, namespace: str
) -> None:
    registered = {w.__name__ for w in workflows_for(namespace)}
    assert workflow in registered, f"{site} starts {workflow} in {namespace}"
