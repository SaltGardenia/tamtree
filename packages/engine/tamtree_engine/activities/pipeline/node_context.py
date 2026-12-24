"""What every node sees while it runs: `_NodeExecutionContext`, and the
asset store wrapper it hands out.
"""

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, NoReturn, cast

import httpx
from tamtree_kernel import NodeInstance
from tamtree_kernel.guardrails import DEFAULT_DETECTOR_TIMEOUT_S, GuardrailEventRecord
from tamtree_kernel.ids import uuid7
from tamtree_kernel.tools import accepts_binary_store
from tamtree_plugin_sdk import (
    AssetStore,
    BinaryRef,
    EnvelopeBinary,
    Item,
    NodeConfigurationError,
)
from tamtree_plugin_sdk.extensions import CredentialProvider, GuardrailContext, GuardrailDetector
from tamtree_plugin_sdk.functions import FunctionProvider
from tamtree_plugin_sdk.http_client import (
    SafeHttpClient,
    check_egress_host,
)
from tamtree_plugin_sdk.records import RecordSource
from tamtree_plugin_sdk.suspension import (
    CallbackWait,
    PollWait,
    ResumeHandle,
    raise_suspended,
)
from tamtree_plugin_sdk.toolbox import ToolboxResult
from tamtree_plugin_sdk.tools import ToolLimits, ToolResult, ToolRuntime, ToolSpec
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tamtree_engine.activities.boundary import (
    worker_misconfigured,
)
from tamtree_engine.activities.pipeline.base import (
    _EPHEMERAL_RECORDS,
    _NEEDS_REAL_RUN,
    StepNeedsRealRun,
    _attempt,
)
from tamtree_engine.digest import DigestHandle
from tamtree_engine.expressions import ExpressionError, ExpressionScope, resolve
from tamtree_engine.external_binaries import binary_link, resolve_binary
from tamtree_engine.models import (
    ResumeTokenRequest,
    RunInput,
)
from tamtree_engine.sent import redact_sent
from tamtree_engine.stores import (
    AgentSource,
    GuardrailGateway,
    Indexer,
    ModelResolver,
    ObjectStore,
    Retriever,
    SkillSource,
    run_scratch_key,
)

if TYPE_CHECKING:
    from tamtree_kernel.events import RunEvent

    from tamtree_engine.stores import ResumeTokenStore
    from tamtree_engine.targets.toolbox import ToolboxGateway


#: Refusal, one wording for both ends. `tamtree_ai`'s `nodes.py`
#: raises the same sentence from the Agent step's own tool partition, which
#: fires before any model call; this copy is `ctx.run_tool`'s second line of
#: defence. Duplicated rather than shared because `packages/engine` does not
#: depend on `packages/ai` — if you edit one, edit the other.
def _autonomy_refusal(tool_ids: list[str]) -> str:
    listed = ", ".join(tool_ids)
    return (
        f"tool {listed} changes things outside this run and needs approval,"
        ' and a pipeline agent step has no way to ask — turn on "Runs without'
        ' asking" for it on the agent, or use a crew for approval-gated work'
    )


class _ResolvingAssetStore:
    """The node's `ctx.assets`, which reads a `BinaryRef` through `get_binary`.

    The asset store reads a ref's `storage_key` itself, which finds nothing for
    a ref whose bytes are still outside Tamtree. Saving one fetches
    it the way any other read does, then hands the store the bytes. Everything
    else is the store's own."""

    def __init__(self, inner: AssetStore, read: Callable[[BinaryRef], Awaitable[bytes]]) -> None:
        self._inner = inner
        self._read = read

    async def save(self, *, data: bytes | BinaryRef, **kwargs: Any) -> Any:
        if isinstance(data, BinaryRef) and data.source is not None:
            data = await self._read(data)
        return await self._inner.save(data=data, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _NodeExecutionContext:
    """Context bound to one `run_node` invocation. `ctx.param` resolves
    `{{ }}` expressions against the first input item, or per-item when
    one is given. Credentials are not wired yet and fail loudly;
    `http()` returns SafeHttpClient; credentials resolve via the
    envelope ``CredentialProvider`` registered at worker boot."""

    def __init__(
        self,
        *,
        run: RunInput,
        node: NodeInstance,
        inputs: dict[str, list[Item]],
        node_items: dict[str, dict[str, list[Item]]],
        store: ObjectStore,
        models: ModelResolver | None = None,
        agents: AgentSource | None = None,
        skills: SkillSource | None = None,
        tool_runtime: ToolRuntime | None = None,
        toolbox: "ToolboxGateway | None" = None,
        publish: Callable[["RunEvent"], Awaitable[None]] | None = None,
        credential_provider: CredentialProvider | None = None,
        assets: AssetStore | None = None,
        retriever: Retriever | None = None,
        indexer: Indexer | None = None,
        egress_block_private: bool = False,
        egress_allowlist: list[str] | None = None,
        variables: dict[str, Any] | None = None,
        detectors: "Mapping[str, GuardrailDetector] | None" = None,
        guardrails: "GuardrailGateway | None" = None,
        function_providers: "Mapping[str, FunctionProvider] | None" = None,
        record_sources: "Mapping[str, RecordSource] | None" = None,
        public_url: str = "",
        resume_tokens: "ResumeTokenStore | None" = None,
        max_suspend_s: float = 7 * 24 * 3600,
        digests: DigestHandle | None = None,
        state: dict[str, Any] | None = None,
        resume_urls: Mapping[str, str] | None = None,
        dry_run: bool = False,
    ) -> None:
        self.run_id = run.run_id
        self.node_id = node.id
        self.workspace_id = run.workspace_id
        self.logger = logging.getLogger(f"tamtree.run.{run.run_id}.{node.id}")
        self.events: list[RunEvent] = []
        self.usage: list[dict[str, Any]] = []  # Report_usage records
        #  (F): what the node's authored code printed, in order. Drained
        # onto the step row by `_execute_step`, on the failure path too.
        # `None` until a node reports, so a Set node's row records "never
        # captured" rather than a measured "it printed nothing" — the two are
        # different facts and the run view renders them differently.
        self.logs: list[str] | None = None
        # What `report_sent` was handed (raw; redacted
        # on the way out by `sent_record`), every credential value this step
        # was handed (what the redaction looks for), and whether the guard
        # asked this step to dry-run.
        self._sent: dict[str, Any] | None = None
        self._secrets: set[str] = set()
        self._dry_run = dry_run
        # 2.8.0: what the step found about its input, as data. Same
        # `None`-until-reported rule as `logs`, and drained the same way.
        self.findings: list[dict[str, Any]] | None = None
        # `$vars`: `variable_updates` is the write buffer this step
        # fills through `set_variable`; `_variables` is the read-only snapshot
        # expressions resolve against, fixed at dispatch.
        self.variable_updates: dict[str, Any] = {}
        self._variables = dict(variables or {})
        self._run = run
        self._node = node
        self._inputs = inputs
        self._node_items = node_items
        self._store = store
        self._models = models
        self._agents = agents
        self._skills = skills
        self._tool_runtime = tool_runtime
        self._toolbox = toolbox
        self._publish = publish
        self._credential_provider = credential_provider
        self._assets = assets
        self._retriever = retriever
        self._indexer = indexer
        self._egress_block_private = egress_block_private
        self._egress_allowlist = list(egress_allowlist or [])
        self._function_providers = dict(function_providers or {})
        self._record_sources = dict(record_sources or {})
        self._public_url = public_url.rstrip("/")
        # Step suspension. `prepared_tokens` is every token this step
        # minted, so the activity can revoke them if the step fails after
        # preparing (step 4); `_state` is what `state()` answers inside a
        # node's `resume`/`poll`.
        self._resume_tokens = resume_tokens
        self._max_suspend_s = max_suspend_s
        self._digests = digests
        self._state = dict(state or {})
        self._resume_urls = dict(resume_urls or {})
        self.prepared_tokens: list[str] = []
        self._http: SafeHttpClient | None = None
        # Monotonic across this node's whole batch, so two identical
        # side-effecting calls the agent genuinely meant to make both run
        # (see `_tool_idempotency_key`).
        self._tool_calls = 0
        # The detectors a `Check` node names. They arrive through
        # `RuntimeContext.registry` only — this module knows no detector names.
        # The read side of knowledge is `self._retriever`, bound above.
        self._detectors = dict(detectors or {})
        self._guardrails = guardrails
        self._judge_fn: Any | None = None
        self._judge_resolved = False

    def input_items(self, port: str = "main") -> list[Item]:
        return list(self._inputs.get(port, []))

    def replace_inputs(self, inputs: dict[str, list[Item]]) -> None:
        """Guardrail in-pass: swap in the checked (possibly redacted)
        items before the node executes. Same-module seam — not part of the
         node-facing surface."""
        self._inputs = inputs

    def param(self, name: str, item: Item | None = None) -> Any:
        main = self._inputs.get("main", [])
        if item is not None:
            target = item
            index = next((i for i, candidate in enumerate(main) if candidate is item), 0)
        else:
            target = main[0] if main else Item()
            index = 0
        scope = ExpressionScope(
            item=target,
            item_index=index,
            node_items=self._node_items,
            workflow_id=self._run.flow_id,
            execution_id=self._run.run_id,
            resume_urls=self._resume_urls,
            params=self._node.params,
            variables=self._variables,
        )
        try:
            return resolve(self._node.params.get(name), scope)
        except ExpressionError as error:
            # The evaluator knows which expression failed; only the caller knows
            # which parameter carried it. Attaching it here is the difference
            # between "$json['data'] is empty" and "the 'url' parameter: …" —
            # the latter tells the author which field to open. Prefixed, not
            # overwritten: `resolve` has already recorded the path within a
            # container param, so a Set node's map lands on `fields.oops`.
            error.field = name if error.field is None else f"{name}.{error.field}"
            raise

    async def credential(self, type_: str) -> dict[str, str]:
        credential_id = self._node.credentials.get(type_)
        if not credential_id:
            raise KeyError(f"no credential bound for type {type_!r}")
        if self._credential_provider is None:
            raise RuntimeError("credential provider is not configured on this worker")
        # run_id keys the decrypt-access audit row to this run.
        values = await self._credential_provider.get(
            self.workspace_id, credential_id, run_id=self.run_id
        )
        self._secrets.update(v for v in values.values() if isinstance(v, str))
        return values

    async def refresh_credential(
        self, type_: str, rejected: dict[str, str]
    ) -> dict[str, str] | None:
        credential_id = self._node.credentials.get(type_)
        if not credential_id:
            raise KeyError(f"no credential bound for type {type_!r}")
        # Optional on a provider (2.5.0): one that cannot write tokens back
        # has nothing newer to give, and the node asks for a reconnect.
        refresh = getattr(self._credential_provider, "refresh", None)
        if refresh is None:
            return None
        result: dict[str, str] | None = await refresh(
            self.workspace_id, credential_id, rejected=rejected, run_id=self.run_id
        )
        if result:
            self._secrets.update(v for v in result.values() if isinstance(v, str))
        return result

    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = SafeHttpClient(
                block_private=self._egress_block_private,
                egress_allowlist=self._egress_allowlist,
                dry_run=self._dry_run,
            )
        return cast(httpx.AsyncClient, self._http)

    async def validate_egress(self, host: str, port: int = 0) -> None:
        await check_egress_host(
            host,
            port or 443,
            block_private=self._egress_block_private,
            egress_allowlist=self._egress_allowlist,
        )

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def put_binary(
        self, data: bytes, mime_type: str, file_name: str | None = None
    ) -> BinaryRef:
        binary_id = str(uuid7())
        # Under the run's folder, so a parked run keeps its scratch.
        key = run_scratch_key(self.workspace_id, self.run_id, binary_id)
        await self._store.put_bytes(key, data)
        return BinaryRef(
            id=binary_id,
            file_name=file_name,
            mime_type=mime_type,
            size_bytes=len(data),
            storage_key=key,
        )

    async def get_binary(self, ref: BinaryRef) -> bytes:
        # A ref with a signed `source` is fetched on its first read
        # and kept in this run's scratch; any other ref reads as it always has.
        return await resolve_binary(
            ref,
            workspace_id=self.workspace_id,
            run_id=self.run_id,
            store=self._store,
            http=self.http,
            credential=self._credential_by_id,
        )

    async def binary_url(self, ref: BinaryRef, *, expires_s: int = 900) -> EnvelopeBinary:
        return await binary_link(
            ref,
            workspace_id=self.workspace_id,
            run_id=self.run_id,
            store=self._store,
            credential=self._credential_by_id,
            expires_s=expires_s,
        )

    async def _credential_by_id(self, credential_id: str) -> dict[str, str]:
        """A connection of this run's workspace, by id: what an S3 source names.
        The provider scopes the read to the workspace, and `run_id` keys the
         decrypt-audit row as `credential()` does."""
        if self._credential_provider is None:
            raise RuntimeError("credential provider is not configured on this worker")
        return await self._credential_provider.get(
            self.workspace_id, credential_id, run_id=self.run_id
        )

    @property
    def assets(self) -> AssetStore:
        """Asset Library seam. Unavailable on workers booted without a DB
        handle (in-memory/dev) — the `Save/Load/List Asset` nodes need it, so
        fail loudly rather than silently drop writes."""
        if self._assets is None:
            raise RuntimeError("asset store is not configured on this worker")
        return cast(AssetStore, _ResolvingAssetStore(self._assets, self.get_binary))

    @property
    def digests(self) -> DigestHandle:
        """Digest: the Add to Digest step's way in. First-party only — not on
        the plugin-SDK Protocol (DG0). Unavailable on a worker booted
        without a digest store, and raising is right: an add that silently
        stored nothing would lose the item."""
        if self._digests is None:
            raise worker_misconfigured("a digest store")
        return self._digests

    def knowledge(self) -> Retriever:
        """Knowledge-retrieval seam. Unavailable on a worker booted
        without one (the CLI local runner, goldens), and raising is the point:
        a `knowledge_search` node that silently retrieved nothing would be
        indistinguishable from an empty knowledge base, which is the single most
        misleading failure this node could have."""
        if self._retriever is None:
            raise RuntimeError(
                "knowledge is not available in this runtime"
                " (no retriever is configured on this worker)"
            )
        return self._retriever

    def indexing(self) -> Indexer:
        """Knowledge-indexing seam. Absent on a worker booted
        without one, and raising for the mirror of `knowledge()`'s reason: an
        upsert that quietly indexed nothing reports success, and the knowledge
        base looks empty for reasons nobody can trace back to this step."""
        if self._indexer is None:
            raise RuntimeError(
                "indexing is not available in this runtime"
                " (no indexer is configured on this worker)"
            )
        return self._indexer

    async def emit_event(self, event: "RunEvent") -> None:
        """Live fan-out: token deltas and node events reach the
        publisher while the step is still running — that is what makes chat
        streaming stream. The buffer stays for tests and post-hoc reads."""
        self.events.append(event)
        if self._publish is not None:
            await self._publish(event)

    def report_usage(
        self,
        *,
        tokens_in: int,
        tokens_out: int,
        provider: str = "",
        model: str = "",
        cost_usd: Decimal | None = None,
    ) -> None:
        """Buffer the node's token counts; `_execute_step`
        prices them and writes the step's `usage_ledger` row — deliberately
        not the event stream, which may be disabled.

        One record per model call, not per step: `cost_usd` is what the
        provider says *that call* cost, and a per-call figure cannot be
        multiplied out of a step's token total."""
        self.usage.append(
            {
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "provider": provider,
                "model": model,
                "cost_usd": cost_usd,
            }
        )

    def function_provider(self, name: str) -> FunctionProvider | None:
        return self._function_providers.get(name)

    def record_source(self, name: str) -> RecordSource | None:
        return self._record_sources.get(name)

    def run_url(self) -> str | None:
        return f"{self._public_url}/runs/{self.run_id}" if self._public_url else None

    def run_mode(self) -> Literal["live", "test"]:
        """`"test"` for an editor draft run (`flow_version` 0, the
        test-run route's marker) or a simulated one, else `"live"`. A published
        child flow nested in a draft run answers `"live"`: it is the published
        version running, and the flag follows the definition, not the trigger."""
        return "test" if self._run.flow_version == 0 or self._run.simulate else "live"

    async def prepare_resume(
        self, *, max_wait_s: float, signing_connection: str | None = None
    ) -> ResumeHandle:
        """Mint this step's resume token. The signal target is fixed
        now, from `activity.info()`, because the callback can arrive before the
        activity returns — and a step in a loop or sub-flow runs in a child
        workflow, not `run-{run_id}` (review). A longer ask than the
        deployment allows is capped, not refused: save already refused it, so
        reaching here means the ceiling moved under a published flow."""
        if _EPHEMERAL_RECORDS.get() is not None:
            raise StepNeedsRealRun(_NEEDS_REAL_RUN)
        if self._resume_tokens is None:
            raise worker_misconfigured("a resume-token store")
        if max_wait_s <= 0:
            raise NodeConfigurationError("max_wait_s must be greater than zero")
        wait_s = min(max_wait_s, self._max_suspend_s)
        # Outside an activity (a direct call in a test) there is no workflow to
        # signal, and an empty target makes a stray callback fail loudly.
        info = activity.info() if activity.in_activity() else None
        handle = await self._resume_tokens.prepare(
            ResumeTokenRequest(
                workspace_id=self.workspace_id,
                run_id=self.run_id,
                workflow_id=(info.workflow_id or "") if info is not None else "",
                node_id=self.node_id,
                step_prefix=self._run.step_prefix,
                attempt=_attempt(),
                purpose="node_callback",
                expires_at=datetime.now(UTC) + timedelta(seconds=wait_s),
                connection_id=self._bound_credential_id(signing_connection),
            )
        )
        self.prepared_tokens.append(handle.token_id)
        return handle

    def _bound_credential_id(self, credential_type: str | None) -> str | None:
        """The credential this step binds for `credential_type`, when it is a
        stored one (a uuid). A secret reference resolves elsewhere and cannot
        vouch for a callback, so it is not recorded."""
        if credential_type is None:
            return None
        bound = self._node.credentials.get(credential_type)
        try:
            return str(uuid.UUID(bound)) if bound else None
        except ValueError:
            return None

    def suspend(self, how: CallbackWait | PollWait, *, state: dict[str, Any]) -> NoReturn:
        """Raise `StepSuspended`. The node-step activity turns it into
        a suspended `StepResult`; until then it is a `BaseException` the
        boundary does not catch, which is what keeps a node's own
        `except Exception` from swallowing it."""
        raise_suspended(how, state)

    def state(self) -> dict[str, Any]:
        return dict(self._state)

    def dry_run(self) -> bool:
        """2.9.0: the side-effect guard asked this step to build its request
        and skip the call (Step Workbench)."""
        return self._dry_run

    def report_sent(self, record: dict[str, Any]) -> None:
        """2.9.0: buffer what this step sent. The last
        report wins; it is redacted once, on the way to the step row."""
        self._sent = dict(record)

    def sent_record(self) -> dict[str, Any] | None:
        """The reported Sent record, redacted, with `dry_run` stamped on so a
        reader never mistakes a request that was built for one that went out."""
        if self._sent is None:
            return None
        record = redact_sent(self._sent, self._secrets)
        if self._dry_run:
            record["dry_run"] = True
        return record

    def report_logs(self, lines: list[str]) -> None:
        """(F): buffer what this step's code printed. `_execute_step`
        writes it onto the `run_steps` row — like `report_usage`, deliberately
        not the event stream, which a deployment may have off and which the run
        view refetches the row on anyway.

        Uncapped here; `capped_logs` trims once, at the write. Capping per call
        would let a node that reports twice keep twice as much. Reporting an
        empty list is meaningful: it is a node saying its code ran and printed
        nothing."""
        self.logs = [*(self.logs or []), *lines]

    def report_findings(self, findings: list[dict[str, Any]]) -> None:
        """2.8.0: buffer what this step found about its input. Written
        onto the `run_steps` row with `logs`, capped once by `capped_findings`."""
        self.findings = [*(self.findings or []), *findings]

    def variables(self) -> dict[str, Any]:
        """This run's workflow variables as of this step's dispatch.

        A copy, and a snapshot: writes made during this step are not in it.
        Reading your own write back would make a value depend on where in the
        node it was read, which is the confusion `$vars` exists to remove — a
        variable changes between steps, never inside one."""
        return dict(self._variables)

    def set_variable(self, name: str, value: Any) -> None:
        """Buffer a workflow-variable write for the rest of the run.

        Sync, like `report_usage`, and for the same reason: `_execute_step`
        collects the buffer and the workflow applies it only when the step
        succeeded, so a node that raises half way through never leaves the run
        holding a partial update."""
        self.variable_updates[name] = value

    async def model_profile(self, name: str | None = None) -> dict[str, Any]:
        if self._models is None:
            raise NotImplementedError("worker booted without a model resolver")
        profile = await self._models.resolve_profile(self.workspace_id, name)
        if profile is None:
            what = f"model profile {name!r}" if name else "a default model profile"
            raise KeyError(f"workspace has no {what}")
        return profile

    async def model_route(
        self, *, tier: str | None = None, name: str | None = None
    ) -> list[dict[str, Any]]:
        if self._models is None:
            raise NotImplementedError("worker booted without a model resolver")
        profiles = await self._models.resolve_route(self.workspace_id, tier=tier, profile_name=name)
        if not profiles:
            what = f"model profile {name!r}" if name else "a default model profile"
            raise KeyError(f"workspace has no {what}")
        return profiles

    async def resolve_agent(
        self, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None:
        """The Agent step's published-agent read. Bound to this run's
        workspace, so a node can never name another tenant's agent. Unavailable
        on workers booted without a DB handle (in-memory/dev) — fail loudly
        there, like `ctx.assets`, rather than pretend the agent is missing."""
        if self._agents is None:
            raise RuntimeError("agent source is not configured on this worker")
        return await self._agents.resolve_agent(self.workspace_id, agent_id, version_id=version_id)

    async def skill_versions(self, skill_version_ids: list[str]) -> list[dict[str, Any]]:
        """Slot ④: the pinned skill versions, workspace-bound like
        `resolve_agent`. Rows come back as stored — matching ids to rows,
        gating on `scan_status` and parsing the SKILL.md body are the caller's,
        because that format lives in the AI layer."""
        if not skill_version_ids:
            return []
        if self._skills is None:
            raise RuntimeError("skill source is not configured on this worker")
        return await self._skills.resolve_skills(self.workspace_id, list(skill_version_ids))

    async def knowledge_search(
        self,
        kb_id: str,
        query: str,
        *,
        k: int | None = None,
        mode: str | None = None,
        min_score: float | None = None,
        filters: dict[str, Any] | None = None,
        kb_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Retrieval for a pipeline node, bound to this run's workspace so
        a node can never search another tenant's knowledge base. Same service,
        and so the same ranked chunks, the managed `knowledge.search` tool gives
        an agent and `ctx.knowledge()` gives the `knowledge_search` node.

        Two translations sit here rather than in the seam, because
        left one `Retriever` and this is the older of its two callers:

        - `min_score` is this method's name for what the seam spells
          `threshold`. Both mean the KB's `retriever_min_score` overridden per
          call; the argument keeps its name because it is the published node
          contract (contracts 1.15.0).
        - The seam returns a `RetrievalPayload` — chunks plus the config the
          search actually resolved to. This flattens it back to the plain dicts
          this method has always returned, dropping `used` and the neighbour
          chunks the payload may carry, which no caller here asks for. A node
          wanting either reaches `ctx.knowledge()` instead.
        """
        if self._retriever is None:
            raise RuntimeError(
                "this worker has no knowledge backend configured, so this step "
                "cannot search a knowledge base"
            )
        # `kb_ids` only when there are several, so a one-base search is
        # the call it always was.
        federated = kb_ids is not None and len(kb_ids) > 1
        payload = await self._retriever.search(
            self.workspace_id,
            kb_ids[0] if federated and kb_ids else kb_id,
            query,
            k=k,
            mode=mode,
            threshold=min_score,
            filters=filters,
            kb_ids=kb_ids if federated else None,
        )
        return [
            {
                "id": chunk.id,
                "text": chunk.text,
                "score": chunk.score,
                "document_id": chunk.document_id,
                "ord": chunk.ord,
                "metadata": dict(chunk.metadata),
                **({"kb_id": chunk.kb_id} if federated else {}),
            }
            for chunk in payload.chunks
            if not chunk.is_context
        ]

    async def check(
        self,
        detector: str,
        text: str,
        *,
        direction: Literal["in", "out"] = "out",
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Single-detector check for a pipeline node.

        Deliberately *not* a `GuardrailRunner` pass: the runner fans a text
        through every detector of a tier and folds workspace rules over the
        verdicts, which is right for the tiers that run without anyone asking.
        Here the node's own params are the policy — it named one detector — so
        the rule table would silently retarget a check the author wrote.

        Fail-open on a crash or a timeout (`detector_error: True`), under the
        same per-detector budget the inline tier applies: diverging would mean
        one detector failure blocks a pipeline but not a crew. An unregistered
        name raises instead, because that is an authoring mistake and a check
        that silently never runs is the worse failure."""
        registered = self._detectors or {}
        found = registered.get(detector)
        if found is None:
            raise NodeConfigurationError(
                f"unknown guardrail detector {detector!r}; this workspace has "
                f"{', '.join(sorted(registered)) or 'none'} installed"
            )
        guard_ctx = GuardrailContext(
            workspace_id=self.workspace_id,
            direction=direction,
            run_id=self.run_id,
            step_id=self.node_id,
            config=dict(config or {}),
            judge=await self._judge(),
        )
        try:
            async with asyncio.timeout(DEFAULT_DETECTOR_TIMEOUT_S):
                verdict = await found.check(text, guard_ctx)
        except Exception as error:
            result = {
                "action": "allow",
                "detail": f"detector error ({type(error).__name__}): {error}",
                "redacted_text": None,
                "confidence": 0.0,
                "detector_error": True,
            }
        else:
            result = {
                "action": verdict.action,
                "detail": verdict.detail,
                "redacted_text": verdict.redacted_text,
                "confidence": verdict.confidence,
                "detector_error": False,
            }
        await self._record_check(detector, direction, result)
        return result

    async def _judge(self) -> Any | None:
        """The workspace's judge callable, resolved once per step. Judge-tier
        detectors need it; a workspace with no `guardrail_model_profile` set
        yields None and those detectors fail open by their own contract."""
        if self._guardrails is None:
            return None
        if not self._judge_resolved:
            self._judge_fn = await self._guardrails.judge(
                self.workspace_id, run_id=self.run_id, step_id=self.node_id
            )
            self._judge_resolved = True
        return self._judge_fn

    async def _record_check(
        self, detector: str, direction: Literal["in", "out"], result: dict[str, Any]
    ) -> None:
        """A node's verdict is a workspace guardrail observation, so it lands in
        `guardrail_events` like any other — same writer, same record shape.

        Clean allows are skipped, exactly as `StepGuard` skips them: a Check
        node runs once per *item*, so recording every pass would write a row
        per item of every batch and bury the decisions someone needs to find.
        A detail-carrying allow (a low-confidence hit, a detector error) is not
        clean and is recorded."""
        if self._guardrails is None:
            return
        if result["action"] == "allow" and result["detail"] is None:
            return
        await self._guardrails.record_event(
            GuardrailEventRecord(
                workspace_id=self.workspace_id,
                run_id=self.run_id,
                step_id=self.node_id,
                # A Check node runs inside the step, so the run's own
                # coordinates are the decision's attribution — as for StepGuard.
                flow_id=self._run.flow_id,
                flow_version=self._run.flow_version,
                detector=detector,
                direction=direction,
                tier="inline",
                action=result["action"],
                detail=result["detail"],
                confidence=result["confidence"],
                detector_error=result["detector_error"],
            )
        )

    async def run_toolbox(
        self, image: str, params: dict[str, Any], targets: list[str]
    ) -> ToolboxResult:
        """A Toolbox image, admitted by `ToolboxGateway` (registered image,
        valid params, every address covered by a verified Target) and run by
        the Toolbox agent. Refusals are `NodeConfigurationError`s."""
        if self._toolbox is None:
            raise NodeConfigurationError(
                "The Toolbox runtime is not installed on this deployment, so Run tool steps"
                " cannot run here."
            )
        return await self._toolbox.run(image, params, targets)

    async def run_tool(self, tool: ToolSpec, input: dict[str, Any]) -> ToolResult:
        """Tool execution for a node, through the same `ToolRuntime` the
        crew harness's shim runs on — so a tool behaves identically under a
        crew and under a pipeline Agent step.

        The engine keeps the choke point rather than handing the node the raw
        runtime: workspace scoping, this run's binary store (a read tool
        that returns bytes stores refs, never inline payloads) and the
        idempotency-key policy are decided once, here.

        A side-effecting tool runs here only when its attachment carries
        `allow_autonomous` — the explicit, audit-logged per-tool
        opt-out from the approval gate, the same flag the crew harness honors in
        `_approval_gate`. Without it the call would have to seek approval, and a
        pipeline step has no seam to park on, so it is refused rather than
        run unapproved. The node partitions its agent's tools and refuses first;
        this is the second line of defence, and the one that holds if a node
        forgets."""
        if tool.side_effecting and not tool.allow_autonomous:
            raise ApplicationError(
                _autonomy_refusal([tool.id]),
                non_retryable=True,
            )
        if self._tool_runtime is None:
            raise RuntimeError("tool runtime is not configured on this worker")
        # `binary_store` is additive at load time but not at call time —
        # a third-party runtime still on the 1.0 signature would TypeError on it.
        extra = {"binary_store": self} if accepts_binary_store(type(self._tool_runtime)) else {}
        return await self._tool_runtime.execute(
            tool,
            input,
            workspace_id=self.workspace_id,
            # Requires a key for a side-effecting tool and forbids nothing
            # for a read-only one, where a key would only cost a store round-trip.
            idempotency_key=(
                self._tool_idempotency_key(tool, input) if tool.side_effecting else None
            ),
            limits=ToolLimits(),
            **extra,
        )

    def _tool_idempotency_key(self, tool: ToolSpec, input: dict[str, Any]) -> str:
        """The dedup key for one side-effecting call.

        The window this exists for: the tool executed, the checkpoint write
        failed, Temporal retries the activity, and the node re-runs its whole
        tool loop from the top. A retry must not send the email twice.

        Four parts, each earning its place. `run_id`/`node_id` scope the key to
        this step. The **ordinal** makes two calls the agent genuinely meant to
        repeat into two sends, matching the crew's `{run_id}:{turn}:{tool_call_id}`
        — a key of tool+input alone would silently collapse them into one and
        report `deduplicated`. The **input digest** covers the case the ordinal
        cannot: a retry re-runs the *model*, which is nondeterministic, so call
        #2 on the retry may be a different call than call #2 was. Without the
        digest that divergence would return the first attempt's result for a
        call that never ran — the agent told "emailed Bob" when it asked to
        email Carol. With it, a diverging call misses the cache and executes,
        while an identical replay hits it and dedups.

        `default=str` keeps the digest total over inputs holding dates or
        Decimals; `sort_keys` keeps it stable across dict ordering."""
        self._tool_calls += 1
        payload = json.dumps({"tool": tool.id, "input": input}, sort_keys=True, default=str)
        digest = hashlib.sha256(payload.encode()).hexdigest()[:16]
        return f"{self.run_id}:{self.node_id}:{self._tool_calls}:{digest}"
