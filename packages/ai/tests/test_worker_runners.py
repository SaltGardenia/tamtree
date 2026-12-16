"""The worker's lazy runners must forward exactly what the real runners take.

The engine's activities call the lazy wrappers in `tamtree_ai.worker`, while
every harness test drives `CrewSegmentRunner` / `ComposerRunner` directly. So a
keyword the real runner gains and the wrapper drops is invisible to the suite
and fails in production: the `reserve` did exactly that (every crew with a
cost cap failed its first step with a TypeError, 2026-11-09).
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from tamtree_ai.composer.runner import ComposerRunner
from tamtree_ai.crew.harness import CrewSegmentRunner
from tamtree_ai.worker import LazyComposerRunner, LazyCrewSegmentRunner


def _public_methods(cls: type) -> dict[str, inspect.Signature]:
    return {
        name: inspect.signature(fn)
        for name, fn in inspect.getmembers(cls, inspect.isfunction)
        if not name.startswith("_")
    }


@pytest.mark.parametrize(
    ("lazy", "real"),
    [(LazyCrewSegmentRunner, CrewSegmentRunner), (LazyComposerRunner, ComposerRunner)],
)
def test_lazy_runner_forwards_the_real_runners_signature(lazy: type, real: type) -> None:
    lazy_methods = _public_methods(lazy)
    for name, real_sig in _public_methods(real).items():
        if name not in lazy_methods:
            continue  # not part of what the engine calls through the wrapper
        assert list(lazy_methods[name].parameters) == list(real_sig.parameters), (
            f"{lazy.__name__}.{name} takes {lazy_methods[name]}, "
            f"but {real.__name__}.{name} takes {real_sig}"
        )


async def test_lazy_crew_runner_passes_reserve_through() -> None:
    seen: dict[str, Any] = {}

    class _Real:
        async def run_segment(self, segment: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            seen.update(kwargs)
            return {"kind": "final"}

    lazy = LazyCrewSegmentRunner.__new__(LazyCrewSegmentRunner)

    async def _get() -> Any:
        return _Real()

    lazy._get = _get  # type: ignore[method-assign]

    async def reserve(_estimate: float) -> bool:
        return True

    def beat(*_args: Any) -> None:
        return None

    await lazy.run_segment({}, heartbeat=beat, reserve=reserve)
    assert seen == {"heartbeat": beat, "reserve": reserve}
