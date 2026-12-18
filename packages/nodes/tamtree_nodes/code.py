"""Code node + `SubprocessToolRuntime`.

What is left here is the *driver*: the hosted-profile refusal, package
resolution on this worker, binary materialization, the idempotency ledger, and
the node itself. The execution — both launchers, the JSON protocol, the payload,
the error copy — moved to `tamtree_exec.code_execution` when the App Runtime
gained a second driver, so that what runs on a self-hosted worker and what
runs inside a workspace pod are one implementation rather than two that agree
for now. The confinement underneath is `tamtree_exec.sandbox`, on the same
principle and for the same reason.
"""

import json
import os
import time
from collections.abc import Callable
from typing import Any, ClassVar, override

from tamtree_exec.code_execution import (
    EMPTY_CODE_MESSAGE,
    LANGUAGES,
    ExecLimits,
    MissingRuntime,
    PackagePaths,
    explain_error,
    run_code,
    unsupported_language,
)
from tamtree_exec.code_run_policy import ALLOWED_IMPORTS
from tamtree_exec.sandbox import (
    DEFAULT_FSIZE_BYTES,
    SandboxResult,
    netns_isolation_available,
    safe_workdir_path,
)
from tamtree_kernel.workspace_runtime import (
    CODE_ISOLATION_UNAVAILABLE,
    NO_APP_RUNTIME_CONFIGURED,
    is_runtime_configuration_refusal,
)
from tamtree_plugin_sdk import (
    BinaryPutter,
    BinaryStore,
    ExecutionContext,
    Item,
    Node,
    NodeConfigurationError,
    NodeManifest,
    StepExecutionError,
    ToolLimits,
    ToolResult,
    ToolRuntime,
    ToolSpec,
)
from tamtree_plugin_sdk.items import BinaryRef
from tamtree_plugin_sdk.tools import NetworkLevel

from tamtree_nodes._support import node_manifest
from tamtree_nodes.packages import (
    PackageProvider,
    PackageUnavailable,
    build_packages,
    set_hash,
)
from tamtree_nodes.runtime_base import CtxBinaryStore

# Shared with the curated-CLI runtime, kept under its historical private
# name here so existing call sites stay valid.
_CtxBinaryStore = CtxBinaryStore

__all__ = [
    "MAX_CODE_TIMEOUT_S",
    "CodeNode",
    "CodeNodeError",
    "MissingRuntime",
    "SubprocessToolRuntime",
    "build_hosts",
    "build_inputs",
    "code_digest",
    "explain_error",
    "resolve_network_level",
    "step_failure",
]


def build_inputs(rows: Any) -> dict[str, Any]:
    """Turn resolved Input Data rows (`[{key, value}, …]`, `{{ }}` already
    resolved by the caller's expression scope) into the `inputs` dict the code
    sees. Shared by `CodeNode.execute` and the studio Run Code endpoint so both
    apply the same validation and duplicate-name rule."""
    if rows in (None, ""):
        return {}
    if not isinstance(rows, list):
        raise ValueError("Input Data must be a list of key/value rows")
    inputs: dict[str, Any] = {}
    for row in rows:
        if not isinstance(row, dict) or "key" not in row:
            raise ValueError("each Input Data row needs a name and a value")
        key = row["key"]
        if not isinstance(key, str) or not key.strip():
            raise ValueError("each Input Data row needs a non-empty name")
        if key in inputs:
            raise ValueError(f"two Input Data rows can't share the name {key!r}")
        inputs[key] = row.get("value")
    return inputs


def resolve_network_level(network: Any, allow_network: Any = None) -> NetworkLevel:
    """The node's egress level, migrating the earlier boolean.

    Flows saved before carry `allow_network` instead of `network`; `true`
    meant "reach anything", which is `full`. Migration happens on read rather
    than in a data migration so an unsaved older flow keeps working.
    """
    if network == "off":
        return "off"
    if network == "allowlist":
        return "allowlist"
    if network == "full":
        return "full"
    if network in (None, "") and allow_network:
        return "full"
    if network in (None, "", False):
        return "off"
    raise ValueError(f"unknown internet access setting {network!r}")


def build_hosts(rows: Any) -> list[str]:
    """Flatten the Allowed-websites rows into hostnames. Accepts the collection
    param's row shape and a plain list of strings, so a flow written by hand or
    by the API behaves the same as one written in the editor."""
    if rows in (None, ""):
        return []
    if not isinstance(rows, list):
        raise ValueError("Allowed websites must be a list of hosts")
    hosts: list[str] = []
    for row in rows:
        raw = row.get("value") if isinstance(row, dict) else row
        if raw in (None, ""):
            continue
        if not isinstance(raw, str):
            raise ValueError("each allowed website must be a hostname")
        host = raw.strip().lower()
        # Forgiving about what people paste, strict about what we enforce.
        host = host.removeprefix("https://").removeprefix("http://").split("/")[0]
        if host and host not in hosts:
            hosts.append(host)
    return hosts


#: The most a code step's own `timeout_s` may ask for. It becomes the
#: child's RLIMIT_CPU and wall-clock deadline, so an unbounded value holds a
#: worker slot for as long as the author typed. Matches the engine's default
#: step ceiling (TAMTREE_MAX_STEP_TIMEOUT_S), which bounds the step as a whole.
MAX_CODE_TIMEOUT_S = 900


def _clamp_timeout(raw: Any) -> int:
    """The Timeout param as the sandbox gets it: blank is the 30 s default,
    anything else is held to 1..MAX_CODE_TIMEOUT_S."""
    return max(1, min(int(raw or 30), MAX_CODE_TIMEOUT_S))


#: The per-invocation `RLIMIT_FSIZE` carve-out for a code step that opted
#: into `materialize_binaries` — well above the 64 MB default so a
#: realistic short-form video render fits, config-overridable. Bounded by the
#: workspace storage quota once T9.3 lands; a fixed ceiling until then.
_MATERIALIZE_FSIZE_ENV = "TAMTREE_CODE_MATERIALIZE_FSIZE"
_DEFAULT_MATERIALIZE_FSIZE = 512 * 1024 * 1024


def step_failure(prefix: str, error: str | None) -> Exception:
    """The exception a code-family node raises for a failed `ToolResult`.

    Two failures arrive on the same wire and deserve different endings. A step
    that ran and went wrong is a `StepExecutionError` — retryable, and the run's
    own banner is the right place for it. A driver refusing because this
    deployment has no App Runtime (or no client for one) is a
    `NodeConfigurationError`: it surfaces the sentence verbatim instead of a
    `platform.unexpected` error ref, and it does not spend a retry budget on a
    gap only an operator can close.

    Both halves now carry their sentence to the banner; they differ in whether
    another attempt is worth making. `StepExecutionError` rather than a bare
    `RuntimeError` because `run_code` writes every one of these messages *for
    the person who wrote the step* — a `KeyError` from their own code, a
    timeout against their own limit — and the boundary cannot tell that from a
    fault of ours unless the node says so."""
    message = f"{prefix}: {error}"
    if is_runtime_configuration_refusal(error):
        return NodeConfigurationError(message)
    return StepExecutionError(message)


def code_digest(code: str) -> str:
    """A short fingerprint of the code a step ran, for the editor to compare
    against the buffer it has open.

    A line number is a claim about one particular text; once the author edits,
    line 12 may be a different line. The editor paints its marker only when its
    buffer hashes to this, and otherwise just says the number.

    FNV-1a over UTF-8, not SHA: the frontend recomputes it, and `crypto.subtle`
    does not exist on a self-hosted install served over plain HTTP. It is a
    staleness check, not a security boundary — a collision paints a marker on an
    edited buffer, which is the status quo without it. `lib/code.ts` holds the
    other copy; `test_code_digest_matches_the_editor` pins them together."""
    value = 0x811C9DC5
    for byte in code.encode("utf-8"):
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return f"{value:08x}"


class CodeNodeError(StepExecutionError):
    """A Code step whose code raised, and where.

    A `StepExecutionError` in every respect the engine reads — same `workflow`
    blame on the banner, same retry budget — plus the line of the author's code
    it broke on and a fingerprint of that code. `as_node_error()` is how they
    reach the step's error bag (`_step_error_bag`) as separate fields rather than
    folded into the sentence, which would leave the run page and the editor to
    parse them back out.
    """

    def __init__(self, message: str, *, line: int | None, code_hash: str) -> None:
        super().__init__(message)
        self.line = line
        self.code_hash = code_hash

    def as_node_error(self) -> dict[str, Any]:
        return {
            "code": type(self).__name__,
            "message": str(self),
            "line": self.line,
            "code_hash": self.code_hash,
        }


def _materialize_fsize_bytes() -> int:
    raw = os.environ.get(_MATERIALIZE_FSIZE_ENV)
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return _DEFAULT_MATERIALIZE_FSIZE


#: A step may declare at most this many output files — a bound on the manifest,
#: separate from the per-file `RLIMIT_FSIZE` byte ceiling.
_MAX_OUTPUT_FILES = 32


class _OutputManifestError(Exception):
    """The materialize output manifest is malformed or names a missing file."""


async def _materialize_inputs(
    items: list[Any], store: BinaryStore
) -> tuple[list[Any], dict[str, bytes]]:
    """Fetch each input item's binary refs to per-item workdir paths and inject
    that path beside the ref (`items[i].binary[name].path`). Returns rewritten
    items (shallow copies — originals untouched) plus the name→bytes map the
    sandbox writes into the workdir before exec."""
    binary_files: dict[str, bytes] = {}
    out: list[Any] = []
    for idx, item in enumerate(items):
        refs = item.get("binary") if isinstance(item, dict) else None
        if not isinstance(refs, dict) or not refs:
            out.append(item)
            continue
        new_refs: dict[str, Any] = {}
        for name, ref_dict in refs.items():
            ref = BinaryRef.model_validate(ref_dict)
            rel = f"_in/{idx}/{name}"
            binary_files[rel] = await store.get_binary(ref)
            new_refs[name] = {**ref_dict, "path": rel} if isinstance(ref_dict, dict) else ref_dict
        out.append({**item, "binary": new_refs})
    return out, binary_files


def _collect_declared_outputs(workdir: str, result: SandboxResult, fsize: int) -> dict[str, bytes]:
    """Runs inside `run_sandboxed` before teardown: parse the stdout manifest,
    confirm each declared path stays in the workdir, and read the bytes back.
    A missing or over-ceiling file is an error, never a silent skip."""
    try:
        manifest = json.loads(result.stdout).get("output_files", [])
    except json.JSONDecodeError:
        return {}
    if not isinstance(manifest, list):
        raise _OutputManifestError("output_files must be a list")
    if len(manifest) > _MAX_OUTPUT_FILES:
        raise _OutputManifestError(f"a step may declare at most {_MAX_OUTPUT_FILES} output files")
    files: dict[str, bytes] = {}
    for entry in manifest:
        if not isinstance(entry, dict):
            raise _OutputManifestError("each output_files entry must be an object")
        path = entry.get("path")
        if not isinstance(path, str):
            raise _OutputManifestError("each output_files entry needs a string 'path'")
        target = safe_workdir_path(workdir, path)  # raises UnsafeWorkdirPath
        try:
            size = os.path.getsize(target)
        except OSError:
            raise _OutputManifestError(f"declared output file was not written: {path}") from None
        if size > fsize:
            raise _OutputManifestError(f"output file {path!r} exceeds the {fsize}-byte limit")
        with open(target, "rb") as handle:
            files[path] = handle.read()
    return files


#: `code_run`: what the code may write to `./out/` and get back.
CODE_RUN_OUT_DIR = "out"
CODE_RUN_MAX_OUT_FILES = 10
CODE_RUN_MAX_OUT_BYTES = 10 * 1024 * 1024
_OUT_MARKER = f"{CODE_RUN_OUT_DIR}/.keep"


def _collect_code_run_out(workdir: str, _result: SandboxResult) -> dict[str, bytes]:
    """Runs inside `run_sandboxed` before teardown: read back the regular files
    `code_run` wrote under `./out/`, keyed by their path below it. Over the
    file or byte cap is an error the model reads, never a silent cut."""
    root = safe_workdir_path(workdir, CODE_RUN_OUT_DIR)
    files: dict[str, bytes] = {}
    total = 0
    for folder, _dirs, names in os.walk(root, followlinks=False):
        for name in sorted(names):
            target = os.path.join(folder, name)
            relative = os.path.relpath(target, root)
            if relative == ".keep" or os.path.islink(target) or not os.path.isfile(target):
                continue
            safe_workdir_path(workdir, os.path.join(CODE_RUN_OUT_DIR, relative))
            if len(files) == CODE_RUN_MAX_OUT_FILES:
                raise _OutputManifestError(
                    f"code_run may write at most {CODE_RUN_MAX_OUT_FILES} files to ./out/"
                )
            total += os.path.getsize(target)
            if total > CODE_RUN_MAX_OUT_BYTES:
                raise _OutputManifestError("the files written to ./out/ are over 10 MB in total")
            with open(target, "rb") as handle:
                files[relative] = handle.read()
    return files


async def _attach_outputs(
    out_items: list[Any],
    manifest: list[Any],
    output_files: dict[str, bytes],
    store: BinaryStore,
) -> list[Any]:
    """Persist each declared output file via `put_binary` and attach the ref to
    the named output item (`items[item].binary[name]`). Refs only — the bytes
    are already in the object store, never in the item."""
    if not manifest:
        return out_items
    items = [dict(it) if isinstance(it, dict) else it for it in out_items]
    for entry in manifest:
        path = entry.get("path")
        idx = entry.get("item", 0)
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            raise _OutputManifestError("each output_files entry needs a string 'name'")
        if not isinstance(idx, int) or not (0 <= idx < len(items)):
            raise _OutputManifestError(f"output_files points at item {idx!r}, which does not exist")
        blob = output_files.get(path) if isinstance(path, str) else None
        if blob is None:
            raise _OutputManifestError(f"declared output file was not read back: {path}")
        target = items[idx]
        if not isinstance(target, dict):
            raise _OutputManifestError(f"output item {idx} is not an object")
        mime = entry.get("mime_type") or "application/octet-stream"
        ref = await store.put_binary(blob, str(mime), os.path.basename(str(path)))
        binary = dict(target.get("binary") or {})
        binary[name] = ref.model_dump(mode="json")
        target["binary"] = binary
    return items


class SubprocessToolRuntime:
    """`ToolRuntime`; v0 executes `kind="code"` tools only. The
    idempotency ledger is in-memory until the Postgres `IdempotencyStore`
    lands (+); refusal and dedup semantics already match the contract."""

    name: ClassVar[str] = "subprocess"

    def __init__(self, packages: PackageProvider | None = None) -> None:
        self._ledger: dict[str, ToolResult] = {}
        self._packages = packages
        self._isolation_required = False
        self._executor: ToolRuntime | None = None

    def set_code_executor(self, executor: ToolRuntime | None) -> None:
        """Hand every `kind="code"` call to
        the built-in code executor. Set by the wiring when
        `TAMTREE_CODE_EXECUTOR_URL` is, on the registry's singleton, which is
        what the Code node, `code_run`, crew code tools, Studio "Run code" and
        knowledge-ingest prep scripts all reach. There is no fallback: an
        unreachable executor fails the step, it never runs here instead."""
        self._executor = executor

    def set_isolation_required(self, required: bool) -> None:
        """One isolation rule for every code
        path. When set, a step that runs with the network off fails if this
        host cannot put it in an empty network namespace, rather than running
        behind the in-process guards alone. Set by the wiring from
        `TAMTREE_ENV` (strict everywhere but dev) on the registry's singleton,
        so the Code node, `code_run` and Studio "Run code" share it. Off for a
        bare construction, which is a test or a dev tool."""
        self._isolation_required = required

    def set_package_provider(self, packages: PackageProvider | None) -> None:
        """Attach the package cache. Set by `build_tool_runtime` on the
        registry's singleton, so the worker and the studio share one cache and
        one code path."""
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
        # `binary_store` is consumed only on the opt-in
        # `materialize_binaries` path, which needs a bidirectional `BinaryStore`
        # (get + put). The Code node always hands one; any other caller's
        # put-only handle simply never triggers materialization.
        if self._executor is not None and tool.kind == "code":
            return await self._executor.execute(
                tool,
                input,
                workspace_id=workspace_id,
                idempotency_key=idempotency_key,
                limits=limits,
                binary_store=binary_store,
            )
        if tool.side_effecting and idempotency_key is None:
            raise ValueError(f"tool {tool.id!r} is side-effecting: idempotency_key is required")
        if idempotency_key is not None and idempotency_key in self._ledger:
            return self._ledger[idempotency_key].model_copy(update={"deduplicated": True})
        result = await self._run(tool, input, limits, binary_store)
        if idempotency_key is not None:
            self._ledger[idempotency_key] = result
        return result

    async def _package_paths(self, input: dict[str, Any], language: str) -> PackagePaths:
        """Resolve the node's declared package set to on-disk paths, building the
        cache entry if this worker hasn't seen it. No declared packages is the
        common case and costs nothing."""
        digest = input.get("package_set_hash")
        if not digest:
            return PackagePaths()
        if self._packages is None:
            raise PackageUnavailable(
                "this step uses packages, but package support isn't configured on this worker"
            )
        return await self._packages.ensure(
            workspace_id=str(input.get("workspace_id") or ""),
            language=language,
            set_hash=str(digest),
        )

    async def _run(  # noqa: C901
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        started = time.monotonic()

        def fail(
            message: str, logs: list[str] | None = None, line: int | None = None
        ) -> ToolResult:
            output: dict[str, Any] | None = None
            if logs is not None:
                output = {"logs": logs}
                # The line it broke on rides `output` beside the logs rather
                # than as a new `ToolResult` field: `ToolResult` is plugin-facing
                # contract, and this is one driver's detail about one tool kind.
                if line is not None:
                    output["error_line"] = line
            return ToolResult(
                ok=False,
                # (F): a failure that *ran the code* carries what it printed
                # before it broke — the half of a failed step its author reads.
                # Every other refusal below never reached a sandbox and so has no
                # output to report at all, which is why `None` is still the
                # default rather than `{}`.
                output=output,
                error=message,
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        if tool.kind == "app":
            # An App reaching *this* driver means the deployment has no App
            # Runtime — there is no weaker place to fall back to, because the
            # image Pipeline B built is the App. The refusal is correct; naming
            # this class in it was not, because the reader's actual problem is a
            # deployment that was never configured to run Apps.
            return fail(NO_APP_RUNTIME_CONFIGURED)
        if tool.kind != "code":
            return fail(f"SubprocessToolRuntime only executes code tools, got {tool.kind!r}")
        language = input.get("language", "python")
        if language not in LANGUAGES:
            return fail(unsupported_language(language))
        code = input.get("code")
        if not isinstance(code, str) or not code.strip():
            return fail(EMPTY_CODE_MESSAGE)

        code_run = input.get("code_run")
        if code_run is not None:
            return await self._run_code_run(code, input, code_run, limits, fail)

        if self._isolation_required and limits.network == "off" and not netns_isolation_available():
            return fail(CODE_ISOLATION_UNAVAILABLE)

        # A declared package set must be `ready` *and* built before the
        # sandbox starts. Failing here keeps run time free of registry access.
        try:
            paths = await self._package_paths(input, language)
        except PackageUnavailable as error:
            return fail(str(error))

        # Ingress: when the step opted into materialize_binaries, fetch
        # each input item's binary refs to the workdir and inject their paths
        # alongside the ref, so user code sees items[i].binary[name].path.
        items = input.get("items", [])
        materialize = bool(input.get("materialize_binaries"))
        binary_files: dict[str, bytes] = {}
        fsize = DEFAULT_FSIZE_BYTES
        if materialize:
            if not isinstance(binary_store, BinaryStore):
                return fail("materialize_binaries needs a binary store — this worker has none")
            fsize = int(input.get("materialize_fsize_bytes") or _DEFAULT_MATERIALIZE_FSIZE)
            try:
                items, binary_files = await _materialize_inputs(items, binary_store)
            except FileNotFoundError as error:
                return fail(f"an input binary could not be read: {error}")

        try:
            execution = await run_code(
                code=code,
                language=language,
                items=items,
                inputs=input.get("inputs", {}),
                variables=input.get("variables") or {},
                # The seam where a runtime's `ToolLimits` becomes an execution's
                # `ExecLimits`: `tamtree_exec` imports nothing of ours, so
                # the copy happens here, field for field.
                limits=ExecLimits(
                    timeout_s=limits.timeout_s,
                    memory_mb=limits.memory_mb,
                    network=limits.network,
                    egress_allowlist=tuple(limits.egress_allowlist),
                ),
                paths=paths,
                binary_files=binary_files or None,
                collect=(lambda wd, res: _collect_declared_outputs(wd, res, fsize))
                if materialize
                else None,
                fsize_limit_bytes=fsize,
            )
        except _OutputManifestError as error:
            # Raised inside the sandbox's `collect` callback, so it surfaces
            # through `run_code` rather than from it.
            return fail(str(error))
        if not execution.ok:
            return fail(execution.error or "the step failed", execution.logs, execution.error_line)

        out_items = execution.items
        if materialize:
            # `binary_store` is a `BinaryStore` here (checked above).
            try:
                out_items = await _attach_outputs(
                    out_items,
                    execution.raw.get("output_files", []),
                    execution.output_files,
                    binary_store,  # type: ignore[arg-type]
                )
            except _OutputManifestError as error:
                return fail(str(error))
        return ToolResult(
            ok=True,
            output={"items": out_items, "logs": execution.logs},
            error=None,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def _run_code_run(
        self,
        code: str,
        input: dict[str, Any],
        code_run: dict[str, Any],
        limits: ToolLimits,
        fail: Callable[..., ToolResult],
    ) -> ToolResult:
        """`code_run`: agent-written Python under the import allowlist,
        with no packages and no network whatever `limits` says. The scratch
        files it names are staged as text; what it writes to `./out/` comes
        back as text in `files_written`."""
        if input.get("package_set_hash") or input.get("materialize_binaries"):
            return fail("code_run can't use packages or binaries")
        if (
            self._isolation_required or input.get("require_netns")
        ) and not netns_isolation_available():
            # Stricter than a Code step, which only warns: without the network
            # namespace the in-process guard is all that stops a connection.
            return fail("code_run needs network isolation, which this worker doesn't have")
        staged = {
            str(name): str(text).encode("utf-8")
            for name, text in (code_run.get("files") or {}).items()
        }
        try:
            execution = await run_code(
                code=code,
                language="python",
                items=[],
                inputs={"data": input.get("data")},
                limits=ExecLimits(timeout_s=limits.timeout_s, memory_mb=limits.memory_mb),
                binary_files={**staged, _OUT_MARKER: b""},
                collect=_collect_code_run_out,
                import_allowlist=ALLOWED_IMPORTS,
                return_result=True,
            )
        except _OutputManifestError as error:
            return fail(str(error))
        if not execution.ok:
            return fail(execution.error or "the code failed", execution.logs, execution.error_line)
        return ToolResult(
            ok=True,
            output={
                "logs": execution.logs,
                "result": execution.raw.get("result"),
                "files_written": {
                    name: data.decode("utf-8", errors="replace")
                    for name, data in execution.output_files.items()
                },
            },
            error=None,
            duration_ms=execution.duration_ms,
        )


class CodeNode(Node):
    name: ClassVar[str] = "tamtree.code"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.code",
        display_name="Code",
        description=(
            "Runs your Python code in a sandbox. Your code sees `items` (the "
            "incoming items), `inputs` (your Inputs values) and `variables` "
            "(the flow's variables, read-only). Set `items` to what the next "
            "step should receive."
        ),
        category="Flow",
        params=[
            {
                "name": "language",
                "label": "Language",
                "type": "options",
                "default": "python",
                "options": [
                    {"value": "python", "label": "Python"},
                    {"value": "javascript", "label": "JavaScript"},
                ],
            },
            {
                # Labelled "Inputs", matching the binding it becomes. "Input
                # Data" collided with the *incoming* items — the editor had
                # three labels containing "input" for three different things —
                # and the binding's own name is the one word that cannot be
                # ambiguous here.
                "name": "input_data",
                "label": "Inputs",
                "type": "collection",
                "default": [],
                # Described in *time order*, not by notation. The two spellings
                # on this card — `{{ }}` in the row, `inputs['name']` in the
                # editor — are one wire's two ends, resolved by two different
                # engines at two different moments, and a sentence naming both
                # notations at once (the previous wording) explains neither.
                # What an author needs is that the fetching has already
                # happened by the time their code runs.
                "description": (
                    "Tamtree works these out before your code runs, then hands "
                    "them over. Your code just reads the value — {{ }} never "
                    "goes inside code."
                ),
            },
            {
                "name": "packages",
                "label": "Packages",
                "type": "collection",
                "default": [],
                "description": (
                    "Public PyPI or npm packages this step can import. Leave the "
                    "version blank to use the newest at the time you add it — it "
                    "is then locked, so later runs get the same code."
                ),
            },
            {"name": "code", "label": "Code", "type": "code", "required": True},
            {"name": "timeout_s", "label": "Timeout (seconds)", "type": "number", "default": 30},
            {
                "name": "network",
                "label": "Internet access",
                "type": "options",
                "default": "off",
                "options": [
                    {"value": "off", "label": "No internet access"},
                    {"value": "allowlist", "label": "Only these websites"},
                    {"value": "full", "label": "Full internet access"},
                ],
                "description": (
                    "Code steps can't reach the internet unless you allow it. "
                    "Listing specific websites is safer than full access."
                ),
            },
            {
                "name": "network_hosts",
                "label": "Allowed websites",
                "type": "collection",
                "default": [],
                "description": (
                    "One host per row, like api.example.com. Subdomains are "
                    "included. Only used with “Only these websites”."
                ),
            },
            {
                # The *inferred* provenance of this step's output
                # contract. Windmill infers a code step's parameter
                # types from its signature; nobody infers a code step's
                # *output*, which is why a substring node's downstream fields
                # are a mystery everywhere. Filled by "Use this shape" after a
                # run — the observed schema promoted to a statement the author
                # has looked at — and editable as typed rows after that.
                #
                # Descriptive, never enforced, like every other schema here: a
                # code step whose output stops matching gets a drift badge, not
                # a failed run.
                # "What this step produces" read as a second thing to fill in,
                # sitting six sections below the editor whose items it
                # describes. It is a promise about the returned items, so it is
                # named after them and the editor now carries it directly.
                "name": "output_schema",
                "label": "Returned items — expected shape",
                "type": "json",
                "description": (
                    "The fields later steps can offer from this one, before it has run. "
                    "Run your code and use “Use this shape” to fill it in."
                ),
            },
            {
                "name": "materialize_binaries",
                "label": "Work with binary files",
                "type": "boolean",
                "default": False,
                "description": (
                    "Give your code the attached files on disk: each incoming "
                    "attachment appears at items[i].binary[name].path, and any "
                    "file you list in output_files is saved back as an "
                    "attachment. Self-hosted only."
                ),
            },
        ],
    )

    def __init__(self, runtime: ToolRuntime | None = None) -> None:
        self._runtime: ToolRuntime = runtime or SubprocessToolRuntime()

    def set_runtime(self, runtime: ToolRuntime) -> None:
        """Which driver this node's steps execute on.

        Code execution is built in: the boot binds the registry's own sandbox
        here (`bind_node_runtimes()`), never the App Runtime. Without it the
        node would keep a second, private sandbox instance, and the step's
        declared packages would be unavailable, because the package cache is
        attached to the registry's tool singleton. One instance means a step
        cannot behave differently depending on where it was run from.

        Left unbound (the in-memory dev engine, tests that construct the node
        directly) the node keeps the subprocess runtime it was built with,
        which is the behaviour every one of those callers already expects.
        """
        self._runtime = runtime

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        # A step with an empty code box does nothing, so it *is* nothing: the
        # items go straight out and the run carries on. Short-circuited here
        # rather than handed to the sandbox because a step that runs no code
        # should not need a runtime installed, a package cache, or a hosted
        # profile that permits code at all — an empty JavaScript step failing
        # with "needs the Deno runtime" would be absurd.
        #
        # Pass-through, never zero items: `emitted_ports` counts only ports
        # that carried something (activities/pipeline/step.py), so emitting nothing
        # prunes every downstream step — an empty step in the middle of a flow
        # would silently delete the rest of it. Passing items through is also
        # exactly what both launchers already do when `exec`/`AsyncFunction`
        # runs an empty body, so this is the same answer by a cheaper route.
        #
        # The blank box is surfaced as an editor-time warning on the required
        # `code` param, not as a run failure — a half-built step is a normal
        # state to save and test through, and failing the run said otherwise.
        blank = ctx.param("code")
        if not isinstance(blank, str) or not blank.strip():
            return {"main": list(ctx.input_items())}
        items = [item.model_dump(mode="json", by_alias=True) for item in ctx.input_items()]
        limits = ToolLimits(
            timeout_s=_clamp_timeout(ctx.param("timeout_s")),
            network=resolve_network_level(ctx.param("network"), ctx.param("allow_network")),
            egress_allowlist=build_hosts(ctx.param("network_hosts")),
        )
        # `input_data` is a collection param: `ctx.param` resolves its `{{ }}`
        # values recursively; `build_inputs` validates and flattens.
        try:
            inputs = build_inputs(ctx.param("input_data"))
        except ValueError as error:
            raise NodeConfigurationError(f"Code node failed: {error}") from error
        language = str(ctx.param("language") or "python")
        # The author's params are checked here, before the runtime, and as
        # `NodeConfigurationError` — the seam that says "this is the flow, not
        # the platform". Left as a bare `RuntimeError`, a bad param was
        # classified `platform.unexpected` and the run banner apologised for an
        # outage ("not caused by your workflow configuration") over the one
        # thing the author had to fix. The runtime keeps its own copies of
        # these checks: it is a public entry point in its own right, and empty
        # code is the one case where the two layers differ on purpose — the
        # runtime still refuses it (give it code or don't call it), while the
        # node above has already turned that case into a no-op.
        code = blank
        if language not in LANGUAGES:
            supported = ", ".join(sorted(LANGUAGES))
            raise NodeConfigurationError(
                f"Code node failed: language {language!r} is not supported — "
                f"choose one of: {supported}"
            )
        # The node computes the set hash from its own params — the same function
        # the save path used — so the runtime never has to guess which closure a
        # step meant, and never queries a database itself.
        try:
            specs = build_packages(ctx.param("packages"), language=language)
        except ValueError as error:
            raise NodeConfigurationError(f"Code node failed: {error}") from error
        # Only when the step opts in does the runtime get a binary
        # handle (built off this node's own ctx — no worker-boot wiring) and the
        # materialize flags. An ordinary step passes neither.
        materialize = bool(ctx.param("materialize_binaries"))
        result = await self._runtime.execute(
            ToolSpec(id=f"code:{ctx.node_id}", kind="code"),
            {
                "language": language,
                "code": code,
                "items": items,
                "inputs": inputs,
                # The run's variables, forwarded rather than resolved.
                # `ctx.variables()` is the snapshot fixed when this step was
                # dispatched (SDK 1.14.0), which is the same value an expression
                # in any other param would read as `$vars` on this step — so the
                # binding and `{{ $vars[...] }}` cannot disagree.
                "variables": ctx.variables(),
                "workspace_id": ctx.workspace_id,
                "package_set_hash": set_hash(specs, language=language) if specs else None,
                "materialize_binaries": materialize,
                "materialize_fsize_bytes": _materialize_fsize_bytes() if materialize else None,
            },
            workspace_id=ctx.workspace_id,
            idempotency_key=None,
            limits=limits,
            binary_store=_CtxBinaryStore(ctx) if materialize else None,
        )
        # (F): report what the code printed **before** the ok check, so a
        # failed step keeps it too — "what did it print before it broke" is the
        # question a failure is asked. `report_logs` puts it on the step row,
        # where the run view shows it to the person who wrote the code;
        # `ctx.logger` keeps its operator-side copy, which is a different
        # audience reading a different log.
        # `.get("logs")`, not `.get("logs", [])`: a refusal that never reached a
        # sandbox — no App Runtime configured, an unknown language — carries no
        # output at all, and reporting `[]` for it would put a measured "it ran
        # and printed nothing" on the step row. Never captured is the truth
        # there, and `None` on the row is how it is told.
        reported = (result.output or {}).get("logs")
        logs = [str(line) for line in reported] if isinstance(reported, list) else []
        if isinstance(reported, list):
            ctx.report_logs(logs)
        # The operator-side copy, unchanged since — the same diagnostic
        # path errors use, not a new SSE channel. The in-editor Run Code
        # endpoint returns these logs directly.
        if logs:
            ctx.logger.info("Code node output:\n%s", "\n".join(logs))
        if not result.ok:
            failure = step_failure("Code node failed", result.error)
            # Only a failure of the code itself has a line; a refusal of the
            # deployment (`NodeConfigurationError`) never ran any. `type() is`,
            # not `isinstance`, so a future subclass of `StepExecutionError` from
            # `step_failure` is not silently re-typed here.
            if type(failure) is StepExecutionError:
                reported_line = (result.output or {}).get("error_line")
                failure = CodeNodeError(
                    str(failure),
                    line=reported_line if isinstance(reported_line, int) else None,
                    code_hash=code_digest(code),
                )
            raise failure
        raw_items = (result.output or {}).get("items", [])
        if not isinstance(raw_items, list):
            raise StepExecutionError("code must leave `items` as a list of objects")
        outputs: list[Item] = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise StepExecutionError("code must leave `items` as a list of objects")
            outputs.append(Item.model_validate(raw if "json" in raw else {"json": raw}))
        return {"main": outputs}
