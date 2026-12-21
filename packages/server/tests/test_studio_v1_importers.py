"""`studio` and `v1` are route modules, and
should not also be libraries. When other modules import them, they cannot be
split, reordered or reasoned about alone, and new shared logic keeps landing in
them (the 35 copies of the tenant transaction helper are one result).

New code imports neither: shared logic goes to a module that imports neither.
`ALLOWED` is today's importers, and it can only shrink. A module that stops
importing them must leave the list (the second test fails until it does), and a
new importer fails the first. Function-level imports count, since that is how a
circular dependency hides. A pytest guard rather than an import-linter contract,
because a `forbidden` contract cannot express "this package may not import two
of its own modules" with a shrinking allowlist.
"""

import ast
from pathlib import Path

import tamtree_server

SERVER = Path(tamtree_server.__file__).parent
TARGETS = frozenset({"tamtree_server.flows.studio", "tamtree_server.v1.api"})
#: Composition roots: they mount the routers, which is their job.
ROOTS = frozenset(
    {"tamtree_server.platform.app", "tamtree_server.webhooks.app", "tamtree_server.cli"}
)

#: Today's importers (2026-11-19) and what each imports. Only ever remove.
ALLOWED: dict[str, set[str]] = {
    "tamtree_server.auth.account_api": {"tamtree_server.v1.api"},
    "tamtree_server.agents.api": {"tamtree_server.v1.api"},
    "tamtree_server.platform.app": {"tamtree_server.flows.studio", "tamtree_server.v1.api"},
    "tamtree_server.apps.runtime_api": {"tamtree_server.v1.api"},
    "tamtree_server.apps.api": {"tamtree_server.v1.api"},
    "tamtree_server.workspace_assets.api": {"tamtree_server.v1.api"},
    "tamtree_server.platform.attach_checks": {"tamtree_server.v1.api"},
    "tamtree_server.auth.session": {"tamtree_server.v1.api"},
    "tamtree_server.auth.authz": {"tamtree_server.v1.api"},
    "tamtree_server.auth.authz_api": {"tamtree_server.v1.api"},
    "tamtree_server.models.budgets_api": {"tamtree_server.v1.api"},
    "tamtree_server.platform.callbacks": {"tamtree_server.v1.api"},
    "tamtree_server.flows.change_proposals_api": {"tamtree_server.v1.api"},
    "tamtree_server.code.egress_api": {"tamtree_server.v1.api"},
    "tamtree_server.agents.composer_api": {"tamtree_server.v1.api"},
    "tamtree_server.credentials.api": {"tamtree_server.v1.api"},
    "tamtree_server.flows.draft_history": {"tamtree_server.v1.api"},
    "tamtree_server.flows.edit_lock": {"tamtree_server.v1.api"},
    "tamtree_server.workspaces.email_settings_api": {"tamtree_server.v1.api"},
    "tamtree_server.workspaces.endusers_api": {"tamtree_server.v1.api"},
    "tamtree_server.evals.api": {"tamtree_server.v1.api"},
    "tamtree_server.plugins.extensions_api": {"tamtree_server.v1.api"},
    "tamtree_server.evals.feedback_api": {"tamtree_server.v1.api"},
    # Split out of evals.api (L9, 2026-12-21): the same `v1.DepsDep` import, not a new use.
    "tamtree_server.evals.flow_tests_api": {"tamtree_server.v1.api"},
    "tamtree_server.flows.refs": {"tamtree_server.v1.api"},
    "tamtree_server.credentials.functions_api": {"tamtree_server.v1.api"},
    "tamtree_server.flows.git_sync": {"tamtree_server.v1.api"},
    "tamtree_server.guardrails.api": {"tamtree_server.v1.api"},
    "tamtree_server.models.insights_api": {"tamtree_server.v1.api"},
    "tamtree_server.auth.keys_api": {"tamtree_server.v1.api"},
    "tamtree_server.knowledge.api": {"tamtree_server.v1.api"},
    "tamtree_server.mcp.tools.catalog": {"tamtree_server.v1.api"},
    "tamtree_server.mcp.tools.flows": {"tamtree_server.v1.api"},
    "tamtree_server.mcp.tools.runs": {"tamtree_server.v1.api"},
    "tamtree_server.agents.memories_api": {"tamtree_server.v1.api"},
    "tamtree_server.models.collections_api": {"tamtree_server.v1.api"},
    "tamtree_server.models.api": {"tamtree_server.v1.api"},
    "tamtree_server.auth.oauth_api": {"tamtree_server.v1.api"},
    "tamtree_server.models.observability_api": {"tamtree_server.v1.api"},
    "tamtree_server.workspaces.organization_api": {"tamtree_server.v1.api"},
    "tamtree_server.agents.personas_api": {"tamtree_server.v1.api"},
    "tamtree_server.plugins.plugin_set_api": {"tamtree_server.v1.api"},
    "tamtree_server.plugins.api": {"tamtree_server.v1.api"},
    "tamtree_server.guardrails.policies_api": {"tamtree_server.v1.api"},
    "tamtree_server.workspaces.privacy_api": {"tamtree_server.v1.api"},
    "tamtree_server.flows.publishing": {"tamtree_server.v1.api"},
    "tamtree_server.records.api": {"tamtree_server.v1.api"},
    "tamtree_server.knowledge.search_api": {"tamtree_server.v1.api"},
    "tamtree_server.templates.seed": {"tamtree_server.v1.api"},
    "tamtree_server.skills.gen_gateway": {"tamtree_server.v1.api"},
    "tamtree_server.skills.api": {"tamtree_server.v1.api"},
    "tamtree_server.flows.sync_api": {"tamtree_server.v1.api"},
    "tamtree_server.templates.install": {"tamtree_server.v1.api"},
    "tamtree_server.templates.api": {"tamtree_server.v1.api"},
    "tamtree_server.tools.api": {"tamtree_server.v1.api"},
    "tamtree_server.agents.turn_try_api": {"tamtree_server.v1.api"},
    "tamtree_server.v1.authoring": {"tamtree_server.v1.api"},
    "tamtree_server.v1.evals": {"tamtree_server.v1.api"},
    "tamtree_server.knowledge.vector_store_connections": {"tamtree_server.v1.api"},
    "tamtree_server.webhooks.widget_runtime": {"tamtree_server.v1.api"},
    "tamtree_server.webhooks.widgets_api": {"tamtree_server.v1.api"},
    "tamtree_server.workspaces.api": {"tamtree_server.v1.api"},
    # Split out of flows.studio (L9, 2026-12-21): studio's own `v1` imports, not a new use.
    "tamtree_server.flows.studio_shared": {"tamtree_server.v1.api"},
    "tamtree_server.flows.triggers_api": {"tamtree_server.v1.api"},
    "tamtree_server.flows.versions_api": {"tamtree_server.v1.api"},
    "tamtree_server.flows.drafts_api": {"tamtree_server.v1.api"},
    "tamtree_server.flows.draft_test_api": {"tamtree_server.v1.api"},
    "tamtree_server.flows.step_code_api": {"tamtree_server.v1.api"},
    "tamtree_server.runs.api": {"tamtree_server.v1.api"},
    "tamtree_server.runs.conversations_api": {"tamtree_server.v1.api"},
}


def _module(path: Path) -> str:
    parts = list(path.relative_to(SERVER.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def importers() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in sorted(SERVER.rglob("*.py")):
        if "migrations" in path.parts:
            continue
        name = _module(path)
        if name in TARGETS:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            hits: set[str] = set()
            if isinstance(node, ast.Import):
                hits = {alias.name for alias in node.names if alias.name in TARGETS}
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module in TARGETS:
                    hits = {node.module}
                else:  # `from tamtree_server import v1`, `from tamtree_server.flows import studio`
                    hits = {f"{node.module}.{alias.name}" for alias in node.names} & TARGETS
            if hits:
                found.setdefault(name, set()).update(hits)
    return found


def test_no_new_module_imports_studio_or_v1() -> None:
    new = {
        name: sorted(imports - ALLOWED.get(name, set()))
        for name, imports in importers().items()
        if name not in ROOTS and imports - ALLOWED.get(name, set())
    }
    assert not new, (
        f"new importers of studio/v1: {new}. Move the shared code to a module that "
        "imports neither, and import it from there."
    )


def test_the_allowlist_only_shrinks() -> None:
    current = importers()
    stale = {
        name: sorted(imports - current.get(name, set()))
        for name, imports in ALLOWED.items()
        if imports - current.get(name, set())
    }
    assert not stale, f"these no longer import studio/v1; remove them from ALLOWED: {stale}"
