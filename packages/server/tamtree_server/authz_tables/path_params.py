"""Which resource each `/api` and `/v1` path parameter names (`authz`)."""

from __future__ import annotations

#: Path parameter -> resource type (a `RESOURCE_TYPES` key) or `None` (not a
#: resource: a child looked up under its parent, or a name). Every parameter
#: of every mounted `/api` and `/v1` route is a key (the bijection test in
#: `test_authz_resources.py`); a parameter missing here is denied by the gate.
#: Content resources.
PATH_PARAMS: dict[str, str | None] = {
    # project-bearing and inheriting (their project comes from a flow)
    "flow_id": "flow",
    "folder_id": "folder",
    "project_id": "project",
    "run_id": "run",
    "conversation_id": "conversation",
    "proposal_id": "change_proposal",
    "widget_id": "widget",
    "trigger_id": "trigger",
    "suite_id": "eval_suite",
    "event_id": "guardrail_event",
    "tool_id": "tool",
    "asset_id": "asset",
    # shared: no project
    "agent_id": "agent",
    "persona_id": "persona",
    "skill_id": "skill",
    "kb_id": "knowledge_base",
    "credential_id": "credential",
    "target_id": "target",
    "profile_id": "profile",
    "collection_id": "model_collection",
    "pricing_id": "model_pricing",
    "connection_id": "connection",
    "server_id": "mcp_server",
    "policy_id": "policy",
    "tag_id": "tag",
    "template_id": "template",
    "install_id": "template_install",
    "app_id": "app",
    "key_id": "api_key",
    "end_user_id": "end_user",
    "memory_id": "memory",
    # children of the root parameter, looked up under it by the handler
    "revision_id": None,
    "version": None,
    "node_id": None,
    "turn_id": None,
    "seq": None,
    "binary_id": None,
    "case_id": None,
    "eval_run_id": None,
    "document_id": None,
    "step_id": None,
    "param": None,
    # workspace-level, or a name
    "user_id": None,
    "invite_id": None,
    "detector": None,
    "family": None,
    "name": None,
    "source": None,
    "kind": None,
    "resource_id": None,
    "plugin_name": None,
    "node_type": None,
    # The caller's own sign-in: a configured provider's id, and one of the
    # caller's linked identities (checked against the session user in-handler).
    "provider_id": None,
    "identity_id": None,
    # One of the caller's own Ask topics (checked against the session user
    # in-handler, by joining on `assistants.user_id`).
    "session_id": None,
}
