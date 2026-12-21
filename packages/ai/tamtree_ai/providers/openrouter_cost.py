"""OpenRouter prices every call and returns the figure on its final usage
frame. LiteLLM 1.91.0 throws it away before a streaming caller can read it.

`_stream_turn` reads `usage.cost` off the streamed frames — the shape the
provider sends, and the shape LiteLLM's own OpenRouter chunk parser preserves.
What sits between them does not: `CustomStreamWrapper.__anext__` strips `usage`
from every outgoing chunk ("so it's not sent twice") and then synthesises the
final usage frame itself from `calculate_total_usage`, which rebuilds `Usage`
out of three token counts. `cost` is not one of them. So no caller of a
*streamed* OpenRouter call can see what the call cost — which is why every
`llm_chat` row ledgers `catalog` while the non-streamed gateways, which read
the same figure out of `_hidden_params`, ledger `billed`. The request was never
the problem: litellm's OpenRouter adapter sends `usage: {include: true}`
already, and the counts on that frame arrive intact.

The figure does reach `OpenRouterChatCompletionStreamingHandler.chunk_parser`
whole. This module catches it there and parks it in a context-local box that
the streaming node reads once its stream is done.

It installs a **subclass**, not a patch: litellm resolves the OpenRouter config
lazily off its own module attribute (`lambda: litellm.OpenrouterConfig()`, in
`utils.py`'s `_build_provider_config_map`), so replacing that attribute is
picked up by every subsequent call with no private method rewritten and no
fork. `packages/ai/tests/test_openrouter_streamed_cost.py` pins both halves —
litellm's frame and this capture — so a version bump that changes either shows
up as a failing test.

Since litellm 1.100.5 the frame carries OpenRouter's figure when OpenRouter
priced the call, but from 1.101 it also carries litellm's *own estimate* when
OpenRouter did not, and the two look the same. This capture, which sees only
what the provider sent, is therefore the one source `_stream_turn` trusts.

Nothing here can make pricing worse: a capture that comes back empty is `None`,
which is exactly what the node saw before, and the ladder falls through to the
catalog rung as it does today.
"""

import functools
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from litellm.llms.openrouter.chat.transformation import OpenrouterConfig

__all__ = ["capture_streamed_cost", "install"]


class StreamedCost:
    """The box one streamed call's frames report into.

    `raw` is whatever the provider put on the frame, unconverted — `billed_cost`
    is the one place a provider figure becomes a `Decimal`, and it lives in
    `model_types.py`.
    """

    __slots__ = ("raw",)

    def __init__(self) -> None:
        self.raw: Any = None


_CURRENT: ContextVar[StreamedCost | None] = ContextVar("tamtree_openrouter_cost", default=None)


@contextmanager
def capture_streamed_cost() -> Any:
    """Collect the billed figure off one streamed OpenRouter call.

    Context-local, so concurrent steps never read each other's cost: an asyncio
    task gets a copy of the context at creation, and chunk parsing happens
    inline in the `__anext__` the streaming node itself awaits. A provider that
    is not OpenRouter, or a litellm that has stopped routing through this
    handler, simply leaves the box empty.
    """
    box = StreamedCost()
    token = _CURRENT.set(box)
    try:
        yield box
    finally:
        _CURRENT.reset(token)


@functools.cache
def _capturing_config() -> "type[OpenrouterConfig]":
    """The capturing config, defined on first use: its bases are litellm's,
    and `tamtree_ai.nodes` imports this module for `capture_streamed_cost`
    while plugin discovery must stay litellm-free (MO9)."""
    from litellm.llms.openrouter.chat.transformation import (
        OpenRouterChatCompletionStreamingHandler,
        OpenrouterConfig,
    )

    class _CostCapturingStreamingHandler(OpenRouterChatCompletionStreamingHandler):
        def chunk_parser(self, chunk: dict[str, Any]) -> Any:
            parsed = super().chunk_parser(chunk)
            box = _CURRENT.get()
            if box is not None:
                cost = getattr(getattr(parsed, "usage", None), "cost", None)
                if cost is not None:
                    # last-wins, on the same rule as the node's token counts.
                    box.raw = cost
            return parsed

    class _CostCapturingOpenrouterConfig(OpenrouterConfig):
        def get_model_response_iterator(
            self,
            streaming_response: Any,
            sync_stream: bool,
            json_mode: bool | None = False,
        ) -> Any:
            return _CostCapturingStreamingHandler(
                streaming_response=streaming_response,
                sync_stream=sync_stream,
                json_mode=json_mode,
            )

    return _CostCapturingOpenrouterConfig


def install() -> None:
    """Point litellm's OpenRouter config at the capturing subclass. Idempotent,
    and called at `models.py` import so it is in place before any call is made."""
    import litellm

    config = _capturing_config()
    if getattr(litellm, "OpenrouterConfig", None) is not config:
        # Assigning over a class attribute is what litellm's own lazy lookup
        # is for; mypy sees only "cannot assign to a type".
        litellm.OpenrouterConfig = config  # type: ignore[misc]
