"""The worker's side of the Toolbox agent: `ToolboxAgent` over HTTP."""

from __future__ import annotations

import httpx
from tamtree_kernel.toolbox import ToolboxRunRequest, result_from_dict
from tamtree_plugin_sdk.context import NodeConfigurationError, StepExecutionError
from tamtree_plugin_sdk.toolbox import ToolboxResult

#: Beyond the step's own time limit: pulling an image on first use, and
#: starting and removing the step's containers.
_OVERHEAD_S = 120.0


class HttpToolboxAgent:
    def __init__(self, url: str, *, token: str | None = None) -> None:
        self._url = url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}

    async def run(self, request: ToolboxRunRequest) -> ToolboxResult:
        timeout = httpx.Timeout(request.timeout_s + _OVERHEAD_S, connect=10.0)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f"{self._url}/v1/runs", json=request.to_dict(), headers=self._headers
                )
        except httpx.HTTPError as error:
            # Retryable: the agent restarting is the common cause.
            raise StepExecutionError(
                f"The Toolbox runtime could not be reached: {error}"
            ) from error
        if response.status_code == 200:
            return result_from_dict(response.json())
        try:
            detail = str(response.json().get("error") or "")
        except ValueError:
            detail = response.text[:300]
        if response.status_code == 422:
            # The agent refused the request itself; a retry would be refused too.
            raise NodeConfigurationError(f"The Toolbox runtime refused this step: {detail}")
        if response.status_code == 401:
            raise RuntimeError(
                "the Toolbox agent refused this worker's token (TAMTREE_TOOLBOX_TOKEN)"
            )
        raise StepExecutionError(f"The Toolbox runtime could not run this step: {detail}")
