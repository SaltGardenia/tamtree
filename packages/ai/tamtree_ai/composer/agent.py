"""Composer (wave 1): the agentic workflow-editing chat behind the flow editor.

One user message = one short-lived turn on the worker. The agent mutates an
in-memory working copy of the flow (`ComposerDraft`) through a small tool set;
every applied mutation streams as a `flow_edit`, and the turn ends with
`composer_done` carrying the whole definition, which the client applies to its
canvas draft as a **single undo step**. Nothing here writes a flow row — the
server never persists on the Composer's behalf.

`ComposerDraft` is the invariant that makes that safe: an op whose result would
be structurally invalid is **rejected** with the exact reason handed back to the
model, so every intermediate definition — and therefore
`composer_done.definition` — parses and passes `tamtree_engine.graph.
validate_flow`'s structural rules. `packages/ai` may not import the engine
(rule 1), so those rules are re-implemented here against sdk types and
pinned to the real validator by a parity test (`packages/server/tests/
test_composer_parity.py`, where the engine is importable).

Deliberately **not** blocking, because they are legitimate mid-build states the
user resolves in the editor: an unresolved credential slot, a missing required
param, a `load_options_method` dropdown left blank, and crew topology (no lead
yet, a second lead, a dead step). Those surface as advisory *open items* on
`composer_done` instead.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel
from tamtree_kernel import Connection, FlowDefinition, FlowSettings, NodeInstance, NodeSettings
from tamtree_plugin_sdk import NodeManifest, ParamField, PortSpec

__all__ = [
    "CODE_NODE_TYPE",
    "CodeSafetyFinding",
    "ComposerDraft",
    "OpResult",
    "check_code",
    "scan_code_safety",
]

# Port types that sequence execution; the compatibility matrix below mirrors
# `tamtree_engine.graph` exactly (main/error interop, `ai_*` like-to-like).
_DATA_PORT_TYPES = frozenset({"main", "error"})

#: The code node whose `code` param the static gate lints (phase 1). Its own
#: package is a plugin, so the *type name* is the contract, not an import.
CODE_NODE_TYPE = "tamtree.code"
#: Public alongside the type name for the same reason: the runner reads both to
#: decide whether an op just wrote a body worth scanning.
LANGUAGE_PARAM = "language"
CODE_PARAM = "code"
#: Names the sandbox binds before running a code node's body
#: (`tamtree_nodes.code`: `scope = {"items": ..., "inputs": ...}`). Without
#: them every generated body would trip an undefined-name diagnostic.
_CODE_SCOPE_NAMES = ("items", "inputs")

#: Auto-layout (deterministic, never model-supplied).
_LAYOUT_DX = 220.0
_LAYOUT_DY = 90.0
_LAYOUT_ORIGIN = (120.0, 200.0)

_MAX_PARAM_ECHO = 200  # per-value cap when rendering the flow for the prompt


class OpResult(BaseModel):
    """One tool call's outcome, rendered back to the model verbatim.

    `ok=False` means the working copy is untouched and `issues` says exactly
    why — the model self-corrects from these strings, so they name the node,
    the param or the port at fault. `ok=True` with issues means the op landed
    and the issues are advisories the user will see as open items.
    """

    ok: bool
    node_id: str | None = None
    issues: list[str] = []
    state_line: str = ""


class _CycleError(Exception):
    """A candidate mutation would close a cycle through data ports."""

    def __init__(self, nodes: list[str]) -> None:
        self.nodes = nodes
        super().__init__(f"cycle through main ports involving nodes {sorted(nodes)}")


# -- static code gate -------------------------------------------------------


def check_code(code: str) -> tuple[list[str], list[str]]:
    """Lint one code-node body: `(blocking, advisory)` diagnostics.

    Two steps, in order: `ast.parse` (a `SyntaxError` is blocking — the step
    could not even be compiled), then pyflakes for name resolution. Undefined
    names and import errors are blocking because they fail at run time with an
    error the user cannot act on from the canvas; unused imports/variables are
    advisory noise, reported but not a reason to refuse the edit.

    The pyflakes pass runs over a prelude that binds the sandbox's own
    `items`/`inputs` names, with line numbers shifted back so every diagnostic
    points at the user's line.
    """
    try:
        ast.parse(code)
    except SyntaxError as error:
        line = error.lineno or 1
        return [f"python syntax error at line {line}: {error.msg}"], []

    from pyflakes.checker import Checker

    prelude = "\n".join(f"{name} = None" for name in _CODE_SCOPE_NAMES)
    offset = len(_CODE_SCOPE_NAMES)
    try:
        tree = ast.parse(f"{prelude}\n{code}")
    except SyntaxError:  # pragma: no cover - the parse above already succeeded
        return [], []

    blocking: list[str] = []
    advisory: list[str] = []
    for message in Checker(tree, filename="code").messages:
        text = message.message % message.message_args
        located = f"line {max(1, message.lineno - offset)}: {text}"
        if isinstance(message, _ADVISORY_PYFLAKES):
            advisory.append(located)
        else:
            blocking.append(located)
    return blocking, advisory


def _advisory_pyflakes_types() -> tuple[type, ...]:
    """Diagnostics that are style, not breakage. Everything else pyflakes
    reports (undefined names, star-import usage, duplicate arguments, `return`
    outside a function) means the body will not run as written."""
    from pyflakes import messages

    names = (
        "UnusedImport",
        "UnusedVariable",
        "UnusedAnnotation",
        "UnusedIndirectAssignment",
        "RedefinedWhileUnused",
        "ImportShadowedByLoopVar",
        "IsLiteral",
        "FStringMissingPlaceholders",
    )
    return tuple(found for name in names if (found := getattr(messages, name, None)) is not None)


_ADVISORY_PYFLAKES = _advisory_pyflakes_types()


# -- destructive-code guardrail ---------------------------------------------


class CodeSafetyFinding(BaseModel):
    """One risky pattern found in a generated code body.

    **Warn, never block.** The user asked for this step; the Composer's job is
    to make the risk visible, not to overrule them. Each finding becomes a
     `guardrail` event (so the chat renders it with the badge every other
    guardrail already uses) and an open item on `composer_done`.
    """

    category: str
    #: The construct as written, e.g. `shutil.rmtree` — quoted back to the user.
    symbol: str
    line: int
    #: Plain-language, node-prefixed by the caller: "deletes files (…)".
    message: str


#: Dotted callables that delete, replace or truncate whatever they are pointed
#: at. `open(..., "w")` is handled separately — the mode makes the difference.
_DESTRUCTIVE_FS_CALLS = {
    "shutil.rmtree": "deletes a directory tree",
    "shutil.move": "moves files",
    "os.remove": "deletes a file",
    "os.unlink": "deletes a file",
    "os.rmdir": "deletes a directory",
    "os.removedirs": "deletes directories",
    "os.truncate": "truncates a file",
    "os.rename": "renames a file",
    "os.replace": "replaces a file",
}
#: Methods that delete, whatever they are called on. `pathlib.Path` is the
#: motivating case (`Path(p).unlink()`), and the receiver is rarely a name this
#: scan can resolve — so match on the method, and accept that a `.unlink()` on
#: something else is a false positive. A warning that is occasionally redundant
#: is much cheaper here than a deletion nobody was told about.
_DESTRUCTIVE_FS_METHODS = {
    "unlink": "deletes a file",
    "rmdir": "deletes a directory",
    "rmtree": "deletes a directory tree",
    "write_text": "overwrites a file",
    "write_bytes": "overwrites a file",
}
_SHELL_EXEC_PREFIXES = ("subprocess.",)
_SHELL_EXEC_CALLS = {
    "os.system": "runs a shell command",
    "os.popen": "runs a shell command",
}
#: `os.exec*` / `os.spawn*` — a family, matched by prefix.
_SHELL_EXEC_OS_PREFIXES = ("os.exec", "os.spawn", "os.fork", "os.posix_spawn")
_DYNAMIC_EXEC_CALLS = {
    "eval": "evaluates code built at run time",
    "exec": "executes code built at run time",
    "compile": "compiles code built at run time",
    "__import__": "imports a module chosen at run time",
}
_ENV_ACCESS_NAMES = {
    "os.environ": "reads environment variables",
    "os.getenv": "reads environment variables",
    "os.environb": "reads environment variables",
}
#: Modules whose mere import means the step intends to talk to the network. The
#: sandbox refuses egress unless the node's `network` param allows it, so this
#: is a "your code will fail closed / you are about to widen egress" notice.
_NETWORK_ROOTS = frozenset(
    {"socket", "requests", "httpx", "aiohttp", "ftplib", "smtplib", "telnetlib"}
)
#: Packages where only some submodules reach out. `urllib.parse` is pure string
#: work and among the most common imports generated code has, and `http` alone
#: is usually `HTTPStatus` — warning on those would tell the user to enable
#: internet access for code that never touches it, which is exactly how a
#: warning system teaches people to ignore it.
_NETWORK_SUBMODULES = ("urllib.request", "urllib.error", "http.client", "http.server")


def _is_network_module(module: str) -> bool:
    return module.split(".")[0] in _NETWORK_ROOTS or module.startswith(_NETWORK_SUBMODULES)


_WRITE_MODES = ("w", "a", "x", "+")


def _dotted(node: ast.AST) -> str | None:
    """`ast.Attribute`/`ast.Name` chain → `a.b.c`, or None if it is not one."""
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    return ".".join(reversed(parts))


class _SafetyVisitor(ast.NodeVisitor):
    """AST walk collecting risky constructs.

    Import aliases are resolved (`from shutil import rmtree as nuke` →
    `shutil.rmtree`) because a generated body that imports a name directly is
    the common shape, and a scan that only understood `module.attr` would miss
    exactly the code most worth flagging.
    """

    def __init__(self) -> None:
        self.findings: list[CodeSafetyFinding] = []
        #: local name → the dotted path it actually refers to.
        self._aliases: dict[str, str] = {}

    def _add(self, category: str, symbol: str, line: int, message: str) -> None:
        # One finding per (category, symbol): a loop calling `os.remove` ten
        # times is one thing to tell the user about, not ten.
        if any(f.category == category and f.symbol == symbol for f in self.findings):
            return
        self.findings.append(
            CodeSafetyFinding(category=category, symbol=symbol, line=line, message=message)
        )

    def _resolve(self, dotted: str) -> str:
        head, _, rest = dotted.partition(".")
        target = self._aliases.get(head)
        if target is None:
            return dotted
        return f"{target}.{rest}" if rest else target

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._aliases[alias.asname or alias.name.split(".")[0]] = alias.name
            self._flag_network_module(alias.name, node.lineno)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        for alias in node.names:
            qualified = f"{module}.{alias.name}".lstrip(".")
            self._aliases[alias.asname or alias.name] = qualified
            # `from urllib import request` names the submodule here, not in
            # `module` — so each imported name gets the same test.
            self._flag_network_module(qualified, node.lineno)
        self._flag_network_module(module, node.lineno)
        self.generic_visit(node)

    def _flag_network_module(self, module: str, line: int) -> None:
        if not _is_network_module(module):
            return
        root = module.split(".")[0]
        self._add(
            "network",
            root,
            line,
            f"reaches the network (`{root}`) — the step needs internet access turned on",
        )

    def visit_Attribute(self, node: ast.Attribute) -> None:
        dotted = _dotted(node)
        if dotted is not None:
            resolved = self._resolve(dotted)
            if (reason := _ENV_ACCESS_NAMES.get(resolved)) is not None:
                self._add("env_access", resolved, node.lineno, reason)
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        resolved = self._resolve(node.id)
        if (reason := _ENV_ACCESS_NAMES.get(resolved)) is not None:
            self._add("env_access", resolved, node.lineno, reason)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        dotted = _dotted(node.func)
        resolved = self._resolve(dotted) if dotted is not None else None
        if resolved is not None:
            self._visit_dotted_call(node, resolved)
        # The method rule is the fallback for a receiver this scan cannot name
        # (`Path(p).unlink()`, `p.unlink()`). Skipped when the dotted form was
        # already recognised, so `shutil.rmtree` is one finding, not two.
        if isinstance(node.func, ast.Attribute) and resolved not in _DESTRUCTIVE_FS_CALLS:
            method = node.func.attr
            if (reason := _DESTRUCTIVE_FS_METHODS.get(method)) is not None:
                self._add("destructive_fs", f".{method}()", node.lineno, reason)
        self.generic_visit(node)

    def _visit_dotted_call(self, node: ast.Call, resolved: str) -> None:
        if (reason := _DESTRUCTIVE_FS_CALLS.get(resolved)) is not None:
            self._add("destructive_fs", resolved, node.lineno, reason)
        if (reason := _SHELL_EXEC_CALLS.get(resolved)) is not None:
            self._add("shell_exec", resolved, node.lineno, reason)
        elif resolved.startswith(_SHELL_EXEC_PREFIXES) or resolved.startswith(
            _SHELL_EXEC_OS_PREFIXES
        ):
            self._add("shell_exec", resolved, node.lineno, "starts another process")
        if (reason := _DYNAMIC_EXEC_CALLS.get(resolved)) is not None:
            self._add("dynamic_exec", resolved, node.lineno, reason)
        self._flag_network_module(resolved, node.lineno)
        if resolved == "open":
            self._flag_open(node)

    def _flag_open(self, node: ast.Call) -> None:
        """`open(path, "w")` on a path that is not relative to the step's own
        scratch directory. A relative path is where the sandbox confines writes
        anyway, so flagging it would warn about the normal case."""
        mode = None
        if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
            mode = node.args[1].value
        for keyword in node.keywords:
            if keyword.arg == "mode" and isinstance(keyword.value, ast.Constant):
                mode = keyword.value.value
        if not isinstance(mode, str) or not any(flag in mode for flag in _WRITE_MODES):
            return
        target = node.args[0] if node.args else None
        # Only a literal path can be judged; anything computed is left alone
        # rather than guessed at (warn-not-block means precision matters more
        # than recall — a noisy scan gets ignored).
        if not isinstance(target, ast.Constant) or not isinstance(target.value, str):
            return
        path = target.value
        if not (path.startswith("/") or path.startswith("~") or path.startswith("..")):
            return
        self._add(
            "destructive_fs",
            f'open("{path}", "{mode}")',
            node.lineno,
            "writes outside the step's own directory",
        )


def scan_code_safety(code: str) -> list[CodeSafetyFinding]:
    """Flag risky constructs in one Python code body — warn, never block.

    Un-parseable code yields nothing: `check_code` has already blocked the op
    with the syntax error, so there is no body to warn about yet. JavaScript is
    not scanned in wave 1; a JS body lands with an open item saying so.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    visitor = _SafetyVisitor()
    visitor.visit(tree)
    return sorted(visitor.findings, key=lambda finding: (finding.line, finding.category))


# -- helpers ----------------------------------------------------------------


def _port(specs: list[PortSpec], name: str) -> PortSpec | None:
    return next((spec for spec in specs if spec.name == name), None)


def _ports_compatible(from_spec: PortSpec, to_spec: PortSpec) -> bool:
    """The `tamtree_engine.graph._check_connection` matrix: a data port feeds
    any `main` input; an `ai_*` port only connects to its own type."""
    if from_spec.type in _DATA_PORT_TYPES or to_spec.type in _DATA_PORT_TYPES:
        return from_spec.type in _DATA_PORT_TYPES and to_spec.type == "main"
    return from_spec.type == to_spec.type


def _param_visible(param: ParamField, params: Mapping[str, Any]) -> bool:
    """Whether a param applies given the current values (`display_options`).

    A hidden param is not "missing" — asking the model to fill the Slack
    channel of an HTTP-mode node would be noise, so hidden required params are
    left out of the open items.
    """
    rules = param.display_options or {}
    for other, allowed in (rules.get("show") or {}).items():
        if params.get(other) not in allowed:
            return False
    for other, blocked in (rules.get("hide") or {}).items():
        if params.get(other) in blocked:
            return False
    return True


def _member_agent_issues(lead: NodeInstance) -> list[str]:
    """A member with neither a listed agent nor a `new_agent` record —
    Publish refuses it (`check_crew_agents`)."""
    members = lead.params.get("members")
    return [
        f"{lead.id}: member {member.get('name') or index + 1!r} needs an agent"
        " — set agent_id to a listed agent, or write new_agent"
        for index, member in enumerate(members if isinstance(members, list) else [])
        if isinstance(member, dict)
        and _is_blank(member.get("agent_id"))
        and _is_blank(member.get("new_agent"))
    ]


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _truncate(value: Any, limit: int) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[: limit - 1] + "…"
    return value


class ComposerDraft:
    """An always-valid, in-memory working copy of a `FlowDefinition`.

    Construction never mutates the caller's snapshot (the definition is deep
    copied), and every mutator returns an `OpResult` instead of raising, so a
    rejected op is a message back to the model rather than a failed turn.
    """

    def __init__(self, definition: FlowDefinition, manifests: Mapping[str, NodeManifest]) -> None:
        self._definition = definition.model_copy(deep=True)
        self._manifests = manifests
        self._ops = 0

    # -- state ---------------------------------------------------------------

    @property
    def definition(self) -> FlowDefinition:
        """The current working copy — structurally valid after every op."""
        return self._definition

    @property
    def changed(self) -> bool:
        """Whether any op has been applied (drives `composer_done.status`)."""
        return self._ops > 0

    @property
    def flow_type(self) -> str:
        return self._definition.flow_type

    def node(self, node_id: str) -> NodeInstance | None:
        return next((node for node in self._definition.nodes if node.id == node_id), None)

    def manifest_of(self, node_id: str) -> NodeManifest | None:
        node = self.node(node_id)
        return self._manifests.get(node.type) if node else None

    def state_line(self) -> str:
        nodes = len(self._definition.nodes)
        connections = len(self._definition.connections)
        line = f"flow: {nodes} nodes, {connections} connections"
        open_items = self.advisory_issues()
        if open_items:
            line += ". open items: [" + "; ".join(open_items) + "]"
        return line + "."

    # -- advisories ----------------------------------------------------------

    def advisory_issues(self) -> list[str]:
        """Open items for `composer_done`: everything the user still has to do
        that the Composer must not decide on its own — credentials it may never
        fill, required values it was not given, and crew topology it is halfway
        through building."""
        issues: list[str] = []
        for node in self._definition.nodes:
            manifest = self._manifests.get(node.type)
            if manifest is None:
                continue
            for requirement in manifest.credentials:
                if requirement.required and requirement.type not in node.credentials:
                    issues.append(f"{node.id} needs a {requirement.type} credential")
            for param in manifest.params:
                if not _param_visible(param, node.params):
                    continue
                blank = _is_blank(node.params.get(param.name))
                if param.name == "agent_id" and not _is_blank(node.params.get("new_agent")):
                    continue  # Apply creates this agent and sets `agent_id`
                if param.required and blank:
                    issues.append(f"{node.id} needs a value for {param.name!r}")
                elif param.load_options_method and blank:
                    issues.append(
                        f"{node.id}: pick {param.name!r} in the editor "
                        f"(the list loads from the connected account)"
                    )
        issues.extend(self._crew_issues())
        return issues

    def _crew_issues(self) -> list[str]:
        """Crew topology as advisories (`tamtree_engine.graph._check_crew`
        raises on these). A crew mid-build legitimately has no lead yet, so
        blocking here would make "replace the agent" impossible."""
        if self._definition.flow_type != "crew":
            return []
        issues: list[str] = []
        leads: list[str] = []
        for node in self._definition.nodes:
            manifest = self._manifests.get(node.type)
            if manifest is None:
                continue
            if manifest.kind == "ai_root" and node.type in _CREW_LEAD_TYPES:
                leads.append(node.id)
                issues.extend(_member_agent_issues(node))
            elif manifest.kind == "trigger":
                issues.append(f"{node.id}: crews start from conversations, not triggers")
            elif manifest.kind == "ai_sub":
                continue
            else:
                issues.append(f"{node.id} will never run — a crew runs its lead agent")
        if not leads:
            issues.append("this crew has no lead agent yet — add an Agent")
        else:
            issues.extend(
                f"{extra}: a crew has one lead — remove or merge it" for extra in leads[1:]
            )
        return issues

    # -- mutations -----------------------------------------------------------

    def add_node(
        self,
        node_type: str,
        params: dict[str, Any] | None = None,
        after_node_id: str | None = None,
        node_id: str | None = None,
    ) -> OpResult:
        """Add one node, seeded from its manifest defaults, and (when
        `after_node_id` names a node whose `main` ports line up) wire it in."""
        manifest = self._manifests.get(node_type)
        if manifest is None:
            return self._reject(
                f"unknown node type {node_type!r} — use a name from the catalog "
                f"(call get_node_details to see one)"
            )
        if manifest.abstract:
            return self._reject(f"{node_type!r} is an abstract base manifest and cannot be added")

        supplied = dict(params or {})
        undeclared = self._undeclared(manifest, supplied)
        if undeclared:
            return self._reject(*undeclared)

        after: NodeInstance | None = None
        if after_node_id is not None:
            after = self.node(after_node_id)
            if after is None:
                return self._reject(f"unknown node {after_node_id!r} (nothing to attach after)")

        existing = {node.id for node in self._definition.nodes}
        if node_id is not None:
            if node_id in existing:
                return self._reject(f"node id {node_id!r} is already taken")
            new_id = node_id
        else:
            new_id = self._next_id(manifest.name, existing)

        code_issues = self._code_gate(node_type, supplied, supplied)
        if code_issues.blocking:
            return self._reject(*code_issues.blocking)

        instance = NodeInstance(
            id=new_id,
            type=manifest.name,
            type_version=manifest.version,
            params={**_manifest_defaults(manifest), **supplied},
            position=self._place(after),
            settings=NodeSettings(),
            credentials={},
        )
        nodes = [*self._definition.nodes, instance]
        connections = list(self._definition.connections)

        advisories = list(code_issues.advisory)
        if after is not None:
            edge, why = self._auto_connect(after, instance)
            if edge is not None:
                connections.append(edge)
            elif why:
                advisories.append(why)

        return self._commit(nodes, connections, node_id=new_id, advisories=advisories)

    def update_node(
        self,
        node_id: str,
        params: dict[str, Any] | None = None,
        remove_params: list[str] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> OpResult:
        """Merge-patch a node's params and settings. Undeclared param names are
        rejected as a whole op — a half-applied edit is not something the user
        can undo in one step."""
        node = self.node(node_id)
        if node is None:
            return self._reject(f"unknown node {node_id!r}")
        manifest = self._manifests.get(node.type)
        if manifest is None:
            return self._reject(f"node {node_id!r} has unknown type {node.type!r}")

        supplied = dict(params or {})
        undeclared = self._undeclared(manifest, supplied)
        if undeclared:
            return self._reject(*undeclared)

        merged = {**node.params, **supplied}
        for key in remove_params or []:
            merged.pop(key, None)

        code_issues = self._code_gate(node.type, supplied, merged)
        if code_issues.blocking:
            return self._reject(*code_issues.blocking)

        new_settings = node.settings
        if settings:
            try:
                new_settings = NodeSettings.model_validate(
                    {**node.settings.model_dump(), **settings}
                )
            except ValueError as error:
                return self._reject(f"invalid settings for {node_id!r}: {_first_line(error)}")

        updated = node.model_copy(update={"params": merged, "settings": new_settings})
        nodes = [updated if other.id == node_id else other for other in self._definition.nodes]
        return self._commit(
            nodes,
            list(self._definition.connections),
            node_id=node_id,
            advisories=list(code_issues.advisory),
        )

    def remove_node(self, node_id: str) -> OpResult:
        """Drop a node with its connections and pinned data (a pin never
        outlives its node — the editor's own rule)."""
        if self.node(node_id) is None:
            return self._reject(f"unknown node {node_id!r}")
        nodes = [node for node in self._definition.nodes if node.id != node_id]
        connections = [
            edge
            for edge in self._definition.connections
            if edge.from_node != node_id and edge.to_node != node_id
        ]
        pinned = {
            key: items for key, items in self._definition.pinned_data.items() if key != node_id
        }
        return self._commit(nodes, connections, node_id=node_id, pinned=pinned)

    def connect(
        self,
        from_node: str,
        to_node: str,
        from_port: str = "main",
        to_port: str = "main",
    ) -> OpResult:
        """Wire two nodes. Port existence, type compatibility, `max_connections`
        and cycles are all blocking — the canvas would refuse the same edge."""
        edge = Connection(
            from_node=from_node, from_port=from_port, to_node=to_node, to_port=to_port
        )
        issues = self._connection_issues(edge, self._definition.connections)
        if issues:
            return self._reject(*issues)
        if any(existing == edge for existing in self._definition.connections):
            return self._reject(
                f"{from_node}.{from_port} is already connected to {to_node}.{to_port}"
            )
        return self._commit(
            list(self._definition.nodes),
            [*self._definition.connections, edge],
            node_id=to_node,
        )

    def disconnect(self, from_node: str, from_port: str, to_node: str, to_port: str) -> OpResult:
        edge = Connection(
            from_node=from_node, from_port=from_port, to_node=to_node, to_port=to_port
        )
        if edge not in self._definition.connections:
            return self._reject(
                f"no connection {from_node}.{from_port} → {to_node}.{to_port} to remove"
            )
        connections = [other for other in self._definition.connections if other != edge]
        return self._commit(list(self._definition.nodes), connections, node_id=to_node)

    def set_flow_settings(self, error_flow_id: str | None) -> OpResult:
        settings = FlowSettings(error_flow_id=error_flow_id)
        self._definition = self._definition.model_copy(update={"settings": settings})
        self._ops += 1
        return OpResult(ok=True, state_line=self.state_line())

    # -- rendering -----------------------------------------------------------

    def compact(self, param_limit: int = _MAX_PARAM_ECHO) -> str:
        """The flow as the prompt shows it: nodes as `{id, type, params}` with
        long values clipped, connections as `a.main → b.main` lines. Positions
        and pinned data are omitted — the model neither sets nor reads them."""
        if not self._definition.nodes:
            return "(empty canvas)"
        lines = ["nodes:"]
        for node in self._definition.nodes:
            params = {key: _truncate(value, param_limit) for key, value in node.params.items()}
            lines.append(f"  {node.id} ({node.type}) params={params}")
        if self._definition.connections:
            lines.append("connections:")
            lines.extend(
                f"  {edge.from_node}.{edge.from_port} → {edge.to_node}.{edge.to_port}"
                for edge in self._definition.connections
            )
        else:
            lines.append("connections: (none)")
        return "\n".join(lines)

    def neighbors(self, node_id: str) -> tuple[list[str], list[str]]:
        """`(upstream, downstream)` node ids over every port — what the
        selected-node section of the prompt shows."""
        upstream = [
            edge.from_node for edge in self._definition.connections if edge.to_node == node_id
        ]
        downstream = [
            edge.to_node for edge in self._definition.connections if edge.from_node == node_id
        ]
        return upstream, downstream

    # -- internals -----------------------------------------------------------

    def _reject(self, *issues: str) -> OpResult:
        return OpResult(ok=False, issues=list(issues), state_line=self.state_line())

    def _commit(
        self,
        nodes: list[NodeInstance],
        connections: list[Connection],
        *,
        node_id: str | None,
        advisories: list[str] | None = None,
        pinned: dict[str, Any] | None = None,
    ) -> OpResult:
        """Order the candidate and swap it in — the last gate every op passes."""
        try:
            order = self._compute_order(nodes, connections)
        except _CycleError as cycle:
            return self._reject(str(cycle))
        update: dict[str, Any] = {
            "nodes": nodes,
            "connections": connections,
            "nodes_in_order": order,
        }
        if pinned is not None:
            update["pinned_data"] = pinned
        self._definition = self._definition.model_copy(update=update)
        self._ops += 1
        return OpResult(
            ok=True,
            node_id=node_id,
            issues=list(advisories or []),
            state_line=self.state_line(),
        )

    def _undeclared(self, manifest: NodeManifest, params: Mapping[str, Any]) -> list[str]:
        declared = {param.name for param in manifest.params}
        return [
            f"param {key!r} is not declared by {manifest.name!r} — declared params: "
            f"{sorted(declared)}"
            for key in params
            if key not in declared
        ]

    def _code_gate(
        self, node_type: str, supplied: Mapping[str, Any], merged: Mapping[str, Any]
    ) -> _CodeGate:
        """Lint a code node's body whenever this op sets one.

        Python only. JavaScript *is* supported by the runtime (Deno, with the
        full control set), but `ast`/pyflakes cannot read it — so a JS
        body lands unlinted and the prompt tells the model to say so."""
        if node_type != CODE_NODE_TYPE or CODE_PARAM not in supplied:
            return _CodeGate([], [])
        language = str(merged.get(LANGUAGE_PARAM) or "python")
        code = supplied.get(CODE_PARAM)
        if language != "python" or not isinstance(code, str):
            return _CodeGate([], [])
        blocking, advisory = check_code(code)
        return _CodeGate(blocking, [f"code: {issue}" for issue in advisory])

    def _connection_issues(self, edge: Connection, existing: Iterable[Connection]) -> list[str]:
        issues: list[str] = []
        specs: dict[str, PortSpec | None] = {}
        ends = (
            (edge.from_node, edge.from_port, "outputs", "output"),
            (edge.to_node, edge.to_port, "inputs", "input"),
        )
        for node_id, port, attr, label in ends:
            node = self.node(node_id)
            if node is None:
                issues.append(f"unknown node {node_id!r}")
                continue
            manifest = self._manifests.get(node.type)
            if manifest is None:
                issues.append(f"node {node_id!r} has unknown type {node.type!r}")
                continue
            spec = _port(getattr(manifest, attr), port)
            if spec is None:
                declared = [other.name for other in getattr(manifest, attr)]
                issues.append(
                    f"{label} port {port!r} is not declared by {node.type!r} — it has {declared}"
                )
            specs[label] = spec
        from_spec, to_spec = specs.get("output"), specs.get("input")
        if issues or from_spec is None or to_spec is None:
            return issues
        if not _ports_compatible(from_spec, to_spec):
            return [
                f"port type mismatch: {edge.from_node}.{edge.from_port} ({from_spec.type}) "
                f"cannot connect to {edge.to_node}.{edge.to_port} ({to_spec.type})"
            ]
        used_out = sum(
            1
            for other in existing
            if other.from_node == edge.from_node and other.from_port == edge.from_port
        )
        used_in = sum(
            1
            for other in existing
            if other.to_node == edge.to_node and other.to_port == edge.to_port
        )
        for spec, used, where in (
            (from_spec, used_out, f"{edge.from_node}.{edge.from_port}"),
            (to_spec, used_in, f"{edge.to_node}.{edge.to_port}"),
        ):
            if spec.max_connections is not None and used >= spec.max_connections:
                issues.append(
                    f"{where} already has its maximum of {spec.max_connections} connection(s)"
                )
        return issues

    def _auto_connect(
        self, after: NodeInstance, instance: NodeInstance
    ) -> tuple[Connection | None, str | None]:
        """`after.main → new.main` when both ends exist and are compatible;
        otherwise nothing, with a note so the model can wire it explicitly."""
        edge = Connection(from_node=after.id, to_node=instance.id)
        source = self._manifests.get(after.type)
        target = self._manifests.get(instance.type)
        if source is None or target is None:
            return None, None
        from_spec = _port(source.outputs, "main")
        to_spec = _port(target.inputs, "main")
        if from_spec is None or to_spec is None or not _ports_compatible(from_spec, to_spec):
            return None, (
                f"not connected to {after.id} automatically — {after.id} and {instance.id} "
                f"have no compatible main ports; connect them explicitly if you meant to"
            )
        used = sum(
            1
            for other in self._definition.connections
            if other.to_node == instance.id and other.to_port == "main"
        )
        if to_spec.max_connections is not None and used >= to_spec.max_connections:
            return None, None
        return edge, None

    def _next_id(self, node_type: str, existing: set[str]) -> str:
        """`{last name segment}_{n}`, unique against the ids already in the
        flow — the same shape the palette produces (`newNodeInstance`)."""
        base = node_type.split(".")[-1] or "node"
        index = 1
        while f"{base}_{index}" in existing:
            index += 1
        return f"{base}_{index}"

    def _place(self, after: NodeInstance | None) -> tuple[float, float]:
        """Deterministic layout: to the right of the node it follows, fanned
        down by that node's existing successors; otherwise past the rightmost
        node on the first row. A dagre-quality tidy is out of scope (wave 1)."""
        if after is not None:
            fanned = sum(1 for edge in self._definition.connections if edge.from_node == after.id)
            return (after.position[0] + _LAYOUT_DX, after.position[1] + _LAYOUT_DY * fanned)
        if not self._definition.nodes:
            return _LAYOUT_ORIGIN
        right = max(node.position[0] for node in self._definition.nodes)
        first_row_y = self._definition.nodes[0].position[1]
        return (right + _LAYOUT_DX, first_row_y)

    def _is_data_edge(self, edge: Connection, nodes: Mapping[str, NodeInstance]) -> bool:
        source = nodes.get(edge.from_node)
        manifest = self._manifests.get(source.type) if source else None
        spec = _port(manifest.outputs, edge.from_port) if manifest else None
        return spec is None or spec.type in _DATA_PORT_TYPES

    def _compute_order(self, nodes: list[NodeInstance], connections: list[Connection]) -> list[str]:
        """Kahn over data edges, ties broken by the previous order then node id
        — byte-for-byte the editor's `computeNodesInOrder`, so a definition the
        Composer produced serializes identically when the user saves it."""
        by_id = {node.id: node for node in nodes}
        rank = {node_id: i for i, node_id in enumerate(self._definition.nodes_in_order)}
        indegree = dict.fromkeys(by_id, 0)
        outgoing: dict[str, list[str]] = {node_id: [] for node_id in by_id}
        for edge in connections:
            if edge.from_node not in by_id or edge.to_node not in by_id:
                continue
            if not self._is_data_edge(edge, by_id):
                continue
            outgoing[edge.from_node].append(edge.to_node)
            indegree[edge.to_node] += 1

        remaining = sorted(by_id, key=lambda node_id: (rank.get(node_id, len(rank)), node_id))
        order: list[str] = []
        while remaining:
            ready = next((node_id for node_id in remaining if indegree[node_id] == 0), None)
            if ready is None:
                raise _CycleError(remaining)
            remaining.remove(ready)
            order.append(ready)
            for successor in outgoing[ready]:
                indegree[successor] -= 1
        return order


class _CodeGate:
    """The static gate's two verdict lists (blocking rejects the op)."""

    __slots__ = ("advisory", "blocking")

    def __init__(self, blocking: list[str], advisory: list[str]) -> None:
        self.blocking = blocking
        self.advisory = advisory


#: Node types that count as a crew lead. Mirrors the server's `crew_lead_types`
#: policy (`tamtree_engine.graph._DEFAULT_CREW_LEAD_TYPES`); the kernel names no
#: plugin node, and neither does the composer's advisory check.
_CREW_LEAD_TYPES = frozenset({"tamtree.agent"})


def _manifest_defaults(manifest: NodeManifest) -> dict[str, Any]:
    return {param.name: param.default for param in manifest.params if param.default is not None}


def _first_line(error: Exception) -> str:
    return str(error).splitlines()[0] if str(error) else error.__class__.__name__
