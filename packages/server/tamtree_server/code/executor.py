"""The built-in code executor, both ends of the wire.

**The service: `tamtree code-executor`.** A process that runs code and does
nothing else. It is the main app's own image, run with this command in a
container of its own (`code-exec`). That container holds the rights code
isolation needs: root, `CAP_SYS_ADMIN` and `CAP_NET_ADMIN`, for per-run uids and
namespaces. It holds none of what the app holds: no database URL, no secrets,
no cloud identity. The app keeps all of that, and keeps none of the rights.

**The driver: `CodeExecutorRuntime`.** What the app runs code through when
`TAMTREE_CODE_EXECUTOR_URL` is set. The wiring installs it on the registry's
`SubprocessToolRuntime` singleton (`set_code_executor`), so every `kind="code"`
call goes there: the Code node, `code_run`, crew code tools, Studio "Run code"
and knowledge-ingest prep scripts. It never falls back to the app's own sandbox.

**Wire format.** The `tamtree.runtime.v1` contract the App Runtime agent
serves, through the same `GrpcWorkspaceRuntime` client. Only the wire is shared:
no per-workspace pods, no entitlement, no reconciler. No contract change was
needed. `_build_spec` lifts `code`, `language` and `package_set_hash` into
`InlineCode` and forwards every other input key in `input_json`, so `code_run`,
`require_netns`, `data`, `items` and the rest arrive intact, and
`_input_from_spec` puts the two halves back into the exact `input` dict
`SubprocessToolRuntime` receives in-process.

**Packages and binaries.** The app has the package index, the database
and the object store; the executor has none of them. So:
- *Packages*: the app builds the cache entry (`PgCodePackageStore.ensure_entry`)
  and sends its content key. The executor resolves it on the same cache volume,
  mounted read-only, re-checking the completion sentinel (`cached_paths`).
- *Binaries* (`materialize_binaries`): the app sends input bytes inline; the
  executor serves them to the unchanged runtime through an in-memory
  `BinaryStore`, which also captures what the step writes and returns
  placeholder refs. The app uploads those bytes and swaps in the real refs.
  Both directions count against the 10 MB wire cap.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import json
import logging
import os
import time
import uuid
from typing import Any, ClassVar

from tamtree_exec.sandbox import (
    MAX_PAYLOAD_BYTES,
    loopback_in_netns_available,
    netns_isolation_available,
    pidns_isolation_available,
    sandbox_uid_pool_size,
)
from tamtree_plugin_sdk.items import BinaryRef
from tamtree_plugin_sdk.tools import (
    BinaryPutter,
    BinaryStore,
    ToolLimits,
    ToolResult,
    ToolSpec,
)

__all__ = [
    "DEFAULT_ADDRESS",
    "CodeExecutorRuntime",
    "CodeExecutorService",
    "isolation_summary",
    "serve",
]

logger = logging.getLogger(__name__)

DEFAULT_ADDRESS = "0.0.0.0:50061"

#: Concurrency when no uid pool sizes it (dev, macOS). With a pool, the pool
#: size is the ceiling, so a run never fails for want of a uid; it waits.
_DEFAULT_CONCURRENCY = 16

#: A request is one execution spec, capped at `MAX_PAYLOAD_BYTES` by the
#: client. The slack covers the envelope around it. Set on both ends: gRPC's
#: default receive cap is 4 MB, below what a step may legitimately return.
_MAX_MESSAGE_BYTES = MAX_PAYLOAD_BYTES + 1024 * 1024

_TOOL = ToolSpec(id="code_executor", kind="code", entrypoint="code")

#: Private keys the two ends add to `input_json` / `output_json`. Prefixed so
#: they can never collide with a step's own input, and stripped from what the
#: app is handed as input before it is sent.
_PREFIX = "_executor_"
_PACKAGE_KEY = "_executor_package_key"
_BINARIES_IN = "_executor_binaries_in"
_BINARIES_OUT = "_executor_binaries_out"
_PLACEHOLDER_STORAGE = "executor-out/"

_LABEL = "the code executor"


def _strict() -> bool:
    """One isolation rule, outside dev. Read from `TAMTREE_ENV` with the
    app's own default, so the two processes cannot disagree about it."""
    return (os.environ.get("TAMTREE_ENV") or "dev").strip().lower() != "dev"


# --- the service ------------------------------------------------------------


def _language(rt: Any, value: int) -> str:
    return "javascript" if value == rt.Language.LANGUAGE_NODE else "python"


def _network(rt: Any, value: int) -> str:
    if value == rt.NetworkLevel.NETWORK_LEVEL_FULL:
        return "full"
    if value == rt.NetworkLevel.NETWORK_LEVEL_ALLOWLIST:
        return "allowlist"
    # UNSPECIFIED reads as off: the safe reading of a field the client forgot.
    return "off"


def _input_from_spec(rt: Any, spec: Any) -> dict[str, Any]:
    """The inverse of `GrpcWorkspaceRuntime._build_spec` for inline code."""
    payload = json.loads(spec.input_json or b"{}")
    if not isinstance(payload, dict):
        raise ValueError("input_json must be a JSON object")
    payload["code"] = spec.inline.source
    payload["language"] = _language(rt, spec.inline.language)
    if spec.inline.package_set_hash:
        payload["package_set_hash"] = spec.inline.package_set_hash
    return payload


def _limits(rt: Any, spec: Any) -> ToolLimits:
    limits = spec.limits
    return ToolLimits(
        timeout_s=limits.timeout_s or ToolLimits().timeout_s,
        memory_mb=limits.memory_mb or ToolLimits().memory_mb,
        network=_network(rt, limits.network),  # type: ignore[arg-type]
        egress_allowlist=list(limits.egress_allowlist),
    )


#: The package-cache key of the request being served. A contextvar because the
#: runtime asks its provider by `set_hash` alone, and each gRPC call runs in its
#: own task, so concurrent requests cannot see each other's key.
_request_package_key: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_request_package_key", default=None
)


class _SharedPackageCache:
    """`PackageProvider` over the read-only shared cache: resolve, never build."""

    async def ensure(self, *, workspace_id: str, language: str, set_hash: str) -> Any:
        from tamtree_nodes.packages import PackageUnavailable

        from tamtree_server.code.package_store import cached_paths

        key = _request_package_key.get()
        if not key:
            raise PackageUnavailable("this step's packages did not arrive with the request")
        return cached_paths(language, key)


class _WireBinaryStore:
    """The executor's `BinaryStore`: input bytes that came with the request,
    and output bytes captured for the response under placeholder refs."""

    def __init__(self, inputs: dict[str, bytes]) -> None:
        self._inputs = inputs
        self.outputs: dict[str, dict[str, Any]] = {}

    async def get_binary(self, ref: BinaryRef) -> bytes:
        try:
            return self._inputs[ref.id]
        except KeyError:
            raise FileNotFoundError(ref.id) from None

    async def put_binary(
        self, data: bytes, mime_type: str, file_name: str | None = None
    ) -> BinaryRef:
        ref_id = str(uuid.uuid4())
        self.outputs[ref_id] = {
            "data": base64.b64encode(data).decode("ascii"),
            "mime_type": mime_type,
            "file_name": file_name,
        }
        return BinaryRef(
            id=ref_id,
            file_name=file_name,
            mime_type=mime_type,
            size_bytes=len(data),
            storage_key=_PLACEHOLDER_STORAGE + ref_id,
        )


def isolation_summary() -> dict[str, Any]:
    """What this host can actually enforce, probed rather than assumed."""
    try:
        pool = sandbox_uid_pool_size()
        pool_error = None
    except Exception as error:  # a misconfigured pool is reported, not hidden
        pool, pool_error = 0, str(error)
    return {
        "network_namespace": netns_isolation_available(),
        "loopback_in_namespace": loopback_in_netns_available(),
        "pid_namespace": pidns_isolation_available(),
        "uid_pool_size": pool,
        "uid_pool_error": pool_error,
        "read_only_root": _read_only_root(),
    }


def isolation_gaps(summary: dict[str, Any]) -> list[str]:
    """The controls a strict executor must have and this host lacks."""
    gaps = []
    if summary["uid_pool_error"]:
        gaps.append(summary["uid_pool_error"])
    elif not summary["uid_pool_size"]:
        gaps.append("no per-run user ids (set TAMTREE_SANDBOX_UID_POOL, e.g. 20000-20063)")
    if not summary["network_namespace"]:
        gaps.append("no network namespace per run (needs CAP_SYS_ADMIN)")
    if not summary["pid_namespace"]:
        gaps.append(
            "no PID namespace per run (needs CAP_SYS_ADMIN and a policy that allows "
            "mounting /proc, e.g. apparmor:unconfined)"
        )
    return gaps


def _read_only_root() -> bool:
    try:
        return bool(os.statvfs("/").f_flag & os.ST_RDONLY)
    except OSError:  # pragma: no cover - statvfs on / does not fail in practice
        return False


class CodeExecutorService:
    """The `RuntimeService` servicer. Duck-typed rather than subclassing the
    generated base, as the contract tests' fake agent is: registration reads
    the five handlers off the object."""

    def __init__(
        self,
        runtime: Any | None = None,
        *,
        concurrency: int | None = None,
        strict: bool | None = None,
    ) -> None:
        import tamtree_runtime_proto as rt
        from tamtree_nodes.code import SubprocessToolRuntime

        self._rt = rt
        if runtime is None:
            runtime = SubprocessToolRuntime(packages=_SharedPackageCache())
            runtime.set_isolation_required(_strict() if strict is None else strict)
        self._runtime = runtime
        size = concurrency or sandbox_uid_pool_size() or _DEFAULT_CONCURRENCY
        self._slots = asyncio.Semaphore(size)

    async def Health(self, request: Any, context: Any) -> Any:
        rt = self._rt
        summary = isolation_summary()
        return rt.HealthResponse(
            status=rt.ServingStatus.SERVING_STATUS_SERVING,
            contract_version=rt.CONTRACT_VERSION,
            agent_version="tamtree-code-executor",
            isolation=rt.IsolationReport(
                runtime_class="tamtree-sandbox",
                network_policy_enforced=summary["network_namespace"],
                seccomp_enforced=False,
                read_only_root_fs=summary["read_only_root"],
            ),
        )

    async def Execute(self, request: Any, context: Any) -> Any:
        rt = self._rt
        spec = request.spec
        started = time.monotonic()

        def refuse(message: str) -> Any:
            return rt.ExecuteResponse(
                result=rt.ExecutionResult(
                    ok=False,
                    error=rt.ExecutionError(code="refused", message=message, retryable=False),
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            )

        if spec.HasField("app"):
            return refuse("the code executor runs code steps, not Apps")
        if not spec.HasField("inline"):
            return refuse("this request carries no code to run")
        if spec.HasField("input_ref") or len(spec.binaries):
            return refuse("the code executor takes its input inline")
        try:
            tool_input = _input_from_spec(rt, spec)
            package_key = tool_input.pop(_PACKAGE_KEY, None)
            shipped = tool_input.pop(_BINARIES_IN, None) or {}
            inputs = {str(k): base64.b64decode(v) for k, v in shipped.items()}
        except (ValueError, TypeError, UnicodeDecodeError) as error:
            return refuse(f"this request's input is not valid: {error}")
        store = _WireBinaryStore(inputs) if tool_input.get("materialize_binaries") else None

        async with self._slots:
            token = _request_package_key.set(str(package_key) if package_key else None)
            try:
                result: ToolResult = await self._runtime.execute(
                    _TOOL,
                    tool_input,
                    workspace_id=spec.workspace_id,
                    idempotency_key=spec.idempotency_key or None,
                    limits=_limits(rt, spec),
                    binary_store=store,
                )
            except Exception as error:
                # A sandbox that could not be set up (no uid free, a control
                # refused) is the executor's failure, reported as one. The code
                # did not run.
                logger.exception("code executor: the run could not start")
                return refuse(f"the code executor could not start this run: {error}")
            finally:
                _request_package_key.reset(token)
        if store is not None and store.outputs and result.ok and isinstance(result.output, dict):
            result = result.model_copy(
                update={"output": {**result.output, _BINARIES_OUT: store.outputs}}
            )
        return rt.ExecuteResponse(result=_to_wire(rt, result))

    async def Submit(self, request: Any, context: Any) -> Any:
        return await self._unimplemented(context)

    async def Watch(self, request: Any, context: Any) -> Any:
        return await self._unimplemented(context)

    async def Cancel(self, request: Any, context: Any) -> Any:
        return await self._unimplemented(context)

    async def _unimplemented(self, context: Any) -> Any:
        import grpc

        await context.abort(
            grpc.StatusCode.UNIMPLEMENTED, "the code executor runs code synchronously only"
        )


def _to_wire(rt: Any, result: ToolResult) -> Any:
    """`ToolResult` → `ExecutionResult`, the inverse of the driver's `_to_result`.

    A failure's `output` (`{"logs": [...], "error_line": n}`) goes back in
    `output_json` as well, which the driver reads as the run's diagnostics."""
    wire = rt.ExecutionResult(
        ok=result.ok,
        duration_ms=result.duration_ms,
        deduplicated=result.deduplicated,
    )
    if result.output is not None:
        wire.output_json = json.dumps(result.output).encode()
    if not result.ok:
        wire.error.CopyFrom(
            rt.ExecutionError(
                code="failed", message=result.error or "the step failed", retryable=False
            )
        )
    return wire


async def _serve(address: str) -> None:
    import grpc
    import tamtree_runtime_proto as rt

    summary = isolation_summary()
    logger.info("code executor isolation: %s", json.dumps(summary))
    gaps = isolation_gaps(summary)
    if gaps and _strict():
        # strict everywhere: an executor that cannot isolate is not a
        # degraded executor, it is the failure it exists to prevent. It does
        # not start, so the app's steps fail with "could not be reached"
        # rather than run with less.
        raise SystemExit("code executor: refusing to start without isolation: " + "; ".join(gaps))
    for gap in gaps:
        logger.warning("code executor (dev): %s", gap)

    server = grpc.aio.server(
        options=[
            ("grpc.max_receive_message_length", _MAX_MESSAGE_BYTES),
            ("grpc.max_send_message_length", _MAX_MESSAGE_BYTES),
        ]
    )
    rt.add_RuntimeServiceServicer_to_server(CodeExecutorService(), server)
    server.add_insecure_port(address)
    await server.start()
    logger.info("code executor listening on %s", address)
    await server.wait_for_termination()


def serve(address: str = DEFAULT_ADDRESS) -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_serve(address))


# --- the driver -------------------------------------------------------------


def _channel(endpoint: Any) -> Any:
    import grpc

    return grpc.aio.insecure_channel(
        endpoint.target,
        options=[
            ("grpc.max_receive_message_length", _MAX_MESSAGE_BYTES),
            ("grpc.max_send_message_length", _MAX_MESSAGE_BYTES),
        ],
    )


def _target(url: str) -> str:
    """`code-exec:50061`, with an optional `grpc://` scheme tolerated."""
    url = url.strip()
    return url.split("://", 1)[1] if "://" in url else url


async def _ship_inputs(items: list[Any], store: BinaryStore) -> dict[str, str]:
    """Every binary ref the step's items carry, read here and sent inline."""
    shipped: dict[str, str] = {}
    for item in items:
        refs = item.get("binary") if isinstance(item, dict) else None
        if not isinstance(refs, dict):
            continue
        for ref_dict in refs.values():
            ref = BinaryRef.model_validate(ref_dict)
            if ref.id not in shipped:
                shipped[ref.id] = base64.b64encode(await store.get_binary(ref)).decode("ascii")
    return shipped


def _swap_refs(items: list[Any], real: dict[str, BinaryRef]) -> list[Any]:
    """Replace the executor's placeholder refs with the ones just uploaded."""
    swapped = []
    for item in items:
        refs = item.get("binary") if isinstance(item, dict) else None
        if not isinstance(refs, dict):
            swapped.append(item)
            continue
        new_refs = {}
        for name, ref_dict in refs.items():
            ref_id = ref_dict.get("id") if isinstance(ref_dict, dict) else None
            storage = ref_dict.get("storage_key", "") if isinstance(ref_dict, dict) else ""
            if str(storage).startswith(_PLACEHOLDER_STORAGE) and ref_id in real:
                new_refs[name] = real[ref_id].model_dump(mode="json")
            else:
                new_refs[name] = ref_dict
        swapped.append({**item, "binary": new_refs})
    return swapped


class CodeExecutorRuntime:
    """`ToolRuntime` for the built-in code executor."""

    name: ClassVar[str] = "code_executor"

    def __init__(
        self,
        url: str,
        *,
        packages: Any | None = None,
        channel_factory: Any | None = None,
    ) -> None:
        from tamtree_kernel.workspace_runtime import (
            GrpcWorkspaceRuntime,
            StaticEndpointResolver,
        )

        self._grpc = GrpcWorkspaceRuntime(
            StaticEndpointResolver(_target(url)),
            channel_factory=channel_factory or _channel,
            label=_LABEL,
        )
        #: A `PgCodePackageStore` (or anything with `ensure_entry`): the app
        #: builds package sets; the executor only reads them.
        self._packages = packages

    async def execute(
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

        if tool.kind != "code":
            return fail(f"the code executor runs code tools, got {tool.kind!r}")
        payload = {k: v for k, v in input.items() if not str(k).startswith(_PREFIX)}

        set_hash = payload.get("package_set_hash")
        if set_hash:
            from tamtree_nodes.packages import PackageUnavailable

            if self._packages is None:
                return fail(
                    "this step uses packages, but package support isn't configured on this worker"
                )
            try:
                payload[_PACKAGE_KEY] = await self._packages.ensure_entry(
                    workspace_id=str(payload.get("workspace_id") or workspace_id),
                    language=str(payload.get("language") or "python"),
                    set_hash=str(set_hash),
                )
            except PackageUnavailable as error:
                return fail(str(error))

        materialize = bool(payload.get("materialize_binaries"))
        if materialize:
            if not isinstance(binary_store, BinaryStore):
                return fail("materialize_binaries needs a binary store — this worker has none")
            try:
                payload[_BINARIES_IN] = await _ship_inputs(payload.get("items") or [], binary_store)
            except FileNotFoundError as error:
                return fail(f"an input binary could not be read: {error}")

        result = await self._grpc.execute(
            tool,
            payload,
            workspace_id=workspace_id,
            idempotency_key=idempotency_key,
            limits=limits,
        )
        if not (result.ok and isinstance(result.output, dict)):
            return result
        output = dict(result.output)
        written = output.pop(_BINARIES_OUT, None) or {}
        if written:
            if not isinstance(binary_store, BinaryStore):  # pragma: no cover - checked above
                return fail("this step wrote files, but this worker has no binary store")
            real = {
                ref_id: await binary_store.put_binary(
                    base64.b64decode(entry["data"]),
                    str(entry.get("mime_type") or "application/octet-stream"),
                    entry.get("file_name"),
                )
                for ref_id, entry in written.items()
            }
            output["items"] = _swap_refs(output.get("items") or [], real)
        return result.model_copy(update={"output": output})
