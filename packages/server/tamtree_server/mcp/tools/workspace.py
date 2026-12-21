"""Workspace tools: skills, credentials (metadata and setup links only),
settings (an allow-list), and API keys (list and revoke, never mint)."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from tamtree_server.auth.keys_api import KeyList
from tamtree_server.mcp.registry import Params, mcp_tool
from tamtree_server.v1.authoring import (
    BudgetIn,
    CredentialMetaPage,
    CredentialSetupIn,
    CredentialSetupOut,
    CredentialTestOut,
    DefaultModelIn,
    ModelPageOut,
    ModelRefOut,
    PluginEnabledIn,
    PluginStateOut,
    SettingsOut,
    SkillImportIn,
    SkillImportOut,
    SkillOut,
    SkillPage,
    SkillWriteIn,
)


class NoArgs(BaseModel):
    pass


class Done(BaseModel):
    ok: bool = True


# -- skills ---------------------------------------------------------------------


@mcp_tool(
    "skills_list",
    route=("GET", "/v1/skills"),
    scope="read:workspace",
    input=NoArgs,
    output=SkillPage,
    read_only=True,
)
def skills_list(args: NoArgs) -> Params:
    """The workspace's skills with their scan status and which agents use them."""
    return args


class SkillIdIn(BaseModel):
    skill_id: str


@mcp_tool(
    "skills_get",
    route=("GET", "/v1/skills/{skill_id}"),
    scope="read:workspace",
    input=SkillIdIn,
    output=SkillOut,
    read_only=True,
)
def skills_get(args: SkillIdIn) -> Params:
    """One skill, with its markdown."""
    return args


@mcp_tool(
    "skills_create",
    route=("POST", "/v1/skills"),
    scope="write:skills",
    input=SkillWriteIn,
    output=SkillOut,
    read_only=False,
)
def skills_create(args: SkillWriteIn) -> Params:
    """Create a skill from markdown with `name`/`description` frontmatter. It
    is scanned before an agent may use it; a quarantined skill says why."""
    return args


class SkillUpdateIn(SkillWriteIn):
    skill_id: str


@mcp_tool(
    "skills_update",
    route=("PATCH", "/v1/skills/{skill_id}"),
    scope="write:skills",
    input=SkillUpdateIn,
    output=SkillOut,
    read_only=False,
)
def skills_update(args: SkillUpdateIn) -> Params:
    """Save a new version of a skill (earlier versions are kept)."""
    return args


@mcp_tool(
    "skills_import_source",
    route=("POST", "/v1/skills/import-source"),
    scope="write:skills",
    input=SkillImportIn,
    output=SkillImportOut,
    read_only=False,
    open_world=True,
)
def skills_import_source(args: SkillImportIn) -> Params:
    """Import skills from a git repository (`config: {repo_url, ref, path}`).
    Each one is scanned and quarantined like a hand-made skill."""
    return args


# -- credentials ------------------------------------------------------------------


@mcp_tool(
    "credentials_list",
    route=("GET", "/v1/credentials"),
    scope="read:workspace",
    input=NoArgs,
    output=CredentialMetaPage,
    read_only=True,
)
def credentials_list(args: NoArgs) -> Params:
    """Credentials in this workspace: id, name, type, whether a secret is
    stored and whether setup is finished. Never a secret value."""
    return args


@mcp_tool(
    "credentials_begin_setup",
    route=("POST", "/v1/credentials/setup"),
    scope="write:credentials",
    input=CredentialSetupIn,
    output=CredentialSetupOut,
    read_only=False,
    idempotent=True,
)
def credentials_begin_setup(args: CredentialSetupIn) -> Params:
    """Get a studio link where a person adds a credential of this type — they
    type the secret or sign in there. Give them the link; never ask for a
    secret, key or password in the chat. Then poll `credentials_list`."""
    return args


class CredentialIdIn(BaseModel):
    credential_id: str


@mcp_tool(
    "credentials_test",
    route=("POST", "/v1/credentials/{credential_id}/test"),
    scope="write:credentials",
    input=CredentialIdIn,
    output=CredentialTestOut,
    read_only=True,
    open_world=True,
)
def credentials_test(args: CredentialIdIn) -> Params:
    """Check that a stored credential still works against its service."""
    return args


@mcp_tool(
    "credentials_delete",
    route=("DELETE", "/v1/credentials/{credential_id}"),
    scope="write:credentials",
    input=CredentialIdIn,
    output=Done,
    read_only=False,
    destructive=True,
)
def credentials_delete(args: CredentialIdIn) -> Params:
    """Delete a credential. Refused while an MCP server or skill depends on
    it. Confirm with the person first: flows using it will fail."""
    return args


# -- settings ---------------------------------------------------------------------


@mcp_tool(
    "settings_get",
    route=("GET", "/v1/settings"),
    scope="read:workspace",
    input=NoArgs,
    output=SettingsOut,
    read_only=True,
)
def settings_get(args: NoArgs) -> Params:
    """The workspace's budget, default chat model and plugin switches."""
    return args


class BudgetOutWrap(BaseModel):
    model_config = ConfigDict(extra="allow")

    budget: dict[str, Any] | None = None


@mcp_tool(
    "budgets_set",
    route=("PUT", "/v1/budgets"),
    scope="write:settings",
    input=BudgetIn,
    output=BudgetOutWrap,
    read_only=False,
    idempotent=True,
)
def budgets_set(args: BudgetIn) -> Params:
    """Set the monthly spend cap in USD. New runs are refused once it is spent."""
    return args


class ModelsListIn(BaseModel):
    modality: str | None = Field(default=None, description="`chat`, `embedding` or `rerank`.")


@mcp_tool(
    "models_list",
    route=("GET", "/v1/models"),
    scope="read:workspace",
    input=ModelsListIn,
    output=ModelPageOut,
    read_only=True,
)
def models_list(args: ModelsListIn) -> Params:
    """The workspace's model profiles (provider, model, which is default)."""
    return args


@mcp_tool(
    "models_set_default",
    route=("PUT", "/v1/models/default"),
    scope="write:settings",
    input=DefaultModelIn,
    output=ModelRefOut,
    read_only=False,
    idempotent=True,
)
def models_set_default(args: DefaultModelIn) -> Params:
    """Make a chat model profile the workspace default."""
    return args


class PluginToggleIn(PluginEnabledIn):
    name: str


@mcp_tool(
    "plugins_set_enabled",
    route=("PATCH", "/v1/plugins/{plugin_name}"),
    scope="write:settings",
    input=PluginToggleIn,
    output=PluginStateOut,
    read_only=False,
    idempotent=True,
)
def plugins_set_enabled(args: PluginToggleIn) -> Params:
    """Turn a plugin's nodes on or off for this workspace. Flows using a
    disabled plugin's nodes stop validating."""
    return {"plugin_name": args.name, "enabled": args.enabled}


# -- keys -------------------------------------------------------------------------


@mcp_tool(
    "keys_list",
    route=("GET", "/v1/keys"),
    scope="manage:keys",
    input=NoArgs,
    output=KeyList,
    read_only=True,
)
def keys_list(args: NoArgs) -> Params:
    """The workspace's API keys: name, prefix, scopes, owner, expiry, last use."""
    return args


class KeyIdIn(BaseModel):
    key_id: str


@mcp_tool(
    "keys_revoke",
    route=("DELETE", "/v1/keys/{key_id}"),
    scope="manage:keys",
    input=KeyIdIn,
    output=Done,
    read_only=False,
    destructive=True,
    idempotent=True,
)
def keys_revoke(args: KeyIdIn) -> Params:
    """Revoke an API key; it stops working on its next request. Confirm with
    the person first — this may be the key this session is using."""
    return args
