"""The Kubernetes substrate against a fake API server (`httpx.MockTransport`):
every pod gets the floor, the tool reaches only its own proxy, and the pods
and policies are deleted whatever happens."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from tamtree_runner.toolbox.agent import build_substrate
from tamtree_runner.toolbox.kubernetes import (
    KubernetesSubstrate,
    _TokenAuth,
    split_log,
    step_policies,
)
from tamtree_runner.toolbox.proxy import CONFIG_ENV, READY_LINE
from tamtree_runner.toolbox.substrate import LABEL, LABEL_STEP, StepSpec, SubstrateError

IMAGE = "acme/probe@sha256:" + "f" * 64
NS = "tt-toolbox"
PODS = f"/api/v1/namespaces/{NS}/pods"
POLICIES = f"/apis/networking.k8s.io/v1/namespaces/{NS}/networkpolicies"
TOOL_LOG = '{"url": "https://example.com"}\nwarn: slow host\n{"url": "https://www.example.com"}\n'


class _ApiServer:
    """Just enough of the Kubernetes API to run one step."""

    def __init__(
        self,
        *,
        tool_state: dict[str, Any] | None = None,
        tool_log: str = TOOL_LOG,
        polls_before_done: int = 1,
    ) -> None:
        self.created_pods: dict[str, dict[str, Any]] = {}
        self.created_policies: dict[str, dict[str, Any]] = {}
        self.deleted: list[str] = []
        self.calls: list[tuple[str, str]] = []
        self.tool_state = (
            tool_state
            if tool_state is not None
            else {"terminated": {"exitCode": 0, "reason": "Completed"}}
        )
        self.tool_log = tool_log
        self.polls_before_done = polls_before_done
        self._tool_polls = 0

    def _status(self, name: str) -> dict[str, Any]:
        if name.endswith("-proxy"):
            return {
                "phase": "Running",
                "podIP": "10.42.0.7",
                "containerStatuses": [{"state": {"running": {}}}],
            }
        self._tool_polls += 1
        if self._tool_polls <= self.polls_before_done:
            return {"phase": "Running", "containerStatuses": [{"state": {"running": {}}}]}
        state = self.tool_state
        if "terminated" in state:
            phase = "Succeeded" if state["terminated"].get("exitCode") == 0 else "Failed"
            return {"phase": phase, "containerStatuses": [{"state": state}]}
        return {"phase": "Pending", "containerStatuses": [{"state": state}]}

    async def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        body: Any = json.loads(request.content) if request.content else None
        if request.method == "POST" and path == PODS:
            self.created_pods[body["metadata"]["name"]] = body
            return httpx.Response(201, json=body)
        if request.method == "POST" and path == POLICIES:
            self.created_policies[body["metadata"]["name"]] = body
            return httpx.Response(201, json=body)
        if request.method == "DELETE":
            self.deleted.append(path)
            return httpx.Response(200, json={})
        if request.method == "GET" and path in (PODS, POLICIES):
            assert request.url.params.get("labelSelector") == LABEL or "limit" in request.url.params
            return httpx.Response(200, json={"items": [{"metadata": {"name": "tt-old-tool"}}]})
        if request.method == "GET" and path.endswith("/log"):
            limit = int(request.url.params["limitBytes"])
            if "-proxy/" in path:
                text = (
                    READY_LINE + '\nEGRESS {"host": "example.com", "port": 443, "allowed": true}\n'
                )
            else:
                text = self.tool_log
            return httpx.Response(200, text=text.encode()[:limit].decode())
        if request.method == "GET" and path.startswith(PODS + "/"):
            name = path.rsplit("/", 1)[1]
            pod = {"metadata": {"name": name}, "status": self._status(name)}
            return httpx.Response(200, json=pod)
        return httpx.Response(404, json={"message": f"unexpected {request.method} {path}"})


def _substrate(api: _ApiServer, **kwargs: Any) -> KubernetesSubstrate:
    client = httpx.AsyncClient(transport=httpx.MockTransport(api.handler), base_url="https://k8s")
    return KubernetesSubstrate(
        client,
        namespace=NS,
        proxy_image="tamtree:test",
        runtime_class=kwargs.pop("runtime_class", "gvisor"),
        poll_s=0.01,
        **kwargs,
    )


def _spec(**overrides: Any) -> StepSpec:
    values: dict[str, Any] = {
        "step_key": "tt-0123456789abcdef",
        "image": IMAGE,
        "argv": ["-u", "example.com", "-json"],
        "network": True,
        "proxy_config": '{"allowed": []}',
        "timeout_s": 30,
        "memory_mb": 256,
        "cpus": 1.0,
        "pids": 256,
        "output_bytes": 1024 * 1024,
        "labels": {"io.tamtree.workspace": "ws-1", "io.tamtree.run": "run-1"},
    }
    values.update(overrides)
    return StepSpec(**values)


EXPECTED_CONTAINER_SECURITY = {
    "runAsNonRoot": True,
    "runAsUser": 65534,
    "runAsGroup": 65534,
    "readOnlyRootFilesystem": True,
    "allowPrivilegeEscalation": False,
    "privileged": False,
    "capabilities": {"drop": ["ALL"]},
    "seccompProfile": {"type": "RuntimeDefault"},
}


async def test_step_runs_tool_behind_its_own_proxy_and_cleans_up() -> None:
    api = _ApiServer()
    outcome = await _substrate(api).run_step(_spec())

    assert outcome.exit_code == 0
    assert not outcome.timed_out
    assert outcome.stdout.splitlines() == [
        '{"url": "https://example.com"}',
        '{"url": "https://www.example.com"}',
    ]
    assert "warn: slow host" in outcome.stderr_tail
    assert "EGRESS" in outcome.proxy_log

    tool = api.created_pods["tt-0123456789abcdef-tool"]
    proxy = api.created_pods["tt-0123456789abcdef-proxy"]
    assert tool["spec"]["hostAliases"] == [{"ip": "10.42.0.7", "hostnames": ["proxy"]}]
    env = {e["name"]: e["value"] for e in tool["spec"]["containers"][0]["env"]}
    assert env["HTTPS_PROXY"] == "http://proxy:3128"
    proxy_env = {e["name"]: e["value"] for e in proxy["spec"]["containers"][0]["env"]}
    assert proxy_env == {CONFIG_ENV: '{"allowed": []}'}
    assert proxy["spec"]["containers"][0]["args"] == ["toolbox-proxy"]
    assert tool["metadata"]["labels"][LABEL] == "tool"
    assert proxy["metadata"]["labels"][LABEL_STEP] == "tt-0123456789abcdef"

    deleted = sorted(path.rsplit("/", 1)[1] for path in api.deleted)
    assert deleted == sorted(
        [
            "tt-0123456789abcdef-tool",
            "tt-0123456789abcdef-proxy",
            "tt-0123456789abcdef-tool",
            "tt-0123456789abcdef-proxy",
        ]
    )
    assert sum(1 for path in api.deleted if path.startswith(POLICIES)) == 2


async def test_every_pod_gets_the_floor() -> None:
    api = _ApiServer()
    await _substrate(api).run_step(_spec())
    for name, pod in api.created_pods.items():
        spec = pod["spec"]
        (container,) = spec["containers"]
        assert container["securityContext"] == EXPECTED_CONTAINER_SECURITY, name
        assert container["resources"]["requests"] == container["resources"]["limits"], name
        assert container["volumeMounts"] == [{"name": "tmp", "mountPath": "/tmp"}]
        assert spec["volumes"] == [
            {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}}
        ]
        assert spec["automountServiceAccountToken"] is False
        assert spec["enableServiceLinks"] is False
        assert spec["restartPolicy"] == "Never"
        assert not (spec["hostNetwork"] or spec["hostPID"] or spec["hostIPC"])
        assert spec["runtimeClassName"] == "gvisor"
        assert spec["activeDeadlineSeconds"] > 0
        assert "serviceAccountName" not in spec
        assert "nodeName" not in spec
    tool = api.created_pods["tt-0123456789abcdef-tool"]
    assert tool["spec"]["dnsPolicy"] == "None"
    assert tool["spec"]["dnsConfig"] == {"nameservers": ["127.0.0.1"]}
    assert tool["spec"]["containers"][0]["resources"]["limits"] == {
        "memory": "256Mi",
        "cpu": "1000m",
    }
    assert "dnsPolicy" not in api.created_pods["tt-0123456789abcdef-proxy"]["spec"]


async def test_no_runtime_class_when_none_configured() -> None:
    api = _ApiServer()
    await _substrate(api, runtime_class=None).run_step(_spec())
    assert all("runtimeClassName" not in p["spec"] for p in api.created_pods.values())


def test_step_policies_let_the_tool_reach_only_its_proxy() -> None:
    tool_policy, proxy_policy = step_policies("tt-x", {})
    assert tool_policy["spec"]["podSelector"] == {
        "matchLabels": {LABEL: "tool", LABEL_STEP: "tt-x"}
    }
    assert tool_policy["spec"]["policyTypes"] == ["Ingress", "Egress"]
    assert tool_policy["spec"]["ingress"] == []
    assert tool_policy["spec"]["egress"] == [
        {
            "to": [{"podSelector": {"matchLabels": {LABEL: "proxy", LABEL_STEP: "tt-x"}}}],
            "ports": [{"protocol": "TCP", "port": 3128}],
        }
    ]
    assert proxy_policy["spec"]["podSelector"] == {
        "matchLabels": {LABEL: "proxy", LABEL_STEP: "tt-x"}
    }
    assert proxy_policy["spec"]["ingress"] == [
        {
            "from": [{"podSelector": {"matchLabels": {LABEL: "tool", LABEL_STEP: "tt-x"}}}],
            "ports": [{"protocol": "TCP", "port": 3128}],
        }
    ]


async def test_offline_tool_gets_no_proxy_and_no_policies() -> None:
    api = _ApiServer()
    outcome = await _substrate(api).run_step(_spec(network=False, proxy_config=""))
    assert list(api.created_pods) == ["tt-0123456789abcdef-tool"]
    assert api.created_policies == {}
    tool = api.created_pods["tt-0123456789abcdef-tool"]
    assert "hostAliases" not in tool["spec"]
    assert tool["spec"]["containers"][0]["env"] == []
    assert outcome.proxy_log == ""


async def test_time_limit_counts_from_running_and_stops_the_tool() -> None:
    api = _ApiServer(polls_before_done=10**9)
    outcome = await _substrate(api).run_step(_spec(timeout_s=1))
    assert outcome.timed_out
    assert outcome.exit_code is None
    assert any(path.endswith("-tool") for path in api.deleted)


async def test_oom_is_reported() -> None:
    api = _ApiServer(tool_state={"terminated": {"exitCode": 137, "reason": "OOMKilled"}})
    outcome = await _substrate(api).run_step(_spec())
    assert outcome.oom_killed
    assert outcome.exit_code == 137


async def test_an_image_that_cannot_be_pulled_is_ours_and_cleaned_up() -> None:
    api = _ApiServer(
        tool_state={"waiting": {"reason": "ImagePullBackOff", "message": "not found"}},
        polls_before_done=0,
    )
    with pytest.raises(SubstrateError, match="ImagePullBackOff"):
        await _substrate(api).run_step(_spec())
    assert sum(1 for path in api.deleted if path.startswith(PODS)) == 2
    assert sum(1 for path in api.deleted if path.startswith(POLICIES)) == 2


async def test_output_over_the_cap_is_flagged_and_truncated() -> None:
    line = '{"url": "https://example.com/' + "a" * 200 + '"}\n'
    api = _ApiServer(tool_log=line * 100)
    outcome = await _substrate(api).run_step(_spec(output_bytes=1000))
    assert outcome.output_exceeded
    assert len(outcome.stdout.encode()) <= 1000


async def test_reap_deletes_labelled_pods_and_policies() -> None:
    api = _ApiServer()
    removed = await _substrate(api).reap()
    assert removed == 2
    assert f"{PODS}/tt-old-tool" in api.deleted
    assert f"{POLICIES}/tt-old-tool" in api.deleted


async def test_health_reports_the_substrate_and_runtime_class() -> None:
    report = await _substrate(_ApiServer()).health()
    assert report == {"substrate": "kubernetes", "namespace": NS, "runtime_class": "gvisor"}


def test_split_log_keeps_json_lines_as_output() -> None:
    out, err = split_log('{"a": 1}\nWARN x\n  {"b": 2}\n[INF] y\n')
    assert out == '{"a": 1}\n  {"b": 2}\n'
    assert err == "WARN x\n[INF] y\n"


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"TAMTREE_TOOLBOX_NAMESPACE": NS}, "TAMTREE_TOOLBOX_TOKEN is required"),
        ({"TAMTREE_TOOLBOX_TOKEN": "t"}, "TAMTREE_TOOLBOX_NAMESPACE is not set"),
        (
            {"TAMTREE_TOOLBOX_TOKEN": "t", "TAMTREE_TOOLBOX_NAMESPACE": NS},
            "needs to run in a pod",
        ),
    ],
)
def test_agent_refuses_to_start_on_kubernetes_without_its_settings(
    env: dict[str, str], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    full = {
        "TAMTREE_TOOLBOX_SUBSTRATE": "kubernetes",
        "TAMTREE_TOOLBOX_PROXY_IMAGE": "tamtree:test",
        **env,
    }
    with pytest.raises(SystemExit, match=message):
        build_substrate(full)


def test_token_is_read_per_request(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("first\n")
    auth = _TokenAuth(token)
    request = httpx.Request("GET", "https://k8s/api")
    assert next(auth.auth_flow(request)).headers["Authorization"] == "Bearer first"
    token.write_text("rotated")
    request = httpx.Request("GET", "https://k8s/api")
    assert next(auth.auth_flow(request)).headers["Authorization"] == "Bearer rotated"
