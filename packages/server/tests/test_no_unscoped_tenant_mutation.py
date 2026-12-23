"""Batch 2 /  (defense-in-depth ratchet): make an accidental *unscoped* tenant
mutation loud at test time.

Every id-addressed write to a tenant table (`UPDATE/DELETE … WHERE id = :id`) that
carries **no** inline `workspace_id` predicate is correct only while it runs inside
a `set_config('app.workspace_id', …)`-scoped transaction — which now is
the layer RLS backstops. This is a deliberately simple static scan, not a perfect
analyzer: its job is to fail when a *new* such statement appears without being
consciously accounted for.

Two guards:
  1. **Ratchet** — the current set of (module, table) RLS-only id-mutations must be
     a subset of the frozen known-good set. A new one fails until an author adds it
     here (and, in review, confirms it is scoped).
  2. **Scoping marker** — every module that contains such a mutation must either
     establish workspace scope itself (`set_tenant(`, `_tx(`,
     `workspace_session`, `require_workspace` / `ctx.workspace_id`) or operate on a
     caller-supplied, already-scoped `AsyncConnection`.
"""

import ast
import re
from pathlib import Path

import tamtree_server

SERVER_ROOT = Path(tamtree_server.__file__).parent
MIGRATIONS = SERVER_ROOT / "migrations" / "versions"

# The frozen known-good set (module path under `tamtree_server/`, tenant table).
# Seeded from a full sweep on 2026-07-21. Adding an entry is a conscious act —
# the reviewer confirms the new mutation runs inside a workspace-scoped
# transaction.
KNOWN_GOOD: frozenset[tuple[str, str]] = frozenset(
    {
        ("agents/api.py", "agents"),
        ("workspace_assets/service.py", "assets"),
        ("flows/change_proposals_api.py", "flows"),
        ("code/package_gateway.py", "code_package_sets"),
        # chat midturn message (to): the queue helpers take the caller's
        # connection, and every caller scopes it first: the /v1 message route,
        # `PgRunStore._begin`, and the sweeper's `_scoped`. Both tables have
        # FORCE RLS.
        ("agents/conversation_queue.py", "conversation_messages"),
        ("agents/conversation_queue.py", "conversations"),
        # Who stopped a run: `claim_stop` takes the cancel route's
        # connection, which `tenant_tx` scoped first; `runs` has RLS.
        ("runs/stops.py", "runs"),
        ("auth/crypto.py", "credentials"),
        ("auth/crypto.py", "workspace_keys"),
        ("workspaces/endusers_api.py", "end_users"),
        ("evals/gateway.py", "eval_runs"),
        ("evals/api.py", "eval_cases"),
        ("evals/api.py", "eval_suites"),
        ("flows/git_sync.py", "agents"),
        ("flows/git_sync.py", "flows"),
        ("flows/git_sync.py", "knowledge_bases"),
        ("flows/git_sync.py", "model_profiles"),
        ("flows/git_sync.py", "skills"),
        ("auth/keys_api.py", "api_keys"),
        ("knowledge/api.py", "kb_documents"),
        ("knowledge/api.py", "knowledge_bases"),
        ("knowledge/ingest.py", "kb_documents"),
        ("agents/memories_api.py", "agent_memories"),
        ("workspaces/organization_api.py", "folders"),
        ("workspaces/organization_api.py", "projects"),
        ("workspaces/organization_api.py", "tags"),
        ("agents/personas_api.py", "personas"),
        ("guardrails/policies_api.py", "policies"),
        ("workspaces/privacy_api.py", "end_users"),
        ("workspaces/privacy_api.py", "kb_documents"),
        ("flows/promotion_gateway.py", "flow_versions"),
        ("flows/promotion_gateway.py", "flows"),
        ("flows/publishing.py", "flows"),
        ("runs/store.py", "conversations"),
        ("templates/seed.py", "agents"),
        ("skills/api.py", "skills"),
        ("skills/scan_gateway.py", "skill_versions"),
        ("flows/studio.py", "flows"),
        ("flows/studio_shared.py", "flows"),  # split out of studio.py (L9)
        ("flows/versions_api.py", "flows"),  # split out of studio.py (L9)
        # workflow-promote: promote-mode updates of an existing flow,
        # eval suite or knowledge base, inside `install_template_package`'s
        # workspace-scoped transaction; all three tables have FORCE RLS.
        ("templates/install.py", "eval_suites"),
        ("templates/install.py", "flows"),
        ("templates/install.py", "knowledge_bases"),
        ("templates/install.py", "agents"),
        ("templates/install.py", "personas"),
        ("templates/install.py", "policies"),
        ("templates/install.py", "skills"),
        ("tools/api.py", "mcp_servers"),
        ("tools/api.py", "tools"),
        ("runs/triggers.py", "triggers"),
        # Every write runs inside `_tx`-style transaction that sets
        # `app.workspace_id` first, and the table has FORCE RLS, so an id-only
        # predicate cannot reach another tenant's row.
        ("knowledge/vector_store_connections.py", "vector_store_connections"),
        ("v1/api.py", "conversations"),
        ("v1/api.py", "flows"),
        ("webhooks/widgets_api.py", "widgets"),
        ("workspaces/api.py", "workspace_invites"),
    }
)

# In-module workspace-scope establishers, or a caller-supplied scoped connection.
_SCOPE_MARKERS = (
    "set_tenant(",  # The one statement, in `db.tenant`
    "_tx(",  # `_tx`, `tenant_tx`, `workspace_tx`
    "workspace_session",
    "require_workspace",
    "ctx.workspace_id",
    "WorkspaceDep",
    "AsyncConnection",  # helper modules run on a connection the caller already scoped
)

_ID_PREDICATE = re.compile(r"\bwhere\b.*\bid\s*=\s*:", re.IGNORECASE | re.DOTALL)
_MUTATION = re.compile(r"\b(?:update|delete\s+from)\s+(\w+)", re.IGNORECASE)


def _tenant_tables() -> set[str]:
    """Tenant tables = any created (or altered) to carry a `workspace_id` column."""
    tables: set[str] = set()
    create = re.compile(
        r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)\s*\((.*?)\)\s*(?:PARTITION|\"\"\"|')",
        re.DOTALL,
    )
    for migration in MIGRATIONS.glob("*.py"):
        text = migration.read_text()
        for name, body in create.findall(text):
            if "workspace_id" in body:
                tables.add(name)
        tables.update(re.findall(r"ALTER TABLE (\w+) ADD COLUMN workspace_id", text))
    return tables


def _rls_only_mutations() -> dict[tuple[str, str], str]:
    """Map (module, table) → a sample statement for every id-addressed tenant
    mutation with no inline workspace_id predicate."""
    tenant = _tenant_tables()
    found: dict[tuple[str, str], str] = {}
    for py in SERVER_ROOT.rglob("*.py"):
        if "migrations" in py.parts:
            continue
        try:
            tree = ast.parse(py.read_text())
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "text"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                continue
            sql = node.args[0].value
            if "workspace_id" in sql.lower() or not _ID_PREDICATE.search(sql):
                continue
            for table in _MUTATION.findall(sql):
                if table in tenant:
                    found.setdefault(
                        (py.relative_to(SERVER_ROOT).as_posix(), table), " ".join(sql.split())
                    )
    return found


def test_tenant_tables_are_detected() -> None:
    # Guard the guard: if this drops toward zero the scan has broken and the two
    # assertions below would pass vacuously.
    assert len(_tenant_tables()) >= 40


def test_no_new_unscoped_tenant_mutation() -> None:
    current = set(_rls_only_mutations())
    new = current - KNOWN_GOOD
    assert not new, (
        "New id-addressed tenant mutation(s) with no workspace_id predicate: "
        f"{sorted(new)}. Each must run inside a set_config('app.workspace_id', …)-"
        "scoped transaction; if so, add it to KNOWN_GOOD in this test."
    )


def test_every_rls_only_mutation_sits_in_a_scoped_module() -> None:
    mutations = _rls_only_mutations()
    unscoped: list[tuple[str, str]] = []
    for (module, table), _sql in mutations.items():
        source = (SERVER_ROOT / module).read_text()
        if not any(marker in source for marker in _SCOPE_MARKERS):
            unscoped.append((module, table))
    assert not unscoped, (
        "id-addressed tenant mutation in a module with no workspace-scoping "
        f"mechanism: {sorted(unscoped)}"
    )
