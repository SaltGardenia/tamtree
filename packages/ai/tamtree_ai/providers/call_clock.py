"""How long one streamed model call may go quiet, and run in all.

A provider's keep-alive comments reset an httpx read timeout, so LiteLLM's
own timeout never fires on a stream that stopped sending frames. What counts
here is frames: no frame for `CREW_CALL_IDLE_S`, or past the deadline, fails
the call alone as a retryable provider error.

Shared by the crew's model (`chat_model._streamed_completion`) and the
pipeline's LLM Chat and Agent steps (`nodes._stream_turn`). Light on purpose:
`nodes` imports it on roles that never make a model call.
"""

import asyncio
from collections.abc import Awaitable
from typing import TypeVar

from tamtree_kernel.errors import TamtreeRunError

__all__ = ["CREW_CALL_DEADLINE_S", "CREW_CALL_IDLE_S", "CallClock"]

#: How long a model call may send no frame at all before it fails, alone, as a
#: retryable provider error. Under the crew segment's `STALL_S`: with every
#: call streaming into progress, one hung call among working members would
#: otherwise never be noticed.
CREW_CALL_IDLE_S = 120.0
#: …and how long it may run in all, however steadily it streams. A backstop
#: well past the evidence run's longest good call (306 s); tighten it once
#: member calls get shorter.
CREW_CALL_DEADLINE_S = 600.0

T = TypeVar("T")


class CallClock:
    """The idle limit and deadline for one call, started when it is made."""

    def __init__(
        self, profile: str, *, idle_s: float | None = None, deadline_s: float | None = None
    ) -> None:
        self._profile = profile
        self._idle = CREW_CALL_IDLE_S if idle_s is None else idle_s
        self._deadline_s = CREW_CALL_DEADLINE_S if deadline_s is None else deadline_s
        self._loop = asyncio.get_running_loop()
        self._deadline = self._loop.time() + self._deadline_s

    async def within(self, step: Awaitable[T]) -> T:
        """`step` (the call, or the next frame), or the classified failure."""
        left = self._deadline - self._loop.time()
        try:
            return await asyncio.wait_for(step, timeout=max(min(self._idle, left), 0))
        except TimeoutError:
            idle = left > self._idle
            raise TamtreeRunError.of(
                "transient.llm_provider",
                f"model profile {self._profile!r} sent nothing for {self._idle:.0f} s"
                if idle
                else f"model profile {self._profile!r} did not finish within"
                f" {self._deadline_s:.0f} s",
            ) from None
