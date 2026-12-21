"""OpenRouter's billed figure survives a *streamed* call.

 read `usage.cost` off the streamed frames, and every test of it scripted the
Router — so it proved the reader, never the delivery. Against the real LiteLLM
1.91.0 stack the figure never arrives: `CustomStreamWrapper.__anext__` strips
`usage` from each outgoing chunk and synthesises the final usage frame from
`calculate_total_usage`, which rebuilds `Usage` out of three token counts and
drops everything else. That is why every `llm_chat` row ledgered `catalog`
while the non-streamed gateways ledgered `billed`.

These run the **whole** stack — `build_router`, litellm's OpenRouter transport,
its stream wrapper — against a local server speaking OpenRouter's SSE shape. No
provider key, no network, and nothing about litellm mocked, which is the only
way this class of defect is visible at all.

`test_litellm_puts_its_own_estimate_on_an_unpriced_frame` is the other half: it
pins the upstream behaviour that makes the frame's `cost` untrustworthy, so a
version bump that changes it fails here rather than in a ledger.
"""

import asyncio
import json
import threading
import uuid
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from tamtree_ai.nodes import LlmChatNode
from tamtree_ai.providers.models import ModelProfile, build_router
from tamtree_kernel.testing import FakeRunContext

_TEXT_FRAME = {
    "id": "gen-1",
    "object": "chat.completion.chunk",
    "created": 1,
    "model": "openai/gpt-4o-mini",
    "choices": [
        {"index": 0, "delta": {"role": "assistant", "content": "Hi"}, "finish_reason": None}
    ],
}
_STOP_FRAME = {
    "id": "gen-1",
    "object": "chat.completion.chunk",
    "created": 1,
    "model": "openai/gpt-4o-mini",
    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
}


def _usage_frame(cost: Any) -> dict[str, Any]:
    """OpenRouter's final frame: no choices, the counts and — when it prices the
    call at all — `cost` alongside them."""
    usage: dict[str, Any] = {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15}
    if cost is not None:
        usage["cost"] = cost
    return {
        "id": "gen-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "openai/gpt-4o-mini",
        "choices": [],
        "usage": usage,
    }


@pytest.fixture
def openrouter(request: pytest.FixtureRequest) -> Any:
    """A local server answering `/chat/completions` in OpenRouter's SSE shape.

    Returns a callable taking the billed cost to report and giving back the
    profile dict pointed at it, plus the request bodies it received — the
    `usage: {include: true}` opt-in is asserted from those rather than assumed.
    """
    bodies: list[dict[str, Any]] = []
    state: dict[str, Any] = {"cost": None}

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", 0))
            bodies.append(json.loads(self.rfile.read(length) or b"{}"))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for frame in (_TEXT_FRAME, _STOP_FRAME, _usage_frame(state["cost"])):
                self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    request.addfinalizer(server.shutdown)
    base = f"http://127.0.0.1:{server.server_port}"

    def profile_for(cost: Any, *, name: str = "probe") -> dict[str, Any]:
        state["cost"] = cost
        return {
            "id": str(uuid.uuid5(uuid.NAMESPACE_OID, name)),
            "name": name,
            "provider": "openrouter",
            "model": "openai/gpt-4o-mini",
            "params": {"api_base": base},
            "api_key": "sk-not-a-real-key",
            "is_default": True,
        }

    profile_for.bodies = bodies  # type: ignore[attr-defined]
    return profile_for


async def _chat(profile: dict[str, Any]) -> dict[str, Any]:
    ctx = FakeRunContext(params={"prompt": "ping"}, model_profiles={profile["name"]: profile})
    await LlmChatNode().execute(ctx)
    [record] = ctx.usage
    return record


async def test_a_streamed_call_ledgers_what_openrouter_charged(openrouter: Any) -> None:
    record = await _chat(openrouter(0.00123456))
    assert record["cost_usd"] == Decimal("0.00123456")
    assert (record["tokens_in"], record["tokens_out"]) == (11, 4)


async def test_the_request_carries_the_usage_opt_in(openrouter: Any) -> None:
    """The half that was never broken, asserted so it stays that way: litellm's
    OpenRouter adapter asks for the cost on our behalf. Without this the frame
    carries counts and nothing else, and the capture has nothing to catch."""
    await _chat(openrouter(0.001))
    [body] = openrouter.bodies
    assert body["usage"] == {"include": True}
    assert body["stream_options"] == {"include_usage": True}


async def test_a_call_openrouter_does_not_price_stays_unpriced(openrouter: Any) -> None:
    """`None`, not zero — the ladder has to be free to fall through to the
    catalog rung, and a zero would stop it there claiming the call was free."""
    assert (await _chat(openrouter(None)))["cost_usd"] is None


async def test_concurrent_streams_do_not_read_each_other_s_cost() -> None:
    """The capture is context-local. Two steps streaming at once are two asyncio
    tasks, and each must ledger its own figure — a module-global box would hand
    both whichever finished last."""
    costs = [0.11, 0.22, 0.33, 0.44]
    servers = []

    def _server(cost: float) -> dict[str, Any]:
        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("content-length", 0)))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for frame in (_TEXT_FRAME, _STOP_FRAME, _usage_frame(cost)):
                    self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode())
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        server = HTTPServer(("127.0.0.1", 0), _Handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return {
            "id": str(uuid.uuid5(uuid.NAMESPACE_OID, str(cost))),
            "name": f"probe-{cost}",
            "provider": "openrouter",
            "model": "openai/gpt-4o-mini",
            "params": {"api_base": f"http://127.0.0.1:{server.server_port}"},
            "api_key": "sk-not-a-real-key",
            "is_default": True,
        }

    try:
        records = await asyncio.gather(*(_chat(_server(cost)) for cost in costs))
    finally:
        for server in servers:
            server.shutdown()
    assert [record["cost_usd"] for record in records] == [Decimal(str(cost)) for cost in costs]


async def test_litellm_delivers_the_priced_streamed_cost(openrouter: Any) -> None:
    """Upstream, pinned: from 1.100.5 the frame carries OpenRouter's figure when
    OpenRouter priced the call (1.91.0 dropped it). `_stream_turn` still reads the
    capture instead; see the next test for why the frame cannot be trusted."""
    profile = openrouter(0.00123456)
    router = build_router([ModelProfile(**profile)])
    response = await router.acompletion(
        model=profile["name"],
        messages=[{"role": "user", "content": "ping"}],
        stream=True,
        stream_options={"include_usage": True},
    )
    frames = [
        usage async for chunk in response if (usage := getattr(chunk, "usage", None)) is not None
    ]
    assert frames, "litellm stopped emitting a usage frame at all"
    assert getattr(frames[-1], "cost", None) == pytest.approx(0.00123456)
    assert (frames[-1].prompt_tokens, frames[-1].completion_tokens) == (11, 4)


async def test_litellm_puts_its_own_estimate_on_an_unpriced_frame(openrouter: Any) -> None:
    """Upstream, pinned: from 1.101 a streamed call the provider did not price
    still ends on a frame with a `cost`, litellm's own estimate from its price
    map (11 in / 4 out of `gpt-4o-mini`). That is why `_stream_turn` takes the
    billed figure from the capture only: read off the frame, this estimate would
    be ledgered as `billed`. If this starts failing, the frame may be honest
    again, and the capture can be reconsidered."""
    profile = openrouter(None)
    router = build_router([ModelProfile(**profile)])
    response = await router.acompletion(
        model=profile["name"],
        messages=[{"role": "user", "content": "ping"}],
        stream=True,
        stream_options={"include_usage": True},
    )
    frames = [
        usage async for chunk in response if (usage := getattr(chunk, "usage", None)) is not None
    ]
    assert frames, "litellm stopped emitting a usage frame at all"
    assert getattr(frames[-1], "cost", None) == pytest.approx(4.05e-06)


async def test_a_cost_on_the_frame_alone_is_not_billed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A `usage.cost` with nothing behind it from the provider's own frame stays
    unpriced, so the ladder falls through to the catalog rung and labels it an
    estimate. This scripted Router never reaches the capture, like any provider
    but OpenRouter."""
    from types import SimpleNamespace

    from tamtree_ai import nodes as ai_nodes

    class _Router:
        async def acompletion(self, **kwargs: Any) -> Any:
            async def gen() -> Any:
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"))], usage=None
                )
                yield SimpleNamespace(
                    choices=[],
                    usage=SimpleNamespace(prompt_tokens=9, completion_tokens=4, cost=0.00042),
                )

            return gen()

    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: _Router())
    profile: dict[str, Any] = {
        "id": str(uuid.uuid5(uuid.NAMESPACE_OID, "direct")),
        "name": "direct",
        "provider": "fake",
        "model": "some-model",
        "params": {},
        "api_key": None,
        "is_default": True,
    }
    assert (await _chat(profile))["cost_usd"] is None
