"""The Records nodes — read a list of records and take work from it (sheet-records).

Four nodes over one `RecordSource` family (`tamtree.record_sources`):

- **Find records** reads the records a filter matches. Read-only.
- **Take next record** finds and *claims* records, so two runs never take the
  same one: it marks each record as held by this run (Tamtree's marker, kept
  out of the user's columns) and, optionally, writes a value the person who
  owns the sheet can see, such as `Status = In progress`.
- **Update record** writes back. By default to "the record this run took", so
  nothing has to be mapped across from the step that read it.
- **Add record** appends one.
- **When a record matches** (a trigger) starts a run for each record that
  starts matching, and takes it for that run.

The provider (a spreadsheet, a table) is a param, the way the Check node's
detector is: everything that is the same for every source lives here, once, and
a source only reads and writes rows. Every record a node emits carries its
`RecordRef` under `_record`, which is how a later step finds it again.
"""

from __future__ import annotations

import datetime
import hashlib
import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Final, override

from tamtree_plugin_sdk import (
    ExecutionContext,
    Item,
    Node,
    NodeConfigurationError,
    NodeManifest,
    Record,
    RecordConflict,
    RecordFilter,
    RecordMarker,
    RecordNotFound,
    RecordQuery,
    RecordRef,
    RecordSort,
    RecordSource,
    RecordSourceError,
    StepExecutionError,
)

__all__ = [
    "RECORD_KEY",
    "AddRecordNode",
    "FindRecordsNode",
    "RecordCheck",
    "RecordTriggerNode",
    "TakeNextRecordNode",
    "UpdateRecordNode",
    "claim_record",
    "record_key",
    "release_held",
]

#: Where an emitted item carries its record's ref.
RECORD_KEY: Final = "_record"

_DEFAULT_SOURCE: Final = "google_sheets"
_DEFAULT_LEASE_MINUTES: Final = 360
_DEFAULT_CLAIM_VALUE: Final = "In progress"
_DEFAULT_FAILED_VALUE: Final = "Failed"
#: The engine's per-fire run cap (`PER_ITEM_RUN_CAP`), restated: nodes do not
#: import the engine.
_MAX_PER_CHECK: Final = 25


# -- shared params ---------------------------------------------------------------

_SOURCE_PARAMS: Final[list[dict[str, Any]]] = [
    {
        "name": "source",
        "label": "Where the records are",
        "type": "options",
        "default": _DEFAULT_SOURCE,
        "options": [{"value": "google_sheets", "label": "Google Sheets"}],
    },
    {
        "name": "location",
        "label": "List",
        "type": "json",
        "default": {},
        "required": True,
        "description": (
            "Which list to read. For Google Sheets: the spreadsheet's link or ID and the "
            'tab, e.g. {"spreadsheet": "https://docs.google.com/…", "sheet": "Videos"}.'
        ),
    },
    {
        "name": "key_column",
        "label": "Key column",
        "type": "string",
        "default": "",
        "description": (
            "A column whose value is different on every row, such as an ID or an email. "
            "Optional: leave it blank and Tamtree keeps its own id for each record it "
            "takes, so sorting or inserting rows never sends a write to the wrong row."
        ),
    },
]

_QUERY_PARAMS: Final[list[dict[str, Any]]] = [
    {
        "name": "filters",
        "label": "Only records where",
        "type": "json",
        "default": [],
        "description": (
            'Conditions, e.g. [{"column": "Status", "op": "eq", "value": "TODO"}]. '
            "Operators: eq, ne, contains, not_contains, starts_with, is_empty, "
            "not_empty, gt, gte, lt, lte, in, not_in. Text compares ignoring case "
            "and surrounding spaces; numbers and dates compare as numbers and dates."
        ),
    },
    {
        "name": "match",
        "label": "Match",
        "type": "options",
        "default": "all",
        "options": [
            {"value": "all", "label": "All conditions"},
            {"value": "any", "label": "Any condition"},
        ],
    },
    {
        "name": "sort",
        "label": "Order",
        "type": "json",
        "default": [],
        "description": (
            'e.g. [{"column": "Publish date", "direction": "asc"}]. Without an order, '
            "records come top to bottom."
        ),
    },
]


# What Take next record and the record trigger share: how a record is marked as
# taken, and what happens to it when the run that took it fails.
_CLAIM_PARAMS: Final[list[dict[str, Any]]] = [
    {
        "name": "claim_column",
        "label": "Mark it as taken in column",
        "type": "string",
        "default": "",
        "description": (
            "Optional. A column to write while the record is being worked on, so "
            "people looking at the sheet can see it, e.g. Status. Tamtree tracks "
            "the claim either way."
        ),
    },
    {
        "name": "claim_value",
        "label": "With the value",
        "type": "string",
        "default": _DEFAULT_CLAIM_VALUE,
    },
    {
        "name": "lease_minutes",
        "label": "Give up a claim after (minutes)",
        "type": "number",
        "default": _DEFAULT_LEASE_MINUTES,
        "description": (
            "If a run stops without finishing, its record becomes available again after this long."
        ),
    },
    {
        "name": "if_run_fails",
        "label": "If the run fails",
        "type": "options",
        "default": "release",
        "options": [
            {"value": "release", "label": "Put the record back"},
            {"value": "mark", "label": "Mark the record as failed"},
            {"value": "keep", "label": "Leave it taken until the claim runs out"},
        ],
        "description": (
            "Put back: the next run can take it again. Mark as failed: it is "
            "set aside for a person to look at."
        ),
    },
    {
        "name": "failed_value",
        "label": "Failed value",
        "type": "string",
        "default": _DEFAULT_FAILED_VALUE,
        "description": "Written to the claim column, e.g. Status = Failed.",
        "display_options": {"show": {"if_run_fails": ["mark"]}},
    },
    {
        "name": "error_column",
        "label": "Write the error to column",
        "type": "string",
        "default": "",
        "description": (
            "Optional. Where to say why the run failed, e.g. Error. Written whether "
            "the record is put back or marked failed, so the sheet shows what went wrong."
        ),
        "display_options": {"show": {"if_run_fails": ["release", "mark"]}},
    },
    {
        # One of the columns written for the person who owns the sheet (SR4.2):
        # every row a run touched points at that run.
        "name": "run_link_column",
        "label": "Write a link to the run in column",
        "type": "string",
        "default": "",
        "description": (
            "Optional, e.g. Last run. Each record gets a link to the run that took it, "
            "so whoever looks at the sheet can open what happened."
        ),
    },
]


def _manifest(**overrides: Any) -> NodeManifest:
    base: dict[str, Any] = {
        "display_name": "",
        "description": "",
        "category": "Data",
        "kind": "action",
        "inputs": [{"name": "main"}],
        "outputs": [{"name": "main"}],
        "params": [],
        # One slot per connection type a source accepts; the step binds the one
        # its source needs (the Cloud Function node's pattern).
        "credentials": [
            {"type": "google_service_account", "required": False},
            {"type": "google_workspace_bot", "required": False},
            {"type": "google_api", "required": False},
        ],
    }
    return NodeManifest.model_validate(base | overrides)


# -- reading params ----------------------------------------------------------------


def _source(ctx: ExecutionContext, item: Item | None) -> RecordSource:
    name = str(ctx.param("source", item=item) or _DEFAULT_SOURCE)
    source = ctx.record_source(name)
    if source is None:
        raise NodeConfigurationError(
            f"Records: there is no record source called {name!r} on this worker. "
            "Choose another, or install the plugin that provides it."
        )
    return source


def _json_param(ctx: ExecutionContext, name: str, item: Item | None, default: Any) -> Any:
    value = ctx.param(name, item=item)
    if value is None or value == "":
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError as error:
            raise NodeConfigurationError(f"Records: {name!r} is not valid JSON") from error
    return value


def _location(ctx: ExecutionContext, item: Item | None) -> dict[str, Any]:
    location = _json_param(ctx, "location", item, {})
    if not isinstance(location, dict) or not location:
        raise NodeConfigurationError("Records: choose the list to read (the 'List' setting)")
    return location


def _key_column(ctx: ExecutionContext, item: Item | None) -> str | None:
    return str(ctx.param("key_column", item=item) or "").strip() or None


def _query(ctx: ExecutionContext, item: Item | None, *, limit: int | None = None) -> RecordQuery:
    filters = _json_param(ctx, "filters", item, [])
    sort = _json_param(ctx, "sort", item, [])
    if isinstance(filters, dict):
        filters = [filters]
    if isinstance(sort, dict | str):
        sort = [sort]
    try:
        return RecordQuery(
            filters=[RecordFilter.model_validate(f) for f in filters],
            match="any" if ctx.param("match", item=item) == "any" else "all",
            sort=[
                RecordSort(column=s) if isinstance(s, str) else RecordSort.model_validate(s)
                for s in sort
            ],
            limit=limit,
        )
    except ValueError as error:
        raise NodeConfigurationError(
            f"Records: the conditions or order are not valid — {error}"
        ) from error


def _limit(ctx: ExecutionContext, name: str, item: Item | None, default: int | None) -> int | None:
    value = ctx.param(name, item=item)
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as error:
        raise NodeConfigurationError(f"Records: {name!r} must be a whole number") from error
    return number if number > 0 else default


def _fields(ctx: ExecutionContext, item: Item | None) -> dict[str, Any]:
    fields = _json_param(ctx, "fields", item, {})
    if not isinstance(fields, dict):
        raise NodeConfigurationError(
            "Records: 'Columns to write' must be an object of column -> value"
        )
    return fields


def _stamped(ctx: ExecutionContext, item: Item | None, fields: dict[str, Any]) -> dict[str, Any]:
    """`fields`, plus the time in "Write the time to column" when one is named."""
    column = str(ctx.param("processed_at_column", item=item) or "").strip()
    if not column:
        return fields
    return {**fields, column: _now().strftime("%Y-%m-%d %H:%M:%S")}


def _item(record: Record, source: Item | None = None) -> Item:
    return Item.model_validate(
        {
            "json": {**record.fields, RECORD_KEY: record.ref.model_dump(mode="json")},
            "binary": source.binary if source else None,
        }
    )


def _failed(error: RecordSourceError) -> StepExecutionError:
    """A source's refusal is the author's to fix, so retrying cannot help."""
    return StepExecutionError(f"Records: {error}", retryable=False)


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


# -- Find records -------------------------------------------------------------------


class FindRecordsNode(Node):
    """Registered as `tamtree.records_find`."""

    name: ClassVar[str] = "tamtree.records_find"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.records_find",
        display_name="Google Sheets — Find records",
        description=(
            "Reads the records in a sheet or table that match your conditions, one item "
            "per record. Nothing is changed."
        ),
        outputs=[{"name": "main"}, {"name": "none"}],
        params=[
            *_SOURCE_PARAMS,
            *_QUERY_PARAMS,
            {
                "name": "limit",
                "label": "At most",
                "type": "number",
                "default": 100,
                "description": "How many records to return for each input item. 0 returns all.",
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        found: list[Item] = []
        none: list[Item] = []
        for item in ctx.input_items() or [Item()]:
            source = _source(ctx, item)
            limit = ctx.param("limit", item=item)
            # 0 means every record; blank means the default the manifest shows.
            everything = limit in (0, "0")
            query = _query(ctx, item, limit=None if everything else _limit(ctx, "limit", item, 100))
            try:
                records = await source.find(
                    ctx, _location(ctx, item), query, key_column=_key_column(ctx, item)
                )
            except RecordSourceError as error:
                raise _failed(error) from error
            if records:
                found.extend(_item(record, item) for record in records)
            else:
                # The input passes through, so a "not found" branch still has
                # whatever it was looking for.
                none.append(item)
        return {"main": found, "none": none}


# -- Take next record ---------------------------------------------------------------


def _held_elsewhere(record: Record, run_id: str, lease: datetime.timedelta) -> bool:
    """Another run holds this record and its lease has not run out."""
    claimed_by, claimed_at = record.marker.claimed_by, record.marker.claimed_at
    if not claimed_by or claimed_by == run_id:
        return False
    return claimed_at is None or _now() - claimed_at < lease


def _lease(ctx: ExecutionContext, item: Item) -> datetime.timedelta:
    return datetime.timedelta(
        minutes=_limit(ctx, "lease_minutes", item, _DEFAULT_LEASE_MINUTES) or 1
    )


def _claim_column(ctx: ExecutionContext, item: Item) -> tuple[str | None, Any]:
    column = str(ctx.param("claim_column", item=item) or "").strip() or None
    value = ctx.param("claim_value", item=item)
    return column, _DEFAULT_CLAIM_VALUE if value in (None, "") else value


async def release_held(
    ctx: ExecutionContext,
    *,
    outcome: str,
    error: str | None = None,
    policy: str | None = None,
) -> int:
    """Let go of every record `ctx.run_id` holds, as "If the run fails" says.

    `policy` overrides the step's setting: the record trigger passes "release"
    to hand back a claim whose run was never admitted, which is not a failure
    anybody should see marked in the sheet.
    """
    item = Item()
    policy = policy or str(ctx.param("if_run_fails", item=item) or "release")
    if policy == "keep":
        return 0
    source = _source(ctx, item)
    held = await source.find(
        ctx,
        _location(ctx, item),
        RecordQuery(claimed_by=ctx.run_id),
        key_column=_key_column(ctx, item),
    )
    claim_column, _ = _claim_column(ctx, item)
    error_column = str(ctx.param("error_column", item=item) or "").strip() or None
    failed_value = ctx.param("failed_value", item=item) or _DEFAULT_FAILED_VALUE
    reason = error or ("The run was cancelled." if outcome == "cancelled" else "The run failed.")
    for record in held:
        if policy == "mark":
            fields: dict[str, Any] = {claim_column: failed_value} if claim_column else {}
            if error_column:
                fields[error_column] = reason
        else:
            fields = dict(record.marker.previous or {})
            if error_column and outcome != "not_started":
                fields[error_column] = reason
        await source.update(ctx, record.ref, fields, marker=RecordMarker(id=record.marker.id))
    return len(held)


async def claim_record(
    ctx: ExecutionContext,
    source: RecordSource,
    record: Record,
    claim_column: str | None,
    claim_value: Any,
    also: Mapping[str, Any] | None = None,
) -> bool:
    """Mark `record` as held by `ctx.run_id`, unless someone got there first.

    `also` is written alongside (the run link), and is not put back on release:
    it says which run last touched the record, which stays true.
    """
    # A record taken over from a run that died keeps what *that* claim
    # overwrote: its "In progress" is not what to put back.
    previous = record.marker.previous or (
        {claim_column: record.fields.get(claim_column)} if claim_column else None
    )
    marker = RecordMarker(
        id=record.marker.id, claimed_by=ctx.run_id, claimed_at=_now(), previous=previous
    )
    try:
        await source.update(
            ctx,
            record.ref,
            {**({claim_column: claim_value} if claim_column else {}), **(also or {})},
            expect={claim_column: record.fields.get(claim_column)} if claim_column else None,
            marker=marker,
        )
    except (RecordConflict, RecordNotFound):
        return False  # someone changed or removed it first: it is not ours
    return True


def _run_link(ctx: ExecutionContext, item: Item) -> dict[str, Any]:
    column = str(ctx.param("run_link_column", item=item) or "").strip()
    return {column: ctx.run_url() or ctx.run_id} if column else {}


class TakeNextRecordNode(Node):
    """Registered as `tamtree.records_claim`.

    Claiming, in order:

    1. Records this run already holds come first. A retried step therefore takes
       the same record again instead of a second one.
    2. Then the records the conditions match, in order, skipping any another
       run holds. If a claim column is set, a record whose claim ran out (its run
       died without releasing it) is offered again as well.
    3. Each is claimed with a compare-before-write: the claim column must still
       hold what was read, or the record is someone else's and is skipped.
    4. The claims are read back, and only records whose marker names this run
       are emitted, so two runs racing for one record cannot both win it.

    If the run then fails or is cancelled, the engine calls `release_claims`
    and the record is put back, marked failed, or left until its claim runs out,
    as "If the run fails" says.
    """

    name: ClassVar[str] = "tamtree.records_claim"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.records_claim",
        display_name="Google Sheets — Take next record",
        description=(
            "Takes the next record that matches your conditions and marks it as taken, "
            "so another run never picks the same one. Use it as a work queue: take a "
            "record, do the work, then mark it done with Update record."
        ),
        side_effecting=True,
        supports_dry_run=True,
        outputs=[{"name": "main"}, {"name": "none"}],
        params=[
            *_SOURCE_PARAMS,
            *_QUERY_PARAMS,
            {
                "name": "count",
                "label": "How many to take",
                "type": "number",
                "default": 1,
            },
            *_CLAIM_PARAMS,
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        inputs = ctx.input_items()
        item = inputs[0] if inputs else Item()
        count = _limit(ctx, "count", item, 1) or 1
        taken = await self.take(ctx, item, count)
        if not taken:
            # Nothing to do is a normal night, not a failure: said once, plainly,
            # in the run view.
            ctx.report_findings(
                [{"level": "info", "message": "Nothing to take: no record matches right now."}]
            )
            return {"main": [], "none": [item]}
        return {"main": [_item(r, item) for r in taken[:count]], "none": []}

    async def take(self, ctx: ExecutionContext, item: Item, count: int) -> list[Record]:
        """Claim up to `count` records for this run (the steps in the class doc)."""
        source = _source(ctx, item)
        location = _location(ctx, item)
        key_column = _key_column(ctx, item)
        lease = _lease(ctx, item)
        claim_column, claim_value = _claim_column(ctx, item)
        also = _run_link(ctx, item)
        try:
            held = await source.find(
                ctx, location, RecordQuery(claimed_by=ctx.run_id), key_column=key_column
            )
            if len(held) >= count:
                return held[:count]
            candidates = await self._candidates(
                ctx,
                source,
                location,
                _query(ctx, item),
                key_column,
                claim_column,
                claim_value,
                lease,
            )
            wanted = count - len(held)
            if ctx.dry_run():
                chosen = candidates[:wanted]
                ctx.report_sent(
                    {
                        "kind": "record_claim",
                        "source": source.name,
                        "location": location,
                        "records": [r.ref.model_dump(mode="json") for r in chosen],
                        "write": {
                            **({claim_column: claim_value} if claim_column else {}),
                            **also,
                        },
                    }
                )
                return held + chosen
            for record in candidates:
                if wanted <= 0:
                    break
                if await claim_record(ctx, source, record, claim_column, claim_value, also):
                    wanted -= 1
            return await source.find(
                ctx, location, RecordQuery(claimed_by=ctx.run_id), key_column=key_column
            )
        except RecordSourceError as error:
            raise _failed(error) from error

    async def release_claims(
        self, ctx: ExecutionContext, *, outcome: str, error: str | None = None
    ) -> int:
        """Give back what this run holds, after it failed or was cancelled.

        Called by the engine (not part of the node contract) once per Take next
        record step in the flow, with the step's own params and credentials.
        A step that never ran holds nothing, so this costs it one read. Returns
        how many records it let go of.
        """
        return await release_held(ctx, outcome=outcome, error=error)

    @staticmethod
    async def _candidates(
        ctx: ExecutionContext,
        source: RecordSource,
        location: Mapping[str, Any],
        query: RecordQuery,
        key_column: str | None,
        claim_column: str | None,
        claim_value: Any,
        lease: datetime.timedelta,
    ) -> list[Record]:
        matching = await source.find(ctx, location, query, key_column=key_column)
        stale: list[Record] = []
        if claim_column:
            # Records stuck showing "In progress" because their run died: the
            # conditions no longer match them, so they are looked for directly.
            stuck = RecordQuery(filters=[RecordFilter(column=claim_column, value=claim_value)])
            stale = [
                r
                for r in await source.find(ctx, location, stuck, key_column=key_column)
                if r.marker.claimed_by
                and r.marker.claimed_at is not None
                and _now() - r.marker.claimed_at >= lease
            ]
        seen: set[tuple[str | None, int | None]] = set()
        ordered: list[Record] = []
        # A record whose run died was ahead in the queue, so it goes first.
        for record in stale + matching:
            identity = (record.ref.id, record.ref.hint)
            if identity in seen or record.marker.claimed_by == ctx.run_id:
                continue  # already counted among the records this run holds
            if _held_elsewhere(record, ctx.run_id, lease):
                continue
            seen.add(identity)
            ordered.append(record)
        return ordered


# -- Record trigger ---------------------------------------------------------------------


@dataclass(frozen=True)
class RecordCheck:
    """What one check of a record trigger found (`RecordTriggerNode.check`)."""

    #: Records to start runs for, in order: matching, new since the last check,
    #: and not held by another run.
    new: list[Record]
    #: The keys to remember as already started for, whatever happens to `new`.
    #: A record that is not in here and still matches is offered next time.
    seen: list[str]


def record_key(record: Record) -> str:
    """How a record trigger remembers a record between checks.

    Its stable id when it has one (a key column, or Tamtree's id once it has
    been taken), else a hash of its values — enough to tell "already there"
    from "new" for a row nothing has written to yet.
    """
    if record.ref.id:
        return f"id:{record.ref.id}"
    canonical = json.dumps(record.fields, sort_keys=True, default=str)
    return "sha:" + hashlib.sha256(canonical.encode()).hexdigest()[:32]


class RecordTriggerNode(Node):
    """Registered as `tamtree.records_trigger` (SR4.1).

    A polling trigger, registered and scheduled like `poll_trigger`, whose
    check is a read of the list instead of a fetch. It starts a run for each
    record that *starts* matching the conditions, and takes the record for that
    run before the run starts, exactly as Take next record would. So the run's
    Update record finds it with no mapping, and a failed run puts it back.

    "Starts matching" is what keeps it from looping: a record is started for
    once, and only again after it has stopped matching and matched afresh — a
    row moved back to TODO, or put back by a failed run that changed its
    status column. A record held by another run is left for later.

    Run from the editor (no fired items), it takes the next record, so a test
    run sees what a real one would.
    """

    name: ClassVar[str] = "tamtree.records_trigger"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.records_trigger",
        display_name="Google Sheets — When a record matches",
        description=(
            "Checks a sheet or table on a schedule and starts the flow for each record "
            "that matches your conditions, taking it so no other run works on it."
        ),
        category="Triggers",
        kind="trigger",
        inputs=[],
        side_effecting=True,
        supports_dry_run=True,
        params=[
            *_SOURCE_PARAMS,
            *_QUERY_PARAMS,
            {
                "name": "interval_minutes",
                "label": "How often to check (minutes)",
                "type": "number",
                "default": 5,
            },
            {
                "name": "existing",
                "label": "Records that already match",
                "type": "options",
                "default": "include",
                "options": [
                    {"value": "include", "label": "Start for them too"},
                    {"value": "skip", "label": "Only records that match from now on"},
                ],
                "description": ("What to do with records that match when the flow is turned on."),
            },
            {
                "name": "fire_mode",
                "label": "Start a run",
                "type": "options",
                "default": "per_item",
                "options": [
                    {"value": "per_item", "label": "Once per record"},
                    {"value": "batch", "label": "Once for all of them"},
                ],
            },
            {
                "name": "max_per_check",
                "label": "At most, per check",
                "type": "number",
                "default": 10,
                "description": ("The rest wait for the next check. At most 25 runs start at once."),
            },
            *_CLAIM_PARAMS,
            {
                "name": "jitter_seconds",
                "label": "Spread the check time (seconds)",
                "type": "number",
                "default": 0,
            },
        ],
    )

    #: How the engine names a record in the trigger's dedupe state.
    record_key = staticmethod(record_key)

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        fired = ctx.input_items()
        if fired:
            return {"main": fired}
        # Started by hand or from the editor: take one, so the steps after this
        # one have a record to work on, as they will when the trigger fires.
        taken = await TakeNextRecordNode().take(ctx, Item(), 1)
        if not taken:
            ctx.report_findings(
                [{"level": "info", "message": "Nothing to take: no record matches right now."}]
            )
            return {"main": []}
        return {"main": [_item(record) for record in taken]}

    async def check(
        self, ctx: ExecutionContext, *, seen: Collection[str], baselined: bool
    ) -> RecordCheck:
        """Read the list once and say which records are new (no writes).

        On the first check (`baselined` false) with "Only records that match
        from now on", everything matching is remembered and nothing is new.
        """
        item = Item()
        source = _source(ctx, item)
        lease = _lease(ctx, item)
        try:
            matching = await source.find(
                ctx, _location(ctx, item), _query(ctx, item), key_column=_key_column(ctx, item)
            )
        except RecordSourceError as error:
            raise _failed(error) from error
        if not baselined and ctx.param("existing", item=item) == "skip":
            return RecordCheck(new=[], seen=[record_key(r) for r in matching])
        cap = min(_limit(ctx, "max_per_check", item, 10) or 10, _MAX_PER_CHECK)
        remembered = set(seen)
        new: list[Record] = []
        keep: list[str] = []
        for record in matching:
            key = record_key(record)
            if key in remembered:
                keep.append(key)  # still matching, already started for
            elif len(new) < cap and not _held_elsewhere(record, ctx.run_id, lease):
                new.append(record)
        return RecordCheck(new=new, seen=keep)

    async def claim(self, ctx: ExecutionContext, records: list[Record]) -> list[Record]:
        """Take `records` for the run `ctx.run_id` names, before it starts.

        Returns the records it now holds; one another run got to first is
        left out, and a run with none of its records is not started.
        """
        item = Item()
        source = _source(ctx, item)
        claim_column, claim_value = _claim_column(ctx, item)
        also = _run_link(ctx, item)
        try:
            for record in records:
                await claim_record(ctx, source, record, claim_column, claim_value, also)
            return await source.find(
                ctx,
                _location(ctx, item),
                RecordQuery(claimed_by=ctx.run_id),
                key_column=_key_column(ctx, item),
            )
        except RecordSourceError as error:
            raise _failed(error) from error

    async def release_claims(
        self, ctx: ExecutionContext, *, outcome: str, error: str | None = None
    ) -> int:
        """The engine's finalize hook, as for Take next record. `outcome`
        "not_started" is the trigger's own: the run was refused admission, so
        the record goes back untouched whatever "If the run fails" says."""
        policy = "release" if outcome == "not_started" else None
        return await release_held(ctx, outcome=outcome, error=error, policy=policy)


# -- Update record --------------------------------------------------------------------


class UpdateRecordNode(Node):
    """Registered as `tamtree.records_update`."""

    name: ClassVar[str] = "tamtree.records_update"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.records_update",
        display_name="Google Sheets — Update record",
        description=(
            "Writes values back to a record — by default to the one this run took with "
            "Take next record, e.g. Status = DONE and the video's link."
        ),
        side_effecting=True,
        supports_dry_run=True,
        params=[
            *_SOURCE_PARAMS,
            {
                "name": "target",
                "label": "Which record",
                "type": "options",
                "default": "taken",
                "options": [
                    {"value": "taken", "label": "The record this run took"},
                    {"value": "item", "label": "The record each item came from"},
                    {"value": "match", "label": "The record where a column has a value"},
                ],
            },
            {
                "name": "record",
                "label": "Record",
                "type": "json",
                "default": "",
                "description": (
                    "Leave blank to use the record each input item came from (its "
                    f"`{RECORD_KEY}`), e.g. from Find records."
                ),
                "display_options": {"show": {"target": ["item"]}},
            },
            {
                "name": "match_column",
                "label": "Column",
                "type": "string",
                "default": "",
                "display_options": {"show": {"target": ["match"]}},
            },
            {
                "name": "match_value",
                "label": "Has the value",
                "type": "string",
                "default": "",
                "display_options": {"show": {"target": ["match"]}},
            },
            {
                "name": "add_if_missing",
                "label": "Add a record if none has it",
                "type": "boolean",
                "default": False,
                "display_options": {"show": {"target": ["match"]}},
            },
            {
                "name": "fields",
                "label": "Columns to write",
                "type": "json",
                "default": {},
                "description": (
                    'Column -> value, e.g. {"Status": "DONE", "Video": "{{ $json.url }}"}. '
                    "Columns you leave out are not changed."
                ),
            },
            {
                # SR4.2: written for the person who owns the sheet.
                "name": "processed_at_column",
                "label": "Write the time to column",
                "type": "string",
                "default": "",
                "description": (
                    "Optional, e.g. Processed at. The date and time this step wrote the "
                    "record, in UTC."
                ),
            },
            {
                "name": "release",
                "label": "This finishes the record",
                "type": "boolean",
                "default": True,
                "description": (
                    "Let go of the record once it is written, so this run no longer holds "
                    "it. Turn off for a progress update when a later step writes again."
                ),
                "display_options": {"show": {"target": ["taken"]}},
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        inputs = ctx.input_items() or [Item()]
        target = str(ctx.param("target", item=inputs[0]) or "taken")
        try:
            if target == "taken":
                return {"main": await self._taken(ctx, inputs[0])}
            written: list[Item] = []
            for item in inputs:
                written.extend(await self._one(ctx, item, target))
            return {"main": written}
        except RecordSourceError as error:
            raise _failed(error) from error

    async def _taken(self, ctx: ExecutionContext, item: Item) -> list[Item]:
        source = _source(ctx, item)
        location = _location(ctx, item)
        key_column = _key_column(ctx, item)
        held = await source.find(
            ctx, location, RecordQuery(claimed_by=ctx.run_id), key_column=key_column
        )
        if not held:
            raise StepExecutionError(
                "Update record: this run has not taken a record from this list. Add a "
                "Take next record step before this one, or choose another 'Which record'.",
                retryable=False,
            )
        fields = _stamped(ctx, item, _fields(ctx, item))
        # Releasing clears the claim and keeps Tamtree's id for the record.
        release = ctx.param("release", item=item) is not False
        if ctx.dry_run():
            return self._dry_run(ctx, source, [r.ref for r in held], fields, held, item)
        written = []
        for record in held:
            marker = RecordMarker(id=record.marker.id) if release else None
            written.append(await source.update(ctx, record.ref, fields, marker=marker))
        return [_item(record, item) for record in written]

    async def _one(self, ctx: ExecutionContext, item: Item, target: str) -> list[Item]:
        source = _source(ctx, item)
        location = _location(ctx, item)
        key_column = _key_column(ctx, item)
        fields = _stamped(ctx, item, _fields(ctx, item))
        if target == "item":
            ref = self._ref_of(ctx, item)
            if ctx.dry_run():
                return self._dry_run(ctx, source, [ref], fields, [], item)
            return [_item(await source.update(ctx, ref, fields), item)]
        column = str(ctx.param("match_column", item=item) or "").strip()
        if not column:
            raise NodeConfigurationError("Update record: choose the column to match on")
        value = ctx.param("match_value", item=item)
        query = RecordQuery(filters=[RecordFilter(column=column, value=value)])
        found = await source.find(ctx, location, query, key_column=key_column or column)
        if ctx.dry_run():
            return self._dry_run(ctx, source, [r.ref for r in found], fields, found, item)
        if not found:
            if not ctx.param("add_if_missing", item=item):
                raise StepExecutionError(
                    f"Update record: no record has {column} = {value!r}", retryable=False
                )
            added = await source.append(
                ctx, location, {column: value, **fields}, key_column=key_column
            )
            return [_item(added, item)]
        return [_item(await source.update(ctx, r.ref, fields), item) for r in found]

    @staticmethod
    def _ref_of(ctx: ExecutionContext, item: Item) -> RecordRef:
        given = _json_param(ctx, "record", item, None) or item.json_.get(RECORD_KEY)
        if not given:
            raise NodeConfigurationError(
                f"Update record: this item did not come from a record (it has no "
                f"`{RECORD_KEY}`). Choose 'The record this run took', or match on a column."
            )
        try:
            return RecordRef.model_validate(given)
        except ValueError as error:
            raise NodeConfigurationError(
                f"Update record: the record is not valid — {error}"
            ) from error

    @staticmethod
    def _dry_run(
        ctx: ExecutionContext,
        source: RecordSource,
        refs: list[RecordRef],
        fields: dict[str, Any],
        records: list[Record],
        item: Item,
    ) -> list[Item]:
        ctx.report_sent(
            {
                "kind": "record_update",
                "source": source.name,
                "records": [ref.model_dump(mode="json") for ref in refs],
                "write": fields,
            }
        )
        return [
            _item(record.model_copy(update={"fields": {**record.fields, **fields}}), item)
            for record in records
        ]


# -- Add record ------------------------------------------------------------------------


class AddRecordNode(Node):
    """Registered as `tamtree.records_add`."""

    name: ClassVar[str] = "tamtree.records_add"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.records_add",
        display_name="Google Sheets — Add record",
        description="Adds a record to a sheet or table, one for each input item.",
        side_effecting=True,
        supports_dry_run=True,
        params=[
            *_SOURCE_PARAMS,
            {
                "name": "fields",
                "label": "Columns",
                "type": "json",
                "default": {},
                "description": (
                    'Column -> value, e.g. {"Title": "{{ $json.title }}", "Status": "TODO"}.'
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        added: list[Item] = []
        for item in ctx.input_items() or [Item()]:
            source = _source(ctx, item)
            location = _location(ctx, item)
            fields = _fields(ctx, item)
            if ctx.dry_run():
                ctx.report_sent(
                    {
                        "kind": "record_add",
                        "source": source.name,
                        "location": location,
                        "write": fields,
                    }
                )
                added.append(Item.model_validate({"json": dict(fields)}))
                continue
            try:
                record = await source.append(
                    ctx, location, fields, key_column=_key_column(ctx, item)
                )
            except RecordSourceError as error:
                raise _failed(error) from error
            added.append(_item(record, item))
        return {"main": added}
