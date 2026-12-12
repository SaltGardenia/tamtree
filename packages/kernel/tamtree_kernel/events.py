"""§17.4 Run events (SSE contract; discriminated on `event`).

Delivery split (§6.10): `TokenEvent` rides the best-effort pub/sub channel and
is excluded from replay guarantees; every other event rides the Redis Stream
with `Last-Event-ID` replay. `seq` is monotonic per run across the lifecycle
stream only.
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, TypeAdapter, model_validator

from tamtree_kernel.errors import ErrorCategory, category_of

#: The `step_id` a crew segment's events carry. A crew segment is one agent
#: loop, not a graph node: it records no `StepRecord`, so nothing downstream may
#: assume a step exists for it (OB-T3's span parentage turns on exactly this).
#: Defined beside the vocabulary that carries it so the producer
#: (`packages/ai`) and its consumers agree on one spelling.
CREW_STEP_ID = "crew"


class _Base(BaseModel):
    event: str
    run_id: str
    seq: int
    ts: datetime


class TokenEvent(_Base):
    event: Literal["token"] = "token"
    step_id: str
    delta: str
    # CW5: the crew member this event is attributed to (`None` = the lead).
    # Additive; existing consumers ignore it.
    member: str | None = None


# S1 `step_path` — the qualified step id both step events carry. A nested child
# (a sub-workflow, a crew-as-node, one loop pass) shares its parent's `run_id`
# and namespaces its `run_steps` rows with a dot-terminated prefix
# (`RunInput.step_prefix`, P4.10), so `"enrich.format"` is the `format` step
# *inside* the `enrich` sub-flow and `"batch:3.send"` is the `send` step of the
# fourth pass of the `batch` loop. `step_id` stays the bare canvas node id,
# which is what a canvas highlight keys on; `step_path` is what identifies the
# row uniquely across a whole run tree.


class StepStartEvent(_Base):
    event: Literal["step_start"] = "step_start"
    step_id: str
    node_id: str | None
    node_type: str
    iteration: int | None
    # Additive (S1): the qualified id, equal to `run_steps.node_id` for the row
    # this event opens. `None` from a pre-S1 worker — a consumer that needs to
    # match a live event to a persisted row falls back to `step_id`, which is
    # correct for a top-level step and ambiguous only inside nesting.
    step_path: str | None = None


class StepWaitingEvent(_Base):
    """§17.13 step suspension: the step handed its work off and is waiting —
    for a callback to its resume URL, or on a poll schedule — until
    `deadline`. The run stays `running`; this event is what lets the canvas
    say "Waiting for callback · 58 min left" instead of a spinner."""

    event: Literal["step_waiting"] = "step_waiting"
    step_id: str
    kind: Literal["callback", "poll"]
    deadline: datetime
    step_path: str | None = None


class StepCompleteEvent(_Base):
    event: Literal["step_complete"] = "step_complete"
    step_id: str
    status: str
    duration_ms: int
    output_ref: str | None
    tokens_in: int
    tokens_out: int
    cost_usd: float
    # Additive (S1): the identity `step_start` already carried. Without these a
    # live consumer cannot close the row it opened without re-deriving the
    # mapping itself, and inside a loop it cannot tell two passes apart at all.
    node_id: str | None = None
    iteration: int | None = None
    step_path: str | None = None
    # Additive (S2): how many items came in and went out, and the per-port
    # breakdown of the latter. The engine knows all three at persist time
    # (`emitted_ports` is derived from the same dict), and reading
    # `items_in → items_out` down a run is how you find where items stopped
    # flowing without opening a single step. `ports` is what lets a branch say
    # "2 items went true, 3 went false" instead of inferring taken/untaken from
    # whether the target started. `None` — not `0` — from a pre-S2 worker: a
    # count that was never measured must not read as "nothing came out".
    items_in: int | None = None
    items_out: int | None = None
    ports: dict[str, int] | None = None
    # Additive (§6.7 `$vars`): the run's variables as of the **end of this
    # step** — a full snapshot, not a delta.
    #
    # A snapshot because the question asked of a step is "what was true when
    # this ran", and answering it from deltas puts a fold over every preceding
    # event on every reader, including the ones that joined mid-run or replayed
    # from a cursor. The cost is that an unchanging variable is repeated on
    # every step, which the size cap bounds and which is the cheaper of the two
    # mistakes.
    #
    # `None` — not `{}` — from a pre-P4a worker, the same rule `items_in` and
    # `items_out` state: state that was never captured must not read as "this
    # run had no variables".
    variables: dict[str, Any] | None = None
    # Additive: on a failed Code step, the line of the author's code it broke on
    # and a fingerprint of that code (`tamtree_nodes.code.code_digest`). The
    # editor marks the line only when its buffer still hashes to `code_hash` —
    # after an edit, "line 12" may be a different line. `None` on every other
    # step, and from a worker that predates them.
    error_line: int | None = None
    code_hash: str | None = None
    # Additive (Step Workbench D8): the side-effect guard ran this step as a
    # dry run — it built its request and skipped the call. Stamped from the
    # guard, not the step's Sent record, so a step that failed before it
    # reported one still says so; that is the step whose missing output
    # surprises an author. `None` from a worker that predates it.
    dry_run: bool | None = None


# CE1 crew member events: a member's own think / act / observe stream with
# `member` set and `delegation_id` naming the lead's `task` call they ran
# inside, so two members working in parallel (CW4) nest under the right
# delegation. `delegation_id` is what tells a member's *internal* event from
# the lead's: the lead's events never carry one — not even the member's
# returned result, which is the lead's `task` observe stamped with `member`
# (CW5). `call_id` is the tool call an act or observe belongs to, the exact
# pairing the positional `iteration` match could only guess at. All additive;
# `None` from a pre-CE1 worker.


class ThinkEvent(_Base):
    event: Literal["think"] = "think"
    iteration: int
    summary: str
    # CW5: attributed member (`None` = the lead). Additive.
    member: str | None = None
    delegation_id: str | None = None
    # B1: `True` when `summary` is text the lead said (its narration, and its
    # reply), not reasoning. The trace draws it; chat skips it, because the same
    # text already reached chat as `token` deltas. Additive; `None` otherwise.
    said: bool | None = None


class ActEvent(_Base):
    event: Literal["act"] = "act"
    iteration: int
    act_type: Literal["tool", "delegate"]
    target: str
    member: str | None = None
    delegation_id: str | None = None
    call_id: str | None = None
    # Additive (conversation debugging T6b): what the tool was asked, as JSON
    # text cut at 4,000 characters. Set only when the workspace captures model
    # calls — the same rule as prompts — so `None` with capture off, and from a
    # worker that predates it.
    arguments: str | None = None


class ObserveEvent(_Base):
    event: Literal["observe"] = "observe"
    iteration: int
    summary: str
    # CW5: attributed member (`None` = the lead). A member's returned result
    # (the `task` tool result) carries the member's name. Additive.
    member: str | None = None
    delegation_id: str | None = None
    call_id: str | None = None
    # Additive (conversation debugging T6b): the object-store key of the whole
    # result when `summary` had to be cut. Set only with capture on; served by
    # the event's payload endpoint and reclaimed by the retention sweep.
    result_ref: str | None = None
    # Additive (knowledge indexing 5.6): for a knowledge search, what the
    # trace's retrieval card shows — the question, the bases, how it ran, what
    # ran short, and each hit's number, source and score. Never passage text.
    # Kept whatever the capture setting: it is the search's shape, not its
    # content. `None` for every other tool.
    retrieval: dict[str, Any] | None = None


class AwaitingHumanEvent(_Base):
    event: Literal["awaiting_human"] = "awaiting_human"
    kind: Literal["input", "approval"]
    prompt: str
    payload: dict[str, Any] | None


class HumanMessageEvent(_Base):
    event: Literal["human_message"] = "human_message"
    content: str
    # Additive (chat midturn message B5): the `conversation_messages` row this
    # is, so a client can match it to the message it sent. `None` from an
    # older server, and for a reply that isn't a chat message.
    message_id: str | None = None


class MessageStatusEvent(_Base):
    """Chat midturn message B5: what became of a message queued behind a
    running turn, on the run routing returned for it — so the editor and the
    widget move a **Queued** bubble along without polling. `delivered` names
    the run that answered it, which is not always this one: a waiting message
    can answer the question the turn in front of it parks on."""

    event: Literal["message_status"] = "message_status"
    message_id: str
    status: Literal["delivered", "cancelled", "expired"]
    answered_by: str | None = None


class GuardrailEvent(_Base):
    event: Literal["guardrail"] = "guardrail"
    rule: str
    action: str
    detail: str | None
    # CW7 (§14.1): set when an async-tier `retract_and_regenerate` fires — the
    # step whose already-streamed content must be retracted on the chat
    # surface. Additive; `None` for every other guardrail decision.
    retracted_step_id: str | None = None
    # Additive (2026-11-04, `changes/2026-11-04-tool-call-arguments/`): which
    # crew member's call the decision was on, the CE1 pairing the other member
    # events carry, and which side of the call it checked: `in` is what the
    # model was sent, `out` what it replied. `None` from an older worker, for
    # the lead, and outside a crew.
    member: str | None = None
    delegation_id: str | None = None
    direction: Literal["in", "out"] | None = None


class UsageEvent(_Base):
    event: Literal["usage"] = "usage"
    tokens_in: int  # cumulative
    tokens_out: int  # cumulative
    cost_usd: float  # cumulative


class RunCompleteEvent(_Base):
    event: Literal["run_complete"] = "run_complete"
    status: str
    output_ref: str | None
    duration_ms: int
    total_cost_usd: float


class RunFailedEvent(_Base):
    """The terminal failure event (§17.4).

    T3.1: `error_code` is a taxonomy code (`tamtree_kernel.errors.CODE_CATEGORIES`)
    and `message` is the audience-appropriate sentence — sanitized already for
    `platform`/`transient`, so this payload is tenant-safe by construction.
    `category` is *derived* from the code rather than passed in: a consumer
    switching on blame can never be told something the code contradicts, and an
    emitter that predates the taxonomy (`composer_failed`) still classifies.
    """

    event: Literal["run_failed"] = "run_failed"
    error_code: str
    message: str
    # Additive: absent on payloads from a pre-T3.1 worker, which is why the
    # frontend falls back to deriving it from `error_code` too.
    category: ErrorCategory | None = None
    ref: str | None = None  # the ERR- support handle (D-E7), copyable in the UI
    node_id: str | None = None  # the failing node, when the fault has coordinates
    attempt: int = 1  # attempts made — what "after N tries" in the UI counts
    # Additive: the parameter at fault, when the classified error names one — the
    # same `RunError.field` the run row stores. The editor's banner offers to
    # open it; absent, it offers nothing rather than a link that lands nowhere.
    field: str | None = None

    @model_validator(mode="after")
    def _derive_category(self) -> "RunFailedEvent":
        if self.category is None:
            self.category = category_of(self.error_code)
        return self


class LlmCallEvent(_Base):
    """OB-T2: one completed model call inside an agent step.

    Emitted **only when the workspace has prompt capture on** — an existing
    consumer that predates this type therefore never sees it in the default
    configuration. `payload_ref` points at the object-store body holding the
    messages and completion; the row itself stays slim so the trace table does
    not carry model output twice.
    """

    event: Literal["llm_call"] = "llm_call"
    step_id: str
    iteration: int
    member: str | None = None
    model: str
    provider: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    duration_ms: int
    payload_ref: str | None = None
    # Conversation debugging F-T6-2: the lead's `task` call a member's model
    # call ran inside, as on its think/act/observe events.
    delegation_id: str | None = None


class FlowEditEvent(_Base):
    """Composer: one mutation the agent applied to its working copy of the
    flow (§20.3 additive). Rides the replayable Redis Stream, never the token
    pub/sub — a `Last-Event-ID` reconnect must be able to reconstruct the
    whole edit sequence of a turn, and a dropped edit would leave the canvas
    disagreeing with `composer_done.definition`.

    The event is advisory UI (the chip strip); the authoritative result of a
    turn is `composer_done.definition`.
    """

    event: Literal["flow_edit"] = "flow_edit"
    op: Literal[
        "add_node",
        "update_node",
        "remove_node",
        "add_connection",
        "remove_connection",
        "set_flow_settings",
    ]
    node_id: str | None = None  # primary node touched (None for connections/settings)
    summary: str  # chip text, e.g. 'Added "Slack" as slack_1'
    detail: dict[str, Any]  # applied args; every value truncated (FLOW_EDIT_DETAIL_MAX)
    revision: int  # 1-based op counter within the turn


class ComposerDoneEvent(_Base):
    """Composer: the terminal *payload* of one composer turn — the full
    definition the client applies as a single undo step. Not a terminal event
    in the §17.4 sense: `run_complete` still closes the stream (`TERMINAL_EVENTS`
    is untouched), and a failed turn ends with `run_failed` as before.
    """

    event: Literal["composer_done"] = "composer_done"
    status: Literal["applied", "no_changes", "failed"]
    definition: dict[str, Any] | None = None  # full FlowDefinition dump iff status == "applied"
    open_items: list[str] = []  # advisory issues for the user
    revision: int  # last flow_edit revision included


#: Per-value cap on `FlowEditEvent.detail` — a code param is kilobytes of
#: Python that the chip never renders, and the whole definition arrives in
#: `composer_done` anyway.
FLOW_EDIT_DETAIL_MAX = 500


class CitationsEvent(_Base):
    """knowledge-plugins E2: the sources behind the answer just streamed.

    Published once per final answer, after its tokens. `citations` are the
    passages the answer's `[n]` markers point to, in the order first cited —
    each `{n, chunk_id, kb_id, document_id, title, uri, page, bbox, image_ref,
    provider_doc_id, snippet}`, empty fields omitted. Numbers come from the
    platform, which numbered every passage the knowledge tool returned this
    turn, so a marker can only point at something the agent was shown. A
    client renders `[n]` as a link to `citations[n]`; one that predates this
    event shows the answer with its markers as plain text.
    """

    event: Literal["citations"] = "citations"
    citations: list[dict[str, Any]]


RunEvent = Annotated[
    TokenEvent
    | StepStartEvent
    | StepCompleteEvent
    | ThinkEvent
    | ActEvent
    | ObserveEvent
    | AwaitingHumanEvent
    | HumanMessageEvent
    | GuardrailEvent
    | UsageEvent
    | RunCompleteEvent
    | RunFailedEvent
    # Additive (OB-T2): new types go at the end of the union so an older
    # consumer's payloads keep parsing unchanged.
    | LlmCallEvent
    # Additive (Composer wave 1): editing events, emitted only by composer
    # turns — a run of a flow never produces them.
    | FlowEditEvent
    | ComposerDoneEvent
    # Additive (cloud-functions F2): a suspended step's wait.
    | StepWaitingEvent
    # Additive (knowledge-plugins E2): the sources behind a final answer.
    | CitationsEvent
    # Additive (chat midturn message B5): a queued chat message's outcome.
    | MessageStatusEvent,
    Field(discriminator="event"),
]

run_event_adapter: TypeAdapter[RunEvent] = TypeAdapter(RunEvent)
