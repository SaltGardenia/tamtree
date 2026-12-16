"""`NodeTestKit` — in-process connector contract tests.

Wraps ``FakeExecutionContext`` with request recording, cassette load/replay,
and assertion helpers so a connector contract test is ~10 lines.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Self, override

import httpx

from tamtree_plugin_sdk import Item
from tamtree_plugin_sdk.context import Node
from tamtree_plugin_sdk.functions import FunctionProvider
from tamtree_plugin_sdk.records import RecordSource
from tamtree_plugin_sdk.suspension import (
    PollOutcome,
    ResumeEvent,
    ResumeHandle,
    StepSuspended,
    can_poll,
    can_resume,
)
from tamtree_plugin_sdk.testing.fakes import FakeExecutionContext

__all__ = ["Cassette", "FakeContext", "NodeTestKit", "RecordingTransport"]


@dataclass
class CassetteRequest:
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    json: Any | None = None
    content: str | None = None


@dataclass
class CassetteResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    json: Any | None = None
    text: str | None = None


@dataclass
class CassetteInteraction:
    request: CassetteRequest
    response: CassetteResponse


@dataclass
class Cassette:
    interactions: list[CassetteInteraction]

    @classmethod
    def load(cls, path: Path) -> Cassette:
        raw = json.loads(path.read_text())
        interactions: list[CassetteInteraction] = []
        for entry in raw.get("interactions", []):
            req = entry["request"]
            res = entry["response"]
            interactions.append(
                CassetteInteraction(
                    request=CassetteRequest(
                        method=req["method"],
                        url=req["url"],
                        headers=dict(req.get("headers") or {}),
                        json=req.get("json"),
                        content=req.get("content"),
                    ),
                    response=CassetteResponse(
                        status=res["status"],
                        headers=dict(res.get("headers") or {}),
                        json=res.get("json"),
                        text=res.get("text"),
                    ),
                )
            )
        return cls(interactions=interactions)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)

        def _request_payload(interaction: CassetteInteraction) -> dict[str, Any]:
            req = interaction.request
            payload: dict[str, Any] = {"method": req.method, "url": req.url}
            if req.headers:
                payload["headers"] = req.headers
            if req.json is not None:
                payload["json"] = req.json
            if req.content:
                payload["content"] = req.content
            return payload

        def _response_payload(interaction: CassetteInteraction) -> dict[str, Any]:
            res = interaction.response
            payload: dict[str, Any] = {"status": res.status}
            if res.headers:
                payload["headers"] = res.headers
            if res.json is not None:
                payload["json"] = res.json
            if res.text:
                payload["text"] = res.text
            return payload

        payload = {
            "interactions": [
                {
                    "request": _request_payload(interaction),
                    "response": _response_payload(interaction),
                }
                for interaction in self.interactions
            ]
        }
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")

    def to_responses(self) -> list[httpx.Response]:
        responses: list[httpx.Response] = []
        for interaction in self.interactions:
            res = interaction.response
            headers = dict(res.headers)
            if res.json is not None:
                responses.append(httpx.Response(res.status, json=res.json, headers=headers))
            elif res.text is not None:
                responses.append(httpx.Response(res.status, text=res.text, headers=headers))
            else:
                responses.append(httpx.Response(res.status, headers=headers))
        return responses


class RecordingTransport:
    """In-process ``httpx.MockTransport`` that records every request."""

    def __init__(self, responses: list[httpx.Response]) -> None:
        self._responses = list(responses)
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        index = len(self.requests) - 1
        if index >= len(self._responses):
            raise AssertionError(
                f"no mocked response for request {index + 1}: {request.method} {request.url}"
            )
        return self._responses[index]

    def as_transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


class FakeContext(FakeExecutionContext):
    """``ExecutionContext`` fake with injectable in-process HTTP transport."""

    def __init__(self, *, transport: RecordingTransport | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._recording = transport

    @override
    def param(self, name: str, item: Item | None = None) -> Any:
        value = self._params.get(name)
        return value(item) if callable(value) else value

    @override
    def http(self) -> httpx.AsyncClient:
        if self._recording is None:
            raise AssertionError("test did not provide a RecordingTransport")
        return httpx.AsyncClient(transport=self._recording.as_transport())


class NodeTestKit:
    """Harness for exercising a node with recorded HTTP and cassette assertions."""

    def __init__(
        self,
        node: Node,
        *,
        cassette: str | Path | None = None,
        cassette_dir: Path | None = None,
    ) -> None:
        self._node = node
        self._inputs: dict[str, list[Item]] = {"main": []}
        self._params: dict[str, Any] = {}
        self._credentials: dict[str, dict[str, str]] = {}
        self._refreshed_credentials: dict[str, dict[str, str]] = {}
        self._egress_block_private = False
        self._egress_allowlist: list[str] = []
        self._function_providers: dict[str, FunctionProvider] = {}
        self._record_sources: dict[str, RecordSource] = {}
        self._run_url: str | None = None
        self._run_mode: Literal["live", "test"] = "live"
        self._dry_run = False
        self._state: dict[str, Any] = {}
        self._last_context: FakeContext | None = None
        self._responses: list[httpx.Response] = []
        self._cassette_path: Path | None = None
        self._expected_cassette: Cassette | None = None
        self._recording = RecordingTransport([])
        if cassette is not None:
            base = cassette_dir or Path("tests/cassettes")
            path = Path(cassette) if isinstance(cassette, Path) else base / f"{cassette}.json"
            self._cassette_path = path
            loaded = Cassette.load(path)
            self._expected_cassette = loaded
            self._responses = loaded.to_responses()
        self._recording = RecordingTransport(self._responses)

    @property
    def requests(self) -> list[httpx.Request]:
        return list(self._recording.requests)

    def inputs(self, port: str, items: list[Item]) -> Self:
        self._inputs[port] = items
        return self

    def params(self, **values: Any) -> Self:
        self._params.update(values)
        return self

    def credentials(self, credentials: dict[str, dict[str, str]]) -> Self:
        self._credentials = dict(credentials)
        return self

    def refreshed_credentials(self, credentials: dict[str, dict[str, str]]) -> Self:
        """What `ctx.refresh_credential(type_)` returns — the token the IdP
        would issue. Unset, a refresh finds nothing and returns `None`."""
        self._refreshed_credentials = dict(credentials)
        return self

    def egress(self, *, block_private: bool = False, allowlist: list[str] | None = None) -> Self:
        """Configure the egress policy `ctx.validate_egress` enforces
        (for non-HTTP connectors like S3/Postgres)."""
        self._egress_block_private = block_private
        self._egress_allowlist = list(allowlist or [])
        return self

    def function_providers(self, *providers: FunctionProvider) -> Self:
        """What `ctx.function_provider(name)` resolves, keyed by `name`."""
        self._function_providers = {provider.name: provider for provider in providers}
        return self

    def record_sources(self, *sources: RecordSource) -> Self:
        """What `ctx.record_source(name)` resolves (2.10.0), keyed by `name`."""
        self._record_sources = {source.name: source for source in sources}
        return self

    def run_url(self, url: str | None) -> Self:
        """What `ctx.run_url()` answers (2.10.0)."""
        self._run_url = url
        return self

    def run_mode(self, mode: Literal["live", "test"]) -> Self:
        """What `ctx.run_mode()` answers: `"test"` stands for a run
        started from the editor."""
        self._run_mode = mode
        return self

    def dry_run(self, enabled: bool = True) -> Self:
        """What `ctx.dry_run()` answers (2.9.0): build the request, report it
        with `report_sent`, skip the call."""
        self._dry_run = enabled
        return self

    @property
    def sent(self) -> dict[str, Any] | None:
        """What the last run reported with `ctx.report_sent`."""
        return None if self._last_context is None else self._last_context.sent

    def state(self, state: dict[str, Any]) -> Self:
        """What `ctx.state()` answers in `resume`/`poll` — normally
        the `state` of the `StepSuspended` that `run_until_suspended` returned."""
        self._state = dict(state)
        return self

    def responses(self, responses: list[httpx.Response]) -> Self:
        self._responses = list(responses)
        self._recording = RecordingTransport(self._responses)
        return self

    def context(self) -> FakeContext:
        return FakeContext(
            transport=self._recording,
            inputs=self._inputs,
            params=self._params,
            credentials=self._credentials,
            refreshed_credentials=self._refreshed_credentials,
            egress_block_private=self._egress_block_private,
            egress_allowlist=self._egress_allowlist,
            function_providers=self._function_providers,
            record_sources=self._record_sources,
            run_url=self._run_url,
            run_mode=self._run_mode,
            state=self._state,
            dry_run=self._dry_run,
        )

    @property
    def resume_handles(self) -> list[ResumeHandle]:
        """Every handle the last run's `ctx.prepare_resume` gave out."""
        return [] if self._last_context is None else list(self._last_context.resume_handles)

    async def run(self) -> dict[str, list[Item]]:
        self._last_context = self.context()
        outputs = await self._node.execute(self._last_context)
        if os.environ.get("UPDATE_CASSETTES") == "1" and self._cassette_path is not None:
            self._write_cassette_from_recording()
        return outputs

    async def run_until_suspended(self) -> StepSuspended:
        """Run `execute` and return the `StepSuspended` it raised.
        A node that finishes instead fails the test, and so does one that
        suspends for a wait it has no method to finish — the engine refuses
        that at run time as `platform.worker_misconfigured`."""
        try:
            outputs = await self.run()
        except StepSuspended as suspended:
            if suspended.how.kind == "callback" and not can_resume(self._node):
                raise AssertionError(
                    "node suspended for a callback but implements no resume()"
                ) from None
            if suspended.how.kind == "poll" and not can_poll(self._node):
                raise AssertionError("node suspended to poll but implements no poll()") from None
            return suspended
        raise AssertionError(f"expected the node to suspend; it finished with {outputs!r}")

    async def resume(self, event: ResumeEvent) -> dict[str, list[Item]]:
        """Call the node's `resume(ctx, event)` with `state()` as set."""
        if not can_resume(self._node):
            raise AssertionError("node implements no resume()")
        self._last_context = self.context()
        result: dict[str, list[Item]] = await self._node.resume(  # type: ignore[attr-defined]
            self._last_context, event
        )
        return result

    async def poll(self) -> PollOutcome:
        """Call the node's `poll(ctx)` once with `state()` as set."""
        if not can_poll(self._node):
            raise AssertionError("node implements no poll()")
        self._last_context = self.context()
        outcome: PollOutcome = await self._node.poll(self._last_context)  # type: ignore[attr-defined]
        return outcome

    def assert_request(
        self,
        index: int = 0,
        *,
        method: str | None = None,
        url: str | None = None,
        json_body: Any | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Request:
        if index >= len(self.requests):
            raise AssertionError(
                f"expected at least {index + 1} request(s), got {len(self.requests)}"
            )
        request = self.requests[index]
        if method is not None and request.method != method:
            raise AssertionError(
                f"request[{index}].method: expected {method!r}, got {request.method!r}"
            )
        if url is not None:
            actual = str(request.url.copy_with(query=None))
            if actual != url:
                raise AssertionError(f"request[{index}].url: expected {url!r}, got {actual!r}")
        if headers is not None:
            for key, value in headers.items():
                actual = request.headers.get(key)
                if actual != value:
                    raise AssertionError(
                        f"request[{index}].headers[{key!r}]: expected {value!r}, got {actual!r}"
                    )
        if json_body is not None:
            body = json.loads(request.content) if request.content else None
            if body != json_body:
                raise AssertionError(f"request[{index}].json: expected {json_body!r}, got {body!r}")
        return request

    def assert_cassette(self) -> None:
        if self._expected_cassette is None:
            raise AssertionError("no cassette loaded — pass cassette= to NodeTestKit")
        expected = self._expected_cassette.interactions
        if len(self.requests) != len(expected):
            raise AssertionError(
                f"cassette expected {len(expected)} request(s), got {len(self.requests)}"
            )
        for index, (_request, interaction) in enumerate(zip(self.requests, expected, strict=True)):
            self.assert_request(
                index,
                method=interaction.request.method,
                url=interaction.request.url,
                json_body=interaction.request.json,
                headers=interaction.request.headers or None,
            )

    def _write_cassette_from_recording(self) -> None:
        if self._cassette_path is None:
            return
        interactions: list[CassetteInteraction] = []
        for request, response in zip(self.requests, self._responses, strict=False):
            req_json: Any | None = None
            if request.content:
                try:
                    req_json = json.loads(request.content)
                except json.JSONDecodeError:
                    req_json = None
            res_json: Any | None = None
            res_text: str | None = None
            content_type = response.headers.get("content-type", "")
            if "json" in content_type:
                try:
                    res_json = json.loads(response.content)
                except json.JSONDecodeError:
                    res_text = response.text
            else:
                res_text = response.text
            interactions.append(
                CassetteInteraction(
                    request=CassetteRequest(
                        method=request.method,
                        url=str(request.url),
                        headers={k: v for k, v in request.headers.items() if k.lower() != "host"},
                        json=req_json,
                        content=None if req_json is not None else request.content.decode(),
                    ),
                    response=CassetteResponse(
                        status=response.status_code,
                        headers=dict(response.headers),
                        json=res_json,
                        text=res_text,
                    ),
                )
            )
        Cassette(interactions=interactions).save(self._cassette_path)
