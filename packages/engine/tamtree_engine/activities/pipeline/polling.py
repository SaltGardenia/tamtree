"""Schedule and poll triggers."""

import contextlib
from typing import Any

import httpx
from tamtree_kernel import NodeInstance
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import (
    NodeConfigurationError,
    StepExecutionError,
)
from tamtree_plugin_sdk.http_client import (
    ResponseTooLargeError,
    SafeHttpClient,
    credential_auth_headers,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory

from tamtree_engine.activities.boundary import (
    run_error_boundary,
    worker_misconfigured,
)
from tamtree_engine.activities.pipeline.base import _PipelineBase
from tamtree_engine.activities.pipeline.node_context import _NodeExecutionContext
from tamtree_engine.models import (
    PolledRunSpec,
    PolledTrigger,
    PollFireInput,
    PollSampleInput,
    PollSampleOutcome,
    RecordPollErrorInput,
    RunInput,
    ScheduleFireInput,
    TriggeredRun,
)
from tamtree_engine.polling import (
    PER_ITEM_RUN_CAP,
    FeedTooLargeError,
    diff_poll_items,
    sample_poll_items,
)
from tamtree_engine.stores import (
    WorkspaceObjectStore,
    trigger_input_key,
)

# Keys `triggers.config` carries that are the *platform's*, not the author's
# declared params. Everything else in the row is a param the spec's
# operation may template, so the two have to be separable — and stating the
# platform's set is the only direction that stays correct as params are added.
_POLL_CONFIG_KEYS = frozenset(
    {
        "node_id",
        "credentials",
        "declarative_type",
        "dedupe_key",
        "items_path",
        "filter",
        "fire_mode",
        "interval_minutes",
        "jitter_seconds",
        "overlap",
        "catchup_minutes",
        "url",
        "input_schema",
        "records_trigger",
    }
)


# The node a `records_trigger` row's poll asks.
_RECORDS_TRIGGER = "tamtree.records_trigger"


def _poll_batches(items: list[dict[str, Any]], fire_mode: str) -> list[list[dict[str, Any]]]:
    """Split a fire's new items into per-run batches: one batch of
    all items in `batch` mode; one item per run in `per_item`, capped at
    `PER_ITEM_RUN_CAP` with the overflow folded into the last run so a burst
    never starts unbounded runs."""
    if fire_mode != "per_item":
        return [items]
    if len(items) <= PER_ITEM_RUN_CAP:
        return [[item] for item in items]
    batches: list[list[dict[str, Any]]] = [[item] for item in items[: PER_ITEM_RUN_CAP - 1]]
    batches.append(items[PER_ITEM_RUN_CAP - 1 :])
    return batches


class PollingActivities(_PipelineBase):
    """Schedule and poll triggers."""

    @activity.defn
    @run_error_boundary
    async def create_scheduled_run(self, inp: ScheduleFireInput) -> TriggeredRun | None:
        """One Schedule fire → one queued run. None when the
        flow is inactive/unpublished (the fire is skipped, not failed). The
        fire's workflow id keys idempotency, so activity retries never create a
        second run. The store records the fire on the trigger's health row in
        the same transaction."""
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        return await self._ctx.runs.create_triggered_run(
            inp.workspace_id,
            inp.flow_id,
            "schedule",
            idempotency_key=f"sched:{activity.info().workflow_id}",
            trigger_id=inp.trigger_id,
        )

    @activity.defn
    @run_error_boundary
    async def execute_poll(self, inp: PollFireInput) -> list[TriggeredRun]:
        """Poll fire (tq-io): fetch → dedupe against the durable
        cursor → (only when there is something new) create the run(s) with the
        items as trigger input. Returns the runs the workflow should start
        (empty = nothing new / trigger gone / admission-skipped). Fail-soft:
        fetch/parse failures raise for bounded retries, then the workflow
        records the error on `trigger_state`; one dead endpoint never poisons
        other triggers or tenants."""
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        runs = self._ctx.runs
        idem_prefix = f"poll:{activity.info().workflow_id}:"

        # Recover a fire that committed but crashed before returning: the cursor
        # already advanced, so re-fetching would find nothing — hand its runs back.
        recovered = await runs.poll_fire_runs(inp.workspace_id, idempotency_prefix=idem_prefix)
        if recovered:
            return recovered

        trigger = await runs.load_poll_trigger(inp.workspace_id, inp.trigger_id)
        if trigger is None or not trigger.enabled:
            return []  # deactivated/deleted between the fire and the run
        config = trigger.config
        if config.get("records_trigger"):
            return await self._records_poll(inp, trigger, idem_prefix)
        # A declarative trigger's address lives in its spec's operation, not
        # in a `url` param, and its records arrive already extracted by the
        # operation's own `record_path` — so `items_path` is empty for it.
        declarative_type = config.get("declarative_type")
        watermark: str | None = None
        if isinstance(declarative_type, str) and declarative_type:
            body, watermark = await self._declarative_poll(
                inp.workspace_id, declarative_type, trigger
            )
            items_path = ""
        else:
            url = config.get("url")
            if not isinstance(url, str) or not url.strip():
                await runs.record_trigger_state(
                    inp.workspace_id,
                    inp.trigger_id,
                    status="error",
                    error="the trigger has no address configured",
                )
                return []
            body = await self._fetch_poll(inp.workspace_id, url, config.get("credentials") or {})
            items_path = str(config.get("items_path") or "")
        try:
            diff = diff_poll_items(
                body,
                items_path=items_path,
                dedupe_key=str(config.get("dedupe_key") or "id"),
                seen_keys=trigger.seen_keys,
                baselined=bool(trigger.cursor.get("baselined")),
                filter_expr=str(config.get("filter") or ""),
            )
        except FeedTooLargeError as error:
            # Deterministic for this response — retrying cannot shrink the feed,
            # so skip the bounded retries and record the (sanitized) error now.
            # BENIGN: a user's oversized feed is expected fail-soft, not a worker
            # fault — Temporal logs it at DEBUG so it never spams the worker log.
            raise ApplicationError(
                str(error),
                type="PollFetchError",
                non_retryable=True,
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        # The watermark rides in the same durable cursor dict as `baselined`, and
        # is written in the same transaction as the dedupe state — so a poll that
        # fails, or whose state write fails, advances neither.
        next_cursor = (
            {**diff.next_cursor, "newest_seen": watermark}
            if watermark is not None
            else diff.next_cursor
        )
        if not diff.new_items:
            # Baseline (no backfill), unchanged feed, or everything filtered
            # out: advance dedupe state, no run. `filtered` is its own status so
            # "my trigger never fires" is answerable without guessing — the
            # filter said no, the endpoint is fine.
            await runs.record_trigger_state(
                inp.workspace_id,
                inp.trigger_id,
                status="filtered" if diff.filtered_count else "ok",
                cursor=next_cursor,
                seen_keys=diff.next_seen,
                error=diff.filter_error,
                filtered_delta=diff.filtered_count,
            )
            return []

        fire_mode = str(config.get("fire_mode") or "batch")
        specs: list[PolledRunSpec] = []
        for index, batch in enumerate(_poll_batches(diff.new_items, fire_mode)):
            run_id = str(uuid7())
            input_ref = trigger_input_key(inp.workspace_id, run_id)
            # Persist the items BEFORE the admission tx: a crash here leaves a
            # harmless orphan object, and the engine reads them back at this key.
            await self._store().put_json(
                input_ref,
                {"main": [{"json": item, "binary": None} for item in batch]},
            )
            specs.append(
                PolledRunSpec(
                    run_id=run_id, idempotency_key=f"{idem_prefix}{index}", input_ref=input_ref
                )
            )

        created = await runs.create_polled_run(
            inp.workspace_id,
            inp.flow_id,
            inp.trigger_id,
            specs=specs,
            cursor=next_cursor,
            seen_keys=diff.next_seen,
            sample={"item": diff.new_items[0]},
            # A fire that creates runs can still have filtered items —
            # and when the filter is *broken* it fails open, so this path (not
            # the no-new-items one) is where its error must land or a malformed
            # filter would never surface on the health row.
            error=diff.filter_error,
            filtered_delta=diff.filtered_count,
        )
        if created is None:
            # Admission skipped (inactive flow / budget / quota): the cursor did
            # not advance, so the next fire re-persists fresh objects under new
            # run ids — delete these so repeated skips never accumulate orphans.
            for spec in specs:
                with contextlib.suppress(Exception):
                    await self._store().delete_prefix(spec.input_ref)
            return []
        return created

    async def _records_poll(
        self, inp: PollFireInput, trigger: "PolledTrigger", idem_prefix: str
    ) -> list[TriggeredRun]:
        """One check of a record trigger.

        The shipped poll's shape, with the trigger node doing the reading: it
        says which records are new, then takes each for the run that will work
        on it — the run id is minted first so the claim can name it — and only
        then are the runs admitted. A run refused admission hands its records
        straight back, and the dedupe state does not advance for them, so the
        next check offers them again. Failures land on the trigger's health row
        through the same BENIGN `PollFetchError` as any other poll.
        """
        assert self._ctx.runs is not None  # checked by the caller
        runs = self._ctx.runs
        config = trigger.config
        impl: Any = self._ctx.registry.nodes().get(_RECORDS_TRIGGER)
        if impl is None:
            raise ApplicationError(
                "this trigger's node is not installed on this worker",
                type="PollFetchError",
                non_retryable=True,
                category=ApplicationErrorCategory.BENIGN,
            )
        node = NodeInstance(
            id=str(config.get("node_id") or "trigger"),
            type=_RECORDS_TRIGGER,
            position=(0.0, 0.0),
            # Every param the node declared, which the trigger row snapshots.
            params={
                key: value
                for key, value in config.items()
                if key not in {"node_id", "credentials", "records_trigger"}
                and not key.startswith("_")
            },
            credentials={str(k): str(v) for k, v in (config.get("credentials") or {}).items()},
        )

        def context(run_id: str) -> _NodeExecutionContext:
            return _NodeExecutionContext(
                run=RunInput(
                    run_id=run_id,
                    flow_id=inp.flow_id,
                    flow_version=1,
                    workspace_id=inp.workspace_id,
                ),
                node=node,
                inputs={"main": []},
                node_items={},
                store=WorkspaceObjectStore(self._store(), inp.workspace_id),
                credential_provider=self._credential_provider(),
                egress_block_private=self._ctx.settings.egress_block_private,
                record_sources=self._ctx.registry.record_sources(),
                public_url=self._ctx.settings.public_url,
            )

        try:
            check = await impl.check(
                context(f"check-{inp.trigger_id}"),
                seen=trigger.seen_keys,
                baselined=bool(trigger.cursor.get("baselined")),
            )
            fire_mode = str(config.get("fire_mode") or "per_item")
            groups = (
                [[record] for record in check.new]
                if fire_mode == "per_item"
                else ([check.new] if check.new else [])
            )
            specs: list[PolledRunSpec] = []
            started: list[str] = []
            sample: dict[str, Any] | None = None
            for index, group in enumerate(groups):
                run_id = str(uuid7())
                held = await impl.claim(context(run_id), group)
                if not held:
                    continue  # another run took them first
                items = [
                    {"json": {**r.fields, "_record": r.ref.model_dump(mode="json")}} for r in held
                ]
                sample = sample or {"item": items[0]["json"]}
                input_ref = trigger_input_key(inp.workspace_id, run_id)
                await self._store().put_json(
                    input_ref, {"main": [{**item, "binary": None} for item in items]}
                )
                specs.append(
                    PolledRunSpec(
                        run_id=run_id,
                        idempotency_key=f"{idem_prefix}{index}",
                        input_ref=input_ref,
                    )
                )
                started.extend(impl.record_key(r) for r in held)
        except (StepExecutionError, NodeConfigurationError) as error:
            # The source's own plain refusal ("Share it with … as an Editor") —
            # written for the person who owns the flow, so it is the message.
            raise ApplicationError(
                str(error).removeprefix("Records: "),
                type="PollFetchError",
                non_retryable=True,
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except Exception as error:
            raise ApplicationError(
                "the list could not be read",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        next_cursor = {**trigger.cursor, "baselined": True}
        seen = list(dict.fromkeys([*check.seen, *started]))
        if not specs:
            await runs.record_trigger_state(
                inp.workspace_id,
                inp.trigger_id,
                status="ok",
                cursor=next_cursor,
                seen_keys=seen,
            )
            return []
        created = await runs.create_polled_run(
            inp.workspace_id,
            inp.flow_id,
            inp.trigger_id,
            specs=specs,
            cursor=next_cursor,
            seen_keys=seen,
            sample=sample,
        )
        if created is None:
            # Not admitted: give the records back and forget the objects, so
            # the next check finds them free and offers them again.
            for spec in specs:
                with contextlib.suppress(Exception):
                    await impl.release_claims(context(spec.run_id), outcome="not_started")
                with contextlib.suppress(Exception):
                    await self._store().delete_prefix(spec.input_ref)
            return []
        return created

    @activity.defn
    @run_error_boundary
    async def sample_poll(self, inp: PollSampleInput) -> PollSampleOutcome:
        """Fetch a polling trigger's source once, for the
        author, on the draft. The fetch is a live fire's — `_fetch_poll` or
        `_declarative_poll`, SafeHttpClient, the trigger's own credentials —
        and the item selection and filter are `polling.sample_poll_items`, the
        same ones a fire applies. What a fire does *after* that is all left
        out: no `trigger_state` read or write, no dedupe, no run. So a sample
        never moves a live trigger's cursor, and an item seen in a sample
        still fires once it is new to the live trigger.

        A fetch failure comes back as `error` (the sanitized message a fire
        would record), not as an exception: it is the answer to "what does my
        endpoint return", and the editor shows it as one."""
        config = inp.config
        declarative_type = config.get("declarative_type")
        try:
            if isinstance(declarative_type, str) and declarative_type:
                # No cursor: a sample asks for the feed as a first poll would.
                trigger = PolledTrigger(config=config, enabled=True, cursor={}, seen_keys=[])
                body, _ = await self._declarative_poll(inp.workspace_id, declarative_type, trigger)
                items_path = ""
            else:
                url = config.get("url")
                if not isinstance(url, str) or not url.strip():
                    return PollSampleOutcome(error="the trigger has no address configured")
                body = await self._fetch_poll(
                    inp.workspace_id, url, config.get("credentials") or {}
                )
                items_path = str(config.get("items_path") or "")
            sample = sample_poll_items(
                body, items_path=items_path, filter_expr=str(config.get("filter") or "")
            )
        except ApplicationError as error:
            if error.type != "PollFetchError":
                raise
            return PollSampleOutcome(error=str(error.message))
        except Exception:
            # An items path that does not resolve against this body, say. Said
            # without the body or the URL, like every poll error.
            return PollSampleOutcome(error="the response could not be read as items")
        fire_mode = str(config.get("fire_mode") or "batch")
        return PollSampleOutcome(
            items=sample.items,
            run_items=sample.items[:1] if fire_mode == "per_item" else sample.items,
            total=sample.total,
            filtered_count=sample.filtered_count,
            filter_error=sample.filter_error,
        )

    async def _declarative_poll(
        self, workspace_id: str, node_type: str, trigger: "PolledTrigger"
    ) -> tuple[Any, str | None]:
        """One poll of a declarative trigger: its records, and the watermark.

        The failure envelope is the shipped poll's, deliberately — a vendor being
        unreachable is an expected fail-soft outcome recorded on the trigger's
        health row, not a worker fault, and a declarative trigger that
        reported failures differently would need its own runbook. So the same
        BENIGN `PollFetchError` comes out, with the same sanitized message: no
        URL, no secret, nothing that could leak into `trigger_state`.
        """
        if self._ctx.declarative_nodes is None:
            raise ApplicationError(
                "this worker cannot run declarative triggers", non_retryable=True
            )
        config = trigger.config
        params = {
            key: value
            for key, value in config.items()
            if key not in _POLL_CONFIG_KEYS and not key.startswith("_")
        }
        credential: dict[str, str] | None = None
        provider = self._credential_provider()
        refs = config.get("credentials") or {}
        if isinstance(refs, dict) and refs and provider is not None:
            credential_id = next(iter(refs.values()), None)
            if credential_id:
                credential = await provider.get(workspace_id, str(credential_id))
        client = SafeHttpClient(
            block_private=self._ctx.settings.egress_block_private,
            max_response_bytes=self._ctx.settings.max_poll_response_bytes,
        )
        try:
            return await self._ctx.declarative_nodes.run_trigger_poll(
                workspace_id,
                node_type,
                params=params,
                credential=credential,
                watermark=(
                    str(trigger.cursor.get("newest_seen"))
                    if trigger.cursor.get("newest_seen")
                    else None
                ),
                http=client,
            )
        except KeyError as error:
            # The spec was deleted (or renamed) out from under a live trigger.
            # Non-retryable: no amount of waiting brings it back, and the health
            # row is where the operator should read about it.
            raise ApplicationError(
                "this trigger's extension is no longer installed",
                type="PollFetchError",
                non_retryable=True,
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except ResponseTooLargeError as error:
            raise ApplicationError(
                "the endpoint returned too much data",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except Exception as error:
            raise ApplicationError(
                "the endpoint could not be reached",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        finally:
            await client.aclose()

    async def _fetch_poll(
        self, workspace_id: str, url: str, credential_refs: dict[str, Any]
    ) -> Any:
        """GET the endpoint through SafeHttpClient (SSRF/egress by construction,
        size-capped) with optional auth decrypted in this worker. Failures
        raise a *sanitized* ApplicationError (no URL/secret) for the bounded
        retry + fail-soft path."""
        headers = await self._poll_auth_headers(workspace_id, credential_refs)
        client = SafeHttpClient(
            block_private=self._ctx.settings.egress_block_private,
            max_response_bytes=self._ctx.settings.max_poll_response_bytes,
        )
        # BENIGN category: a user's endpoint being unreachable / oversized / 4xx
        # is an expected fail-soft outcome recorded on the trigger's health
        # row — not a worker fault. Temporal then logs the activity failure at
        # DEBUG instead of WARNING, so one broken user URL can't flood the worker
        # log with a traceback on every poll (retry behaviour is unchanged).
        try:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            return response.json()
        except ResponseTooLargeError as error:
            raise ApplicationError(
                "the endpoint returned too much data",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except httpx.HTTPStatusError as error:
            raise ApplicationError(
                f"the endpoint returned HTTP {error.response.status_code}",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        except (httpx.HTTPError, ValueError) as error:
            # ValueError covers EgressPolicyError + JSON decode; the message stays
            # generic so no URL or secret leaks into trigger_state.
            raise ApplicationError(
                "the endpoint could not be reached",
                type="PollFetchError",
                category=ApplicationErrorCategory.BENIGN,
            ) from error
        finally:
            await client.aclose()

    async def _poll_auth_headers(
        self, workspace_id: str, credential_refs: dict[str, Any]
    ) -> dict[str, str]:
        """Resolve at most one bound HTTP credential (decrypted in-worker)
        into request headers — bearer > basic > api_key. No binding = no auth;
        a bound credential with no usable secret (e.g. an empty token) also
        sends none, matching `credential_auth_headers` everywhere else."""
        provider = self._credential_provider()
        if not credential_refs or provider is None:
            return {}
        for type_ in ("bearer", "basic_auth", "api_key"):
            credential_id = credential_refs.get(type_)
            if not credential_id:
                continue
            data = await provider.get(workspace_id, str(credential_id))
            return credential_auth_headers(type_, data)
        return {}

    @activity.defn
    @run_error_boundary
    async def record_poll_error(self, inp: RecordPollErrorInput) -> None:
        """Fail-soft: persist the workflow's sanitized poll error on
        `trigger_state` after the fetch retries are exhausted."""
        if self._ctx.runs is None:
            return
        await self._ctx.runs.record_trigger_state(
            inp.fire.workspace_id, inp.fire.trigger_id, status="error", error=inp.message
        )
