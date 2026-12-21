"""`PgSkillScanGateway`: the server side of `SkillScanWorkflow`.

Upgrades the interim synchronous scan. The engine holds only the Temporal
envelope; the scan itself lives here so the engine imports neither the scan
code nor the guardrail detectors (rule 4). One pass folds three checks
over the SKILL.md version:

- the secret/entropy + size heuristics of `tamtree_ai.skills.scan` (already run
  inline on create/edit — reused verbatim, never duplicated), and
- the `injection` guardrail detector (resolved through the plugin
  registry, same as the eval judges) over the skill body — a strong
  injection/jailbreak signal quarantines the version.

The verdict write, the agent detach, and the audit row all commit in one
RLS-scoped transaction. On a clean/pending → quarantined flip the version is
detached from every agent (`agent_skills`) and one `audit_log` row is written
(`skill.quarantined`); a re-scan that finds it already quarantined is a no-op.

Fail-closed: `mark_failed` (the workflow's error path) leaves the version
`pending` — still non-attachable per `attach_checks` — never `clean`, and it
never un-quarantines a version.
"""

import json
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_ai.skills.scan import ScanFinding, scan_skill_markdown
from tamtree_engine import SkillScanResult
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.extensions import GuardrailContext

from tamtree_server.db.tenant import set_tenant

__all__ = ["PgSkillScanGateway"]

# The registry name of the inline injection heuristics detector.
_INJECTION_DETECTOR = "injection"

# Verdicts that become an advisory `injection_suspect` finding: the
# detector said something explicit, short of a block. `allow` is not here even
# when it carries a weak-signal detail — see `_injection_findings`. `flag` is
# listed for forward compatibility: it is in the *rule* vocabulary
# (`tamtree_kernel.guardrails`) but not yet in `DetectorVerdict.action`, and the
# plan that specified this tier named it, so the day it is a verdict it lands
# where it was meant to.
_ADVISORY_VERDICT_ACTIONS: frozenset[str] = frozenset(
    {"flag", "redact", "regenerate", "escalate_to_human"}
)


class PgSkillScanGateway:
    """`SkillScanGateway` over Postgres, run by the tamtree-system worker."""

    def __init__(self, engine: AsyncEngine, *, registry: PluginRegistry) -> None:
        self._engine = engine
        self._registry = registry

    @staticmethod
    async def _begin(conn: AsyncConnection, workspace_id: str) -> None:
        await set_tenant(conn, workspace_id)

    async def _injection_findings(self, workspace_id: str, body: str) -> list[ScanFinding]:
        """Run the `injection` detector over the skill body. A terminal (block)
        verdict — a strong jailbreak phrasing or an encoded blob — is a finding;
        weak allow+detail signals are common in benign prose and are ignored so
        they never quarantine a legitimate module. No detector installed (kernel
        rule) leaves this a no-op, exactly like an unconfigured runner.

        One advisory step sits in the middle: an explicit non-`allow`
        verdict that is short of a block becomes a `warn` finding. It still
        quarantines nothing — the point is that the detector had *something* to
        say and the author should see it. The weak `allow`+detail signals stay
        ignored exactly as before: they fire on ordinary prose, and a caution on
        half the corpus teaches people to ignore the panel.

        The in-tree heuristics detector only ever answers `block` or `allow`, so
        today this branch belongs to plugin detectors registered under the same
        name — which is the point of resolving the detector through the registry
        rather than importing it."""
        detector = self._registry.guardrails().get(_INJECTION_DETECTOR)
        if detector is None:
            return []
        # The heuristics detector only passes on the inbound direction.
        verdict = await detector.check(
            body, GuardrailContext(workspace_id=workspace_id, direction="in")
        )
        if verdict.action == "block":
            detail = verdict.detail or "input matches a prompt-injection heuristic"
            return [ScanFinding(rule="injection", detail=detail)]
        if verdict.action in _ADVISORY_VERDICT_ACTIONS:
            detail = verdict.detail or "some wording here resembles a prompt-injection pattern"
            return [ScanFinding(rule="injection_suspect", severity="warn", detail=detail)]
        return []

    async def scan(self, workspace_id: str, skill_version_id: str) -> SkillScanResult:
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT content_md, scan_status::text AS scan_status"
                        " FROM skill_versions WHERE id = :id"
                    ),
                    {"id": skill_version_id},
                )
            ).first()
            if row is None:
                return SkillScanResult(skill_version_id=skill_version_id, skipped=True)

            content_md = str(row.content_md or "")
            previous = str(row.scan_status)
            # Reuse the interim scan (secret/entropy + size) and fold in the
            # injection heuristic; both are bounded local work, safe to await
            # inside the transaction (no second connection is touched).
            base = scan_skill_markdown(content_md)
            findings = list(base.findings)
            findings.extend(await self._injection_findings(workspace_id, content_md))
            # The verdict is `block` findings alone. Advisory findings
            # are stored and rendered, but a version that only carries them is
            # clean and attaches normally.
            blocked = any(finding.severity == "block" for finding in findings)
            status: Literal["clean", "quarantined"] = "quarantined" if blocked else "clean"
            findings_json = json.dumps([finding.model_dump() for finding in findings])

            await conn.execute(
                text(
                    "UPDATE skill_versions"
                    " SET scan_status = :status, scan_findings = CAST(:findings AS jsonb)"
                    " WHERE id = :id"
                ),
                {"status": status, "findings": findings_json, "id": skill_version_id},
            )

            detached = 0
            quarantined = status == "quarantined" and previous in ("pending", "clean")
            if quarantined:
                detach = await conn.execute(
                    text("DELETE FROM agent_skills WHERE skill_version_id = :id RETURNING id"),
                    {"id": skill_version_id},
                )
                detached = len(detach.all())
                await conn.execute(
                    text(
                        "INSERT INTO audit_log (workspace_id, actor_role, action,"
                        " target_type, target_id, outcome, metadata)"
                        " VALUES (:ws, 'system', 'skill.quarantined', 'skill', :target,"
                        " 'success', CAST(:metadata AS jsonb))"
                    ),
                    {
                        "ws": workspace_id,
                        "target": skill_version_id,
                        "metadata": json.dumps(
                            {
                                "detached_agents": detached,
                                # The reasons, not the commentary: an audit row
                                # for a quarantine names the findings that
                                # caused it, never the advisory ones.
                                "findings": [
                                    finding.rule
                                    for finding in findings
                                    if finding.severity == "block"
                                ],
                                "previous_status": previous,
                            }
                        ),
                    },
                )

        return SkillScanResult(
            skill_version_id=skill_version_id,
            status=status,
            quarantined=quarantined,
            detached=detached,
            findings=len(findings),
        )

    async def mark_failed(self, workspace_id: str, skill_version_id: str, *, error: str) -> None:
        """Fail-closed: leave the version `pending` so an unscannable version is
        never treated as clean. A version already `quarantined` stays that way —
        an error must never relax a verdict."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            await conn.execute(
                text(
                    "UPDATE skill_versions SET scan_status = 'pending'"
                    " WHERE id = :id AND scan_status <> 'quarantined'"
                ),
                {"id": skill_version_id},
            )
