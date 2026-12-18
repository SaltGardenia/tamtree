"""The AI nodes — LLM Chat streaming `TokenEvent`s through the
context, deterministic fake embeddings, and Classify/Extract structured
output with exactly one schema-validation retry. Router calls run through
the real LiteLLM Router with the fake provider's `mock_response` (scriptable
via profile params since); the retry counting uses a stub router."""

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from tamtree_ai import nodes as ai_nodes
from tamtree_ai.crew.prompt import PromptAssemblyInput, assemble_system_prompt, wrap_untrusted
from tamtree_ai.nodes import (
    AI_NODES,
    AgentNode,
    AgentStepNode,
    ClassifyNode,
    EmbedNode,
    ExtractNode,
    LlmChatNode,
)
from tamtree_ai.providers.embeddings import fake_embedding
from tamtree_ai.providers.models import FAKE_RESPONSE
from tamtree_kernel.events import TokenEvent
from tamtree_kernel.testing import FakeRunContext
from tamtree_plugin_sdk import Item, NodeConfigurationError


def _fake_profile(
    name: str = "fake default", *, is_default: bool = True, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    # A distinct id per name so the node's per-profile `_RouterCache` (keyed by
    # id) builds one router per cascade candidate.
    ident = str(uuid.uuid5(uuid.NAMESPACE_OID, name))
    return {
        "id": ident,
        "name": name,
        "provider": "fake",
        "model": "fakemodel",
        "params": params or {},
        "api_key": None,
        "is_default": is_default,
    }


def _ctx(
    params: dict[str, Any],
    profile: dict[str, Any] | None = None,
) -> FakeRunContext:
    profile = profile or _fake_profile()
    return FakeRunContext(params=params, model_profiles={profile["name"]: profile})


# -- manifests ----------------------------------------------------------------


def test_ai_nodes_are_ai_root_single_call_nodes() -> None:
    assert [node.manifest.name for node in AI_NODES] == [
        "tamtree.agent",
        "tamtree.agent_step",
        "tamtree.llm_chat",
        "tamtree.embed",
        "tamtree.classify",
        "tamtree.extract",
    ]
    for node in AI_NODES:
        assert node.manifest.kind == "ai_root"  # routes to run_agent_step
        assert node.manifest.category == "AI"


def test_agent_manifest_matches_crew_config_and_spec() -> None:
    manifest = AgentNode.manifest
    param_names = [field.name for field in manifest.params]
    # P-AGENTS: the lead's config lives on the referenced agent (agent_id);
    # crew composition (members), this crew's changes to the agent
    # (`overrides`) and the loop knobs stay on the node. `new_agent` is the
    # Composer's ask for an agent to create on Apply, hidden in the panel.
    assert param_names == [
        "agent_id",
        "agent_version_id",
        "members",
        "overrides",
        "new_agent",
        "max_iterations",
        "on_max_iterations",
        "max_cost_usd",
        "output_schema",
        "member_threads",
        "segment_max_turns",
        "human_input_timeout_s",
        "on_human_timeout",
        "timeout_default",
    ]
    defaults = {field.name: field.default for field in manifest.params}
    assert defaults["members"] == []
    assert defaults["max_iterations"] == 40
    assert defaults["segment_max_turns"] == 10
    assert defaults["member_threads"] == "per_call"  # `CrewSpec`'s default too
    assert defaults["human_input_timeout_s"] == 86_400.0
    # The same defaults `CrewSpec` falls back to when a flow stores neither.
    assert defaults["on_max_iterations"] == "fail"
    assert defaults["on_human_timeout"] == "continue"
    assert defaults["timeout_default"] == (
        "No human reply arrived in time; continue with your best judgment."
    )
    # The lead's attachments live on the referenced agent, not on canvas ports.
    assert [port.name for port in manifest.inputs] == ["main"]


async def test_agent_execute_refuses_non_retryably() -> None:
    """Defense in depth behind the plan-time refusal, and the same plain-language
    copy: the author reads it in the editor lint, the run error, or (never, in
    practice) here.

    `NodeConfigurationError`, not a bare exception — this node can never run in
    a pipeline whatever the attempt count, and the engine maps the type to a
    non-retryable step failure. It subclasses `ValueError`, which is what lets
    the type change without breaking any caller."""
    with pytest.raises(NodeConfigurationError, match="only runs inside a crew workflow"):
        await AgentNode().execute(FakeRunContext(params={}))


# -- LLM Chat -------------------------------------------------------------------


async def test_llm_chat_streams_tokens_and_outputs_text() -> None:
    ctx = _ctx({"prompt": "ping", "system_prompt": "be terse"})
    outputs = await LlmChatNode().execute(ctx)

    [item] = outputs["main"]
    assert item.json_["text"] == FAKE_RESPONSE
    assert item.json_["model_profile"] == "fake default"

    tokens = [event for event in ctx.events if isinstance(event, TokenEvent)]
    assert tokens, "chat must stream TokenEvents while executing"
    assert "".join(token.delta for token in tokens) == FAKE_RESPONSE
    assert all(token.step_id == ctx.node_id for token in tokens)


async def test_llm_chat_named_profile_and_missing_profile() -> None:
    named = _fake_profile("scripted", is_default=False)
    ctx = FakeRunContext(
        params={"prompt": "ping", "model_profile": "scripted"},
        model_profiles={"scripted": named},
    )
    outputs = await LlmChatNode().execute(ctx)
    assert outputs["main"][0].json_["model_profile"] == "scripted"

    with pytest.raises(KeyError):
        # No default profile configured and no name given.
        await LlmChatNode().execute(FakeRunContext(params={"prompt": "ping"}))


async def test_llm_chat_requires_a_prompt() -> None:
    with pytest.raises(ValueError, match="prompt"):
        await LlmChatNode().execute(_ctx({"prompt": ""}))


# -- Embed ----------------------------------------------------------------------


async def test_embed_fake_provider_is_deterministic() -> None:
    outputs = await EmbedNode().execute(_ctx({"text": "hello world"}))
    [item] = outputs["main"]
    assert item.json_["dims"] == ai_nodes.FAKE_EMBED_DIMS
    assert item.json_["embedding"] == fake_embedding("hello world")
    assert all(-1.0 <= value <= 1.0 for value in item.json_["embedding"])
    assert fake_embedding("hello world") != fake_embedding("goodbye world")


# -- Classify / Extract -----------------------------------------------------------


async def test_classify_picks_a_category() -> None:
    profile = _fake_profile(params={"mock_response": '{"category": "billing"}'})
    ctx = _ctx({"text": "refund my card", "categories": ["billing", "support"]}, profile)
    outputs = await ClassifyNode().execute(ctx)
    assert outputs["main"][0].json_["category"] == "billing"


async def test_classify_rejects_bad_categories() -> None:
    with pytest.raises(ValueError, match="categories"):
        await ClassifyNode().execute(_ctx({"text": "x", "categories": []}))


async def test_extract_parses_fenced_json() -> None:
    profile = _fake_profile(params={"mock_response": '```json\n{"name": "Ada"}\n```'})
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    }
    ctx = _ctx({"text": "Ada wrote the notes", "schema": schema}, profile)
    outputs = await ExtractNode().execute(ctx)
    assert outputs["main"][0].json_["data"] == {"name": "Ada"}


async def test_extract_rejects_a_non_schema() -> None:
    with pytest.raises(ValueError, match="schema"):
        await ExtractNode().execute(_ctx({"text": "x", "schema": {}}))


# -- Schema-validation retry x1 (`schema` row) ---------------------------------


class _ScriptedRouter:
    """Stands in for the LiteLLM Router: returns scripted replies in order
    and counts calls, so the retry contract is assertable."""

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.calls = 0
        self.messages_seen: list[list[dict[str, str]]] = []

    async def acompletion(self, **kwargs: Any) -> Any:
        self.messages_seen.append(list(kwargs["messages"]))
        reply = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> Any:
    def _install(replies: list[str]) -> _ScriptedRouter:
        router = _ScriptedRouter(replies)
        monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: router)
        return router

    return _install


async def test_invalid_output_retries_once_with_feedback(scripted: Any) -> None:
    router = scripted(['{"category": "nope"}', '{"category": "billing"}'])
    ctx = _ctx({"text": "refund", "categories": ["billing", "support"]})
    outputs = await ClassifyNode().execute(ctx)
    assert outputs["main"][0].json_["category"] == "billing"
    assert router.calls == 2
    # The retry turn carries the failed reply + the validation error back.
    retry_messages = router.messages_seen[1]
    assert retry_messages[-2]["role"] == "assistant"
    assert retry_messages[-2]["content"] == '{"category": "nope"}'
    assert "invalid" in retry_messages[-1]["content"]


async def test_still_invalid_after_retry_fails_the_step(scripted: Any) -> None:
    router = scripted(["not json at all"])
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    }
    with pytest.raises(ValueError, match="after one retry"):
        await ExtractNode().execute(_ctx({"text": "x", "schema": schema}))
    assert router.calls == 2  # exactly one retry, then fail


async def test_valid_json_wrong_schema_counts_as_invalid(scripted: Any) -> None:
    router = scripted([json.dumps({"name": 42})])
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    }
    with pytest.raises(ValueError, match="after one retry"):
        await ExtractNode().execute(_ctx({"text": "x", "schema": schema}))
    assert router.calls == 2


# -- Streamed token-usage capture (LLM Chat node) -----------------------


async def test_llm_chat_captures_usage_from_final_empty_choices_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The LLM-Chat node requests the final usage frame (`include_usage`) and
    records the tokens it carries — the OpenAI-style streamed-spend path."""

    class _UsageTailRouter:
        async def acompletion(self, **kwargs: Any) -> Any:
            assert kwargs.get("stream_options") == {"include_usage": True}

            async def gen() -> Any:
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"))], usage=None
                )
                yield SimpleNamespace(
                    choices=[], usage=SimpleNamespace(prompt_tokens=9, completion_tokens=4)
                )

            return gen()

    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: _UsageTailRouter())
    outputs = await LlmChatNode().execute(_ctx({"prompt": "ping"}))
    assert outputs["main"][0].json_["text"] == "hi"
    assert outputs["main"][0].json_["usage"] == {"tokens_in": 9, "tokens_out": 4}


# -- Routing & cascades -------------------------------------------------


class _StreamRouter:
    """A Router whose `acompletion(stream=True)` either raises (a provider
    failure) or yields one scripted content chunk."""

    def __init__(self, *, fail: bool = False, text: str = "") -> None:
        self.fail = fail
        self.text = text
        self.calls = 0

    async def acompletion(self, **kwargs: Any) -> Any:
        self.calls += 1
        if self.fail:
            raise RuntimeError("provider down")

        async def gen() -> Any:
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=self.text))],
                usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2),
            )

        return gen()


def _by_profile(monkeypatch: pytest.MonkeyPatch, routers: dict[str, Any]) -> None:
    """Route `build_router([profile])` to the stub keyed by the profile name,
    so a cascade over two profiles gets two distinct scripted routers."""
    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: routers[profiles[0].name])


def _route_ctx(params: dict[str, Any]) -> FakeRunContext:
    profiles = {
        "cheap": _fake_profile("cheap", is_default=False),
        "smart": _fake_profile("smart", is_default=False),
    }
    return FakeRunContext(
        params={**params, "model_tier": "balanced"},
        model_profiles=profiles,
        model_collections={"balanced": ["cheap", "smart"]},
    )


async def test_classify_cascades_to_next_profile_on_schema_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    routers = {
        "cheap": _ScriptedRouter(["not json"]),  # invalid on both the call + retry
        "smart": _ScriptedRouter(['{"category": "billing"}']),
    }
    _by_profile(monkeypatch, routers)
    ctx = _route_ctx({"text": "refund", "categories": ["billing", "support"]})
    outputs = await ClassifyNode().execute(ctx)
    assert outputs["main"][0].json_["category"] == "billing"
    assert outputs["main"][0].json_["model_profile"] == "smart"  # failed over
    assert routers["cheap"].calls == 2  # first call + one retry, both invalid
    assert routers["smart"].calls == 1


async def test_structured_cascade_exhausted_raises_last_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    routers = {"cheap": _ScriptedRouter(["not json"]), "smart": _ScriptedRouter(["also bad"])}
    _by_profile(monkeypatch, routers)
    schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    with pytest.raises(ValueError, match="after one retry"):
        await ExtractNode().execute(_route_ctx({"text": "x", "schema": schema}))
    assert routers["cheap"].calls == 2
    assert routers["smart"].calls == 2  # both candidates tried, then the last error surfaced


async def test_llm_chat_fails_over_before_first_token(monkeypatch: pytest.MonkeyPatch) -> None:
    routers = {"cheap": _StreamRouter(fail=True), "smart": _StreamRouter(text="hello")}
    _by_profile(monkeypatch, routers)
    outputs = await LlmChatNode().execute(_route_ctx({"prompt": "hi"}))
    assert outputs["main"][0].json_["text"] == "hello"
    assert outputs["main"][0].json_["model_profile"] == "smart"
    assert routers["cheap"].calls == 1
    assert routers["smart"].calls == 1


async def test_llm_chat_pinned_profile_does_not_route(monkeypatch: pytest.MonkeyPatch) -> None:
    # An explicit model_profile wins over the tier — no cascade, "cheap" unused.
    routers = {"cheap": _StreamRouter(fail=True), "smart": _StreamRouter(text="pinned")}
    _by_profile(monkeypatch, routers)
    ctx = _route_ctx({"prompt": "hi", "model_profile": "smart"})
    outputs = await LlmChatNode().execute(ctx)
    assert outputs["main"][0].json_["model_profile"] == "smart"
    assert routers["cheap"].calls == 0


# -- Agent step ----------------------------------------------------------------


SKILL_MD = "---\nname: summarizing\ndescription: how to summarize\n---\nKeep it to three lines."


def _agent(**overrides: Any) -> dict[str, Any]:
    """A `resolve_agent` result, in the exact shape `PostgresAgentResolver`
    returns — including the two crew-only keys the Agent step ignores."""
    return {
        "instructions": "Summarize the input.",
        "model_profile": None,
        "model_tier": None,
        "persona": "",
        "policies": [],
        "allow_general_subagents": True,  # crew-only — the step must not care
        "memory_mode": "always",  # crew-only — the step must not care
        "skills": [],
        "tools": [],
    } | overrides


class _CapturingRouter:
    """Records the messages each call was given, then streams `text`."""

    def __init__(self, text: str = "summary") -> None:
        self.text = text
        self.messages: list[list[Any]] = []

    async def acompletion(self, **kwargs: Any) -> Any:
        self.messages.append(kwargs["messages"])

        async def gen() -> Any:
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=self.text))],
                usage=SimpleNamespace(prompt_tokens=7, completion_tokens=2),
            )

        return gen()


def _agent_ctx(
    params: dict[str, Any] | None = None,
    *,
    agent: dict[str, Any] | None = None,
    inputs: dict[str, list[Item]] | None = None,
    skills: dict[str, dict[str, Any]] | None = None,
    profiles: dict[str, dict[str, Any]] | None = None,
    model_collections: dict[str, list[str]] | None = None,
) -> FakeRunContext:
    profile = _fake_profile()
    return FakeRunContext(
        params={"agent_id": "a1", "prompt": "", "model_tier": "", **(params or {})},
        inputs=inputs,
        model_profiles=profiles or {profile["name"]: profile},
        model_collections=model_collections or {},
        agents={"a1": agent if agent is not None else _agent()},
        skills=skills or {},
    )


def test_agent_step_manifest_is_an_ai_root_with_the_agent_picker() -> None:
    manifest = AgentStepNode.manifest
    assert manifest.kind == "ai_root"  # inherits the run_agent_step envelope
    assert manifest.display_name == "Agent step"
    assert [field.name for field in manifest.params] == [
        "agent_id",
        "prompt",
        "dry_run",
        "max_tool_calls",
        "output_schema",
        "model_tier",
        "agent_version_id",
    ]
    agent_param = manifest.params[0]
    # The same picker the crew lead uses (`agent_reference`), and required —
    # unlike the lead, this node has nothing to run without one.
    assert agent_param.type == "agent_reference"
    assert agent_param.required is True
    # The preview toggle sits next to the input it previews, and is off by
    # default: a step nobody touched still calls the model.
    dry_run_param = manifest.params[2]
    assert dry_run_param.type == "boolean"
    assert dry_run_param.default is False


async def test_agent_step_summarizes_an_upstream_item(monkeypatch: pytest.MonkeyPatch) -> None:
    """The summarization path: the agent's own prompt parts compose the system
    message, and a blank `prompt` sends the upstream item's text."""
    router = _CapturingRouter()
    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: router)
    ctx = _agent_ctx(
        agent=_agent(
            persona="You are careful.",
            policies=["Never invent facts."],
            skills=["sv1"],
        ),
        skills={
            "sv1": {
                "id": "sv1",
                "name": "summarizing",
                "content_md": SKILL_MD,
                "scan_status": "clean",
            }
        },
        inputs={"main": [Item.model_validate({"json": {"text": "a long article"}})]},
    )
    outputs = await AgentStepNode().execute(ctx)

    [system, user] = router.messages[0]
    # Order ①→②→③→④, and the body of the SKILL.md — not its frontmatter.
    assert system["content"] == assemble_system_prompt(
        PromptAssemblyInput(
            policies=["Never invent facts."],
            persona="You are careful.",
            instructions="Summarize the input.",
            skills=["Keep it to three lines."],
            include_harness_sections=False,
        )
    )
    # No harness sections: a step has no todo list or filesystem to offer.
    assert "Harness tools" not in system["content"]
    # What flowed down the pipeline is data, not instructions.
    assert user["content"] == wrap_untrusted("a long article", source="pipeline")

    [item] = outputs["main"]
    assert item.json_ == {
        "text": "summary",
        "agent_id": "a1",
        "model_profile": "fake default",
        "usage": {"tokens_in": 7, "tokens_out": 2},
    }
    assert ctx.usage == [
        {
            "tokens_in": 7,
            "tokens_out": 2,
            "provider": "fake",
            "model": "fakemodel",
            "cost_usd": None,
        }
    ]


async def test_agent_step_prompt_param_replaces_the_item_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = _CapturingRouter()
    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: router)
    ctx = _agent_ctx(
        {"prompt": "Summarize in one line."},
        inputs={"main": [Item.model_validate({"json": {"text": "ignored"}})]},
    )
    await AgentStepNode().execute(ctx)
    assert router.messages[0][1]["content"] == wrap_untrusted(
        "Summarize in one line.", source="pipeline"
    )


async def test_agent_step_reads_item_text_like_the_harness_reads_a_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blank `prompt` + the crew harness's key order (`message`/`text`/
    `prompt`), with the whole payload as JSON when none of them is present —
    an agent sees the same thing wherever its input came from."""
    router = _CapturingRouter()
    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: router)
    ctx = _agent_ctx(
        inputs={
            "main": [
                Item.model_validate({"json": {"message": "m", "text": "t", "prompt": "p"}}),
                Item.model_validate({"json": {"text": "t", "prompt": "p"}}),
                Item.model_validate({"json": {"other": 1}}),
            ]
        }
    )
    await AgentStepNode().execute(ctx)
    assert [messages[1]["content"] for messages in router.messages] == [
        wrap_untrusted("m", source="pipeline"),
        wrap_untrusted("t", source="pipeline"),
        wrap_untrusted('{"other": 1}', source="pipeline"),
    ]


async def test_agent_step_resolves_the_agent_once_for_the_whole_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = _CapturingRouter()
    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: router)
    ctx = _agent_ctx(
        inputs={"main": [Item.model_validate({"json": {"text": str(n)}}) for n in range(3)]}
    )
    resolves: list[str] = []
    original = ctx.resolve_agent

    async def counting(agent_id: str, *, version_id: str | None = None) -> Any:
        resolves.append(agent_id)
        return await original(agent_id, version_id=version_id)

    monkeypatch.setattr(ctx, "resolve_agent", counting)
    outputs = await AgentStepNode().execute(ctx)

    assert len(outputs["main"]) == 3  # one call, one output item, per input item
    assert len(router.messages) == 3
    assert resolves == ["a1"]  # config + prompt assembly are the same for every item


async def test_agent_step_dry_run_emits_the_input_and_calls_no_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The preview: the step passes its resolved input through as its output,
    with no model call and nothing on the usage ledger."""
    monkeypatch.setattr(
        ai_nodes,
        "build_router",
        lambda profiles: pytest.fail("dry_run must not reach a model"),
    )
    ctx = _agent_ctx(
        {"dry_run": True},
        agent=_agent(persona="You are careful."),
        inputs={"main": [Item.model_validate({"json": {"text": "a long article"}})]},
    )
    outputs = await AgentStepNode().execute(ctx)

    [item] = outputs["main"]
    assert item.json_ == {
        # What the agent would have been sent, unwrapped — downstream steps
        # still get something to read while the plumbing is being built.
        "text": "a long article",
        "agent_id": "a1",
        "model_profile": None,
        "usage": {"tokens_in": 0, "tokens_out": 0},
        "dry_run": True,
        # The assembled system prompt rides along: the other half of "what
        # would this call have looked like", free to compute.
        "system_prompt": assemble_system_prompt(
            PromptAssemblyInput(
                policies=[],
                persona="You are careful.",
                instructions="Summarize the input.",
                skills=[],
                include_harness_sections=False,
            )
        ),
    }
    assert ctx.usage == []


async def test_agent_step_dry_run_previews_the_prompt_param_for_every_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The preview is there to check the input the step was configured with, so
    `prompt` still wins over the item text — and the step stays one-in one-out,
    keeping the shape of the graph downstream the same as a real run."""
    monkeypatch.setattr(
        ai_nodes,
        "build_router",
        lambda profiles: pytest.fail("dry_run must not reach a model"),
    )
    ctx = _agent_ctx(
        {"prompt": "Summarize in one line.", "dry_run": True},
        inputs={"main": [Item.model_validate({"json": {"text": str(n)}}) for n in range(3)]},
    )
    outputs = await AgentStepNode().execute(ctx)
    assert [item.json_["text"] for item in outputs["main"]] == ["Summarize in one line."] * 3


async def test_agent_step_refuses_a_missing_or_unpublished_agent() -> None:
    ctx = _agent_ctx({"agent_id": "gone"})
    with pytest.raises(ValueError, match="no published version"):
        await AgentStepNode().execute(ctx)

    with pytest.raises(ValueError, match="must resolve to an agent"):
        await AgentStepNode().execute(_agent_ctx({"agent_id": ""}))


async def test_agent_step_refuses_a_skill_whose_scan_flipped() -> None:
    """The CRUD layer rejects attaching non-clean content, so a non-clean row
    here means the scan flipped after pinning — the same refusal the crew
    harness makes, rather than injecting it."""
    ctx = _agent_ctx(
        agent=_agent(skills=["sv1"]),
        skills={
            "sv1": {
                "id": "sv1",
                "name": "summarizing",
                "content_md": SKILL_MD,
                "scan_status": "quarantined",
            }
        },
    )
    with pytest.raises(ValueError, match="not clean"):
        await AgentStepNode().execute(ctx)


async def test_agent_step_step_tier_overrides_the_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    routers = {"cheap": _StreamRouter(text="cheap reply"), "smart": _StreamRouter(text="smart")}
    _by_profile(monkeypatch, routers)
    profiles = {
        "cheap": _fake_profile("cheap", is_default=False),
        "smart": _fake_profile("smart", is_default=False),
    }
    rules = {"fast": ["cheap"], "deep": ["smart"]}

    # The agent's own tier routes the step when the param is blank...
    ctx = _agent_ctx(agent=_agent(model_tier="fast"), profiles=profiles, model_collections=rules)
    outputs = await AgentStepNode().execute(ctx)
    assert outputs["main"][0].json_["model_profile"] == "cheap"

    # ...and the step's own tier wins when it is set.
    ctx = _agent_ctx(
        {"model_tier": "deep"},
        agent=_agent(model_tier="fast"),
        profiles=profiles,
        model_collections=rules,
    )
    outputs = await AgentStepNode().execute(ctx)
    assert outputs["main"][0].json_["model_profile"] == "smart"


async def test_agent_step_agent_profile_pin_beats_both_tiers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pinning a model on the agent is a stronger statement than any tier —
    the same precedence `ctx.model_route` gives LLM Chat."""
    routers = {"cheap": _StreamRouter(fail=True), "smart": _StreamRouter(text="pinned")}
    _by_profile(monkeypatch, routers)
    ctx = _agent_ctx(
        {"model_tier": "fast"},
        agent=_agent(model_profile="smart", model_tier="fast"),
        profiles={
            "cheap": _fake_profile("cheap", is_default=False),
            "smart": _fake_profile("smart", is_default=False),
        },
        model_collections={"fast": ["cheap"]},
    )
    outputs = await AgentStepNode().execute(ctx)
    assert outputs["main"][0].json_["model_profile"] == "smart"
    assert routers["cheap"].calls == 0
