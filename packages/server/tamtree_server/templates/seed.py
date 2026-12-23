"""`tamtree seed --dev`: idempotent dev fixtures.

Creates the dev workspace + user (credentials printed to stdout), a
FakeModel model profile plus an optional local-Ollama profile, and
installs the `examples/` corpus as editable drafts so the first-run
gallery is populated on first login. The Playwright journey signs in with
the same printed credentials — one fixture path, not two.

The corpus is installed **and published at version 1** (`_publish_seeded`),
and its cross-flow references are resolved from corpus stems to the real
flow ids (`_resolve_child_flow_refs`). Both exist for the same reason: a
child-flow reference (`tamtree.loop.flow_id`, `tamtree.subworkflow.flow_id`)
only ever resolves against a *published* flow, so a corpus of pure drafts
holding placeholder slugs left the Loop and Run Sub-workflow steps
undemonstrable — their pickers offered nothing but "publish first", and
`loop-while` pointed at a flow id that never existed.

Dev/test only: the CLI refuses under `TAMTREE_ENV=prod` before a single
connection is opened (the boot-refusal pattern). Idempotency keys:
`users.email`, `workspaces.slug`, the membership PK, and `(workspace,
name)` lookups for model profiles and flows — a second run converges with
no duplicates and never resets what already exists.
"""

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TextIO

from argon2 import PasswordHasher
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import TQ_CREW, TQ_DEFAULT
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.ids import uuid7

from tamtree_server.agents.crew_member_agents import materialize_blank_members
from tamtree_server.auth.session import generate_api_key
from tamtree_server.db.tenant import set_tenant
from tamtree_server.tools.dev import DEV_ACTION_ENTRYPOINT, DEV_FAIL_ENTRYPOINT
from tamtree_server.v1.api import _validate_definition

__all__ = [
    "DEV_EMAIL",
    "DEV_PASSWORD",
    "SeedSummary",
    "default_examples_dir",
    "flow_corpus_dir",
    "seed_dev",
]

DEV_EMAIL = "dev@tamtree.local"
DEV_PASSWORD = "tamtree dev sandbox"  # ≥ MIN_PASSWORD_CHARS; dev/test only
DEV_USER_NAME = "Tamtree Dev"
DEV_WORKSPACE_SLUG = "tamtree-dev"
DEV_WORKSPACE_NAME = "Tamtree Dev"

FAKEMODEL_PROFILE = "FakeModel (dev)"
OLLAMA_PROFILE = "Ollama (local)"
DEV_API_KEY_NAME = "dev (seeded)"

# A browser-verifiable crew-HiL fixture. The lead runs on a scripted
# fake profile that emits one side-effecting tool call then a final answer, so an
# untrusted-channel run organically parks on a approval gate.
HIL_CREW_NAME = "Refund Assistant (crew, HiL demo)"
HIL_SCRIPTED_PROFILE = "Scripted HiL (dev)"
HIL_TOOL_NAME = "Send refund (demo)"

# A crew whose lead delegates to one member that calls a tool, so a real
# run streams the member's own steps (think / act / observe under its
# delegation). Both run on scripted profiles; the member reuses the HiL tool,
# which runs ungated on the editor's trusted channel.
MEMBER_EVENTS_CREW_NAME = "Order Desk (crew, member events demo)"
MEMBER_EVENTS_MEMBER = "Order Lookup"
MEMBER_EVENTS_LEAD_PROFILE = "Scripted delegation (dev)"
MEMBER_EVENTS_MEMBER_PROFILE = "Scripted member (dev)"

# A crew whose lead reads one web page with the `web_fetch` built-in. The
# lead is seeded with no built-ins, so the e2e switches the tool on in the
# editor first; the page is served by the spec itself on a fixed local port
# (dev egress allows private addresses).
WEB_FETCH_CREW_NAME = "Release Notes Reader (crew, web fetch demo)"
WEB_FETCH_PROFILE = "Scripted web fetch (dev)"
WEB_FETCH_FIXTURE_URL = "http://127.0.0.1:4599/release-notes.html"

# A crew whose scripted lead keeps calling a status check that always fails
# the same way (`dev.fail`): the loop guard refuses the third call and the
# fourth ends the turn with `workflow.tool_loop`.
LOOP_GUARD_CREW_NAME = "Status Checker (crew, loop guard demo)"
LOOP_GUARD_PROFILE = "Scripted loop guard (dev)"
LOOP_GUARD_TOOL_NAME = "Check status (demo)"

# A pipeline whose Crew step carries an `output_schema`, and the crew it
# runs. The crew's scripted lead answers with `final_answer`, so the Set Fields
# step after it reads `$json['status']` straight off the step's item.
STRUCTURED_CREW_NAME = "Order Status (crew, answer shape demo)"
STRUCTURED_PIPELINE_NAME = "Order Status Report (answer shape demo)"
STRUCTURED_PROFILE = "Scripted answer shape (dev)"
STRUCTURED_ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"order": {"type": "integer"}, "status": {"type": "string"}},
    "required": ["order", "status"],
}

# Plain-language gallery titles for the golden-file corpus (fallback: the
# file stem, de-hyphenated).
FLOW_NAMES = {
    "branching-if-merge": "Branching: If → Merge",
    "error-continue": "Continue past a failing step",
    "filter-noop": "Filter with a pass-through",
    "kernel-smoke": "Kernel smoke (Set → Wait → Set)",
    "set-expressions": "Set fields with expressions",
    "support-assistant": "Support Assistant (crew)",
    "switch-routing": "Route with Switch",
}


def default_examples_dir() -> Path:
    """Where the `examples/` corpus lives (the gallery + `seed --dev`).

    `TAMTREE_EXAMPLES_DIR` wins when set (the production image ships the corpus
    and points here — a `--no-editable` install puts this module in
    site-packages, so the source-relative fallback below would miss). Otherwise
    the from-source checkout's `examples/` (the product loop is from-source by
    definition)."""
    from tamtree_server.platform.settings import Settings

    configured = Settings().examples_dir
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[4] / "examples"


def flow_corpus_dir(examples_dir: Path | None = None) -> Path:
    """The `*.flow.json` corpus `seed --dev` installs: `flows/` under the
    examples root, beside the `templates/` gallery."""
    return (examples_dir or default_examples_dir()) / "flows"


@dataclass
class SeedSummary:
    workspace_id: str
    user_id: str
    flows_created: int
    flows_existing: int
    profiles_created: int
    profiles_existing: int


async def _ensure_user(conn: AsyncConnection) -> str:
    # Hash outside the conflict path is wasted work on reruns, but keeps the
    # statement single-round-trip; DO NOTHING never resets a changed password.
    password_hash = PasswordHasher().hash(DEV_PASSWORD)
    await conn.execute(
        text(
            "INSERT INTO users (email, password_hash, display_name)"
            " VALUES (:email, :hash, :name) ON CONFLICT (email) DO NOTHING"
        ),
        {"email": DEV_EMAIL, "hash": password_hash, "name": DEV_USER_NAME},
    )
    row = (
        await conn.execute(text("SELECT id FROM users WHERE email = :email"), {"email": DEV_EMAIL})
    ).one()
    return str(row.id)


async def _ensure_workspace(conn: AsyncConnection) -> str:
    await conn.execute(
        text(
            "INSERT INTO workspaces (name, slug) VALUES (:name, :slug)"
            " ON CONFLICT (slug) DO NOTHING"
        ),
        {"name": DEV_WORKSPACE_NAME, "slug": DEV_WORKSPACE_SLUG},
    )
    row = (
        await conn.execute(
            text("SELECT id FROM workspaces WHERE slug = :slug"), {"slug": DEV_WORKSPACE_SLUG}
        )
    ).one()
    return str(row.id)


async def _lookup_id(
    conn: AsyncConnection,
    table: Literal["agents", "tools", "model_profiles", "flows", "eval_suites"],
    workspace_id: str,
    name: str,
) -> str | None:
    """The id of a workspace-scoped row with this name, or None."""
    row = (
        await conn.execute(
            text(f"SELECT id FROM {table} WHERE workspace_id = :ws AND name = :name"),
            {"ws": workspace_id, "name": name},
        )
    ).first()
    return str(row.id) if row else None


async def _attach_seed_agent(
    conn: AsyncConnection, workspace_id: str, flow_name: str, definition: FlowDefinition
) -> None:
    """Create a reusable lead agent for a seeded crew and point its Agent-root
    node at it (P-AGENTS), so a fresh install shows the reference model rather
    than inline config. Reuses the agent when one of that name survives a
    hand-deleted flow — `agents(workspace_id, name)` is unique."""
    root = next((node for node in definition.nodes if node.type == "tamtree.agent"), None)
    if root is None or root.params.get("agent_id"):
        return
    agent_name = f"{flow_name} lead"
    existing = await _lookup_id(conn, "agents", workspace_id, agent_name)
    if existing is not None:
        root.params["agent_id"] = existing
        return
    agent_id, version_id = str(uuid7()), str(uuid7())
    await conn.execute(
        text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, :name)"),
        {"id": agent_id, "ws": workspace_id, "name": agent_name},
    )
    await conn.execute(
        text(
            "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
            " VALUES (:id, :ws, :aid, 1, :ins)"
        ),
        {
            "id": version_id,
            "ws": workspace_id,
            "aid": agent_id,
            "ins": "You are the lead agent of this crew. Help the user and delegate when useful.",
        },
    )
    await conn.execute(
        text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
        {"vid": version_id, "id": agent_id},
    )
    root.params["agent_id"] = agent_id


async def _ensure_profile(
    conn: AsyncConnection,
    workspace_id: str,
    *,
    name: str,
    provider: str,
    model: str,
    params: dict[str, object],
    is_default: bool,
) -> bool:
    """True when the profile was created on this run."""
    exists = (
        await conn.execute(
            text("SELECT 1 FROM model_profiles WHERE workspace_id = :ws AND name = :name"),
            {"ws": workspace_id, "name": name},
        )
    ).first()
    if exists:
        return False
    await conn.execute(
        text(
            "INSERT INTO model_profiles (workspace_id, name, provider, model, params, is_default)"
            " VALUES (:ws, :name, :provider, :model, CAST(:params AS jsonb), :is_default)"
        ),
        {
            "ws": workspace_id,
            "name": name,
            "provider": provider,
            "model": model,
            "params": json.dumps(params),
            "is_default": is_default,
        },
    )
    return True


async def _ensure_hil_demo_crew(
    conn: AsyncConnection, workspace_id: str, registry: PluginRegistry
) -> tuple[bool, bool]:
    """Install the crew-HiL fixture. Returns (flow, profile) created.

    Wires, in one transaction: a `dev.action` side-effecting tool, a scripted
    `fake` model profile whose `scripted_tool` block drives a tool call →
    final-answer sequence against that tool, a reusable lead agent bound to
    both, and a crew flow referencing the agent. On an untrusted-channel run
    (the editor's "As customer" preview, or a real widget channel) the lead's
    scripted tool call lands on the approval gate.

    Every piece is keyed independently by `(workspace, name)` rather than the
    whole fixture by the flow name: a dev sandbox is a place where things get
    deleted by hand, and a flow-name-only guard re-ran all four inserts against
    the surviving rows — a hard `agents_workspace_id_name_key` violation that
    left `make bootstrap` unable to finish until the agent was deleted too."""
    tool_id = await _lookup_id(conn, "tools", workspace_id, HIL_TOOL_NAME)
    if tool_id is None:
        tool_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO tools (id, workspace_id, name, description, kind, side_effecting,"
                " entrypoint, review_status)"
                " VALUES (:id, :ws, :name, :desc, 'native', true, :entrypoint, 'approved')"
            ),
            {
                "id": tool_id,
                "ws": workspace_id,
                "name": HIL_TOOL_NAME,
                "desc": "Dev-only echo action used to demo the human-in-the-loop approval gate.",
                "entrypoint": DEV_ACTION_ENTRYPOINT,
            },
        )

    scripted = {
        "tool_name": tool_id,  # the crew binds the tool by its id
        "tool_input": {"message": "Refund order #4021 ($120) to the customer"},
        "prelude": "I'll send that refund now.",
        "final_text": "Done — the refund has been sent.",
        "reject_text": "Understood — I won't send the refund without your approval.",
    }
    params = json.dumps({"scripted_tool": scripted})
    profile_id = await _lookup_id(conn, "model_profiles", workspace_id, HIL_SCRIPTED_PROFILE)
    profile_created = profile_id is None
    if profile_id is None:
        profile_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO model_profiles (id, workspace_id, name, provider, model, params,"
                " is_default)"
                " VALUES (:id, :ws, :name, 'fake', 'fakemodel', CAST(:params AS jsonb), false)"
            ),
            {
                "id": profile_id,
                "ws": workspace_id,
                "name": HIL_SCRIPTED_PROFILE,
                "params": params,
            },
        )
    else:
        # A hand-deleted tool comes back with a fresh id; repoint the script at
        # it, but leave a profile that already agrees untouched.
        await conn.execute(
            text(
                "UPDATE model_profiles SET params = CAST(:params AS jsonb)"
                " WHERE id = :id AND workspace_id = :ws"
                " AND params -> 'scripted_tool' ->> 'tool_name' IS DISTINCT FROM :tool_id"
            ),
            {"id": profile_id, "ws": workspace_id, "params": params, "tool_id": tool_id},
        )

    agent_name = f"{HIL_CREW_NAME} lead"
    agent = (
        await conn.execute(
            text("SELECT id, active_version_id FROM agents WHERE workspace_id = :ws AND name = :n"),
            {"ws": workspace_id, "n": agent_name},
        )
    ).first()
    agent_id = str(agent.id) if agent else str(uuid7())
    version_id = str(agent.active_version_id) if agent and agent.active_version_id else None
    if agent is None:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": agent_id, "ws": workspace_id, "name": agent_name},
        )
    if version_id is None:
        version_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions,"
                " model_profile_id)"
                " SELECT :id, :ws, :aid, COALESCE(MAX(version), 0) + 1, :ins, :mp"
                " FROM agent_versions WHERE agent_id = :aid"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "aid": agent_id,
                "ins": "You are a support agent. Use your tool to take the requested action.",
                "mp": profile_id,
            },
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    else:
        # `ON DELETE SET NULL` on the profile FK means a deleted profile leaves
        # the surviving version modelless — rebind it to the one above.
        await conn.execute(
            text(
                "UPDATE agent_versions SET model_profile_id = :mp"
                " WHERE id = :vid AND workspace_id = :ws"
                " AND model_profile_id IS DISTINCT FROM :mp"
            ),
            {"mp": profile_id, "ws": workspace_id, "vid": version_id},
        )
    await conn.execute(
        text(
            "INSERT INTO agent_tools (workspace_id, agent_version_id, tool_id, attach_order)"
            " VALUES (:ws, :vid, :tid, 0)"
            " ON CONFLICT (agent_version_id, tool_id) DO NOTHING"
        ),
        {"ws": workspace_id, "vid": version_id, "tid": tool_id},
    )

    flow_exists = (
        await conn.execute(
            text("SELECT 1 FROM flows WHERE workspace_id = :ws AND name = :name"),
            {"ws": workspace_id, "name": HIL_CREW_NAME},
        )
    ).first()
    if flow_exists:
        return False, profile_created

    definition = FlowDefinition.model_validate(
        {
            "api_version": "tamtree.dev/v1",
            "flow_type": "crew",
            "nodes": [
                {
                    "id": "lead",
                    "type": "tamtree.agent",
                    "position": [80.0, 160.0],
                    "params": {"agent_id": agent_id, "members": []},
                }
            ],
            "connections": [],
            "nodes_in_order": ["lead"],
        }
    )
    _validate_definition(definition, registry)
    await conn.execute(
        text(
            "INSERT INTO flows (workspace_id, name, flow_type, task_queue, draft_definition)"
            " VALUES (:ws, :name, 'crew', :task_queue, CAST(:definition AS jsonb))"
        ),
        {
            "ws": workspace_id,
            "name": HIL_CREW_NAME,
            "task_queue": TQ_CREW,
            "definition": json.dumps(definition.model_dump(mode="json", by_alias=True)),
        },
    )
    return True, profile_created


async def _ensure_scripted_profile(
    conn: AsyncConnection, workspace_id: str, name: str, script: dict[str, Any]
) -> tuple[str, bool]:
    """A `fake` profile carrying `script` as its `scripted_tool`, and whether
    it was created. Repoints an existing one whose script drifted (a
    hand-deleted tool's fresh id)."""
    params = json.dumps({"scripted_tool": script})
    profile_id = await _lookup_id(conn, "model_profiles", workspace_id, name)
    if profile_id is not None:
        await conn.execute(
            text(
                "UPDATE model_profiles SET params = CAST(:params AS jsonb)"
                " WHERE id = :id AND workspace_id = :ws"
                " AND params -> 'scripted_tool' IS DISTINCT FROM CAST(:script AS jsonb)"
            ),
            {"id": profile_id, "ws": workspace_id, "params": params, "script": json.dumps(script)},
        )
        return profile_id, False
    profile_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO model_profiles (id, workspace_id, name, provider, model, params,"
            " is_default)"
            " VALUES (:id, :ws, :name, 'fake', 'fakemodel', CAST(:params AS jsonb), false)"
        ),
        {"id": profile_id, "ws": workspace_id, "name": name, "params": params},
    )
    return profile_id, True


async def _ensure_scripted_agent(
    conn: AsyncConnection, workspace_id: str, name: str, instructions: str, profile_id: str
) -> str:
    """A reusable agent with one active version on `profile_id`, by name. The
    crew lead's config lives on the agent, never on the Agent root node."""
    agent = (
        await conn.execute(
            text("SELECT id, active_version_id FROM agents WHERE workspace_id = :ws AND name = :n"),
            {"ws": workspace_id, "n": name},
        )
    ).first()
    if agent is not None and agent.active_version_id:
        await conn.execute(
            text(
                "UPDATE agent_versions SET model_profile_id = :mp"
                " WHERE id = :vid AND workspace_id = :ws"
                " AND model_profile_id IS DISTINCT FROM :mp"
            ),
            {"mp": profile_id, "ws": workspace_id, "vid": str(agent.active_version_id)},
        )
        return str(agent.id)
    agent_id = str(agent.id) if agent else str(uuid7())
    if agent is None:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": agent_id, "ws": workspace_id, "name": name},
        )
    version_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions,"
            " model_profile_id)"
            " SELECT :id, :ws, :aid, COALESCE(MAX(version), 0) + 1, :ins, :mp"
            " FROM agent_versions WHERE agent_id = :aid"
        ),
        {
            "id": version_id,
            "ws": workspace_id,
            "aid": agent_id,
            "ins": instructions,
            "mp": profile_id,
        },
    )
    await conn.execute(
        text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
        {"vid": version_id, "id": agent_id},
    )
    return agent_id


async def _ensure_member_events_demo_crew(
    conn: AsyncConnection, workspace_id: str, registry: PluginRegistry
) -> tuple[bool, int]:
    """Install the member-events fixture. Returns (flow created, profiles
    created). Runs after `_ensure_hil_demo_crew`, whose tool the member uses."""
    tool_id = await _lookup_id(conn, "tools", workspace_id, HIL_TOOL_NAME)
    if tool_id is None:
        return False, 0
    lead_profile_id, lead_created = await _ensure_scripted_profile(
        conn,
        workspace_id,
        MEMBER_EVENTS_LEAD_PROFILE,
        {
            "tool_name": "task",
            "tool_args": {
                "description": "Look up order #4021 and say where it is.",
                "subagent_type": MEMBER_EVENTS_MEMBER,
            },
            "prelude": "I'll ask Order Lookup.",
            "final_text": "Order Lookup checked: order #4021 is on its way.",
        },
    )
    _, member_created = await _ensure_scripted_profile(
        conn,
        workspace_id,
        MEMBER_EVENTS_MEMBER_PROFILE,
        {
            "tool_name": tool_id,
            "tool_input": {"message": "Look up order #4021"},
            "prelude": "Checking the order system.",
            "final_text": "Order #4021 shipped yesterday.",
        },
    )
    profiles = int(lead_created) + int(member_created)
    agent_id = await _ensure_scripted_agent(
        conn,
        workspace_id,
        f"{MEMBER_EVENTS_CREW_NAME} lead",
        "You run the order desk. Ask Order Lookup for order status.",
        lead_profile_id,
    )
    if await _lookup_id(conn, "flows", workspace_id, MEMBER_EVENTS_CREW_NAME) is not None:
        return False, profiles

    raw: dict[str, Any] = {
        "api_version": "tamtree.dev/v1",
        "flow_type": "crew",
        "nodes": [
            {
                "id": "lead",
                "type": "tamtree.agent",
                "position": [80.0, 160.0],
                "params": {
                    "agent_id": agent_id,
                    "members": [
                        {
                            "name": MEMBER_EVENTS_MEMBER,
                            "description": "Looks orders up in the order system.",
                            "instructions": "Use your tool to look the order up.",
                            "model_profile": MEMBER_EVENTS_MEMBER_PROFILE,
                            "tools": [{"id": tool_id, "kind": "native", "side_effecting": True}],
                        }
                    ],
                },
            }
        ],
        "connections": [],
        "nodes_in_order": ["lead"],
    }
    # Every member is based on a workspace agent (lead agent authoring): the
    # member's fields become its agent, the way the migration converts one.
    await materialize_blank_members(conn, workspace_id, raw, MEMBER_EVENTS_CREW_NAME)
    definition = FlowDefinition.model_validate(raw)
    _validate_definition(definition, registry)
    await conn.execute(
        text(
            "INSERT INTO flows (workspace_id, name, flow_type, task_queue, draft_definition)"
            " VALUES (:ws, :name, 'crew', :task_queue, CAST(:definition AS jsonb))"
        ),
        {
            "ws": workspace_id,
            "name": MEMBER_EVENTS_CREW_NAME,
            "task_queue": TQ_CREW,
            "definition": json.dumps(definition.model_dump(mode="json", by_alias=True)),
        },
    )
    return True, profiles


async def _ensure_loop_guard_demo_crew(
    conn: AsyncConnection, workspace_id: str, registry: PluginRegistry
) -> tuple[bool, bool]:
    """Install the loop guard fixture. Returns (flow, profile) created."""
    tool_id = await _lookup_id(conn, "tools", workspace_id, LOOP_GUARD_TOOL_NAME)
    if tool_id is None:
        tool_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO tools (id, workspace_id, name, description, kind, side_effecting,"
                " entrypoint, review_status)"
                " VALUES (:id, :ws, :name, :desc, 'native', false, :entrypoint, 'approved')"
            ),
            {
                "id": tool_id,
                "ws": workspace_id,
                "name": LOOP_GUARD_TOOL_NAME,
                "desc": "Dev-only status check that always fails, for the loop guard demo.",
                "entrypoint": DEV_FAIL_ENTRYPOINT,
            },
        )
    profile_id, profile_created = await _ensure_scripted_profile(
        conn,
        workspace_id,
        LOOP_GUARD_PROFILE,
        {
            "tool_name": tool_id,
            "tool_input": {"service": "billing"},
            "prelude": "Checking the billing service.",
            "final_text": "Billing is up.",
            "reject_text": "I couldn't check the billing service.",
            "repeat": 6,  # past the guard's refusal, so it ends the turn
        },
    )
    agent_id = await _ensure_scripted_agent(
        conn,
        workspace_id,
        f"{LOOP_GUARD_CREW_NAME} lead",
        "Check whether the billing service is up.",
        profile_id,
    )
    await conn.execute(
        text(
            "INSERT INTO agent_tools (workspace_id, agent_version_id, tool_id, attach_order)"
            " SELECT :ws, active_version_id, :tid, 0 FROM agents WHERE id = :aid"
            " ON CONFLICT (agent_version_id, tool_id) DO NOTHING"
        ),
        {"ws": workspace_id, "tid": tool_id, "aid": agent_id},
    )
    if await _lookup_id(conn, "flows", workspace_id, LOOP_GUARD_CREW_NAME) is not None:
        return False, profile_created
    definition = FlowDefinition.model_validate(
        {
            "api_version": "tamtree.dev/v1",
            "flow_type": "crew",
            "nodes": [
                {
                    "id": "lead",
                    "type": "tamtree.agent",
                    "position": [80.0, 160.0],
                    "params": {"agent_id": agent_id, "members": []},
                }
            ],
            "connections": [],
            "nodes_in_order": ["lead"],
        }
    )
    _validate_definition(definition, registry)
    await conn.execute(
        text(
            "INSERT INTO flows (workspace_id, name, flow_type, task_queue, draft_definition)"
            " VALUES (:ws, :name, 'crew', :task_queue, CAST(:definition AS jsonb))"
        ),
        {
            "ws": workspace_id,
            "name": LOOP_GUARD_CREW_NAME,
            "task_queue": TQ_CREW,
            "definition": json.dumps(definition.model_dump(mode="json", by_alias=True)),
        },
    )
    return True, profile_created


async def _ensure_web_fetch_demo_crew(
    conn: AsyncConnection, workspace_id: str, registry: PluginRegistry
) -> tuple[bool, bool]:
    """Install the web-fetch fixture. Returns (flow, profile) created."""
    profile_id, profile_created = await _ensure_scripted_profile(
        conn,
        workspace_id,
        WEB_FETCH_PROFILE,
        {
            # `tool_input`, not `tool_args`: a built-in takes the same
            # `{"input": …}` envelope as any catalog tool, and a failed fetch
            # then answers `reject_text`, so the reply shows the read worked.
            "tool_name": "web_fetch",
            "tool_input": {"url": WEB_FETCH_FIXTURE_URL},
            "prelude": "Reading the release notes page.",
            "final_text": "The release notes say version 4.2 adds dark mode.",
            "reject_text": "I couldn't read the release notes page.",
        },
    )
    agent_id = await _ensure_scripted_agent(
        conn,
        workspace_id,
        f"{WEB_FETCH_CREW_NAME} lead",
        "Read the release notes page and summarise what is new.",
        profile_id,
    )
    if await _lookup_id(conn, "flows", workspace_id, WEB_FETCH_CREW_NAME) is not None:
        return False, profile_created

    definition = FlowDefinition.model_validate(
        {
            "api_version": "tamtree.dev/v1",
            "flow_type": "crew",
            "nodes": [
                {
                    "id": "lead",
                    "type": "tamtree.agent",
                    "position": [80.0, 160.0],
                    "params": {"agent_id": agent_id, "members": []},
                }
            ],
            "connections": [],
            "nodes_in_order": ["lead"],
        }
    )
    _validate_definition(definition, registry)
    await conn.execute(
        text(
            "INSERT INTO flows (workspace_id, name, flow_type, task_queue, draft_definition)"
            " VALUES (:ws, :name, 'crew', :task_queue, CAST(:definition AS jsonb))"
        ),
        {
            "ws": workspace_id,
            "name": WEB_FETCH_CREW_NAME,
            "task_queue": TQ_CREW,
            "definition": json.dumps(definition.model_dump(mode="json", by_alias=True)),
        },
    )
    return True, profile_created


async def _ensure_structured_answer_demo(
    conn: AsyncConnection, workspace_id: str, registry: PluginRegistry
) -> tuple[int, bool]:
    """Install the answer-shape fixture: a published crew and a pipeline
    that runs it as a Crew step. Returns (flows created, profile created)."""
    profile_id, profile_created = await _ensure_scripted_profile(
        conn,
        workspace_id,
        STRUCTURED_PROFILE,
        {
            "tool_name": "final_answer",
            "tool_args": {"order": 4021, "status": "shipped"},
            "prelude": "Order 4021 has shipped.",
        },
    )
    agent_id = await _ensure_scripted_agent(
        conn,
        workspace_id,
        f"{STRUCTURED_CREW_NAME} lead",
        "Look up the order and report its status.",
        profile_id,
    )
    created = 0
    crew_id = await _lookup_id(conn, "flows", workspace_id, STRUCTURED_CREW_NAME)
    if crew_id is None:
        crew_id = str(uuid7())
        crew = FlowDefinition.model_validate(
            {
                "api_version": "tamtree.dev/v1",
                "flow_type": "crew",
                "nodes": [
                    {
                        "id": "lead",
                        "type": "tamtree.agent",
                        "position": [80.0, 160.0],
                        "params": {"agent_id": agent_id, "members": []},
                    }
                ],
                "connections": [],
                "nodes_in_order": ["lead"],
            }
        )
        _validate_definition(crew, registry)
        await _insert_flow(conn, workspace_id, crew_id, STRUCTURED_CREW_NAME, crew, TQ_CREW)
        created += 1
    # The Crew step resolves the published crew at plan time.
    await _publish_seeded(conn, workspace_id, [crew_id])

    if await _lookup_id(conn, "flows", workspace_id, STRUCTURED_PIPELINE_NAME) is None:
        pipeline = FlowDefinition.model_validate(
            {
                "api_version": "tamtree.dev/v1",
                "flow_type": "pipeline",
                "nodes": [
                    {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
                    {
                        # A crew handed a bare Manual trigger's empty item
                        # fails before any model call, so give it a message.
                        "id": "question",
                        "type": "tamtree.set",
                        "position": [240.0, 0.0],
                        "params": {"fields": {"message": "Where is order 4021?"}},
                    },
                    {
                        "id": "ask",
                        "type": "tamtree.crew",
                        "position": [480.0, 0.0],
                        "params": {
                            "crew_flow_id": crew_id,
                            "output_schema": STRUCTURED_ANSWER_SCHEMA,
                        },
                    },
                    {
                        "id": "report",
                        "type": "tamtree.set",
                        "position": [720.0, 0.0],
                        "params": {
                            "fields": {
                                "status_line": (
                                    "Order {{ $json['order'] }} is {{ $json['status'] }}"
                                )
                            }
                        },
                    },
                ],
                "connections": [
                    {"from_node": "start", "to_node": "question"},
                    {"from_node": "question", "to_node": "ask"},
                    {"from_node": "ask", "to_node": "report"},
                ],
                "nodes_in_order": ["start", "question", "ask", "report"],
            }
        )
        _validate_definition(pipeline, registry)
        await _insert_flow(
            conn, workspace_id, str(uuid7()), STRUCTURED_PIPELINE_NAME, pipeline, TQ_DEFAULT
        )
        created += 1
    return created, profile_created


async def _insert_flow(
    conn: AsyncConnection,
    workspace_id: str,
    flow_id: str,
    name: str,
    definition: FlowDefinition,
    task_queue: str,
) -> None:
    await conn.execute(
        text(
            "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue, draft_definition)"
            " VALUES (:id, :ws, :name, :flow_type, :task_queue, CAST(:definition AS jsonb))"
        ),
        {
            "id": flow_id,
            "ws": workspace_id,
            "name": name,
            "flow_type": definition.flow_type,
            "task_queue": task_queue,
            "definition": json.dumps(definition.model_dump(mode="json", by_alias=True)),
        },
    )


#: Params that name another flow by id. Both are resolved statically when the
#: run's plan is built (`build_plan`), against published flows only — which is
#: why the seeder has to rewrite the corpus slugs and publish what they point at.
CHILD_FLOW_PARAMS = {
    "tamtree.loop": "flow_id",
    "tamtree.subworkflow": "flow_id",
}


async def _resolve_child_flow_refs(
    conn: AsyncConnection, workspace_id: str, ids_by_stem: dict[str, str]
) -> int:
    """Rewrite corpus-stem child-flow references to the ids just installed.

    The corpus is hand-written JSON, so `loop-while` names its body the only
    way a file can — `"flow_id": "loop-body"`, the other file's stem. Nothing
    rewrote it, so the seeded flow pointed at a flow id that does not exist and
    the run failed at plan time. The template importer already does this for
    packaged flows (`template_io`, slug→id); this is the same rewrite for the
    flat corpus, and it runs on every seed so a sandbox seeded before the fix
    repairs itself rather than needing a re-`make bootstrap`.

    Unknown values are left alone: a reference that is already a real id (a
    re-seed) or points outside the corpus is not ours to guess at."""
    rows = (
        await conn.execute(
            text("SELECT id, draft_definition FROM flows WHERE workspace_id = :ws"),
            {"ws": workspace_id},
        )
    ).all()
    rewritten = 0
    for row in rows:
        definition = row.draft_definition or {}
        nodes = definition.get("nodes") or []
        changed = False
        for node in nodes:
            param = CHILD_FLOW_PARAMS.get(node.get("type", ""))
            if param is None:
                continue
            target = ids_by_stem.get(str((node.get("params") or {}).get(param) or ""))
            if target is None or node["params"][param] == target:
                continue
            node["params"][param] = target
            changed = True
        if not changed:
            continue
        await conn.execute(
            text(
                "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
                " updated_at = now() WHERE id = :id AND workspace_id = :ws"
            ),
            {"definition": json.dumps(definition), "id": str(row.id), "ws": workspace_id},
        )
        rewritten += 1
    return rewritten


async def _publish_seeded(conn: AsyncConnection, workspace_id: str, flow_ids: list[str]) -> int:
    """Publish each seeded flow at version 1, skipping any that already has one.

    The ungated half of `stage_publish`, inlined rather than called: the seeder
    is one raw-SQL transaction with no `WorkspaceContext`, and the checks
    `stage_publish` adds around these two statements (entitlements, budget,
    skill re-scan) are about *user* publishes of drafts that may have changed
    since — the corpus was validated by `_validate_definition` moments ago and
    has no gate suites. Trigger registration is skipped for a reason too, not
    an omission: seeded flows are `is_active = false`, so the ungated path
    would register nothing anyway, and the seeder holds no Temporal client.

    Publishing at all is the point: `resolve_published` is what a Loop body, a
    Run Sub-workflow target and a Crew step each resolve against, so a corpus
    of drafts cannot demonstrate any of the three."""
    published = 0
    for flow_id in flow_ids:
        existing = (
            await conn.execute(
                text("SELECT 1 FROM flow_versions WHERE flow_id = :id AND workspace_id = :ws"),
                {"id": flow_id, "ws": workspace_id},
            )
        ).first()
        if existing:
            continue
        version_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition,"
                " status) SELECT :vid, :ws, :id, 1, draft_definition, 'published'"
                " FROM flows WHERE id = :id AND workspace_id = :ws"
            ),
            {"vid": version_id, "ws": workspace_id, "id": flow_id},
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :vid WHERE id = :id AND workspace_id = :ws"),
            {"vid": version_id, "id": flow_id, "ws": workspace_id},
        )
        published += 1
    return published


async def seed_dev(
    engine: AsyncEngine,
    registry: PluginRegistry,
    *,
    examples_dir: Path | None = None,
    ollama: bool = False,
    out: TextIO = sys.stdout,
) -> SeedSummary:
    """Install the dev fixtures in one transaction and print the credentials."""
    corpus_dir = flow_corpus_dir(examples_dir)
    flow_files = sorted(corpus_dir.glob("*.flow.json"))
    if not flow_files:
        raise SystemExit(
            f"no *.flow.json corpus found in {corpus_dir} — run from a source checkout"
        )

    flows_created = flows_existing = 0
    profiles_created = profiles_existing = 0
    async with engine.begin() as conn:
        user_id = await _ensure_user(conn)
        workspace_id = await _ensure_workspace(conn)
        # RLS context for every workspace-scoped row below (memberships,
        # model_profiles, flows) — same order the register handler uses.
        await set_tenant(conn, workspace_id)
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, 'owner') ON CONFLICT DO NOTHING"
            ),
            {"ws": workspace_id, "user": user_id},
        )

        has_default = (
            await conn.execute(
                text("SELECT 1 FROM model_profiles WHERE workspace_id = :ws AND is_default"),
                {"ws": workspace_id},
            )
        ).first()
        created = await _ensure_profile(
            conn,
            workspace_id,
            name=FAKEMODEL_PROFILE,
            provider="fake",
            model="fakemodel",
            params={},
            is_default=not has_default,
        )
        profiles_created += created
        profiles_existing += not created
        if ollama:
            created = await _ensure_profile(
                conn,
                workspace_id,
                name=OLLAMA_PROFILE,
                provider="ollama",
                model="llama3.2",
                params={"base_url": "http://localhost:11434"},
                is_default=False,
            )
            profiles_created += created
            profiles_existing += not created

        # stem -> flow id, for the reference rewrite and the publish pass below.
        # Pre-existing flows go in it too: a re-seed then repairs a sandbox
        # installed before either pass existed, instead of only ever helping a
        # brand-new one.
        ids_by_stem: dict[str, str] = {}
        for path in flow_files:
            stem = path.name.removesuffix(".flow.json")
            name = FLOW_NAMES.get(stem, stem.replace("-", " ").capitalize())
            definition = FlowDefinition.model_validate(json.loads(path.read_text()))
            _validate_definition(definition, registry)
            exists = (
                await conn.execute(
                    text("SELECT id FROM flows WHERE workspace_id = :ws AND name = :name"),
                    {"ws": workspace_id, "name": name},
                )
            ).first()
            if exists:
                ids_by_stem[stem] = str(exists.id)
                flows_existing += 1
                continue
            if definition.flow_type == "crew":
                # Fresh installs demonstrate the reference model: the crew lead
                # is a reusable agent, not inline config (P-AGENTS).
                await _attach_seed_agent(conn, workspace_id, name, definition)
            flow_type = definition.flow_type
            task_queue = TQ_CREW if flow_type == "crew" else TQ_DEFAULT
            flow_id = str(uuid7())
            await conn.execute(
                text(
                    "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                    " draft_definition)"
                    " VALUES (:id, :ws, :name, :flow_type, :task_queue,"
                    " CAST(:definition AS jsonb))"
                ),
                {
                    "id": flow_id,
                    "ws": workspace_id,
                    "name": name,
                    "flow_type": flow_type,
                    "task_queue": task_queue,
                    "definition": json.dumps(definition.model_dump(mode="json", by_alias=True)),
                },
            )
            ids_by_stem[stem] = flow_id
            flows_created += 1

        # Order matters: resolve the slugs first, so the version published below
        # carries the real id rather than freezing the placeholder into v1.
        await _resolve_child_flow_refs(conn, workspace_id, ids_by_stem)
        await _publish_seeded(conn, workspace_id, list(ids_by_stem.values()))

        # The crew-HiL browser-verify fixture (its own profile +
        # tool + agent, so it lives outside the examples corpus / prod gallery).
        hil_flow, hil_profile = await _ensure_hil_demo_crew(conn, workspace_id, registry)
        flows_created += hil_flow
        flows_existing += not hil_flow
        profiles_created += hil_profile
        profiles_existing += not hil_profile
        events_flow, events_profiles = await _ensure_member_events_demo_crew(
            conn, workspace_id, registry
        )
        flows_created += events_flow
        flows_existing += not events_flow
        profiles_created += events_profiles
        profiles_existing += 2 - events_profiles
        fetch_flow, fetch_profile = await _ensure_web_fetch_demo_crew(conn, workspace_id, registry)
        flows_created += fetch_flow
        flows_existing += not fetch_flow
        profiles_created += fetch_profile
        profiles_existing += not fetch_profile
        loop_flow, loop_profile = await _ensure_loop_guard_demo_crew(conn, workspace_id, registry)
        flows_created += loop_flow
        flows_existing += not loop_flow
        profiles_created += loop_profile
        profiles_existing += not loop_profile
        shape_flows, shape_profile = await _ensure_structured_answer_demo(
            conn, workspace_id, registry
        )
        flows_created += shape_flows
        flows_existing += 2 - shape_flows
        profiles_created += shape_profile
        profiles_existing += not shape_profile

        # A ready-to-use /v1 key. The plaintext is recoverable only
        # at creation, so idempotency here means: print it on the first run,
        # point at `/api/keys` after.
        dev_key: str | None = None
        has_key = (
            await conn.execute(
                text(
                    "SELECT 1 FROM api_keys WHERE workspace_id = :ws AND name = :name"
                    " AND revoked_at IS NULL"
                ),
                {"ws": workspace_id, "name": DEV_API_KEY_NAME},
            )
        ).first()
        if not has_key:
            dev_key, prefix, key_hash = generate_api_key(workspace_id)
            await conn.execute(
                text(
                    "INSERT INTO api_keys (workspace_id, name, key_hash, prefix, scopes)"
                    " VALUES (:ws, :name, :key_hash, :prefix, :scopes)"
                ),
                {
                    "ws": workspace_id,
                    "name": DEV_API_KEY_NAME,
                    "key_hash": key_hash,
                    "prefix": prefix,
                    # `admin` is required by `POST /v1/sync/import` — i.e. by
                    # `tamtree push`, the first thing a developer does with this
                    # key (USER-GUIDE). Scoped to the local `--dev`
                    # sandbox workspace only; production keys are minted at
                    # `/api/keys` with the narrowest scopes that fit the job.
                    "scopes": ["run:flow", "read:runs", "write:flows", "admin"],
                },
            )

    key_line = (
        f"  /v1 key:  {dev_key}  (shown once — it is not recoverable)"
        if dev_key
        else "  /v1 key:  already provisioned (mint another at /api/keys if lost)"
    )
    print(
        f"seeded workspace '{DEV_WORKSPACE_NAME}' ({workspace_id}):"
        f" {flows_created} flows created, {flows_existing} already present;"
        f" {profiles_created} model profiles created, {profiles_existing} already present\n"
        f"sign in at http://localhost:5173/login\n"
        f"  email:    {DEV_EMAIL}\n"
        f"  password: {DEV_PASSWORD}\n"
        f"{key_line}",
        file=out,
    )
    return SeedSummary(
        workspace_id=workspace_id,
        user_id=user_id,
        flows_created=flows_created,
        flows_existing=flows_existing,
        profiles_created=profiles_created,
        profiles_existing=profiles_existing,
    )
