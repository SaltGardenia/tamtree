"""The Cloud Function step's studio lookups: the function picker and the
AWS setup screen — plus the role template they hand out, and the `aws_role`
connection test."""

import json
import re
import uuid
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import httpx
import pytest
import yaml
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import (
    FunctionConnection,
    FunctionPage,
    FunctionRef,
    FunctionReply,
    FunctionSummary,
    FunctionTrustError,
    ProviderLimits,
)
from tamtree_plugin_sdk.groups import GROUP_FUNCTION_PROVIDERS
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials import functions_api
from tamtree_server.credentials import setup_aws as credential_setup_aws
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROLE = "arn:aws:iam::123456789012:role/tamtree-functions"


class FakeProvider:
    """Lists what it is told to, counts how often it is asked, and can refuse."""

    name: ClassVar[str] = "fake"
    credential_types: ClassVar[tuple[str, ...]] = ("https_function",)
    calls = 0
    refuse = False
    #: What `invoke` answers (the describe call), and what it was sent.
    reply: ClassVar[dict[str, Any]] = {}
    sent: ClassVar[list[bytes]] = []

    def limits(self) -> ProviderLimits:
        return ProviderLimits(
            sync_max_s=300,
            request_max_bytes=10,
            reply_max_bytes=10,
            wait_modes=frozenset({"result"}),
        )

    async def list_functions(
        self, conn: FunctionConnection, *, region: str | None, cursor: str | None
    ) -> FunctionPage:
        FakeProvider.calls += 1
        if FakeProvider.refuse:
            raise FunctionTrustError("AWS refused", missing="lambda:ListFunctions")
        assert conn.fields["url"] == "https://fn.example.com"
        return FunctionPage(
            functions=[
                FunctionSummary(
                    ref=FunctionRef(name="tamtree-resize"),
                    label="tamtree-resize",
                    runtime="python3.12",
                    timeout_s=900,
                )
            ],
            next_cursor="p2",
        )

    async def describe(self, conn: FunctionConnection, ref: FunctionRef) -> FunctionSummary:
        raise NotImplementedError

    async def invoke(self, conn: FunctionConnection, ref: FunctionRef, call: Any) -> Any:
        FakeProvider.sent.append(call.body)
        return FunctionReply(status="ok", body=json.dumps(FakeProvider.reply).encode())

    async def poll(self, *args: Any) -> Any:
        raise NotImplementedError


@pytest.fixture
def app(app_engine: AsyncEngine) -> FastAPI:
    crypto = EnvelopeCrypto(b"\x0a" * 32)
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    registry.register(GROUP_FUNCTION_PROVIDERS, "fake", FakeProvider(), plugin="test")
    FakeProvider.calls, FakeProvider.refuse = 0, False
    FakeProvider.reply, FakeProvider.sent = {}, []
    functions_api._list_cache.clear()
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4()), crypto=crypto),
        auth=AuthDeps(db=app_engine, jwt_secret="functions-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        register = await api.post(
            "/api/auth/register",
            json={
                "name": "Functions Tester",
                "email": f"fn-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield api


async def _credential(api: httpx.AsyncClient, type_: str, data: dict[str, str]) -> str:
    response = await api.post(
        "/api/credentials",
        json={"name": f"c-{uuid.uuid4().hex[:6]}", "type": type_, "data": data},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


# -- the function picker -------------------------------------------------------


async def test_the_picker_lists_a_connections_functions(client: httpx.AsyncClient) -> None:
    cid = await _credential(client, "https_function", {"url": "https://fn.example.com"})
    page = (
        await client.get("/api/functions/list", params={"credential_id": cid, "provider": "fake"})
    ).json()
    assert page["options"] == [
        {
            "value": "tamtree-resize",
            "label": "tamtree-resize",
            "description": "python3.12 · runs up to 900 s",
        }
    ]
    assert page["next_cursor"] == "p2"
    assert page["error"] is None


async def test_a_page_is_cached_so_the_control_plane_is_not_hammered(
    client: httpx.AsyncClient,
) -> None:
    cid = await _credential(client, "https_function", {"url": "https://fn.example.com"})
    params = {"credential_id": cid, "provider": "fake"}
    for _ in range(3):
        await client.get("/api/functions/list", params=params)
    assert FakeProvider.calls == 1


async def test_a_refusal_is_a_sentence_not_an_error_status(client: httpx.AsyncClient) -> None:
    """The picker must still leave the free-text field usable."""
    FakeProvider.refuse = True
    cid = await _credential(client, "https_function", {"url": "https://fn.example.com"})
    response = await client.get(
        "/api/functions/list", params={"credential_id": cid, "provider": "fake"}
    )
    assert response.status_code == 200
    assert response.json()["options"] == []
    assert "AWS refused" in response.json()["error"]


async def test_the_wrong_kind_of_connection_is_refused(client: httpx.AsyncClient) -> None:
    cid = await _credential(client, "aws_role", {"role_arn": ROLE})
    response = await client.get(
        "/api/functions/list", params={"credential_id": cid, "provider": "fake"}
    )
    assert response.status_code == 422


# -- describe -------------------------------------------------------------


async def _describe(api: httpx.AsyncClient) -> httpx.Response:
    cid = await _credential(api, "https_function", {"url": "https://fn.example.com"})
    return await api.post(
        "/api/functions/describe",
        json={"credential_id": cid, "provider": "fake", "function": "render"},
        headers=CSRF,
    )


async def test_describe_hands_back_the_functions_own_shapes(client: httpx.AsyncClient) -> None:
    FakeProvider.reply = {
        "input_schema": {"type": "object", "properties": {"topic": {"type": "string"}}},
        "output_schema": {"type": "object", "properties": {"video": {"type": "string"}}},
    }
    response = await _describe(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["error"] is None
    assert body["input_schema"]["properties"] == {"topic": {"type": "string"}}
    assert body["output_schema"]["properties"] == {"video": {"type": "string"}}
    assert [json.loads(sent) for sent in FakeProvider.sent] == [{"v": 1, "describe": True}]


async def test_a_function_that_does_not_describe_itself_is_a_sentence(
    client: httpx.AsyncClient,
) -> None:
    FakeProvider.reply = {"items": [{"json": {"rendered": True}}]}
    response = await _describe(client)
    assert response.status_code == 200
    assert response.json()["input_schema"] is None
    assert "does not describe itself" in response.json()["error"]


async def test_a_shape_outside_the_dialect_is_refused(client: httpx.AsyncClient) -> None:
    FakeProvider.reply = {"output_schema": {"$ref": "#/defs/Video"}}
    response = await _describe(client)
    assert response.status_code == 200
    assert response.json()["output_schema"] is None
    assert "not valid" in response.json()["error"]


# -- the AWS setup screen ------------------------------------------------------


async def test_setup_hands_out_the_external_id_principal_and_one_click_link(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", "arn:aws:iam::999999999999:role/tamtree")
    monkeypatch.setenv("TAMTREE_AWS_TEMPLATE_URL", "https://s3.amazonaws.com/b/role.yaml")
    cid = await _credential(client, "aws_role", {"role_arn": ROLE})
    setup = (await client.get("/api/functions/aws/setup", params={"credential_id": cid})).json()
    assert setup["external_id"].startswith("tamtree-")
    assert setup["principal_arn"] == "arn:aws:iam::999999999999:role/tamtree"
    assert "quickcreate" in setup["quick_create_url"]
    assert f"param_ExternalId={setup['external_id']}" in setup["quick_create_url"]
    assert f"ExternalId={setup['external_id']}" in setup["cli_command"]
    # Named per connection, so a `tamtree-*` AssumeRole policy matches it and a
    # second connection in the same account does not collide with the first.
    name = f"tamtree-functions-{setup['external_id'].removeprefix('tamtree-')[:8]}"
    assert f"param_RoleName={name}" in setup["quick_create_url"]
    assert f"stackName={name}" in setup["quick_create_url"]
    assert f"RoleName={name}" in setup["cli_command"]
    assert "CAPABILITY_NAMED_IAM" in setup["cli_command"]


async def test_without_a_published_template_setup_offers_the_body_instead(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", "arn:aws:iam::999999999999:role/tamtree")
    monkeypatch.delenv("TAMTREE_AWS_TEMPLATE_URL", raising=False)
    cid = await _credential(client, "aws_role", {"role_arn": ROLE})
    setup = (await client.get("/api/functions/aws/setup", params={"credential_id": cid})).json()
    assert setup["quick_create_url"] is None
    assert "AWS::IAM::Role" in setup["template_body"]
    assert "--template-file tamtree-lambda-role.yaml " in setup["cli_command"]


async def test_a_role_connection_saves_before_the_role_exists(client: httpx.AsyncClient) -> None:
    """The role's trust policy needs the External ID, which only exists once the
    connection is saved — so saving cannot require the role's ARN."""
    cid = await _credential(client, "aws_role", {"region": "ap-southeast-2"})
    setup = (await client.get("/api/functions/aws/setup", params={"credential_id": cid})).json()
    assert setup["external_id"].startswith("tamtree-")


async def test_bedrock_setup_names_its_own_role_and_its_own_template(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", "arn:aws:iam::999999999999:role/tamtree")
    monkeypatch.setenv("TAMTREE_AWS_TEMPLATE_URL", "https://s3.amazonaws.com/b/role.yaml")
    cid = await _credential(client, "aws_role", {"role_arn": ROLE})
    response = await client.get(f"/api/credentials/{cid}/aws-setup", params={"purpose": "bedrock"})
    assert response.status_code == 200, response.text
    setup = response.json()
    # Still `tamtree-*`, so the worker's AssumeRole policy matches it, but not
    # the Cloud Functions role's name: one connection may need both.
    name = f"tamtree-bedrock-{setup['external_id'].removeprefix('tamtree-')[:8]}"
    assert f"stackName={name}" in setup["quick_create_url"]
    assert f"param_RoleName={name}" in setup["quick_create_url"]
    assert "param_BedrockModels=%2A" in setup["quick_create_url"]
    assert f"RoleName={name}" in setup["cli_command"]
    # Quoted, or a shell globs the `*`.
    assert "'BedrockModels=*'" in setup["cli_command"]
    # The Bedrock template, published beside the Lambda one — and nothing of
    # Lambda in the link, the command or the template.
    assert setup["template_url"] == "https://s3.amazonaws.com/b/tamtree-bedrock-role.yaml"
    assert (
        "templateURL=https%3A%2F%2Fs3.amazonaws.com%2Fb%2Ftamtree-bedrock-role.yaml&"
        in (setup["quick_create_url"])
    )
    assert "--template-file tamtree-bedrock-role.yaml " in setup["cli_command"]
    for handed_out in (setup["quick_create_url"], setup["cli_command"]):
        assert "lambda" not in handed_out.lower()
    assert "lambda" not in setup["template_body"].lower()
    assert "bedrock:InvokeModel" in setup["template_body"]


async def test_functions_setup_under_the_credential_matches_the_old_route(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", "arn:aws:iam::999999999999:role/tamtree")
    monkeypatch.setenv("TAMTREE_AWS_TEMPLATE_URL", "https://s3.amazonaws.com/b/role.yaml")
    cid = await _credential(client, "aws_role", {"role_arn": ROLE})
    new = await client.get(f"/api/credentials/{cid}/aws-setup", params={"purpose": "functions"})
    old = await client.get("/api/functions/aws/setup", params={"credential_id": cid})
    assert new.status_code == old.status_code == 200
    assert new.json() == old.json()
    # The Lambda template is published at the configured URL, as given, and
    # says nothing of Bedrock.
    assert new.json()["template_url"] == "https://s3.amazonaws.com/b/role.yaml"
    for handed_out in ("cli_command", "quick_create_url", "template_body"):
        assert "bedrock" not in new.json()[handed_out].lower()


async def test_all_is_one_role_under_a_name_of_its_own(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One connection holds one role ARN, so a connection used for everything
    is one role. It is named for that, and still under the Lambda role's
    prefix, which is what an operator's AssumeRole policy lists."""
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", "arn:aws:iam::999999999999:role/tamtree")
    monkeypatch.setenv("TAMTREE_AWS_TEMPLATE_URL", "https://s3.amazonaws.com/b/role.yaml")
    cid = await _credential(client, "aws_role", {"role_arn": ROLE})
    every = (
        await client.get(f"/api/credentials/{cid}/aws-setup", params={"purpose": "all"})
    ).json()
    functions = (
        await client.get(f"/api/credentials/{cid}/aws-setup", params={"purpose": "functions"})
    ).json()
    short = every["external_id"].removeprefix("tamtree-")[:8]
    name = f"tamtree-functions-all-{short}"
    assert f"--stack-name {name} " in every["cli_command"]
    assert f" RoleName={name} " in every["cli_command"]
    assert f"stackName={name}&" in every["quick_create_url"]
    assert f"param_RoleName={name}&" in every["quick_create_url"]
    # Not the Lambda role's stack: deploying "All" leaves that one alone.
    assert f"--stack-name tamtree-functions-{short} " in functions["cli_command"]
    assert "'BedrockModels=*'" in every["cli_command"]
    assert "param_BedrockModels=%2A" in every["quick_create_url"]
    # Generic: with no buckets on the connection it names none, and S3 stays off.
    assert "BucketNames" not in every["cli_command"]
    assert "param_BucketNames" not in every["quick_create_url"]
    assert "--template-file tamtree-all-role.yaml " in every["cli_command"]
    assert every["template_url"] == "https://s3.amazonaws.com/b/tamtree-all-role.yaml"
    for action in ("lambda:InvokeFunction", "bedrock:InvokeModel", "s3:GetObject"):
        assert action in every["template_body"]


@pytest.mark.parametrize("params", [{}, {"purpose": "s3"}])
async def test_setup_needs_a_known_purpose(
    client: httpx.AsyncClient, params: dict[str, str]
) -> None:
    cid = await _credential(client, "aws_role", {"role_arn": ROLE})
    response = await client.get(f"/api/credentials/{cid}/aws-setup", params=params)
    assert response.status_code == 422


async def test_setup_is_only_for_aws_role_connections(client: httpx.AsyncClient) -> None:
    cid = await _credential(client, "https_function", {"url": "https://fn.example.com"})
    response = await client.get("/api/functions/aws/setup", params={"credential_id": cid})
    assert response.status_code == 422


# -- the template and the connection test --------------------------------------


_PURPOSES: tuple[credential_setup_aws.AwsPurpose, ...] = ("functions", "bedrock", "storage", "all")
_LAMBDA_ACTIONS = {
    "lambda:ListFunctions",
    "lambda:InvokeFunction",
    "lambda:GetFunctionConfiguration",
    "lambda:GetFunctionEventInvokeConfig",
}
_BEDROCK_ACTIONS = {
    "bedrock:InvokeModel",
    "bedrock:InvokeModelWithResponseStream",
    "bedrock:Rerank",
}
_STORAGE_ACTIONS = {
    "s3:GetObject",
    "s3:GetObjectVersion",
    "s3:PutObject",
    "s3:ListBucket",
    "s3:GetBucketLocation",
    "kms:Decrypt",
    "kms:GenerateDataKey",
}


def _unless(node: dict[str, Any]) -> dict[str, Any]:
    """A conditional policy or statement (`Fn::If`) as what it grants when on."""
    return node["Fn::If"][1] if "Fn::If" in node else node


def _template(purpose: credential_setup_aws.AwsPurpose = "functions") -> dict[str, Any]:
    return yaml.safe_load(credential_setup_aws.role_template(purpose))  # type: ignore[no-any-return]


def _role(purpose: credential_setup_aws.AwsPurpose) -> dict[str, Any]:
    return _template(purpose)["Resources"]["TamtreeFunctionsRole"]["Properties"]  # type: ignore[no-any-return]


def _actions(role: dict[str, Any]) -> set[str]:
    return {
        action
        for policy in role["Policies"]
        for stmt in map(_unless, _unless(policy)["PolicyDocument"]["Statement"])
        for action in ([stmt["Action"]] if isinstance(stmt["Action"], str) else stmt["Action"])
    }


@pytest.mark.parametrize("purpose", _PURPOSES)
def test_every_template_trusts_only_the_principal_with_the_external_id(
    purpose: credential_setup_aws.AwsPurpose,
) -> None:
    role = _role(purpose)
    (statement,) = role["AssumeRolePolicyDocument"]["Statement"]
    assert statement["Principal"] == {"AWS": {"Ref": "TamtreePrincipalArn"}}
    assert statement["Condition"] == {"StringEquals": {"sts:ExternalId": {"Ref": "ExternalId"}}}
    # Named by parameter, not after the stack (the manual run's surprise).
    assert role["RoleName"] == {"Ref": "RoleName"}


@pytest.mark.parametrize(
    ("purpose", "actions"),
    [
        ("functions", _LAMBDA_ACTIONS),
        ("bedrock", _BEDROCK_ACTIONS),
        ("storage", _STORAGE_ACTIONS),
        ("all", _LAMBDA_ACTIONS | _BEDROCK_ACTIONS | _STORAGE_ACTIONS),
    ],
)
def test_a_template_grants_only_its_purposes_calls_and_lists(
    purpose: credential_setup_aws.AwsPurpose, actions: set[str]
) -> None:
    # Call and list (and S3's own objects) — no iam:*, no aws-marketplace:*.
    assert _actions(_role(purpose)) == actions


@pytest.mark.parametrize(
    ("purpose", "absent"),
    [("functions", ("bedrock",)), ("bedrock", ("lambda", "FunctionNamePrefix"))],
)
def test_a_single_purpose_template_says_nothing_of_the_other(
    purpose: credential_setup_aws.AwsPurpose, absent: tuple[str, ...]
) -> None:
    """Not a parameter, a condition or a statement: a Bedrock role's template is
    read by someone who asked for a Bedrock role."""
    body = credential_setup_aws.role_template(purpose).lower()
    for word in absent:
        assert word.lower() not in body


@pytest.mark.parametrize("purpose", ["bedrock", "all"])
def test_the_bedrock_statement_names_the_models_parameter(
    purpose: credential_setup_aws.AwsPurpose,
) -> None:
    (invoke,) = [
        stmt
        for policy in _role(purpose)["Policies"]
        for stmt in map(_unless, _unless(policy)["PolicyDocument"]["Statement"])
        if stmt.get("Sid") == "InvokeModels"
    ]
    assert {"Fn::Sub": "arn:${AWS::Partition}:bedrock:*::foundation-model/${BedrockModels}"} in (
        invoke["Resource"]
    )
    assert _template(purpose)["Parameters"]["BedrockModels"]["Default"] == "*"


def test_the_templates_differ_only_in_what_the_role_may_do() -> None:
    """One trust policy, one logical ID and one output in all four: a stack
    made from an earlier template updates in place, which a renamed resource
    would turn into a second role of the same name."""
    functions = _template("functions")
    for purpose in _PURPOSES:
        template = _template(purpose)
        assert list(template["Resources"]) == ["TamtreeFunctionsRole"]
        assert template["Outputs"] == functions["Outputs"]
        for name in ("TamtreePrincipalArn", "ExternalId"):
            assert template["Parameters"][name] == functions["Parameters"][name]
        assert (
            _role(purpose)["AssumeRolePolicyDocument"]
            == (_role("functions")["AssumeRolePolicyDocument"])
        )
    # "All" is the single-purpose roles' policies, unchanged; S3's only when
    # buckets are named.
    every = _role("all")["Policies"]
    assert every[:2] == _role("functions")["Policies"] + _role("bedrock")["Policies"]
    assert every[2]["Fn::If"][0] == "HasBucket1"
    assert every[2]["Fn::If"][1] == _role("storage")["Policies"][0]
    assert _template("all")["Parameters"]["BucketNames"]["Default"] == ""


def test_the_lambda_template_leaves_an_existing_cloud_functions_role_as_it_was() -> None:
    template = _template("functions")
    assert template["Parameters"]["RoleName"]["Default"] == "tamtree-functions"
    assert template["Parameters"]["FunctionNamePrefix"]["Default"] == "tamtree-"
    role = _role("functions")
    (policy,) = role["Policies"]
    assert policy["PolicyName"] == "tamtree-cloud-functions"
    assert role["Description"] == (
        "Assumed by Tamtree to call Lambda functions for Cloud Function steps."
    )


@pytest.mark.parametrize("purpose", ["bedrock", "all"])
@pytest.mark.parametrize(
    ("value", "allowed"),
    [
        ("*", True),
        ("anthropic.*", True),
        ("amazon.titan-embed-text-v2:0", True),
        # A Bedrock role that names no model is a role for nothing.
        ("", False),
        ("anthropic.*.v2", False),
        ("anthropic claude", False),
    ],
)
def test_bedrock_models_takes_all_or_a_prefix(
    purpose: credential_setup_aws.AwsPurpose, value: str, allowed: bool
) -> None:
    pattern = _template(purpose)["Parameters"]["BedrockModels"]["AllowedPattern"]
    assert (re.fullmatch(pattern, value) is not None) is allowed


async def test_an_aws_role_connection_test_runs_the_trust_probe(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    probed: list[dict[str, str]] = []

    async def probe(**kwargs: str) -> tuple[bool, str]:
        probed.append(kwargs)
        return False, "lets Tamtree in without an External ID"

    monkeypatch.setattr("tamtree_nodes.functions.aws_identity.probe_role", probe)
    cid = await _credential(client, "aws_role", {"role_arn": ROLE, "region": "eu-west-1"})
    result = (await client.post(f"/api/credentials/{cid}/test", headers=CSRF)).json()
    assert result["ok"] is False
    assert "without an External ID" in result["message"]
    assert probed[0]["role_arn"] == ROLE
    assert probed[0]["region"] == "eu-west-1"
    assert probed[0]["external_id"].startswith("tamtree-")


async def test_a_storage_role_connection_test_also_reaches_its_buckets(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[list[str]] = []

    async def probe(**kwargs: str) -> tuple[bool, str]:
        return True, "connected as the role"

    async def probe_buckets(*, buckets: list[str], **kwargs: str) -> tuple[bool, str]:
        checked.append(buckets)
        return False, "the role was refused by exports (AccessDenied)"

    monkeypatch.setattr("tamtree_nodes.functions.aws_identity.probe_role", probe)
    monkeypatch.setattr("tamtree_nodes.functions.aws_identity.probe_buckets", probe_buckets)
    cid = await _credential(
        client,
        "aws_role",
        {"role_arn": ROLE, "purpose": "storage", "buckets": "renders, exports"},
    )
    result = (await client.post(f"/api/credentials/{cid}/test", headers=CSRF)).json()
    assert result["ok"] is False
    assert result["message"] == (
        "connected as the role. The role was refused by exports (AccessDenied)"
    )
    assert checked == [["renders", "exports"]]
