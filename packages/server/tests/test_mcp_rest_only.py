"""MP3: `/v1/mcp` reaches the core only through REST (MP2's guard).

Every MCP tool is one `/v1` request through the app's full stack. These tests
read the source of `tamtree_server/mcp/` and fail on anything that would let a
tool reach past it again: a database, object store or workflow engine import,
an authorization or key-lookup import, or a `/v1` handler function imported to
be called directly. From the API modules, `mcp/` may import pydantic models
(tool inputs and outputs), nothing else.
"""

import ast
import importlib
from pathlib import Path

import pytest
import tamtree_server.mcp
from pydantic import BaseModel

MCP_DIR = Path(tamtree_server.mcp.__file__).parent
SOURCES = sorted(MCP_DIR.rglob("*.py"))

#: Never imported from `mcp/`: what a tool would need to work around REST.
FORBIDDEN_PREFIXES = (
    "sqlalchemy",
    "asyncpg",
    "temporalio",
    "tamtree_engine",
    "tamtree_server.db",
    "tamtree_server.platform.deps",
    "tamtree_server.auth.session",
    "tamtree_server.auth.authz",
    "tamtree_server.authz_tables",  # covered by the old "tamtree_server.auth" prefix
    "tamtree_server.audit.writer",
    "tamtree_server.runs.run_admission",
    "tamtree_server.models.budget_gate",
    "tamtree_server.runs.concurrency",
    "tamtree_server.platform.ratelimit",
    "tamtree_server.auth.key_scopes",
)

#: API modules whose pydantic models describe a tool's input and output.
MODEL_MODULES = frozenset(
    {
        "tamtree_server.v1.api",
        "tamtree_server.v1.authoring",
        "tamtree_server.flows.studio",
        "tamtree_server.flows.drafts_api",
        "tamtree_server.auth.keys_api",
    }
)

#: The only other core names `mcp/` uses, each for the transport alone.
ALLOWED = {
    ("tamtree_server.auth.key_gate", "MCP_INNER"),  # marks the mount's own `/v1` requests
    ("tamtree_server.platform.settings", "current_settings"),  # the Origin check
    ("tamtree_server.workspaces.application", "extension_mcp_tools"),  # an extension's descriptors
}


def _imports(path: Path) -> list[tuple[str, str | None, int]]:
    """(module, name or None for `import x`, line) for every import in `path`."""
    found: list[tuple[str, str | None, int]] = []
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            found.extend((alias.name, None, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.extend((node.module, alias.name, node.lineno) for alias in node.names)
    return found


def test_the_mcp_package_has_sources() -> None:
    names = {path.name for path in SOURCES}
    assert {"server.py", "registry.py", "flows.py", "runs.py"} <= names


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(MCP_DIR)))
def test_mcp_imports_nothing_that_reaches_past_rest(path: Path) -> None:
    offenders: list[str] = []
    for module, name, line in _imports(path):
        where = f"{path.relative_to(MCP_DIR)}:{line}"
        if module.startswith(FORBIDDEN_PREFIXES):
            offenders.append(f"{where}: imports {module}")
            continue
        if not module.startswith("tamtree_server") or module.startswith("tamtree_server.mcp"):
            continue
        if (module, name) in ALLOWED:
            continue
        if module in MODEL_MODULES and name is not None:
            value = getattr(importlib.import_module(module), name)
            if isinstance(value, type) and issubclass(value, BaseModel):
                continue
            offenders.append(f"{where}: imports {module}.{name}, which is not a model")
            continue
        offenders.append(f"{where}: imports {module}{'.' + name if name else ''}")
    assert not offenders, "\n".join(offenders)


def test_every_tool_is_a_v1_request() -> None:
    """A tool's route is a `/v1` route and its function returns parameters,
    not a coroutine: nothing a tool does runs outside the request."""
    from tamtree_server.mcp.registry import all_tools

    for tool in all_tools().values():
        method, path = tool.route
        assert path.startswith("/v1/") and not path.startswith("/v1/mcp"), tool.name
        assert method in {"GET", "POST", "PUT", "PATCH", "DELETE"}, tool.name
        assert not _is_coroutine_function(tool.params), tool.name


def _is_coroutine_function(fn: object) -> bool:
    import inspect

    return inspect.iscoroutinefunction(fn)
