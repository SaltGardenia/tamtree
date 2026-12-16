"""Live smoke: one real round-trip through the provider path
against an API model and local Ollama.

Deterministic CI runs entirely on `FakeModel`, so this is the one
module that touches the network. It is gated on `TAMTREE_LIVE_SMOKE=1` — unset
in `make gates` and on every PR, set by the manually started `live-smoke`
workflow, which supplies the provider env from secrets and starts Ollama.
Each test also self-skips when its own credentials/host are absent, so a
partial config still runs what it can.
"""

import os

import pytest
from langchain_core.messages import HumanMessage
from tamtree_ai.providers.chat_model import get_chat_model
from tamtree_ai.providers.models import ModelProfile

pytestmark = pytest.mark.skipif(
    os.getenv("TAMTREE_LIVE_SMOKE") != "1",
    reason="live smoke runs on demand; set TAMTREE_LIVE_SMOKE=1 with provider env",
)

_PING = "Reply with exactly the single word: pong"


def _api_profile() -> ModelProfile | None:
    key = os.getenv("TAMTREE_LIVE_API_KEY")
    if not key:
        return None
    return ModelProfile(
        id="live-api",
        name="live-api",
        provider=os.getenv("TAMTREE_LIVE_API_PROVIDER", "openai"),
        model=os.getenv("TAMTREE_LIVE_API_MODEL", "gpt-4o-mini"),
        api_key=key,
    )


def _ollama_profile() -> ModelProfile:
    return ModelProfile(
        id="live-ollama",
        name="live-ollama",
        provider="ollama",
        model=os.getenv("TAMTREE_LIVE_OLLAMA_MODEL", "llama3.2"),
        params={"base_url": os.getenv("TAMTREE_LIVE_OLLAMA_BASE_URL", "http://localhost:11434")},
    )


@pytest.mark.live_smoke
async def test_live_api_model_answers() -> None:
    profile = _api_profile()
    if profile is None:
        pytest.skip("TAMTREE_LIVE_API_KEY not set")
    reply = await get_chat_model(profile).ainvoke([HumanMessage(_PING)])
    assert str(reply.content).strip(), "live API model returned an empty response"


@pytest.mark.live_smoke
async def test_live_ollama_model_answers() -> None:
    reply = await get_chat_model(_ollama_profile()).ainvoke([HumanMessage(_PING)])
    assert str(reply.content).strip(), "live Ollama model returned an empty response"
