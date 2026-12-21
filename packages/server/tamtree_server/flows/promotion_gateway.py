"""`PromotionGateway` backed by Postgres — the server-side seam
the `PromotionWorkflow` finalize activity calls.

After each gate's `EvalRunWorkflow` has run, this reads every gate's
`eval_runs` score and, when all pass their thresholds, **activates** the
candidate flow version: it moves `active_version_id`, stamps
`flow_versions.eval_score`, flips the version `pending_gate → published`, and
(for an already-active flow) re-registers the flow's triggers against the new
definition. When any gate fails — fail-closed on a missing/failed/incomplete
eval run — the version is left `blocked` and `active_version_id` is untouched.

Every statement runs under `app.workspace_id` (RLS). The worker role
already owns `flows`/`flow_versions`/`triggers` writes (WRITE_GRANTS),
so no new grants are needed. Trigger re-registration talks to the runs
namespace via the injected `runs_client_factory` (the same lazy-client shape
`EvalActivities` uses); without one the DB activation still lands and only the
narrow "active flow whose trigger nodes changed" case lags until re-activate.
"""

import asyncio
from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import PromotionGateItem, PromotionGateResult, PromotionOutcome
from tamtree_kernel import FlowDefinition
from tamtree_kernel.hooks import PromotionReview
from tamtree_kernel.registry import PluginRegistry
from temporalio.client import Client

from tamtree_server.db.tenant import set_tenant
from tamtree_server.runs.triggers import rearm_published_triggers

__all__ = ["PgPromotionGateway"]

RunsClientFactory = Callable[[], Awaitable[Client]]


class PgPromotionGateway:
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        runs_client_factory: RunsClientFactory | None = None,
        registry: PluginRegistry | None = None,
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._runs_client_factory = runs_client_factory
        self._runs_client: Client | None = None
        self._client_lock = asyncio.Lock()

    @staticmethod
    async def _begin(conn: AsyncConnection, workspace_id: str) -> None:
        await set_tenant(conn, workspace_id)

    async def _client(self) -> Client | None:
        if self._runs_client_factory is None:
            return None
        async with self._client_lock:
            if self._runs_client is None:
                self._runs_client = await self._runs_client_factory()
        return self._runs_client

    async def finalize_promotion(
        self,
        workspace_id: str,
        *,
        flow_id: str,
        version_id: str,
        candidate_version: int,
        gates: list[PromotionGateItem],
    ) -> PromotionOutcome:
        results: list[PromotionGateResult] = []
        scores: list[float] = []
        all_passed = True
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            for gate in gates:
                row = (
                    await conn.execute(
                        text("SELECT status, score FROM eval_runs WHERE id = :id"),
                        {"id": gate.eval_run_id},
                    )
                ).first()
                status = row.status if row is not None else None
                score = float(row.score) if row is not None and row.score is not None else None
                # Fail-closed: only a succeeded run with a score at/above the
                # threshold passes its gate.
                passed = status == "succeeded" and score is not None and score >= gate.threshold
                if not passed:
                    all_passed = False
                if score is not None:
                    scores.append(score)
                results.append(
                    PromotionGateResult(
                        suite_id=gate.suite_id,
                        eval_run_id=gate.eval_run_id,
                        score=score,
                        threshold=gate.threshold,
                        passed=passed,
                    )
                )
            eval_score = min(scores) if scores else None

            held = all_passed and not await self._approved(
                PromotionReview(
                    workspace_id=workspace_id,
                    flow_id=flow_id,
                    version_id=version_id,
                    candidate_version=candidate_version,
                    eval_score=eval_score,
                )
            )
            # Licensing: a held candidate gets no write at all — it stays
            # `pending_gate` and the active version does not move.
            if all_passed and not held:
                await self._activate(
                    conn,
                    workspace_id=workspace_id,
                    flow_id=flow_id,
                    version_id=version_id,
                    eval_score=eval_score,
                )
            elif not all_passed:
                await conn.execute(
                    text(
                        "UPDATE flow_versions SET status = 'blocked', eval_score = :score,"
                        " updated_at = now() WHERE id = :id"
                    ),
                    {"score": eval_score, "id": version_id},
                )
        return PromotionOutcome(
            published=all_passed and not held, eval_score=eval_score, results=results, held=held
        )

    async def _approved(self, review: PromotionReview) -> bool:
        approver = self._registry.promotion_approver() if self._registry is not None else None
        return True if approver is None else await approver.review(review)

    async def _activate(
        self,
        conn: AsyncConnection,
        *,
        workspace_id: str,
        flow_id: str,
        version_id: str,
        eval_score: float | None,
    ) -> None:
        """Publish the candidate: stamp the score, flip it `published`, and
        move `active_version_id`. Idempotent — a replay re-sets the same
        values. An already-active flow re-registers its triggers against the
        newly published definition (unchanged trigger config re-converges to
        the same rows; a run resolves `active_version_id` live regardless), and
        is switched off when that definition has none left."""
        await conn.execute(
            text(
                "UPDATE flow_versions SET status = 'published', eval_score = :score,"
                " updated_at = now() WHERE id = :id"
            ),
            {"score": eval_score, "id": version_id},
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :vid, updated_at = now() WHERE id = :fid"),
            {"vid": version_id, "fid": flow_id},
        )
        flow = (
            await conn.execute(text("SELECT is_active FROM flows WHERE id = :id"), {"id": flow_id})
        ).first()
        if flow is None or not flow.is_active:
            return
        client = await self._client()
        if client is None:
            return
        defrow = (
            await conn.execute(
                text("SELECT definition FROM flow_versions WHERE id = :id"), {"id": version_id}
            )
        ).first()
        if defrow is None:
            return
        definition = FlowDefinition.model_validate(defrow.definition)
        await rearm_published_triggers(
            conn,
            workspace_id=workspace_id,
            flow_id=flow_id,
            definition=definition,
            temporal=client,
        )
