"""The Composer turn: tool set, event emitter and the agent loop (wave 1).

One user message = one call to `ComposerRunner.run_turn`, started async on the
worker like a draft test-run. There is no checkpointer and no durable
thread: the transcript is client-side and arrives with the message, so
a failed turn is simply retried by the user against a fresh snapshot.

Layering: `composer.py` owns the rules and imports no langchain;
`composer_prompt.py` owns the text; this module is the only one that touches
the agent stack, mirroring `CrewSegmentRunner`'s seams (`registry`, `models`,
`object_store`, `events`, `model_factory`) so it is testable with a FakeModel
and no keys. Provider credentials are resolved through `ProfileSource` **here,
on the worker** — the API process never sees them.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.events import (
    FLOW_EDIT_DETAIL_MAX,
    ComposerDoneEvent,
    FlowEditEvent,
    ObserveEvent,
    RunCompleteEvent,
    RunFailedEvent,
)
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.tools import ToolLimits, ToolResult, ToolRuntime, ToolSpec

from tamtree_ai.composer.agent import (
    CODE_NODE_TYPE,
    CODE_PARAM,
    LANGUAGE_PARAM,
    ComposerDraft,
    OpResult,
    scan_code_safety,
)
from tamtree_ai.composer.prompt import (
    build_composer_messages,
    build_composer_prompt,
    render_manifest,
)
from tamtree_ai.crew.events import (
    CrewEventEmitter,
    EventSink,
    map_stream_chunk,
    reset_token_sink,
    set_token_sink,
)
from tamtree_ai.providers.chat_model import get_chat_model
from tamtree_ai.providers.models import ModelProfile

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

    from tamtree_ai.crew.harness import ObjectStore, ProfileSource

__all__ = [
    "COMPOSER_INPUT_KEY",
    "MAX_MODEL_CALLS",
    "ComposerEventEmitter",
    "ComposerRunner",
    "composer_tools",
]

_log = logging.getLogger(__name__)

#: Where the server parks the turn's snapshot + context. Duplicated
#: shape, not a shared function: the server owns the original, and rule 1
#: makes these siblings — the *format string* is the contract, exactly as
#: `_DRAFT_DEFINITION_KEY` is in `harness.py`.
COMPOSER_INPUT_KEY = "ws/{workspace_id}/composer/{turn_id}/input.json"

#: Loop bound. A composer turn that has not finished in this many model calls
#: is looping, not thinking; whatever it built is still emitted, with a note.
#: LangGraph counts supersteps (model, then tools), hence the doubling.
MAX_MODEL_CALLS = 24
_RECURSION_LIMIT = MAX_MODEL_CALLS * 2 + 1

_LOOP_EXHAUSTED = (
    "the composer stopped after reaching its step limit for one message — "
    "the edits so far are applied; send another message to continue"
)


def _now() -> datetime:
    return datetime.now(UTC)


class ComposerEventEmitter(CrewEventEmitter):
    """`CrewEventEmitter` plus the two composer-only events.

    Subclassed rather than folded into `events.py` so the crew adapter stays
    crew-clean: think/act/observe/token/usage are identical here, and only the
    editing vocabulary is new. `revision` is the per-turn op counter the client
    uses to order chips against `composer_done`.
    """

    def __init__(
        self,
        *,
        run_id: str,
        workspace_id: str,
        sink: EventSink | None,
        rates: dict[str, Decimal] | None = None,
    ) -> None:
        super().__init__(run_id=run_id, workspace_id=workspace_id, sink=sink, rates=rates)
        self._revision = 0

    @property
    def revision(self) -> int:
        return self._revision

    async def on_flow_edit(
        self,
        *,
        op: str,
        summary: str,
        detail: dict[str, Any],
        node_id: str | None = None,
    ) -> int:
        self._revision += 1
        await self._publish(
            FlowEditEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                op=op,  # type: ignore[arg-type]
                node_id=node_id,
                summary=summary,
                detail={key: _clip(value) for key, value in detail.items()},
                revision=self._revision,
            )
        )
        return self._revision

    async def on_composer_done(
        self,
        *,
        status: Literal["applied", "no_changes", "failed"],
        definition: dict[str, Any] | None,
        open_items: list[str],
    ) -> None:
        await self._publish(
            ComposerDoneEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                status=status,
                definition=definition,
                open_items=open_items,
                revision=self._revision,
            )
        )

    async def on_observe(self, summary: str) -> None:
        """A note from the turn's own machinery — currently the dry-run's
        verdict. Deliberately the same `observe` event a crew tool result
        rides, so the panel renders it with no new vocabulary to learn."""
        await self._publish(
            ObserveEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                iteration=self._iteration,
                summary=summary,
            )
        )

    async def on_run_complete(self, *, duration_ms: int) -> None:
        # `succeeded`, not `success`: this is the run lifecycle vocabulary
        # (`TERMINAL_STATUSES = {succeeded, failed, cancelled}`), and the panel
        # reads it literally — anything else is rendered as a failure *and*
        # never recognised as terminal, so the turn would land its edits and
        # then hang mid-stream. `RunCompleteEvent.status` is a bare `str`, so
        # nothing but this comment and the test below holds the line.
        await self._publish(
            RunCompleteEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                status="succeeded",
                output_ref=None,
                duration_ms=duration_ms,
                total_cost_usd=float(self.cost_usd),
            )
        )

    async def on_run_failed(self, *, error_code: str, message: str) -> None:
        await self._publish(
            RunFailedEvent(
                run_id=self._run_id, seq=0, ts=_now(), error_code=error_code, message=message
            )
        )


def _clip(value: Any) -> Any:
    """One `flow_edit.detail` value. A code param is kilobytes the chip never
    renders — and the whole definition rides `composer_done` anyway."""
    if isinstance(value, str):
        return (
            value if len(value) <= FLOW_EDIT_DETAIL_MAX else value[: FLOW_EDIT_DETAIL_MAX - 1] + "…"
        )
    encoded = json.dumps(value, default=str)
    if len(encoded) <= FLOW_EDIT_DETAIL_MAX:
        return value
    return encoded[: FLOW_EDIT_DETAIL_MAX - 1] + "…"


# -- tools -------------------------------------------------------------------


def _render(result: OpResult) -> str:
    """One tool result, as the model reads it. Every result — accepted or not —
    ends with the state line, so the model always knows the current shape of
    the flow without asking."""
    if not result.ok:
        return "rejected: " + " ".join(result.issues) + f"\n{result.state_line}"
    head = "ok." if not result.node_id else f"ok, {result.node_id}."
    notes = (" note: " + " ".join(result.issues)) if result.issues else ""
    return f"{head}{notes}\n{result.state_line}"


#: Categories whose code is never executed, however curious we are about
#: whether it works. The sandbox confines writes to a scratch directory and
#: refuses egress, but "confined" is not "harmless": a body that shells out or
#: deletes files would do exactly that, on the worker, during a *test* the user
#: never asked to run. Such a step lands with its warning and an open item.
_NEVER_DRY_RUN = frozenset({"destructive_fs", "shell_exec"})

#: Attempts per code node per turn. Two is one correction: the model writes a
#: body, sees the traceback, rewrites it once. A third would spend the user's
#: tokens re-litigating a body that is probably fine but untestable here.
MAX_DRY_RUNS_PER_NODE = 2

#: Wave 1 caps a dry-run well under the node's own default (30s). A test run
#: blocks the turn, and code that needs longer than this to prove it parses and
#: touches its input is not something a 10s test would have validated anyway.
DRY_RUN_TIMEOUT_S = 10

#: What the body sees when no upstream step has pinned data — enough for
#: import-time and top-level errors to surface, which is most of what a
#: generated body gets wrong.
_SYNTHETIC_ITEMS: list[dict[str, Any]] = [{"json": {}}]


def _dry_run_items(draft: ComposerDraft, node_id: str) -> list[Any]:
    """What the body is tested against: the first pinned item of an upstream
    step if the user has pinned one, else a synthetic empty item.

    Pinned data is the only real data the Composer ever sees, and it is what
    makes a test run meaningful — a body that indexes `item['json']['email']`
    is only proved by data that has that key.
    """
    upstream, _ = draft.neighbors(node_id)
    for upstream_id in upstream:
        items = draft.definition.pinned_data.get(upstream_id) or []
        if items:
            # JSON dicts, not `Item` models: the payload is serialized on its
            # way to the sandbox, and `by_alias` is what makes the body see
            # `item["json"]` — exactly what the real node sends.
            return [items[0].model_dump(mode="json", by_alias=True)]
    return list(_SYNTHETIC_ITEMS)


class _DryRunner:
    """Runs bodies the turn produced through the real code sandbox.

    Environment detection is a **probe, not a string match**: rule 4 forbids
    `packages/ai` from importing `tamtree_nodes`, so a deployment that refuses
    code outright (hosted) and a worker missing the Deno binary
    both arrive as an ordinary failed `ToolResult` — indistinguishable from a
    bug in the model's code by anything except message text we are not allowed
    to know. So the first dry-run of a turn runs a body that cannot fail. If
    `items = items` does not run here, nothing will, and every later failure is
    the environment's rather than the model's.

    That distinction is the whole point: reporting "your code is broken" to a
    user whose deployment simply cannot execute code would be a lie, and
    feeding it back to the model would burn the correction budget on a bug that
    does not exist.
    """

    def __init__(self, runtime: ToolRuntime | None, workspace_id: str) -> None:
        self._runtime = runtime
        self._workspace_id = workspace_id
        self._attempts: dict[str, int] = {}
        self._usable: bool | None = None
        self._unusable_reason = ""

    def attempts_left(self, node_id: str) -> int:
        return MAX_DRY_RUNS_PER_NODE - self._attempts.get(node_id, 0)

    async def _usable_here(self) -> bool:
        if self._usable is not None:
            return self._usable
        result = await self._execute("probe", "items = items", _SYNTHETIC_ITEMS)
        self._usable = result.ok
        if not result.ok:
            self._unusable_reason = (result.error or "code cannot run on this worker").strip()
        return self._usable

    async def _execute(self, node_id: str, code: str, items: list[Any]) -> ToolResult:
        assert self._runtime is not None
        return await self._runtime.execute(
            ToolSpec(id=f"composer-dry-run:{node_id}", kind="code"),
            {
                "language": "python",
                "code": code,
                "items": items,
                "inputs": {},
                "workspace_id": self._workspace_id,
                "package_set_hash": None,
                "materialize_binaries": False,
                "materialize_fsize_bytes": None,
            },
            workspace_id=self._workspace_id,
            # A test run must never dedupe against a real step's result, and
            # re-running the same body after an edit must actually re-run.
            idempotency_key=None,
            limits=ToolLimits(
                timeout_s=DRY_RUN_TIMEOUT_S,
                # Forced off whatever the node's own `network` param says: a
                # test the user did not ask for must not make outbound calls.
                network="off",
            ),
        )

    async def run(self, node_id: str, code: str, items: list[Any]) -> tuple[bool, str]:
        """`(tested, message)` — `tested=False` means nothing was executed and
        `message` says why, which is a different thing from a failure."""
        if self._runtime is None:
            return False, "no code runtime is wired on this worker"
        if self.attempts_left(node_id) <= 0:
            return False, "already test-run twice this turn"
        if not await self._usable_here():
            return False, self._unusable_reason
        self._attempts[node_id] = self._attempts.get(node_id, 0) + 1
        result = await self._execute(node_id, code, items)
        if result.ok:
            return True, ""
        return True, (result.error or "the test run failed with no message").strip()


def composer_tools(  # noqa: C901
    draft: ComposerDraft,
    manifests: Mapping[str, NodeManifest],
    emitter: ComposerEventEmitter | None = None,
    warnings: list[str] | None = None,
    dry_runner: _DryRunner | None = None,
) -> list[BaseTool]:
    """The editing tool set, bound to one turn's working copy.

    Each mutating tool is `ComposerDraft`'s method plus one `flow_edit` on
    success — the draft decides, the tool narrates. `get_node_details` is the
    only read tool, and it exists so the catalog in the prompt can stay one
    line per type.

    `warnings` collects the code-safety notices raised along the way; the
    caller folds them into `composer_done.open_items` at the end of the turn.
    """

    async def _emit(op: str, result: OpResult, summary: str, detail: dict[str, Any]) -> str:
        if result.ok and emitter is not None:
            await emitter.on_flow_edit(
                op=op, summary=summary, detail=detail, node_id=result.node_id
            )
        return _render(result)

    async def _warn_about_code(result: OpResult, supplied: Mapping[str, Any] | None) -> str:
        """Scan a body this op just wrote, and tell both audiences about it.

        Two audiences, deliberately: the user gets a `guardrail` event (the
        badge the chat already renders) plus an open item, and the model gets
        the same text appended to its tool result so it can mention the risk in
        its reply rather than being the only party unaware of it.

        Warn, never block — the op has already landed. The user asked for this
        step; making the risk visible is the job, overruling them is not.
        """
        if not result.ok or not supplied or CODE_PARAM not in supplied:
            return ""
        node = draft.node(result.node_id) if result.node_id else None
        if node is None or node.type != CODE_NODE_TYPE:
            return ""
        code = node.params.get(CODE_PARAM)
        if not isinstance(code, str):
            return ""

        if str(node.params.get(LANGUAGE_PARAM) or "python") != "python":
            # JS runs on Deno but neither `ast` nor pyflakes can read it, so it
            # lands unchecked — which the user is told rather than left to
            # assume the same gates ran.
            note = f"{node.id} is JavaScript — not checked by the Composer, review it yourself"
            if warnings is not None and note not in warnings:
                warnings.append(note)
            return f" note: {note}"

        findings = scan_code_safety(code)
        notes: list[str] = []
        for finding in findings:
            note = f"{node.id} {finding.message} (`{finding.symbol}`) — review before running"
            notes.append(note)
            # The model often rewrites one body several times in a turn; the
            # user should read each risk once.
            if warnings is not None and note not in warnings:
                warnings.append(note)
            if emitter is not None:
                await emitter.on_guardrail(
                    rule=f"code_safety.{finding.category}", action="warn", detail=note
                )

        notes.extend(await _test_run(node.id, code, {f.category for f in findings}))
        return (" note: " + " ".join(notes)) if notes else ""

    async def _test_run(node_id: str, code: str, categories: set[str]) -> list[str]:
        """Execute the body once in the real sandbox and report what happened.

        The result is an `observe` event — the stream vocabulary the panel
        already renders — plus, on a failure that survives the retry budget, an
        open item. Never an exception: a step whose test run could not be
        performed still lands, because the alternative is refusing to edit a
        flow over a sandbox the user may not even be able to run.
        """

        async def _skipped(reason: str) -> list[str]:
            """Not run, and the user is told why. "Untested" is a different
            claim from "tested and fine", and only one of them is true."""
            note = f"{node_id} was not test-run: {reason}"
            await _observe(f"{node_id}: not test-run — {reason}")
            if warnings is not None and note not in warnings:
                warnings.append(note)
            return [note]

        if dry_runner is None:
            return []
        if dry_runner.attempts_left(node_id) <= 0:
            # The budget is this turn's pacing, not something the user asked
            # about: they already have the failure item from the last attempt,
            # and adding "not test-run" beside it would contradict it. The
            # model still hears, so it stops rewriting to chase a green run.
            return [f"{node_id} was not re-tested: its test budget for this turn is spent"]
        blocked = sorted(categories & _NEVER_DRY_RUN)
        if blocked:
            return await _skipped("it " + " and ".join(item.replace("_", " ") for item in blocked))
        node = draft.node(node_id)
        if node is not None and (node.params.get("packages") or []):
            # The real step gets its declared packages installed and put on the
            # path; this test run has none, so an import of one would fail for a
            # reason that is not the model's fault.
            return await _skipped("it declares packages")

        last_attempt = dry_runner.attempts_left(node_id) <= 1
        tested, message = await dry_runner.run(node_id, code, _dry_run_items(draft, node_id))
        if not tested:
            return await _skipped(message)
        if not message:
            await _observe(f"{node_id}: test run passed ✓")
            return []
        await _observe(f"{node_id}: test run failed — {message}")
        # Mid-budget the traceback goes to the model only: it gets one chance to
        # fix the body before the user is told about a failure that may not
        # survive the next edit.
        if last_attempt and warnings is not None:
            item = f"{node_id} failed a test run: {message}"
            if item not in warnings:
                warnings.append(item)
        return [f"{node_id} failed a test run: {message} — fix the code and update the step"]

    async def _observe(text: str) -> None:
        if emitter is not None:
            await emitter.on_observe(text)

    async def add_node(
        node_type: str,
        params: dict[str, Any] | None = None,
        after_node_id: str | None = None,
    ) -> str:
        """Add a step to the workflow. `node_type` must be a type from the
        catalog, spelled exactly. `params` sets that type's declared params
        (manifest defaults fill the rest); leave out anything you do not know.
        `after_node_id` is the step this one follows — it is wired up and
        placed automatically. Returns the new step's id."""
        result = draft.add_node(node_type, params, after_node_id)
        manifest = manifests.get(node_type)
        label = manifest.display_name if manifest else node_type
        rendered = await _emit(
            "add_node",
            result,
            f'Added "{label}" as {result.node_id}',
            {"node_type": node_type, "params": params or {}, "after_node_id": after_node_id},
        )
        return rendered + await _warn_about_code(result, params)

    async def connect_nodes(
        from_node: str,
        to_node: str,
        from_port: str = "main",
        to_port: str = "main",
    ) -> str:
        """Connect one step's output port to another step's input port. The
        default ports (`main` → `main`) are the ordinary data flow; use
        `error` as `from_port` to route failures, and matching `ai_*` ports to
        attach a capability to an agent."""
        result = draft.connect(from_node, to_node, from_port, to_port)
        return await _emit(
            "add_connection",
            result,
            f"Connected {from_node}.{from_port} → {to_node}.{to_port}",
            {
                "from_node": from_node,
                "from_port": from_port,
                "to_node": to_node,
                "to_port": to_port,
            },
        )

    async def update_node(
        node_id: str,
        params: dict[str, Any] | None = None,
        remove_params: list[str] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> str:
        """Change an existing step. `params` is merged into what is already
        there (only the keys you pass change); `remove_params` clears keys;
        `settings` accepts `retry_on_fail`, `max_retries` (0-5), `on_error`
        (`stop`/`continue`/`error_output`) and `timeout_s`."""
        result = draft.update_node(node_id, params, remove_params, settings)
        touched = sorted({*(params or {}), *(remove_params or [])})
        changed = ", ".join(touched) if touched else "settings"
        rendered = await _emit(
            "update_node",
            result,
            f"Updated {node_id} ({changed})",
            {
                "params": params or {},
                "remove_params": remove_params or [],
                "settings": settings or {},
            },
        )
        return rendered + await _warn_about_code(result, params)

    async def remove_node(node_id: str) -> str:
        """Delete a step, along with its connections and any pinned data."""
        result = draft.remove_node(node_id)
        return await _emit("remove_node", result, f"Removed {node_id}", {"node_id": node_id})

    async def remove_connection(from_node: str, from_port: str, to_node: str, to_port: str) -> str:
        """Remove one connection between two steps."""
        result = draft.disconnect(from_node, from_port, to_node, to_port)
        return await _emit(
            "remove_connection",
            result,
            f"Disconnected {from_node}.{from_port} → {to_node}.{to_port}",
            {
                "from_node": from_node,
                "from_port": from_port,
                "to_node": to_node,
                "to_port": to_port,
            },
        )

    async def set_flow_settings(error_flow_id: str | None = None) -> str:
        """Set the flow this one hands off to when a run fails (`error_flow_id`
        is another flow's id, or null to clear it)."""
        result = draft.set_flow_settings(error_flow_id)
        summary = (
            f"Set the error workflow to {error_flow_id}"
            if error_flow_id
            else "Cleared the error workflow"
        )
        return await _emit("set_flow_settings", result, summary, {"error_flow_id": error_flow_id})

    async def get_node_details(node_type: str) -> str:
        """The full schema of one node type: every param with its type,
        options, default and conditions, the input/output ports, and any
        credential the user has to connect. Call this before setting params on
        a type you have not been shown in full."""
        manifest = manifests.get(node_type)
        if manifest is None:
            return f"unknown node type {node_type!r} — use a name from the catalog."
        return render_manifest(manifest)

    return [
        StructuredTool.from_function(
            coroutine=tool, name=tool.__name__, description=tool.__doc__ or ""
        )
        for tool in (
            add_node,
            connect_nodes,
            update_node,
            remove_node,
            remove_connection,
            set_flow_settings,
            get_node_details,
        )
    ]


# -- the turn ----------------------------------------------------------------


class ComposerRunner:
    """Runs one composer turn on the worker.

    Failure policy: everything from the model call onward is caught
    here and reported as `composer_done(status="failed")` + `run_failed`, so
    the SSE stream always closes and the panel never hangs. Failures *before*
    the emitter exists — no input document, no resolvable model profile — are
    raised for the caller (phase 2's activity) to report, because there is no
    turn to close yet.
    """

    def __init__(
        self,
        *,
        registry: PluginRegistry,
        models: ProfileSource,
        object_store: ObjectStore,
        events: EventSink | None = None,
        model_factory: Callable[[dict[str, Any]], BaseChatModel] | None = None,
        tool_runtime: ToolRuntime | None = None,
        ledger: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._registry = registry
        self._models = models
        self._store = object_store
        self._events = events
        # The same runtime the crew harness executes tools through, used
        # here to test-run generated code. Optional — a worker without one
        # composes exactly as before, and says so rather than claiming the code
        # was checked.
        self._tool_runtime = tool_runtime
        # A composer turn spends real money and, until now, recorded none
        # of it. The runner cannot write the row itself — `packages/ai` may not
        # import the server (rule 1) and a turn deliberately holds no
        # database handle — so boot hands it this callback the way it
        # hands it `events`. None (any worker booted without one, and every
        # test) composes exactly as before and simply ledgers nothing.
        self._ledger = ledger
        self._model_factory = model_factory or (
            lambda profile: get_chat_model(ModelProfile.model_validate(profile))
        )

    async def run_turn(
        self, turn: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        started = _now()
        workspace_id = str(turn["workspace_id"])
        turn_id = str(turn["turn_id"])

        document = await self._store.get_json(
            COMPOSER_INPUT_KEY.format(workspace_id=workspace_id, turn_id=turn_id)
        )
        if document is None:
            raise ValueError(f"composer turn {turn_id} has no input document")

        profile = await self._models.resolve_profile(
            workspace_id, document.get("model_profile_name")
        )
        if profile is None:
            raise ValueError("no model profile is configured for this workspace")
        rates = await self._models.resolve_pricing(str(profile["provider"]), str(profile["model"]))

        manifests = {name: impl.manifest for name, impl in self._registry.nodes().items()}
        draft = ComposerDraft(_definition_of(document), manifests)
        emitter = ComposerEventEmitter(
            run_id=turn_id, workspace_id=workspace_id, sink=self._events, rates=rates
        )

        notes: list[str] = []
        # Owned here rather than returned from `_loop`, so warnings raised
        # before a turn broke down still reach the user with the edits that
        # earned them.
        warnings: list[str] = []
        status: Literal["applied", "no_changes", "failed"] = "no_changes"
        try:
            notes = await self._loop(
                document, draft, manifests, emitter, profile, heartbeat, warnings, workspace_id
            )
            status = "applied" if draft.changed else "no_changes"
        except Exception as error:  # the panel must never hang on a failed turn
            _log.warning("composer turn %s failed", turn_id, exc_info=True)
            status = "applied" if draft.changed else "failed"
            notes.append(f"the composer stopped early: {error.__class__.__name__}")
            if not draft.changed:
                await emitter.on_composer_done(status="failed", definition=None, open_items=notes)
                await emitter.on_run_failed(
                    error_code="composer_failed", message="The composer could not finish this turn."
                )
                # A turn that broke down still burned tokens getting there.
                await self._ledger_turn(workspace_id, turn_id, emitter, profile)
                return _result(status, emitter, notes)

        # Safety warnings lead: "this step deletes files" outranks "pick a
        # channel on slack_1" in anything the user reads only the top of.
        open_items = [*warnings, *draft.advisory_issues(), *notes]
        await emitter.on_composer_done(
            status=status,
            definition=draft.definition.model_dump(mode="json") if status == "applied" else None,
            open_items=open_items,
        )
        await emitter.on_run_complete(duration_ms=int((_now() - started).total_seconds() * 1000))
        await self._ledger_turn(workspace_id, turn_id, emitter, profile)
        return _result(status, emitter, open_items)

    async def _ledger_turn(
        self,
        workspace_id: str,
        turn_id: str,
        emitter: ComposerEventEmitter,
        profile: dict[str, Any],
    ) -> None:
        """Hand the turn's spend to boot's ledger seam, keyed by turn so
        an at-least-once activity retry cannot double-count it.

        Best-effort, like every other ledger write: the turn's edits are
        already applied and streamed by the time this runs, so failing here
        would cost the user their work over a cost row."""
        if self._ledger is None or not (emitter.tokens_in or emitter.tokens_out):
            return
        try:
            await self._ledger(
                {
                    "workspace_id": workspace_id,
                    "turn_id": turn_id,
                    "provider": str(profile["provider"]),
                    "model": str(profile["model"]),
                    "tokens_in": emitter.tokens_in,
                    "tokens_out": emitter.tokens_out,
                }
            )
        except Exception:
            _log.warning("composer turn %s: ledger write failed", turn_id, exc_info=True)

    async def _loop(
        self,
        document: Mapping[str, Any],
        draft: ComposerDraft,
        manifests: Mapping[str, NodeManifest],
        emitter: ComposerEventEmitter,
        profile: dict[str, Any],
        heartbeat: Callable[[], None],
        warnings: list[str],
        workspace_id: str,
    ) -> list[str]:
        """The agent loop. Returns any notes for `open_items` (currently only
        the step-limit note); every applied edit has already streamed.

        `warnings` is appended to in place by the tool set — see
        `composer_tools` — so it survives a turn that breaks down mid-way."""
        # Deferred like the crew harness's heavy stack: a worker that never
        # gets a composer message never imports langgraph/deepagents.
        from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
        from langchain.agents import create_agent
        from langgraph.errors import GraphRecursionError

        # The context chips. `selected_node_id` is the earlier spelling and is
        # read only as a fallback: the server normalizes the two spellings
        # before it writes the document, so this covers turn documents already
        # in the object store when a deploy rolls, and nothing else.
        context_node_ids = document.get("context_node_ids") or []
        if not context_node_ids and document.get("selected_node_id"):
            context_node_ids = [document["selected_node_id"]]
        prompt = build_composer_prompt(
            draft=draft,
            manifests=manifests,
            context_node_ids=[str(node_id) for node_id in context_node_ids],
            agents=document.get("agents") or [],
            model_profiles=document.get("model_profiles") or [],
            flows=document.get("flows") or [],
            # Decides whether the code-node guide is worth its tokens this turn
            # (the flow's own contents are the other half of that test).
            user_message=str(document.get("content") or ""),
        )
        graph = create_agent(
            model=self._model_factory(profile),
            tools=composer_tools(
                draft,
                manifests,
                emitter,
                warnings,
                _DryRunner(self._tool_runtime, workspace_id),
            ),
            system_prompt=prompt,
            middleware=[PatchToolCallsMiddleware()],  # dangling tool-call repair
        )
        messages = build_composer_messages(
            document.get("messages") or [], str(document.get("content") or "")
        )

        notes: list[str] = []
        payload: Any = {"messages": messages}
        config: RunnableConfig = {"recursion_limit": _RECURSION_LIMIT}
        # `Any`: the overload returns a bare AsyncIterator, but the object is an
        # async generator and the `aclose()` below is what stops a broken-out-of
        # loop leaving the graph run dangling.
        stream: Any = graph.astream(payload, config=config, stream_mode="updates")
        token = set_token_sink(emitter.on_token_delta)
        try:
            async for update in stream:
                heartbeat()
                await map_stream_chunk(emitter, update)
        except GraphRecursionError:
            notes.append(_LOOP_EXHAUSTED)
        finally:
            reset_token_sink(token)
            await stream.aclose()
        return notes


def _definition_of(document: Mapping[str, Any]) -> FlowDefinition:
    """The turn's starting flow. A brand-new flow arrives as `flow_type` with
    no definition, which is a legitimate "build me one from nothing" turn."""
    definition = document.get("definition")
    if definition:
        return FlowDefinition.model_validate(definition)
    return FlowDefinition.model_validate(
        {
            "flow_type": str(document.get("flow_type") or "pipeline"),
            "nodes": [],
            "connections": [],
            "nodes_in_order": [],
        }
    )


def _result(status: str, emitter: ComposerEventEmitter, open_items: list[str]) -> dict[str, Any]:
    """The activity's return value: counters and coordinates only. The
    definition itself rode `composer_done` — putting it here too would copy the
    whole flow into Temporal history for no reader."""
    return {
        "status": status,
        "revision": emitter.revision,
        "open_items": open_items,
        "tokens_in": emitter.tokens_in,
        "tokens_out": emitter.tokens_out,
        "cost_usd": float(emitter.cost_usd),
    }
