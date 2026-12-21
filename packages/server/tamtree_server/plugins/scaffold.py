"""Project scaffolds emitted by `tamtree new`.

`new tool --mcp` renders a standalone MCP-server project. MCP is Tamtree's
official custom-tool path on Cloud
(https://docs.tamtree.io/developer-guide/package/what-runs-where/): the
developer's code runs as its own process — a workspace binds the server as a `requires.mcp`
slot (v2) and never runs the code in-process. Rendering is pure (a path→
content map) so it is trivially testable; the CLI writes the map to disk.

Templates use `__NAME__` (the distribution name) and `__PKG__` (the importable
package name) placeholders rather than `str.format`, so the literal braces in
`launch.json` and Python set/dict literals need no escaping.
"""

from __future__ import annotations

import re

__all__ = [
    "ScaffoldError",
    "render_mcp_tool_scaffold",
    "render_python_crew_scaffold",
    "slug_to_package",
    "validate_name",
]


class ScaffoldError(Exception):
    """The requested scaffold name is not usable as a project/package name."""


_NAME = re.compile(r"^[a-z][a-z0-9-]*[a-z0-9]$")


def slug_to_package(name: str) -> str:
    """`orders-mcp` -> `orders_mcp` (the importable package name)."""
    return name.replace("-", "_")


def validate_name(name: str) -> None:
    """Refuse a name that is not usable as both a project and a package name."""
    if not _NAME.match(name):
        raise ScaffoldError(
            f"{name!r} is not a valid project name — use lowercase letters, digits, "
            "and hyphens (e.g. 'orders-mcp')"
        )


def _fill(template: str, *, name: str, pkg: str) -> str:
    return template.replace("__NAME__", name).replace("__PKG__", pkg)


def render_mcp_tool_scaffold(name: str) -> dict[str, str]:
    """Return {relative path: file content} for an MCP-server project."""
    validate_name(name)
    pkg = slug_to_package(name)

    def fill(template: str) -> str:
        return _fill(template, name=name, pkg=pkg)

    return {
        "pyproject.toml": fill(_PYPROJECT),
        "README.md": fill(_README),
        f"src/{pkg}/__init__.py": '"""An MCP server exposing custom tools to Tamtree."""\n',
        f"src/{pkg}/tools.py": _TOOLS,
        f"src/{pkg}/server.py": fill(_SERVER),
        "tests/__init__.py": "",
        "tests/test_tools.py": fill(_TEST_TOOLS),
        "tests/test_server.py": fill(_TEST_SERVER),
        ".vscode/launch.json": fill(_LAUNCH),
        ".gitignore": ".venv/\n__pycache__/\ndist/\n*.egg-info/\n",
    }


def render_python_crew_scaffold(name: str) -> dict[str, str]:
    """Return {relative path: file content} for a code-first crew project.

    The layout is a CrewAI-style Python package plus a `tamtree.yaml` manifest and
    a pre-compiled `dist/`. `tamtree compile` re-emits `dist/flows/<name>.yaml`
    byte-identically (guardrail 4) — the shipped `dist/` here is exactly what a
    fresh compile produces, so `tamtree compile && git diff --exit-code dist/`
    passes on the untouched scaffold. `tamtree push --dir dist` deploys only the
    compiled YAML through the normal draft→gate→publish path.

    If you change the schema the compiler emits, regenerate the `_DIST_FLOW`
    constant below from `to_yaml(Crew(...).agent("assistant", name="assistant"),
    managed_by="code")` — the round-trip test in the server suite guards this.
    """
    validate_name(name)
    pkg = slug_to_package(name)

    def fill(template: str) -> str:
        return _fill(template, name=name, pkg=pkg)

    return {
        "pyproject.toml": fill(_CREW_PYPROJECT),
        "README.md": fill(_CREW_README),
        "tamtree.yaml": fill(_TAMTREE_YAML),
        f"src/{pkg}/__init__.py": '"""A code-first Tamtree crew."""\n',
        f"src/{pkg}/crew.py": fill(_CREW_PY),
        f"dist/flows/{name}.yaml": fill(_DIST_FLOW),
        "tests/test_crew.py": fill(_CREW_TEST),
        ".gitignore": ".venv/\n__pycache__/\n*.egg-info/\n",
    }


_PYPROJECT = """\
[project]
name = "__NAME__"
version = "0.1.0"
description = "An MCP server exposing custom tools to Tamtree."
requires-python = ">=3.11"
# MCP is the only runtime dependency — the server speaks the protocol Tamtree
# binds to. Add your tool's own dependencies here.
dependencies = ["mcp>=1.0"]

[project.scripts]
__NAME__ = "__PKG__.server:main"

[dependency-groups]
dev = ["pytest>=8", "anyio>=4"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/__PKG__"]
"""


_TOOLS = '''\
"""The tools this MCP server exposes.

Keep the logic here as ordinary typed functions — pure, unit-testable, and
debuggable with a plain breakpoint. `server.py` is only a thin MCP adapter over
them, so you never have to run the protocol to test your tool.
"""

from dataclasses import dataclass


@dataclass
class Greeting:
    message: str


def greet(name: str, *, excited: bool = False) -> Greeting:
    """Return a friendly greeting for `name`. Replace this with your real tool."""
    punctuation = "!" if excited else "."
    return Greeting(message=f"Hello, {name}{punctuation}")
'''


_SERVER = '''\
"""An MCP server exposing this project's tools over stdio.

Run it locally under the debugger with the bundled `.vscode/launch.json` (F5),
or from the terminal with `__NAME__` (the console script). Register it in a
Tamtree workspace and bind it to a template's `requires.mcp` slot.
"""

from mcp.server.fastmcp import FastMCP

from __PKG__.tools import greet

mcp = FastMCP("__NAME__")


@mcp.tool()
def greet_tool(name: str, excited: bool = False) -> str:
    """Greet someone by name."""
    return greet(name, excited=excited).message


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
'''


_TEST_TOOLS = """\
from __PKG__.tools import greet


def test_greet_plain() -> None:
    assert greet("Ada").message == "Hello, Ada."


def test_greet_excited() -> None:
    assert greet("Ada", excited=True).message == "Hello, Ada!"
"""


_TEST_SERVER = '''\
"""The server starts and lists its tool over stdio (the real MCP handshake)."""

import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_server_lists_tool_over_stdio() -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "__PKG__.server"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
    assert "greet_tool" in {tool.name for tool in tools.tools}
'''


_LAUNCH = """\
{
  "version": "0.2.0",
  "configurations": [
    {
      "name": "Debug __NAME__ (MCP server)",
      "type": "debugpy",
      "request": "launch",
      "module": "__PKG__.server",
      "console": "integratedTerminal",
      "env": { "PYTHONPATH": "${workspaceFolder}/src" },
      "justMyCode": false
    }
  ]
}
"""


_README = """\
# __NAME__

A standalone [MCP](https://modelcontextprotocol.io) server exposing custom tools
to Tamtree. Your code runs as its own process — Tamtree binds this server as a
`requires.mcp` slot and never runs your code in-process (see
`https://docs.tamtree.io/developer-guide/package/what-runs-where/`).

## Develop

```sh
uv sync
uv run pytest            # tool logic + a real stdio handshake
uv run __NAME__          # start the server on stdio
```

Press **F5** in VS Code to run the server under the debugger.

## Add a tool

1. Write a typed function in `src/__PKG__/tools.py`.
2. Register it with `@mcp.tool()` in `src/__PKG__/server.py`.
3. Test it directly in `tests/test_tools.py`.
"""


# --- code-first crew project (`tamtree new crew --python`) ---------------------

_CREW_PYPROJECT = """\
[project]
name = "__NAME__"
version = "0.1.0"
description = "A code-first Tamtree crew."
requires-python = ">=3.12"
# Author-time only: this compiles to canonical resource YAML — it is never
# imported by a running Tamtree service.
dependencies = ["tamtree-authoring"]

[dependency-groups]
# The skeleton test skips until it is present.
dev = ["pytest>=8"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/__PKG__"]
"""


_TAMTREE_YAML = """\
# A code-first Tamtree project. `tamtree compile` imports each build
# target's entrypoint, compiles the returned Pipeline/Crew builder to canonical
# resource YAML, and writes it under dist/ in Git-sync layout. Deploy only the
# compiled artifacts with `tamtree push --dir dist`.
name: __NAME__
src: src
dist: dist
build:
  - name: __NAME__
    entrypoint: __PKG__.crew:build
"""


_CREW_PY = '''\
"""The __NAME__ crew, authored in typed Python.

`build()` returns a `Crew` builder; `tamtree compile` turns it into the same
canonical FlowDefinition the studio canvas saves — validated by the same single
validation function, never a parallel format or a runtime. Edit the agents and
wiring here, then `tamtree compile` to refresh dist/.
"""

from tamtree_authoring import Crew


def build() -> Crew:
    crew = Crew("__NAME__")
    # The lead agent references a standalone Agent by id — create one named
    # "assistant" in your workspace (studio or `tamtree push`), or rename here.
    crew.agent("assistant", name="assistant")
    return crew
'''


_CREW_TEST = '''\
"""Skeleton crew test.

Fills in against `tamtree-testkit`: a `run_flow` fixture + a scripted
`fake_model` let you assert the crew's behavior with no live models. Until testkit
is installed, this skips rather than failing the suite.
"""

import pytest

pytest.importorskip("tamtree_testkit")


def test_crew_runs() -> None:
    from tamtree_testkit import fake_model, run_flow  # noqa: F401

    # result = run_flow("dist/flows/__NAME__.yaml", model=fake_model([...]))
    # assert result.ok
    pytest.skip("write me once tamtree-testkit lands")
'''


# Exactly what `to_yaml(Crew(...).agent("assistant", name="assistant"))` emits —
# see the regeneration note in `render_python_crew_scaffold`.
_DIST_FLOW = """\
apiVersion: tamtree.dev/v1
kind: Flow
metadata:
  name: __NAME__
  managed_by: code
spec:
  api_version: tamtree.dev/v1
  flow_type: crew
  nodes:
  - id: assistant
    type: tamtree.agent
    type_version: 1
    params:
      agent_id: assistant
    position:
    - 0.0
    - 0.0
    settings:
      retry_on_fail: false
      max_retries: 3
      on_error: stop
      timeout_s: null
    credentials: {}
    note: null
  connections: []
  nodes_in_order:
  - assistant
  pinned_data: {}
  settings:
    error_flow_id: null
    test_data_sources: {}
  variables: []
"""


_CREW_README = """\
# __NAME__

A code-first Tamtree crew. Author agents and wiring in typed Python under
`src/__PKG__/`, then compile to canonical resource YAML — the same artifact the
studio canvas produces, validated the same way.

## Develop

```sh
uv sync
tamtree compile                 # (re)generate dist/flows/*.yaml from your code
git diff --exit-code dist/      # compilation is deterministic — this stays clean
tamtree push --dir dist         # deploy the compiled YAML as drafts
```

`tamtree compile` is local-only: no Tamtree service runs your Python — only the
compiled YAML in `dist/` ever crosses the API (see
`https://docs.tamtree.io/developer-guide/package/what-runs-where/`).
The repo is the source of truth for this crew; edits go through code, not the
canvas.

## Layout

- `src/__PKG__/crew.py` — `build()` returns the `Crew` builder.
- `tamtree.yaml` — build targets (entrypoint → compiled flow name).
- `dist/` — compiled YAML (committed, determinism-gated).
- `tests/` — testkit tests.
"""
