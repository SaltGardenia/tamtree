"""The Toolbox contract: what a Toolbox image *is*, with none of the machinery
that runs one (2.17.0).

A Toolbox image is a vetted, third-party command-line tool shipped as a
container image (httpx, nuclei, subfinder), registered by a pack through the
`tamtree.toolbox_images` entry-point group. A workspace cannot name an
arbitrary image: it picks one of the registered ones by `name`.

The split mirrors `curated.py`, and for the same reason. Everything that varies
per tool lives here, pure: the pinned image, a pydantic `params_model` that is
the security boundary for the tool's arguments, a `command` that turns validated
params and the allowed hosts into a **fixed argv** (never a shell string), and a
`parse` that turns the tool's stdout into items. The machinery that runs a step
(the Toolbox agent, its container substrate and the per-step egress proxy) is
the host's, and a pack never touches it.

Network reach is not the image's to decide. An image declares only whether it
needs the network at all (`network`); which hosts it may reach is the step's
verified Targets, enforced by the proxy with `host_allowed`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel

__all__ = [
    "AllowedHost",
    "EgressRecord",
    "ToolboxImage",
    "ToolboxLimits",
    "ToolboxResult",
    "host_allowed",
    "pinned_image_problem",
]

#: `repo[:tag]@sha256:<64 hex>`. A tag alone can be moved; only a digest names
#: the bytes that were vetted.
_PINNED = re.compile(r"^[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class ToolboxLimits:
    """Per-image resource ceilings. A step may ask for less time, never more."""

    timeout_s: int = 300
    memory_mb: int = 512
    cpus: float = 1.0
    pids: int = 256
    #: Stdout beyond this is a failed step, not a truncated result.
    output_bytes: int = 10 * 1024 * 1024
    #: Requests per second and open connections the proxy allows the step, per
    #: Target host. A scanner left unpaced is what gets a host blocklisted.
    requests_per_s: float = 10.0
    concurrency: int = 10


@runtime_checkable
class ToolboxImage(Protocol):
    """One vetted tool image. Pure: no member does I/O."""

    #: The id a step names, e.g. `"httpx"`. Unique across installed packs.
    name: str
    #: The image pinned by digest, `repo@sha256:…`. Refused at load otherwise.
    image: str
    #: The tool's license, shown where the image is picked (e.g. `"MIT"`).
    license: str
    #: `"targets"`: reaches the step's verified Targets through the proxy.
    #: `"none"`: no network at all.
    network: Literal["none", "targets"]
    #: Whether the tool sends traffic beyond plain requests (active probes,
    #: fuzzing). An intrusive image runs only on Targets an admin marked
    #: intrusive.
    intrusive: bool
    limits: ToolboxLimits
    #: Validates every knob before any argv exists.
    params_model: type[BaseModel]

    def command(self, *, params: BaseModel, hosts: Sequence[str]) -> list[str]:
        """The argv passed to the image's entrypoint. `hosts` are the step's
        Target addresses (URLs or bare hosts), already admitted. Pure."""
        ...

    def parse(self, stdout: str) -> list[dict[str, Any]]:
        """The tool's stdout as item payloads. Pure; must not evaluate input."""
        ...


@dataclass(frozen=True)
class AllowedHost:
    """One host the proxy lets a step reach: a verified Target's host, with its
    subdomains when the Target was verified for them."""

    host: str
    include_subdomains: bool = False
    #: Ports the step may reach on this host. A Target proves control of a
    #: name, not consent to a port scan: web ports by default, plus a `url`
    #: Target's own explicit port.
    ports: tuple[int, ...] = (80, 443)


def host_allowed(host: str, allowed: Sequence[AllowedHost], port: int | None = None) -> bool:
    """Whether `host` (as a client names it in `CONNECT` or an absolute URL) is
    one the step may reach, and on `port` when one is given. Case-insensitive;
    a trailing dot is ignored; an IP literal is never allowed, because a Target
    is always a name."""
    name = host.strip().lower().rstrip(".")
    if not name or ":" in name or re.fullmatch(r"[0-9.]+", name):
        return False
    for rule in allowed:
        matches = name == rule.host or (rule.include_subdomains and name.endswith("." + rule.host))
        if matches and (port is None or port in rule.ports):
            return True
    return False


def pinned_image_problem(image: str) -> str | None:
    """Why `image` is not a digest-pinned reference, or `None` when it is."""
    if _PINNED.fullmatch(image):
        return None
    return f"image {image!r} is not pinned by digest (expected repo@sha256:<64 hex>)"


@dataclass(frozen=True)
class EgressRecord:
    """One connection the step's proxy saw: what was asked for, and the verdict."""

    host: str
    port: int
    allowed: bool
    reason: str = ""


@dataclass(frozen=True)
class ToolboxResult:
    """What `ExecutionContext.run_toolbox` returns.

    `ok` is false when the tool exited non-zero, ran past its deadline or wrote
    more than its output cap; `error` then says which, in a sentence. `items`
    are `parse(stdout)` when the tool succeeded and empty otherwise."""

    ok: bool
    items: list[dict[str, Any]] = field(default_factory=list)
    exit_code: int | None = None
    error: str | None = None
    duration_ms: int = 0
    egress: list[EgressRecord] = field(default_factory=list)
    stderr_tail: str = ""
