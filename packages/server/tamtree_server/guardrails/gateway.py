"""`GuardrailGateway` backed by Postgres — the one server object
both guardrail tiers and the crew middleware share: workspace rule overrides
(`guardrails` merged with `agent_guardrails`), the LLM judge bound to the
workspace's `guardrail_model_profile` setting, the append-only
`guardrail_events` writer, and the async-tier context loaders (kb chunk
texts, policy documents).

Every statement runs inside a transaction carrying `app.workspace_id`
(RLS); the worker roles hold SELECT on the config tables and INSERT
on `guardrail_events` (0022) — plus UPDATE on `runs` since 0002, which is what
lets the same write roll the verdict onto `runs.trust_status` without
a second connection. The judge lazily imports the LiteLLM router
glue from `tamtree_ai.providers.models` — pipeline-only workers that never hit a judge
detector never load it.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine.models import GuardrailDriftTarget
from tamtree_kernel.guardrails import GuardrailEventRecord, GuardrailRule

from tamtree_server.db.tenant import set_tenant
from tamtree_server.guardrails.seeding import seed_guardrail_case
from tamtree_server.guardrails.trust import TRUST_STATUS_LADDER, trust_status_for_action
from tamtree_server.models.usage_ledger import NS_GUARDRAIL, node_id, record_usage
from tamtree_server.platform import telemetry

logger = logging.getLogger("tamtree.guardrails")

__all__ = [
    "DEFAULT_DRIFT_FACTOR",
    "DEFAULT_DRIFT_MIN_EVENTS",
    "DEFAULT_DRIFT_WINDOW_DAYS",
    "DRIFT_FACTOR_SETTING",
    "DRIFT_MIN_EVENTS_SETTING",
    "DRIFT_WINDOW_SETTING",
    "MAX_DRIFT_WINDOW_DAYS",
    "PgGuardrailGateway",
]

_JUDGE_SETTING = "guardrail_model_profile"

# Drift thresholds, per workspace, written by the
# `/api/guardrails/drift-config` endpoints (the online-config shape).
DRIFT_WINDOW_SETTING = "guardrail_drift_window_days"
DRIFT_FACTOR_SETTING = "guardrail_drift_factor"
DRIFT_MIN_EVENTS_SETTING = "guardrail_drift_min_events"

DEFAULT_DRIFT_WINDOW_DAYS = 7
DEFAULT_DRIFT_FACTOR = 2.0
DEFAULT_DRIFT_MIN_EVENTS = 10
# The tick reads two windows, so the widest configurable window bounds how far
# back any workspace's pass can reach.
MAX_DRIFT_WINDOW_DAYS = 30

_DRIFT_WINDOW_SETTING = DRIFT_WINDOW_SETTING
_DRIFT_FACTOR_SETTING = DRIFT_FACTOR_SETTING
_DRIFT_MIN_EVENTS_SETTING = DRIFT_MIN_EVENTS_SETTING

# The feed's own definition of a firing (`guardrails_api._SIGNIFICANT`):
# an action was applied, or the detector errored (fail-open leaves 'allow').
# Duplicated rather than imported — `guardrails_api` is the API layer and the
# gateway is reached from the worker, which never loads it.
_SIGNIFICANT = "(action <> 'allow' OR detector_error)"


def _drift_verdict(row: Any, target: GuardrailDriftTarget) -> tuple[float, float, bool]:
    """`(rate, baseline_rate, tripped)` for one (detector, flow, version).

    Rates are firings per run. The guards, in the order they matter:

    - **no baseline runs** → nothing to compare against. A flow version that
      did not exist a window ago cannot have *drifted*; calling its first busy
      week a regression would make every new version alert.
    - **below the event floor** → a rate over three firings is noise, and the
      floor is what keeps a quiet flow from alerting on a rounding error.
    - **no current runs** → the version stopped running; a rate of x/0 is not a
      rate. (Firings without runs in the window can happen — an async verdict
      lands after the run row's window — so this is a real case, not a
      theoretical one.)
    - **baseline rate of zero** → a check that never fired here now fires often
      enough to clear the floor. No factor can be computed from zero, and this
      is the clearest drift there is, so it trips.
    """
    events, runs = int(row.events), int(row.runs)
    base_events, base_runs = int(row.base_events), int(row.base_runs)
    rate = events / runs if runs else 0.0
    baseline = base_events / base_runs if base_runs else 0.0
    if not base_runs or events < target.min_events or not runs:
        return rate, baseline, False
    if baseline == 0.0:
        return rate, baseline, True
    return rate, baseline, rate > baseline * target.factor


class PgGuardrailGateway:
    def __init__(
        self, engine: AsyncEngine, *, models: Any = None, object_store: Any = None
    ) -> None:
        # `models` is the boot-time ModelResolver (decrypts profile keys);
        # None disables the judge (local detectors still run). `object_store`
        # is the eval seeding, which reads the caught run's payloads;
        # None disables seeding the same way — the verdict is still recorded.
        self._engine = engine
        self._models = models
        self._object_store = object_store

    @staticmethod
    async def _begin(conn: AsyncConnection, workspace_id: str) -> None:
        await set_tenant(conn, workspace_id)

    @staticmethod
    def _rule(row: Any) -> GuardrailRule:
        config = row.config
        if isinstance(config, str):
            config = json.loads(config)
        return GuardrailRule(
            detector=row.detector,
            enabled=row.enabled,
            action=row.action,
            fail_closed=row.fail_closed,
            tier_override=row.tier_override,
            config=config if isinstance(config, dict) else {},
        )

    async def rules(
        self, workspace_id: str, *, agent_version_id: str | None = None
    ) -> list[GuardrailRule]:
        """Workspace override rows, with the agent version's rows (when
        given) winning per detector — "workspace defaults, overridable
        per agent". One carve-out: while the workspace has a mandatory
        policy, no override at any scope may disable `policy_compliance` or
        soften its action away from the verdict's own block."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            merged: dict[str, GuardrailRule] = {}
            rows = await conn.execute(
                text(
                    "SELECT detector, enabled, action, fail_closed, tier_override, config"
                    " FROM guardrails WHERE workspace_id = :workspace_id"
                ),
                {"workspace_id": workspace_id},
            )
            for row in rows:
                merged[row.detector] = self._rule(row)
            if agent_version_id is not None:
                rows = await conn.execute(
                    text(
                        "SELECT detector, enabled, action, fail_closed, tier_override, config"
                        " FROM agent_guardrails WHERE agent_version_id = :agent_version_id"
                    ),
                    {"agent_version_id": agent_version_id},
                )
                for row in rows:
                    merged[row.detector] = self._rule(row)
            has_mandatory = (
                await conn.execute(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM policies"
                        " WHERE workspace_id = :workspace_id AND enforcement = 'mandatory'"
                        # A switched-off policy is not being enforced, so it
                        # cannot be the reason `policy_compliance` is pinned on.
                        " AND enabled)"
                    ),
                    {"workspace_id": workspace_id},
                )
            ).scalar_one()
        if has_mandatory:
            prior = merged.get("policy_compliance")
            merged["policy_compliance"] = GuardrailRule(
                detector="policy_compliance",
                enabled=True,
                action=None,  # the detector's own verdict blocks on mandatory
                fail_closed=prior.fail_closed if prior is not None else False,
                tier_override=prior.tier_override if prior is not None else None,
                config=prior.config if prior is not None else {},
            )
        return list(merged.values())

    async def judge(
        self, workspace_id: str, *, run_id: str | None = None, step_id: str | None = None
    ) -> Callable[[str, str], Awaitable[str]] | None:
        """One async `(system, user) -> completion_text` bound to the
        workspace's judge profile, or None when the setting is unset or the
        profile no longer resolves (judge detectors then fail open).

        `run_id`/`step_id` are the ledger's attribution and are optional
        because two of the four callers are API previews with no run behind
        them. A judge call costs real money on **every** run that has one
        configured, and until none of it was recorded anywhere."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT settings->>:key AS profile_name"
                        " FROM workspaces WHERE id = :workspace_id"
                    ),
                    {"key": _JUDGE_SETTING, "workspace_id": workspace_id},
                )
            ).first()
        profile_name = row.profile_name if row is not None else None
        if not profile_name or self._models is None:
            return None
        raw = await self._models.resolve_profile(workspace_id, str(profile_name))
        if raw is None:
            return None

        # Per-closure call counter, so N judge calls in one step ledger as N
        # rows instead of colliding on one `node_id` and silently dropping all
        # but the first. It is stable across an at-least-once retry because the
        # retry re-runs the same detectors in the same order.
        calls = 0

        async def _complete(system: str, user: str) -> str:
            # Lazy: litellm loads only when a judge detector actually runs.
            from tamtree_ai.providers.models import (
                ModelProfile,
                billed_cost_of_response,
                build_router,
            )

            nonlocal calls
            calls += 1
            profile = ModelProfile.model_validate(raw)
            router = build_router([profile])
            response = await router.acompletion(
                model=profile.name,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            )
            usage = getattr(response, "usage", None)
            await record_usage(
                self._engine,
                workspace_id=workspace_id,
                run_id=run_id,
                node_id=node_id(NS_GUARDRAIL, step_id or "preview", str(calls)),
                provider=profile.provider,
                model=profile.model,
                tokens_in=int(getattr(usage, "prompt_tokens", 0) or 0),
                tokens_out=int(getattr(usage, "completion_tokens", 0) or 0),
                # The provider's own figure, off the same response the
                # token counts came from. `record_usage` still walks the same
                # ladder the engine does when there is no figure to pass — this
                # only stops the row estimating spend the provider has already
                # priced. Guardrails fire on every run, so this line was the
                # largest unpriced item in the product until it ledgered at
                # all, and the largest *estimated* one until now.
                cost_usd=billed_cost_of_response(response),
            )
            return str(response.choices[0].message.content or "")

        return _complete

    async def record_event(self, record: GuardrailEventRecord) -> None:
        async with self._engine.begin() as conn:
            await self._begin(conn, record.workspace_id)
            # `RETURNING id` because the row is the only stable identity
            # a decision has — the record carries no sequence, and its shape
            # repeats when one detector fires twice in a step. The id keys the
            # verdict's span, so a re-export lands on the same span rather than
            # showing the decision twice.
            event_id = (
                await conn.execute(
                    text(
                        # `flow_id`/`flow_version` ride the same
                        # statement — `model_dump()` already carries them, so
                        # attribution costs a column list, not a round trip.
                        "INSERT INTO guardrail_events"
                        " (workspace_id, run_id, step_id, flow_id, flow_version, detector,"
                        "  direction, tier, action, detail, confidence, detector_error)"
                        " VALUES (:workspace_id, :run_id, :step_id, :flow_id, :flow_version,"
                        "  :detector, :direction, :tier, :action, :detail, :confidence,"
                        "  :detector_error)"
                        " RETURNING id"
                    ),
                    record.model_dump(),
                )
            ).scalar_one()
            await self._raise_trust_status(conn, record)
        await self._maybe_seed_eval_case(record)
        # Both tiers land here, so this is the one place the trust
        # layer becomes visible to Prometheus and to exported traces. After the
        # commit and fail-soft on the telemetry side — observability never fails
        # a guardrail write, and never blocks the check that produced it.
        telemetry.record_guardrail_event(record, event_id=str(event_id))

    async def _maybe_seed_eval_case(self, record: GuardrailEventRecord) -> None:
        """When the workspace has opted this detector in, turn the
        catch into an eval case.

        Its own transaction, after the event's has committed, and fail-soft: a
        seeding problem must never fail the guardrail write, and a case that
        does not get created is recoverable by hand from the feed. That is the
        same posture as the telemetry call below, for the same reason — the
        decision itself is what the tier owes the run.

        Only significant verdicts seed: an `allow` caught nothing, and a
        detector *error* means the check did not run, so there is nothing for
        a case to assert.
        """
        if not record.run_id or self._object_store is None:
            return
        if record.detector_error or record.action == "allow":
            return
        try:
            async with self._engine.begin() as conn:
                await self._begin(conn, record.workspace_id)
                opted_in = (
                    await conn.execute(
                        text(
                            "SELECT auto_seed FROM guardrails"
                            " WHERE workspace_id = CAST(:ws AS uuid) AND detector = :detector"
                        ),
                        {"ws": record.workspace_id, "detector": record.detector},
                    )
                ).scalar_one_or_none()
                if not opted_in:
                    return
                await seed_guardrail_case(
                    conn,
                    self._object_store,
                    workspace_id=record.workspace_id,
                    run_id=record.run_id,
                    step_id=record.step_id,
                    detector=record.detector,
                    action=record.action,
                )
        except Exception:  # pragma: no cover - defensive
            logger.warning("guardrail eval-case seeding failed", exc_info=True)

    @staticmethod
    async def _raise_trust_status(conn: AsyncConnection, record: GuardrailEventRecord) -> None:
        """Roll this decision onto `runs.trust_status`, worst wins.

        In the same transaction as the INSERT — the rollup and the log entry
        are one fact, and a crash between them would leave a run whose status
        disagrees with its own decision log.

        One statement, and the comparison is in the `WHERE`: `array_position`
        over the ladder means the update simply does not match when the run is
        already at or above this rung, so concurrent tiers cannot lose a
        verdict to a read-then-write race (the row lock serialises them and the
        loser re-evaluates against the committed value).

        A detector error raises nothing (`trust_status_for_action` returns None
        for `allow`), and a decision with no run has no run to roll up. The
        update deliberately does **not** exclude terminal runs: the async tier
        legitimately escalates a run that already finished, which is precisely
        when an operator most needs the rollup to say so.
        """
        status = trust_status_for_action(record.action)
        if status is None or not record.run_id:
            return
        await conn.execute(
            text(
                "UPDATE runs SET trust_status = :status, updated_at = now()"
                " WHERE id = CAST(:run_id AS uuid)"
                # RLS already fences this, but the predicate is written out:
                # a statement whose tenant scoping lives only in the session
                # changes meaning on a connection that bypasses RLS (a dev box
                # still running as the owner), and this one writes.
                " AND workspace_id = CAST(:workspace_id AS uuid)"
                " AND array_position(CAST(:ladder AS text[]), trust_status)"
                "   < array_position(CAST(:ladder AS text[]), :status)"
            ),
            {
                "status": status,
                "run_id": record.run_id,
                "workspace_id": record.workspace_id,
                "ladder": list(TRUST_STATUS_LADDER),
            },
        )

    async def policy_docs(self, workspace_id: str) -> list[dict[str, Any]]:
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            rows = await conn.execute(
                text(
                    "SELECT p.name, p.enforcement, v.content_md"
                    " FROM policies p"
                    " JOIN policy_versions v ON v.id = p.active_version_id"
                    # Off (0073) means the detector is never handed the text,
                    # so no reply is ever judged against this rule.
                    " WHERE p.workspace_id = :workspace_id AND p.enabled"
                    " ORDER BY p.name"
                ),
                {"workspace_id": workspace_id},
            )
            return [
                {
                    "name": str(row.name),
                    "enforcement": str(row.enforcement),
                    "content": str(row.content_md),
                }
                for row in rows
            ]

    async def drift_targets(self) -> list[GuardrailDriftTarget]:
        """The workspaces worth a drift pass this tick, with their
        thresholds — every workspace that recorded a firing in the two windows
        the comparison spans. A workspace with no guardrail traffic has no rate
        to compare, so it is not visited at all (the same shape as online quality's
        `list_online_targets`, which visits only sampling-enabled workspaces).

        Runs without `app.workspace_id`: this is the one cross-tenant read in
        the guardrail path, and it is the tick asking *which* tenants to visit.
        It reads ids and settings only — never a decision, never a detail — and
        every per-workspace statement after it is RLS-scoped as usual.
        """
        async with self._engine.begin() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT w.id,"
                        " COALESCE((w.settings->>CAST(:window_key AS text))::int, :window)"
                        "   AS window_days,"
                        " COALESCE((w.settings->>CAST(:factor_key AS text))::float, :factor)"
                        "   AS factor,"
                        " COALESCE((w.settings->>CAST(:floor_key AS text))::int, :floor)"
                        "   AS min_events"
                        " FROM workspaces w"
                        " WHERE EXISTS ("
                        "  SELECT 1 FROM guardrail_events e"
                        "  WHERE e.workspace_id = w.id"
                        "   AND e.created_at >= now() - make_interval(days => :span)"
                        "   AND e.flow_id IS NOT NULL)"
                        " ORDER BY w.id"
                    ),
                    {
                        "window_key": _DRIFT_WINDOW_SETTING,
                        "factor_key": _DRIFT_FACTOR_SETTING,
                        "floor_key": _DRIFT_MIN_EVENTS_SETTING,
                        "window": DEFAULT_DRIFT_WINDOW_DAYS,
                        "factor": DEFAULT_DRIFT_FACTOR,
                        "floor": DEFAULT_DRIFT_MIN_EVENTS,
                        # The widest window any workspace can configure — a
                        # narrower per-workspace setting simply sees less.
                        "span": MAX_DRIFT_WINDOW_DAYS * 2,
                    },
                )
            ).all()
        return [
            GuardrailDriftTarget(
                workspace_id=str(row.id),
                window_days=int(row.window_days),
                factor=float(row.factor),
                min_events=int(row.min_events),
            )
            for row in rows
        ]

    async def detect_drift(self, target: GuardrailDriftTarget) -> list[str]:
        """One workspace's drift pass. Returns the alerts that *rose* this tick
        (`"{detector}:{flow_id}:{version}"`), never the ones already alerting.

        The measure is firings per run, per (detector, flow, flow_version): a
        raw count would trip on a busy Monday, and the whole question is
        whether the *proportion* of runs a check acts on has moved. "Firing"
        is the feed's own definition of significant — an action was applied, or
        the detector errored — so the alert and the feed can never disagree
        about what happened.

        Both halves come out of one statement over the 0060 index: the current
        window, and the window of the same length immediately before it. The
        baseline is trailing rather than a fixed reference score (online quality has a
        promotion-gate baseline to compare against; a detector has no such
        thing), which also means an alert resolves itself once the new rate has
        been normal for a full window.
        """
        rising: list[str] = []
        async with self._engine.begin() as conn:
            await self._begin(conn, target.workspace_id)
            rows = (
                await conn.execute(
                    text(
                        "WITH fired AS ("
                        "  SELECT detector, flow_id, flow_version,"
                        "   count(*) FILTER (WHERE created_at >= now()"
                        "     - make_interval(days => :window)) AS events,"
                        "   count(*) FILTER (WHERE created_at < now()"
                        "     - make_interval(days => :window)) AS base_events"
                        "  FROM guardrail_events"
                        "  WHERE workspace_id = CAST(:ws AS uuid)"
                        "   AND created_at >= now() - make_interval(days => :span)"
                        f"   AND {_SIGNIFICANT}"
                        "   AND flow_id IS NOT NULL AND flow_version IS NOT NULL"
                        "  GROUP BY detector, flow_id, flow_version),"
                        " ran AS ("
                        "  SELECT flow_id, flow_version,"
                        "   count(*) FILTER (WHERE created_at >= now()"
                        "     - make_interval(days => :window)) AS runs,"
                        "   count(*) FILTER (WHERE created_at < now()"
                        "     - make_interval(days => :window)) AS base_runs"
                        "  FROM runs"
                        "  WHERE workspace_id = CAST(:ws AS uuid)"
                        "   AND created_at >= now() - make_interval(days => :span)"
                        "  GROUP BY flow_id, flow_version)"
                        " SELECT f.detector, f.flow_id, f.flow_version, f.events, f.base_events,"
                        "  COALESCE(r.runs, 0) AS runs, COALESCE(r.base_runs, 0) AS base_runs,"
                        "  a.active AS already_alerting"
                        " FROM fired f"
                        " LEFT JOIN ran r"
                        "  ON r.flow_id = f.flow_id AND r.flow_version = f.flow_version"
                        " LEFT JOIN guardrail_drift_alerts a"
                        "  ON a.workspace_id = CAST(:ws AS uuid) AND a.detector = f.detector"
                        "   AND a.flow_id = f.flow_id AND a.flow_version = f.flow_version"
                    ),
                    {
                        "ws": target.workspace_id,
                        "window": target.window_days,
                        "span": target.window_days * 2,
                    },
                )
            ).all()
            for row in rows:
                rate, baseline, tripped = _drift_verdict(row, target)
                if tripped:
                    if not row.already_alerting:
                        rising.append(f"{row.detector}:{row.flow_id}:{row.flow_version}")
                    await self._raise_drift_alert(conn, target, row, rate, baseline)
                elif row.already_alerting:
                    await conn.execute(
                        text(
                            "UPDATE guardrail_drift_alerts SET active = false,"
                            " resolved_at = now(), updated_at = now(), rate = :rate,"
                            " baseline_rate = :baseline"
                            " WHERE workspace_id = CAST(:ws AS uuid)"
                            "  AND detector = :detector AND flow_id = :flow_id"
                            "  AND flow_version = :version"
                        ),
                        {
                            "ws": target.workspace_id,
                            "rate": rate,
                            "baseline": baseline,
                            "detector": str(row.detector),
                            "flow_id": str(row.flow_id),
                            "version": int(row.flow_version),
                        },
                    )
        return rising

    @staticmethod
    async def _raise_drift_alert(
        conn: AsyncConnection,
        target: GuardrailDriftTarget,
        row: Any,
        rate: float,
        baseline: float,
    ) -> None:
        """Upsert the alert row, and write the audit entry only on the rising
        edge — an alert that is already active is the same event continuing,
        and re-announcing it every tick is how an alert becomes noise."""
        await conn.execute(
            text(
                "INSERT INTO guardrail_drift_alerts (workspace_id, detector, flow_id,"
                " flow_version, active, rate, baseline_rate, events, runs)"
                " VALUES (CAST(:ws AS uuid),"
                "  :detector, :flow_id, :version, true, :rate, :baseline, :events, :runs)"
                " ON CONFLICT ON CONSTRAINT guardrail_drift_alerts_key DO UPDATE SET"
                "  active = true, rate = EXCLUDED.rate, baseline_rate = EXCLUDED.baseline_rate,"
                "  events = EXCLUDED.events, runs = EXCLUDED.runs, updated_at = now(),"
                # A re-trip starts a new episode: the timestamps describe *this*
                # alert, not the first one this pair ever had.
                "  first_alerted_at = CASE WHEN guardrail_drift_alerts.active"
                "   THEN guardrail_drift_alerts.first_alerted_at ELSE now() END,"
                "  resolved_at = NULL"
            ),
            {
                "ws": target.workspace_id,
                "detector": str(row.detector),
                "flow_id": str(row.flow_id),
                "version": int(row.flow_version),
                "rate": rate,
                "baseline": baseline,
                "events": int(row.events),
                "runs": int(row.runs),
            },
        )
        if row.already_alerting:
            return
        await conn.execute(
            text(
                "INSERT INTO audit_log (workspace_id, actor_role, action, target_type,"
                " target_id, outcome, metadata)"
                " VALUES (CAST(:ws AS uuid),"
                " 'system', 'guardrail.drift_alert', 'flow', :target, 'success',"
                " CAST(:metadata AS jsonb))"
            ),
            {
                "ws": target.workspace_id,
                "target": str(row.flow_id),
                "metadata": json.dumps(
                    {
                        "detector": str(row.detector),
                        "flow_version": int(row.flow_version),
                        "rate": round(rate, 4),
                        "baseline_rate": round(baseline, 4),
                        "factor": target.factor,
                        "events": int(row.events),
                        "runs": int(row.runs),
                    }
                ),
            },
        )
