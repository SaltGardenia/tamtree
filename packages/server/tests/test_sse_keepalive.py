"""SSE keepalive: a run parked on a Wait or an approval sends no events for a
long time, and proxies cut connections idle for 60 to 100 s. The stream sends
a comment line after each quiet interval, without losing or reordering any
event, and without closing the source to do it."""

import asyncio
from collections.abc import AsyncIterator

from tamtree_server.runs.events import KEEPALIVE_FRAME, with_keepalive


async def _slow(closed: list[bool]) -> AsyncIterator[str]:
    try:
        yield "first"
        await asyncio.sleep(0.35)
        yield "second"
        yield "third"
    finally:
        closed.append(True)


async def test_quiet_gaps_get_keepalives_and_every_frame_arrives_in_order() -> None:
    closed: list[bool] = []
    frames = [frame async for frame in with_keepalive(_slow(closed), 0.1)]

    real = [frame for frame in frames if frame != KEEPALIVE_FRAME]
    assert real == ["first", "second", "third"]
    gap = frames[frames.index("first") + 1 : frames.index("second")]
    assert len(gap) >= 2 and set(gap) == {KEEPALIVE_FRAME}
    assert KEEPALIVE_FRAME.startswith(":") and KEEPALIVE_FRAME.endswith("\n\n")
    assert closed == [True]


async def test_a_client_leaving_mid_wait_closes_the_source() -> None:
    closed: list[bool] = []
    stream = with_keepalive(_slow(closed), 0.1)
    assert await anext(stream) == "first"
    assert await anext(stream) == KEEPALIVE_FRAME
    await stream.aclose()  # what Starlette does when the client disconnects
    assert closed == [True]
