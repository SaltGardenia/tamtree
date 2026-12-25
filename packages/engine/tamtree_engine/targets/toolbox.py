"""Admission for Toolbox steps (capability packs B1): the engine's half of
`ExecutionContext.run_toolbox`.

Everything here happens before any container exists, and every refusal is a
`NodeConfigurationError`: an unregistered image, params its model rejects, an
address no verified Target covers, or an intrusive image pointed at a Target
nobody marked intrusive. Only an admitted step reaches the Toolbox agent, with
the allowed hosts computed here from the covering Targets.

The proxy enforces hosts, not paths: `CONNECT` shows a host and a port and
nothing more. A `url` Target therefore admits its host at the proxy, and the
path rule (`covers`) is enforced here, on the addresses the tool is pointed at.
"""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit

from pydantic import ValidationError
from tamtree_kernel.toolbox import ToolboxAgent, ToolboxRunRequest
from tamtree_plugin_sdk.context import NodeConfigurationError
from tamtree_plugin_sdk.toolbox import AllowedHost, ToolboxImage, ToolboxResult

from tamtree_engine.assets import AssetTxFactory
from tamtree_engine.targets.store import TargetRow, _scope, find_covering_target

#: Requests per second a Target's pacing profile allows. `standard` defers to
#: the image's own ceiling.
PACING_RPS: Mapping[str, float | None] = {"gentle": 2.0, "standard": None}

#: More addresses than this in one step is a list scan, which is a different
#: feature with its own pacing story.
MAX_TARGETS = 50


def allowed_host_of(target: TargetRow) -> AllowedHost:
    if target.kind == "domain":
        return AllowedHost(host=target.value, include_subdomains=target.include_subdomains)
    parts = urlsplit(target.value)
    ports = (80, 443) if parts.port is None else tuple(sorted({80, 443, parts.port}))
    return AllowedHost(host=(parts.hostname or "").lower(), ports=ports)


class ToolboxGateway:
    """Bound per step by the pipeline activity; `run` is what
    `ctx.run_toolbox` calls."""

    def __init__(
        self,
        *,
        images: Mapping[str, ToolboxImage],
        agent: ToolboxAgent | None,
        db: AssetTxFactory | None,
        workspace_id: str,
        run_id: str,
        step_key: str,
    ) -> None:
        self._images = dict(images)
        self._agent = agent
        self._db = db
        self._workspace_id = workspace_id
        self._run_id = run_id
        self._step_key = step_key

    async def run(
        self, image_name: str, params: dict[str, object], targets: list[str]
    ) -> ToolboxResult:
        image = self._images.get(image_name)
        if image is None:
            known = ", ".join(sorted(self._images)) or "none"
            raise NodeConfigurationError(
                f"There is no Toolbox image called {image_name!r} (installed: {known})."
            )
        try:
            image.params_model.model_validate(params)
        except ValidationError as error:
            raise NodeConfigurationError(
                f"The {image_name} settings are not valid: {error.errors()[0]['msg']}."
            ) from error
        addresses = [t.strip() for t in targets if t and t.strip()]
        if image.network == "targets" and not addresses:
            raise NodeConfigurationError(f"{image_name} needs at least one Target to point at.")
        if image.network == "none" and addresses:
            raise NodeConfigurationError(
                f"{image_name} does not use the network; remove the Targets."
            )
        if len(addresses) > MAX_TARGETS:
            raise NodeConfigurationError(
                f"One step can point at {MAX_TARGETS} Targets at most;"
                f" this one names {len(addresses)}."
            )
        covering = await self._admit(image, addresses)
        if self._agent is None:
            raise NodeConfigurationError(
                "The Toolbox runtime is not installed on this deployment, so Run tool steps"
                " cannot run here. An operator turns it on with the `toolbox` service."
            )
        hosts: dict[tuple[str, bool], AllowedHost] = {}
        for target in covering:
            rule = allowed_host_of(target)
            hosts[(rule.host, rule.include_subdomains)] = rule
        rps = image.limits.requests_per_s
        for target in covering:
            profile = PACING_RPS.get(target.pacing)
            if profile is not None:
                rps = min(rps, profile)
        request = ToolboxRunRequest(
            workspace_id=self._workspace_id,
            run_id=self._run_id,
            step_key=self._step_key,
            image=image_name,
            params=dict(params),
            targets=addresses,
            allowed_hosts=list(hosts.values()),
            timeout_s=image.limits.timeout_s,
            requests_per_s=rps,
            concurrency=image.limits.concurrency,
        )
        return await self._agent.run(request)

    async def _admit(self, image: ToolboxImage, addresses: list[str]) -> list[TargetRow]:
        if not addresses:
            return []
        if self._db is None:
            raise NodeConfigurationError(
                "This worker cannot check Targets (no database), so it cannot run Toolbox steps."
            )
        covering: list[TargetRow] = []
        async with self._db() as conn:
            await _scope(conn, self._workspace_id)
            for address in addresses:
                target = await find_covering_target(conn, address)
                if target is None:
                    raise NodeConfigurationError(
                        f"{address} is not covered by a verified Target in this workspace."
                        " Add it on the Targets page and verify it first."
                    )
                if image.intrusive and not target.intrusive:
                    raise NodeConfigurationError(
                        f"{image.name} sends intrusive traffic, and the Target {target.value}"
                        " is not marked intrusive. An admin can allow it on the Targets page."
                    )
                covering.append(target)
        return covering
