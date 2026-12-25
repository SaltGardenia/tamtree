"""What the Toolbox agent asks of a container substrate, and the isolation
floor every substrate applies.

A substrate runs exactly one shape of thing: a tool container whose only way
out is a proxy container, both torn down when the step ends. Everything that
varies per step is in `StepSpec`; everything that must not vary (no mounts, no
capabilities, a read-only root, a non-root user) is the substrate's own code,
with no field in `StepSpec` that could ask for anything else.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

#: The user every tool and proxy container runs as: `nobody`.
NONROOT_USER = "65534:65534"
#: Labels on every object a substrate creates, so the reaper can find leftovers.
LABEL = "io.tamtree.toolbox"
LABEL_STEP = "io.tamtree.toolbox.step"
#: Memory and pids for the proxy container; it is small and does one thing.
PROXY_MEMORY_MB = 128
PROXY_PIDS = 64
#: `/tmp` inside the tool container, the only writable path.
TMPFS_MB = 64
#: Seconds a substrate waits for the proxy to say it is ready.
PROXY_READY_TIMEOUT_S = 20.0


@dataclass(frozen=True)
class StepSpec:
    step_key: str
    #: Digest-pinned, from a manifest the agent loaded itself.
    image: str
    argv: list[str]
    #: Whether the tool gets a proxy (and so a way out) at all.
    network: bool
    #: `ProxyConfig.to_env()`; empty when `network` is false.
    proxy_config: str
    timeout_s: int
    memory_mb: int
    cpus: float
    pids: int
    output_bytes: int
    labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class StepOutcome:
    exit_code: int | None
    stdout: str
    stderr_tail: str
    timed_out: bool = False
    output_exceeded: bool = False
    oom_killed: bool = False
    proxy_log: str = ""


class SubstrateError(RuntimeError):
    """The substrate could not run the step at all (the daemon or API server is
    down, the image cannot be pulled). Ours, not the tool's."""


@runtime_checkable
class Substrate(Protocol):
    name: str

    async def run_step(self, spec: StepSpec) -> StepOutcome:
        """Run the step and remove everything it created, whatever happens."""
        ...

    async def reap(self) -> int:
        """Remove every labelled object left behind (a crashed agent).
        Returns how many were removed."""
        ...

    async def health(self) -> dict[str, object]: ...


def tail(text: str, limit: int = 2000) -> str:
    return text[-limit:]
