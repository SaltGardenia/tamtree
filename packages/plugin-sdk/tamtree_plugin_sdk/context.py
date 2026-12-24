"""Execution context — what a programmatic node sees — and the Node protocol.

`ctx.http()` returns the SafeHttpClient: every node reaches the
network through this seam, so the SSRF policy carries everywhere. Raw `httpx`
for user-supplied URLs is prohibited anywhere in the tree.
"""

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, ClassVar, Literal, NoReturn, Protocol, runtime_checkable

import httpx

from tamtree_plugin_sdk.assets import AssetStore
from tamtree_plugin_sdk.functions import EnvelopeBinary, FunctionProvider
from tamtree_plugin_sdk.indexing import Indexer
from tamtree_plugin_sdk.items import BinaryRef, Item
from tamtree_plugin_sdk.manifest import NodeManifest
from tamtree_plugin_sdk.records import RecordSource
from tamtree_plugin_sdk.retrieval import Retriever
from tamtree_plugin_sdk.suspension import CallbackWait, PollWait, ResumeHandle
from tamtree_plugin_sdk.toolbox import ToolboxResult
from tamtree_plugin_sdk.tools import ToolResult, ToolSpec

if TYPE_CHECKING:
    from decimal import Decimal


@runtime_checkable
class ExecutionContext(Protocol):
    run_id: str
    node_id: str
    workspace_id: str
    logger: logging.Logger

    def input_items(self, port: str = "main") -> list[Item]: ...

    def param(self, name: str, item: Item | None = None) -> Any: ...  # expression-resolved

    async def credential(self, type_: str) -> dict[str, str]: ...  # decrypted; redacted in logs

    async def refresh_credential(
        self, type_: str, rejected: dict[str, str]
    ) -> dict[str, str] | None: ...

    # 2.5.0: the vendor refused `rejected` (the credential `credential()` gave
    # out) as an expired or revoked token. Returns the credential with a newer
    # access token — refreshed now, or already refreshed by a concurrent step —
    # or `None` when there is none to get (not OAuth, no refresh token, the IdP
    # refused the refresh): the node then says to reconnect. Retry once at most.

    def http(self) -> httpx.AsyncClient: ...  # SafeHttpClient in production

    async def validate_egress(self, host: str, port: int = 0) -> None: ...

    # Egress check for non-HTTP connectors (S3, Postgres): resolves
    # `host` and rejects private/loopback/metadata ranges under the same policy
    # `http()` applies to URLs. Raises EgressPolicyError when disallowed.

    async def put_binary(
        self, data: bytes, mime_type: str, file_name: str | None = None
    ) -> BinaryRef: ...

    async def get_binary(self, ref: BinaryRef) -> bytes: ...

    # 2.6.0: a link another system can download `ref` from for
    # `expires_s`, as the envelope carries it. An S3 source is signed from its
    # own connection (and its `s3` location rides along); a link source is
    # passed on while it is valid; bytes Tamtree holds are presigned from the
    # object store. Raises `NodeConfigurationError` where no link can be made:
    # an unsigned source, an expired link, a store on local disk.
    async def binary_url(self, ref: BinaryRef, *, expires_s: int = 900) -> EnvelopeBinary: ...

    @property
    def assets(self) -> AssetStore: ...

    # The workspace Asset Library. `Save Asset` graduates
    # a run's bytes into a durable, listable object; `Load`/`List Asset` read
    # them back. Tenant-scoped by the engine — a node can never reach another
    # workspace's library.

    def knowledge(self) -> Retriever: ...

    # The knowledge-retrieval seam the `knowledge_search` node
    # asks its question through. A method rather than a property, matching
    # `http()`, because a runtime without retrieval configured must fail loudly
    # at the call rather than at attribute access — a pipeline that quietly
    # retrieved nothing would look like an empty knowledge base. Tenant-scoped
    # by the implementation, so a node cannot reach another workspace's KB.

    def indexing(self) -> Indexer: ...

    # The write half of the same story — `knowledge_upsert` hands
    # text to a knowledge base through this. A method, and loudly absent on a
    # worker booted without one, for exactly the reason `knowledge()` is: a
    # pipeline that quietly indexed nothing looks like a pipeline that worked.
    # Scoped to a KB and nothing else: there is no seam here for naming
    # an embedding model or addressing a vector store, so what a workflow writes
    # and what a search reads cannot disagree about the vector space.

    def report_usage(
        self,
        *,
        tokens_in: int,
        tokens_out: int,
        provider: str = "",
        model: str = "",
        cost_usd: "Decimal | None" = None,
    ) -> None: ...

    # Cost capture: nodes that call an LLM report token counts (and the
    # provider/model that priced them) so the engine writes the step's
    # `usage_ledger` row — usage must reach the ledger even when the event
    # stream is disabled, so it never rides the run-event stream (the kernel's
    # `RunContext.emit_event`).
    #
    # `cost_usd` is what the provider itself says the call cost, when it
    # says. It is per call and already carries caching, BYOK and routing
    # discounts, so the engine sums it record by record rather than pricing a
    # step's token total once (`resolve_cost`, `tamtree_kernel.pricing`). `None`
    # is the normal case — a provider that offers no figure.

    def report_logs(self, lines: list[str]) -> None: ...

    # 2.8.0: what the step found about its
    # input, as data — `EnvelopeFinding`-shaped dicts (`level`, `message`,
    # optional `check`, `path`, `at`). A Cloud Function's reply carries them;
    # this puts them on the step row, on success and on failure, where the run
    # view's Findings block reads them.
    def report_findings(self, findings: list[dict[str, Any]]) -> None: ...

    # (F): what the step's *code* printed, on its way to the person who
    # wrote it. A node that runs authored code — Code, App — captures stdout
    # already; this is the seam that carries it out of the worker log and onto
    # the step row, where the run view reads it.
    #
    # Buffered, exactly as `report_usage` is, and for the same two reasons: the
    # engine writes it in the same `run_steps` upsert it was going to make
    # anyway, and diagnostic output must survive a deployment with the event
    # stream disabled. It is deliberately **not** an event — a step's logs are
    # read when a step is inspected, and `RunDetailPage` refetches the step rows
    # on `step_complete` regardless, so a copy on the wire would cost every
    # consumer's replay and buy no latency.
    #
    # Reported on the failure path too. "What did it print before it broke" is
    # the question a failed step is asked, and a success-only report cannot
    # answer it. Calls accumulate; the engine caps what it stores.

    def dry_run(self) -> bool: ...

    # 2.9.0 (Step Workbench): whether this step must build its request and
    # skip the call. True only for a node whose manifest `supports_dry_run`, in
    # a test that did not allow it to run live; such a node reports what it
    # would have sent with `report_sent` and returns its declared output shape
    # with send-only fields null and `"status": "dry_run"`. A node that never
    # declared dry-run support is never asked.

    def report_sent(self, record: dict[str, Any]) -> None: ...

    # 2.9.0: what this step sent, or in a dry run would
    # have sent — the "Sent" tab. A plain dict with a `kind`: `http` (`method`,
    # `url`, `query`, `headers`, `body`), `llm` (`model`, `params`, `messages`),
    # `email` (`to`, `cc`, `subject`, `body`), `message` (`channel`, `text`), or
    # any other a node needs. Buffered like `report_logs` and stored on the step
    # row, not in its output, so downstream data never changes. The platform
    # redacts before storing: every value of a credential this step read, and
    # well-known secret headers (`Authorization`, `Cookie`, `X-Api-Key`, …).
    # The last call wins; a node that sends twice reports a list under `calls`.

    def variables(self) -> dict[str, Any]: ...

    def set_variable(self, name: str, value: Any) -> None: ...

    # Workflow variables: the run's declared, run-scoped state, which
    # expressions read as `$vars`. `variables()` is the snapshot fixed when this
    # step was *dispatched* — a retried attempt sees exactly what the first one
    # saw, which is what makes `{{ $vars['n'] + 1 }}` idempotent under
    # at-least-once execution. `set_variable` buffers a write the way
    # `report_usage` buffers a cost: the engine collects it and the workflow
    # applies it only when the step succeeded, so a node that raises half way
    # through leaves no partial state behind. The write is visible to the next
    # node, never to this one.

    async def model_profile(self, name: str | None = None) -> dict[str, Any]: ...

    # One `model_profiles` row as a plain dict (id/name/provider/model/params/
    # api_key/is_default), decrypted key included; None = workspace default.
    # A dict (not a typed model) so the sdk stays free of the AI layer.

    async def model_route(
        self, *, tier: str | None = None, name: str | None = None
    ) -> list[dict[str, Any]]: ...

    # The ordered model-profile candidates for one model call (cascade).
    # An explicit `name` pins one profile; a `tier` resolves its workspace
    # routing rule's ordered list; neither ⇒ the workspace default. Same dict
    # shape as `model_profile`. Raises if the resolver yields no candidate.

    async def resolve_agent(
        self, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None: ...

    # One published reusable agent's config as a plain dict — instructions /
    # model_profile / model_tier / persona (content) / policies (contents, with
    # the mandatory ones auto-attached) / skills (skill_version_ids in
    # attachment order) / tools (ToolSpec-shaped dicts), plus the crew-only
    # `allow_general_subagents` and `memory_mode`. None = the agent is gone or
    # has no published version. Workspace-bound by the engine: a node can never
    # name another tenant's agent. A dict (not a typed model) for the same
    # reason `model_profile` is one — the sdk stays free of the AI layer.

    async def run_tool(self, tool: ToolSpec, input: dict[str, Any]) -> ToolResult: ...

    # The only path a node executes a tool through. Deliberately the
    # runtime's *result*, not the runtime itself — the engine keeps the choke
    # point, so workspace scoping, this run's binary store (a tool that
    # returns bytes stores refs) and the idempotency-key policy are decided in
    # one place rather than per node. A `side_effecting` spec runs only when it
    # carries `allow_autonomous`; without that flag it is refused
    # here, because a pipeline step has no approval seam to park on.
    # Raises when the worker was booted without a tool runtime.

    async def run_toolbox(
        self, image: str, params: dict[str, Any], targets: list[str]
    ) -> ToolboxResult: ...

    # 2.17.0: the only path a step runs a Toolbox image through
    # (`tamtree.toolbox_images`), kept on the engine's side for the reason
    # `run_tool` is: the choke point decides once. The engine resolves `image`
    # among the registered images, validates `params` against its
    # `params_model`, and refuses any address in `targets` (URLs or bare hosts)
    # that no verified Target of this workspace covers, or that is not marked
    # intrusive when the image is. Only then does the Toolbox agent run it,
    # behind an egress proxy that allows exactly those Targets' hosts. Admission
    # failures raise `NodeConfigurationError`; a tool that ran and failed is
    # a `ToolboxResult` with `ok=False`. Raises when the worker has no Toolbox
    # agent configured.

    async def skill_versions(self, skill_version_ids: list[str]) -> list[dict[str, Any]]: ...

    # Slot ④: the pinned skill versions behind those ids, each
    # `{"id", "name", "content_md", "scan_status"}`. Unordered and possibly
    # short (a missing id yields no row) — the caller matches ids to rows, gates
    # on `scan_status` and parses the SKILL.md body, because the document format
    # belongs to the AI layer, not to this seam.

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
    ) -> list[dict[str, Any]]: ...

    # Retrieval for pipeline nodes. Returns ranked chunks as plain dicts
    # ({"id", "text", "score", "document_id", "ord", "metadata"}) — the same
    # shape, from the same code, the managed `knowledge.search` tool returns to
    # an agent, so a node and an agent never see a knowledge base differently.
    # `k`/`mode`/`min_score`/`filters` fall back to the knowledge base's own
    # retriever settings; `filters` merges over the KB's (per-call keys win).
    # `mode` is the KB vocabulary — "hybrid" | "dense" | "keyword". `kb_ids`
    # (2.14.0) searches several bases as one, fused; `kb_id` is then ignored and
    # each chunk dict also carries its `kb_id`. Raises when
    # the KB does not resolve or no retriever is wired; an empty result is an
    # empty list, not an error. A dict (not a typed model) for the same reason
    # `model_profile` is one — the sdk stays free of the vectorstore layer.

    async def check(
        self,
        detector: str,
        text: str,
        *,
        direction: Literal["in", "out"] = "out",
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    # Single-detector check for pipeline nodes. Runs one registered
    # detector and returns its verdict as a plain dict:
    # {"action": "allow"|"redact"|"block"|"regenerate"|"escalate_to_human",
    #  "detail": str|None, "redacted_text": str|None, "confidence": float,
    #  "detector_error": bool}. A crashing or timing-out detector yields action
    # "allow" with detector_error True (fail-open, the same policy the inline
    # tier applies) — the node decides what to do with that. An unregistered
    # detector name is an authoring mistake, not a runtime condition, so it
    # raises rather than failing open. Workspace guardrail *rules* do not apply
    # here: the node's own params are the policy, and the rule table exists to
    # configure the tiers that run without a node asking.

    def function_provider(self, name: str) -> FunctionProvider | None: ...

    # The registered `tamtree.function_providers` implementation called
    # `name`, or `None` when this worker has none by that name — the Cloud
    # Function node turns that into a sentence naming the provider, because an
    # uninstalled cloud plugin is the author's to fix, not a platform fault.
    # Handed over the way `check` reaches detectors: the host passes the family
    # map in, and the node never touches the registry.

    def record_source(self, name: str) -> RecordSource | None: ...

    # 2.10.0: the registered `tamtree.record_sources`
    # implementation called `name`, or `None` when this worker has none by that
    # name. Handed over the way `function_provider` is: the host passes the
    # family map in, and the Records nodes never touch the registry.

    def run_url(self) -> str | None: ...

    # 2.10.0: the address of this run's page in the Tamtree app,
    # for a node that leaves a link where a person will see it (a sheet's "Last
    # run" column). `None` when the host does not know its public address.

    def run_mode(self) -> Literal["live", "test"]: ...

    # Whether this step is running for real or being tried out: `"test"`
    # for a run started from the editor (a draft test-run, "Run from here") or a
    # simulated one, `"live"` for a published version's run. A node that calls
    # something outside Tamtree passes it on — the Cloud Function envelope's
    # `run.mode` — so the far side can skip what a trial should not do (send the
    # email, charge the card). A method, not an attribute, like `variables()`.

    async def prepare_resume(
        self, *, max_wait_s: float, signing_connection: str | None = None
    ) -> ResumeHandle: ...

    # Step suspension (`suspension.py`): a single-use resume URL for this
    # step, valid for `max_wait_s` (capped by the deployment's
    # `TAMTREE_MAX_SUSPEND_S`). Call it *before* handing work to something that
    # will call back, because the callback may arrive before the step has
    # suspended — the platform keeps it. A step that fails after preparing has
    # its token revoked on the way out. `signing_connection` names the
    # credential *type* this step is bound to whose `signing_secret` the
    # callback is verified against (Standard Webhooks); the platform resolves
    # the binding, so the node never handles a credential id.

    def suspend(self, how: CallbackWait | PollWait, *, state: dict[str, Any]) -> NoReturn: ...

    # End this activity and let the workflow wait — for a POST to the
    # prepared URL (`CallbackWait`) or on a poll schedule (`PollWait`). Raises
    # `StepSuspended`, a `BaseException`; `state` (≤ 64 KiB of JSON) comes back
    # through `state()` in the node's `resume`/`poll`. A node that suspends
    # without the matching method fails the step as misconfigured.

    def state(self) -> dict[str, Any]: ...

    # The `state` this step suspended with, inside `resume`/`poll`;
    # `{}` in an ordinary `execute`.


class NodeConfigurationError(ValueError):
    """The node cannot run as configured, and no retry will change that.

    A node raising is normally a *transient* domain event — a flaky API, a
    timeout — so the engine surfaces it as a retryable step failure and lets the
    bounded retry budget do its job. That is wrong for a misconfiguration: a
    crew lead dropped into a pipeline, an agent carrying a tool the step may not
    run, a required reference left blank. None of those can succeed on attempt
    two, so retrying only delays a failure the author must fix by editing the
    flow, and buries the real message under
    `RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED`.

    **Contract:** a `ToolRuntime`/`Node` implementer raising this gets a
    **non-retryable** step failure carrying `str(error)` verbatim. It exists
    because `packages/ai` may not import `temporalio` and so cannot
    raise a non-retryable `ApplicationError` itself — this is the seam that
    carries that intent across the layer boundary.

    Subclasses `ValueError` so existing `except ValueError` handlers (and the
    tests written against them) keep working unchanged.
    """


class StepExecutionError(RuntimeError):
    """The step ran, went wrong, and has already written the sentence to say so.

    The mirror of `NodeConfigurationError`, and the distinction between them is
    *who has to act*, not how bad the failure is. A configuration error is the
    author's to fix by editing the flow and can never succeed on attempt two. A
    step execution error is the author's to *read* — their code raised, their
    request 404'd, their App returned the wrong shape — and another attempt may
    well succeed, so the retry budget still applies.

    **Contract:** a node raising this gets a **retryable** step failure whose
    run banner carries `str(error)` verbatim under `workflow.step_failed`.

    It exists because the two halves of that contract were previously split. A
    node that failed this way raised a bare `RuntimeError`, which kept the retry
    budget but told the engine nothing — so the run banner fell back to
    `platform.unexpected` and its fixed sentence, *"An internal error occurred
    while running this workflow. This is not caused by your workflow
    configuration"*, over a `KeyError` in code the tenant wrote. The message the
    node had written for them survived only on the step row.

    Raise it where the sentence is already the author's to read; leave a bare
    `RuntimeError` for a fault that is genuinely ours, which is what the
    boundary's sanitized default is for.

    Subclasses `RuntimeError` so existing `except RuntimeError` handlers (and
    the tests written against them) keep working unchanged.

    `retryable=False` (2.8.0) is for a failure the node knows will repeat: a
    Cloud Function that rejected its input and said a retry won't help. The
    step then fails on the first attempt instead of spending its retry budget
    on the same answer. It is still a `workflow.step_failed` with the same
    banner, because blame and retryability are separate questions. `code` is
    the other side's own code for the failure (`"check-failed"`), kept as data
    for whoever reads the exception. Both default to the pre-2.8.0 behaviour.
    """

    def __init__(self, message: str, *, retryable: bool = True, code: str | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.code = code


@runtime_checkable
class Node(Protocol):
    manifest: ClassVar[NodeManifest]

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]: ...  # port -> items


@runtime_checkable
class TargetDescribing(Node, Protocol):
    """2.16.0: a node that says what a live run of it reaches.

    Subclass it explicitly and mark the method `@override`: a type checker then
    reports a misspelled `describe_target` (the class stays abstract) or a wrong
    signature. The server asks with `isinstance`, so a node that only has the
    method still works. `ProgrammaticNode` subclasses it, with a default that
    returns `None`."""

    @classmethod
    def describe_target(cls, params: Mapping[str, Any]) -> str | None:
        """What a live run of a side-effecting step with these stored params
        reaches, in a few words the editor shows before it starts:
        `"POST api.example.com"`, `"s3://media-bucket"`. `None` makes the editor
        show the step's name only. Read params only; a value that is an
        expression is known at run time, not here, so say less rather than
        guess."""
        ...
