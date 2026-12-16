"""The built-in tool registry and its native specs."""

import pytest
from pydantic import ValidationError
from tamtree_ai.tools.builtin import (
    BUILTIN_TOOLS,
    DEFAULT_BUILTIN_TOOLS,
    BuiltinToolEntry,
    builtin_tool_specs,
    with_builtin_tools,
)
from tamtree_plugin_sdk.tools import ToolSpec


def test_ids_are_provider_safe_and_defaults_are_the_read_only_pair_plus_code_run() -> None:
    for tool_id, tool in BUILTIN_TOOLS.items():
        assert tool.id == tool_id
        assert tool_id.replace("_", "").replace("-", "").isalnum()
    # revised by crew economy (2026-11-11): a new agent starts with the
    # read-only pair, which never needs approval, and `code_run`, whose
    # default mode asks a person once the agent has read web content.
    assert DEFAULT_BUILTIN_TOOLS == ("web_fetch", "current_datetime", "code_run")
    side_effecting = {t for t in DEFAULT_BUILTIN_TOOLS if BUILTIN_TOOLS[t].side_effecting}
    assert side_effecting == {"code_run"}
    assert BuiltinToolEntry(id="code_run").code_run_approval == "after_untrusted_content"


def test_specs_carry_the_policy_flags() -> None:
    specs = builtin_tool_specs(
        [
            BuiltinToolEntry(id="http_request", allow_autonomous=True),
            BuiltinToolEntry(id="current_datetime"),
        ]
    )
    by_id = {spec.id: spec for spec in specs}
    request = by_id["http_request"]
    assert request.kind == "native"
    assert request.entrypoint == "builtin.http_request"
    assert request.side_effecting and request.untrusted_source and request.allow_autonomous
    clock = by_id["current_datetime"]
    assert not clock.side_effecting and not clock.untrusted_source
    # The model is told the declared schema, not the open-object fallback.
    assert request.advertised_input_schema()["required"] == ["method", "url"]


def test_a_repeated_id_binds_once() -> None:
    specs = builtin_tool_specs(
        [BuiltinToolEntry(id="web_fetch"), BuiltinToolEntry(id="web_fetch", allow_autonomous=True)]
    )
    assert [(spec.id, spec.allow_autonomous) for spec in specs] == [("web_fetch", False)]


def test_unknown_id_is_refused() -> None:
    with pytest.raises(ValidationError, match="web_fetch"):
        BuiltinToolEntry.model_validate({"id": "web_scrape"})


def test_with_builtin_tools_never_doubles_an_id() -> None:
    catalog = ToolSpec(id="web_fetch", kind="native", entrypoint="custom.fetch")
    bound = with_builtin_tools(
        [catalog], [BuiltinToolEntry(id="web_fetch"), BuiltinToolEntry(id="current_datetime")]
    )
    assert [(spec.id, spec.entrypoint) for spec in bound] == [
        ("web_fetch", "custom.fetch"),
        ("current_datetime", "builtin.current_datetime"),
    ]


async def test_a_default_agent_where_code_cannot_run_is_told_and_not_given_it() -> None:
    """Crew economy: `code_run` has no native runtime, so its availability
    comes from a check the host registers; the harness drops it as it drops
    `web_search` without a key."""
    from tamtree_ai.crew.config import CrewConfig
    from tamtree_ai.crew.runtime_tools import _drop_unavailable_builtins
    from tamtree_ai.tools.builtin import unavailable_note
    from tamtree_ai.tools.runtime import CompositeToolRuntime
    from tamtree_kernel.builtin_tools import DEFAULT_BUILTIN_TOOLS as DEFAULTS

    async def off(workspace_id: str) -> str | None:
        return "Running code is switched off for this workspace."

    runtime = CompositeToolRuntime(availability={"builtin.code_run": off})
    config = CrewConfig.model_validate(
        {"instructions": "You lead.", "builtin_tools": [{"id": t} for t in DEFAULTS]}
    )
    await _drop_unavailable_builtins(config, runtime, "ws-1")
    assert [entry.id for entry in config.builtin_tools] == ["web_fetch", "current_datetime"]
    assert config.instructions == f"You lead.\n\n{unavailable_note('code_run')}"

    async def on(workspace_id: str) -> str | None:
        return None

    kept = CrewConfig.model_validate(
        {"instructions": "You lead.", "builtin_tools": [{"id": t} for t in DEFAULTS]}
    )
    await _drop_unavailable_builtins(
        kept, CompositeToolRuntime(availability={"builtin.code_run": on}), "ws-1"
    )
    assert [entry.id for entry in kept.builtin_tools] == list(DEFAULTS)
