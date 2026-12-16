"""Curated-CLI tool runtime — the extensibility spine for first-party
tools whose implementation is a *fixed*, non-arbitrary binary invocation
(ffmpeg today; image generation, thumbnailing, audio transcode later).

The whole point is that a new curated tool is a *registration*, never a new
runtime. Three small units carry all the variation, and one runtime carries all
the shared machinery:

- `CuratedBackend` — everything that varies per **tool**: how to find its binary,
  its curated operation vocabulary (`presets`), and its resource `limits`.
- `Preset` — one curated operation = the security surface: a pydantic
  `params_model` that validates every knob to a bounded numeric/enum value
  *before* any argv exists, and a pure `compile` that returns a **fixed argv
  list** (never a shell string, never a user-interpolated filtergraph).
- `CuratedCliToolRuntime` — written once, tool-agnostic: the hosted gate,
  binary resolution, input materialization, sandboxed exec (via
  `sandbox.py`), and output collection. It knows nothing about ffmpeg.

Adding a curated tool = one `CuratedBackend` + its `Preset`s, registered into the
runtime's map. Nothing about isolation, gating, materialization, or limits is
re-implemented — that is the "extend, don't duplicate" guarantee, made
structural. The runtime rides the `ToolRuntime` contract, so a future
`K8sPodToolRuntime` (per-tool pod on SaaS) swaps in with zero node changes.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import AsyncIterator, Mapping
from typing import Any, ClassVar

from pydantic import ValidationError
from tamtree_exec.sandbox import (
    PayloadTooLarge,
    SandboxResult,
    run_sandboxed,
    safe_workdir_path,
)
from tamtree_plugin_sdk import BinaryPutter, BinaryStore, ToolLimits, ToolResult, ToolSpec
from tamtree_plugin_sdk.curated import (
    CompiledCommand,
    CuratedBackend,
    CuratedCompileError,
    MediaLimits,
    Preset,
    PresetOutput,
)
from tamtree_plugin_sdk.items import BinaryRef

from tamtree_nodes.runtime_base import MissingRuntime, is_hosted_profile

__all__ = [
    "CompiledCommand",
    "CuratedBackend",
    "CuratedCliToolRuntime",
    "CuratedCompileError",
    "MediaLimits",
    "Preset",
    "PresetOutput",
    "WorkspaceConcurrencyGate",
]

# `MediaLimits`, `PresetOutput`, `CompiledCommand`, `CuratedCompileError`,
# `Preset` and `CuratedBackend` moved to `tamtree_kernel.curated` (contracts
# 1.35.0) so an out-of-tree author can name what they implement; they are
# re-exported here unchanged, so every existing `from tamtree_nodes.curated
# import …` still resolves to the same objects. What stayed is the half a
# plugin must not reach: the runtime, the gate and the sandbox.

# A curated tool is first-party, not customer code — but ffmpeg (and any media
# decoder) parses attacker-controlled bytes, so on shared multi-tenant hosting
# the subprocess boundary is not enough. v1 disables curated tools on
# hosted exactly like code; the per-tool pod runtime is the SaaS answer.
_HOSTED_REFUSAL = (
    "This tool is turned off on this deployment. Curated media tools run a local "
    "renderer in the shared subprocess sandbox, which is only supported on "
    "self-hosted installations; hosted multi-tenant requires the "
    "per-tool pod runtime."
)


class WorkspaceConcurrencyGate:
    """In-process fairness for heavy curated renders (decision D-c): at most
    `cap` concurrent renders per workspace on this worker. A render over the cap
    *awaits* a slot rather than failing, so a burst is serialised, not dropped.

    This is deliberately a nodes-layer gate, not the engine's Temporal
    `WorkspaceHeavyLimiter` (which lives in a package the nodes layer must not
    import and speaks Temporal errors). Same intent, correct layer; dedicated
    heavy-worker isolation via `TQ_HEAVY` dispatch is the post-v1 upgrade."""

    def __init__(self, cap: int) -> None:
        self._cap = max(1, cap)
        self._sems: dict[str, asyncio.Semaphore] = {}
        self._guard = asyncio.Lock()

    async def _sem(self, workspace_id: str) -> asyncio.Semaphore:
        async with self._guard:
            return self._sems.setdefault(workspace_id, asyncio.Semaphore(self._cap))

    @contextlib.asynccontextmanager
    async def slot(self, workspace_id: str) -> AsyncIterator[None]:
        sem = await self._sem(workspace_id)
        async with sem:
            yield


def _input_ext(ref: BinaryRef) -> str:
    """A best-effort extension for a materialized input, from its filename then
    its mime. Cosmetic — ffmpeg sniffs the real container — but a sane name keeps
    the workdir legible and some tools do look at the suffix."""
    name = ref.file_name or ""
    _, dot, suffix = name.rpartition(".")
    if dot and 1 <= len(suffix) <= 5 and suffix.isalnum():
        return f".{suffix.lower()}"
    subtype = (ref.mime_type or "").partition("/")[2].split(";")[0].strip()
    if subtype and subtype.isalnum() and len(subtype) <= 5:
        return f".{subtype.lower()}"
    return ".bin"


def _stderr_tail(stderr: bytes, limit: int = 600) -> str:
    text = stderr.decode("utf-8", errors="replace").strip()
    return text[-limit:] if len(text) > limit else text


class CuratedCliToolRuntime:
    """`ToolRuntime` for `kind="curated"` tools — one runtime for every
    curated backend registered into it. Structurally a sibling of
    `SubprocessToolRuntime`; shares nothing with it but the sandbox and
    the gate, both defined once elsewhere."""

    #: The `tamtree.tools` name this runtime registers under, so the host can
    #: resolve it out of the registry rather than importing this module.
    name: ClassVar[str] = "curated"

    def __init__(self, registry: Mapping[str, CuratedBackend] | None = None) -> None:
        #: backend id -> backend. A new curated tool adds an entry here; the
        #: execute() path below never changes. Empty is the entry-point case:
        #: the host constructs the runtime at boot and attaches the backends it
        #: discovered through `register_backends`.
        self._registry: dict[str, CuratedBackend] = dict(registry or {})

    def register_backends(self, backends: Mapping[str, CuratedBackend]) -> None:
        """Merge discovered backends into this runtime's map.

        A clash is refused rather than resolved. Two backends answering to one
        id is not a precedence question — neither is more authoritative, and
        silently picking one would hand a workspace a different renderer than
        the tool it thinks it is calling. Same posture as a credential-type
        clash.

        The key is the backend's own `id`, and a mapping whose key disagrees
        with it is refused too: `id` is what every error message names, so a
        backend reachable as `x` while calling itself `y` produces refusals
        nobody can act on."""
        for key, backend in backends.items():
            if backend.id != key:
                raise ValueError(
                    f"curated backend registered as {key!r} calls itself {backend.id!r} — "
                    "the registered name and the backend's id must agree"
                )
            existing = self._registry.get(key)
            if existing is not None and existing is not backend:
                raise ValueError(
                    f"two curated backends claim the id {key!r} — refusing rather than "
                    "picking one; rename the contributed backend"
                )
            self._registry[key] = backend

    async def execute(  # noqa: C901
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        started = time.monotonic()

        def fail(message: str) -> ToolResult:
            return ToolResult(
                ok=False,
                output=None,
                error=message,
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        if tool.kind != "curated":
            return fail(f"CuratedCliToolRuntime only executes curated tools, got {tool.kind!r}")
        # The backend id rides `entrypoint` (contract), with an `input` fallback
        # for direct callers that build the tool spec loosely.
        backend_id = str(tool.entrypoint or input.get("backend") or "")
        backend = self._registry.get(backend_id) if backend_id else None
        if backend is None:
            known = ", ".join(sorted(self._registry)) or "none"
            return fail(f"no curated backend named {backend_id!r} (known: {known})")

        # Refuse before touching the binary or any input bytes.
        if is_hosted_profile():
            return fail(_HOSTED_REFUSAL)

        preset_name = str(input.get("preset") or "")
        preset = backend.presets.get(preset_name)
        if preset is None:
            known = ", ".join(sorted(backend.presets)) or "none"
            return fail(f"unknown preset {preset_name!r} for {backend.id} (have: {known})")

        # The security boundary: knobs are validated to the preset's typed,
        # bounded schema before any argv is built. An out-of-vocabulary or
        # out-of-range value is rejected here, never interpolated into a command.
        # It runs before binary resolution so a hostile request is refused with
        # the same validation error on every worker, whether or not the tool's
        # binary happens to be installed on it.
        try:
            params = preset.params_model.model_validate(input.get("params") or {})
        except ValidationError as error:
            return fail(f"invalid parameters for preset {preset.name!r}: {error}")

        # `MissingRuntime` is the in-tree spelling of "not installed here". A
        # contributed backend cannot import it — it lives in this package,
        # not the SDK — so any exception from resolution is reported as the tool
        # being unavailable on this worker rather than escaping as a traceback
        # through the engine. Resolution is a `which`, so there is no other
        # failure it could be hiding.
        try:
            binary = backend.resolve_binary()
        except MissingRuntime as error:
            return fail(str(error))
        except Exception as error:  # a contributed backend's own error, not ours
            return fail(f"{backend.id} is not available on this worker: {error}")

        refs = input.get("inputs") or []
        if not refs:
            return fail("a curated render needs at least one input attachment")
        if not isinstance(binary_store, BinaryStore):
            return fail("curated rendering needs a binary store — this worker has none")

        # Materialize each input ref to a workdir-relative path (machinery).
        # Inputs ride the workdir filesystem, not stdin, so the stdin cap
        # doesn't apply; the render is bounded by the backend's fsize + timeout.
        binary_files: dict[str, bytes] = {}
        input_paths: list[str] = []
        for index, ref_data in enumerate(refs):
            ref = BinaryRef.model_validate(ref_data)
            rel = f"_in/{index}{_input_ext(ref)}"
            binary_files[rel] = await binary_store.get_binary(ref)
            input_paths.append(rel)

        try:
            command = preset.compile(binary=binary, inputs=input_paths, params=params)
        except CuratedCompileError as error:
            return fail(str(error))

        # A node may lower the timeout but never raise it past the backend ceiling.
        timeout_s = backend.limits.timeout_s
        requested = input.get("timeout_s")
        if isinstance(requested, int) and requested > 0:
            timeout_s = min(requested, backend.limits.timeout_s)

        out_rel = command.output.rel_path

        def collect(workdir: str, _result: SandboxResult) -> dict[str, bytes]:
            target = safe_workdir_path(workdir, out_rel)
            if not os.path.exists(target):
                return {}
            with open(target, "rb") as handle:
                return {out_rel: handle.read()}

        try:
            result = await run_sandboxed(
                command.argv,
                b"",
                memory_mb=backend.limits.memory_mb,
                timeout_s=timeout_s,
                network_off=True,
                binary_files=binary_files,
                collect=collect,
                fsize_limit_bytes=backend.limits.fsize_bytes,
                # Contracts 1.36.0: a backend may decline the `RLIMIT_AS`
                # ceiling. Only a backend knows whether its tool allocates
                # roughly what it uses (ffmpeg) or reserves terabytes of
                # address space at startup (a browser), and the second kind
                # cannot boot under any cap a worker could survive. Declining
                # it is a declared property of the backend, not a per-call
                # knob — a node cannot reach this.
                limit_address_space=backend.limits.limit_address_space,
            )
        except PayloadTooLarge as error:
            return fail(f"curated render exceeded the {error.channel} size cap")

        if result.timed_out:
            return fail(f"curated render exceeded its {timeout_s}s time limit")
        if result.returncode != 0:
            detail = _stderr_tail(result.stderr)
            return fail(f"curated render failed{f': {detail}' if detail else ''}")

        blob = result.output_files.get(out_rel)
        if not blob:
            return fail("the curated tool produced no output file")
        ref = await binary_store.put_binary(blob, command.output.mime, os.path.basename(out_rel))
        return ToolResult(
            ok=True,
            output={"backend": backend.id, "preset": preset.name},
            error=None,
            duration_ms=int((time.monotonic() - started) * 1000),
            binary={command.output.attachment: ref},
        )
