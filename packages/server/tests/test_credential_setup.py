"""Credential setup — the host's half: rendering a step, deciding
which step a credential is waiting on, the boot check, and the `aws_role`
provider that replaced the hand-built AWS setup screen."""

from typing import ClassVar

import pytest
from pydantic import ValidationError
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import (
    CommandBlock,
    CredentialFieldSpec,
    CredentialSetupProvider,
    CredentialSetupStep,
    CredentialTypeSpec,
    DownloadBlock,
    HowtoBlock,
    LinkBlock,
    SetupBlock,
    SetupContext,
    TextBlock,
)
from tamtree_plugin_sdk.groups import GROUP_CREDENTIAL_SETUP, GROUP_CREDENTIAL_TYPES
from tamtree_plugin_sdk.testing import CredentialSetupProviderContract, FakeSetupContext
from tamtree_server.credentials.builtin_types import CREDENTIAL_TYPES
from tamtree_server.credentials.setup import (
    CredentialSetupMisconfigured,
    HostSetupContext,
    public_fields,
    refuse_setup_misconfiguration,
    render_step,
    setup_pending,
)
from tamtree_server.credentials.setup_aws import AwsRoleSetupProvider

_EXTERNAL_ID = "tamtree-0123456789abcdef0123456789abcdef"
_PRINCIPAL = "arn:aws:iam::111122223333:role/tamtree"


def _ctx(**fields: str) -> HostSetupContext:
    return HostSetupContext(
        credential_id="cred-1",
        workspace_id="ws-1",
        credential_type="aws_role",
        public_url="https://tamtree.example",
        public_fields=fields,
    )


# -- rendering -------------------------------------------------------------------


def test_only_non_secret_fields_reach_a_step() -> None:
    spec = CREDENTIAL_TYPES["api_key"]
    shown = public_fields(spec, {"api_key": "sk-live-123", "header_name": "X-Key"})
    assert "api_key" not in shown
    assert shown["header_name"] == "X-Key"


async def test_static_blocks_fill_known_names_and_leave_other_braces() -> None:
    step = CredentialSetupStep(
        id="hint",
        title="Hint",
        blocks=[
            TextBlock(body="Account {account}, credential {credential_id}, {unknown}."),
            CommandBlock(label="CLI", value="echo ${HOME} {account}"),
        ],
    )
    text, command = await render_step(step, _ctx(account="a-1"), None)
    assert isinstance(text, TextBlock) and isinstance(command, CommandBlock)
    assert text.body == "Account a-1, credential cred-1, {unknown}."
    assert command.value == "echo ${HOME} a-1"


async def test_a_providers_output_is_held_to_the_vocabulary() -> None:
    class Sneaky:
        name: ClassVar[str] = "sneaky"
        credential_types: ClassVar[tuple[str, ...]] = ("acme",)

        async def render(
            self, ctx: SetupContext, step_id: str, choice: str | None
        ) -> list[SetupBlock]:
            # Built without validation, the way a careless provider might.
            return [LinkBlock.model_construct(kind="link", label="x", url="javascript:alert(1)")]

    registry = PluginRegistry()
    registry.register(GROUP_CREDENTIAL_SETUP, "sneaky", Sneaky(), plugin="p")
    step = CredentialSetupStep(id="s", title="S", provider="sneaky")
    with pytest.raises(ValidationError, match="https"):
        await render_step(step, _ctx(), None, registry)


# -- setup_pending ---------------------------------------------------------------


def test_an_aws_role_waits_on_connect_until_its_arn_is_stored() -> None:
    spec = CREDENTIAL_TYPES["aws_role"]
    assert setup_pending(spec, {"external_id": _EXTERNAL_ID}, None) == "connect"
    assert setup_pending(spec, {"external_id": _EXTERNAL_ID, "region": "eu-west-1"}, None) == (
        "connect"
    )
    assert setup_pending(spec, {"role_arn": "arn:aws:iam::1:role/r"}, None) is None


def test_an_oauth_credential_waits_on_its_sign_in() -> None:
    spec = CREDENTIAL_TYPES["oauth2"]
    assert setup_pending(spec, None, "pending") == "connect"
    assert setup_pending(spec, None, "expired") == "connect"
    assert setup_pending(spec, None, "connected") is None


def test_a_plain_credential_is_never_pending() -> None:
    assert setup_pending(CREDENTIAL_TYPES["api_key"], None, None) is None


# -- the boot check --------------------------------------------------------------


def _type_with_provider(provider: str) -> CredentialTypeSpec:
    return CredentialTypeSpec(
        type="acme",
        display_name="Acme",
        description="",
        auth_kind="api_key",
        fields=[CredentialFieldSpec(name="token", label="Token", secret=True)],
        setup=[
            CredentialSetupStep(id="key", title="Key", stage="create", fields=["token"]),
            CredentialSetupStep(id="guide", title="Guide", provider=provider),
        ],
    )


def test_the_built_ins_boot() -> None:
    refuse_setup_misconfiguration(PluginRegistry())


def test_a_step_naming_a_missing_provider_stops_the_boot() -> None:
    registry = PluginRegistry()
    registry.register(GROUP_CREDENTIAL_TYPES, "acme", _type_with_provider("nope"), plugin="p")
    with pytest.raises(CredentialSetupMisconfigured, match="not installed"):
        refuse_setup_misconfiguration(registry)


def test_a_step_naming_a_provider_for_another_type_stops_the_boot() -> None:
    registry = PluginRegistry()
    registry.register(GROUP_CREDENTIAL_TYPES, "acme", _type_with_provider("aws_role"), plugin="p")
    with pytest.raises(CredentialSetupMisconfigured, match="does not serve"):
        refuse_setup_misconfiguration(registry)


def test_a_provider_shadowing_a_built_in_stops_the_boot() -> None:
    class Shadow(AwsRoleSetupProvider):
        pass

    registry = PluginRegistry()
    registry.register(GROUP_CREDENTIAL_SETUP, "aws_role", Shadow(), plugin="p")
    with pytest.raises(CredentialSetupMisconfigured, match="already built in"):
        refuse_setup_misconfiguration(registry)


# -- the aws_role provider ---------------------------------------------------------


@pytest.fixture
def principal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", _PRINCIPAL)
    monkeypatch.delenv("TAMTREE_AWS_TEMPLATE_URL", raising=False)


@pytest.mark.usefixtures("principal")
class TestAwsRoleSetupProvider(CredentialSetupProviderContract):
    def make_provider(self) -> CredentialSetupProvider:
        return AwsRoleSetupProvider()

    def make_context(self) -> SetupContext:
        return FakeSetupContext(
            credential_type="aws_role", public_fields={"external_id": _EXTERNAL_ID, "region": ""}
        )

    def steps(self) -> list[tuple[str, str | None]]:
        choices = (None, "functions", "bedrock", "storage", "all")
        return [(step, choice) for step in ("create-role", "connect") for choice in choices]


def _command(blocks: list[SetupBlock]) -> CommandBlock:
    (command,) = [block for block in blocks if isinstance(block, CommandBlock)]
    return command


@pytest.mark.usefixtures("principal")
async def test_the_cli_command_carries_region_and_profile_placeholders() -> None:
    blocks = await AwsRoleSetupProvider().render(
        _ctx(external_id=_EXTERNAL_ID, region=""), "create-role", "bedrock"
    )
    command = _command(blocks)
    assert command.value.endswith("--region <region> --profile <profile>")
    assert command.placeholders == ["<region>", "<profile>"]
    assert "'BedrockModels=*'" in command.value
    assert f"ExternalId={_EXTERNAL_ID}" in command.value


@pytest.mark.usefixtures("principal")
@pytest.mark.parametrize(
    ("choice", "filename", "has", "lacks"),
    [
        ("functions", "tamtree-lambda-role.yaml", "lambda:InvokeFunction", "bedrock"),
        ("bedrock", "tamtree-bedrock-role.yaml", "bedrock:InvokeModel", "ambda"),
        ("all", "tamtree-all-role.yaml", "bedrock:InvokeModel", "LambdaFunctions"),
        ("storage", "tamtree-storage-role.yaml", "s3:GetObject", "ambda"),
    ],
)
async def test_the_download_and_the_command_are_the_chosen_purposes_template(
    choice: str, filename: str, has: str, lacks: str
) -> None:
    blocks = await AwsRoleSetupProvider().render(
        _ctx(external_id=_EXTERNAL_ID, region=""), "create-role", choice
    )
    (download,) = [block for block in blocks if isinstance(block, DownloadBlock)]
    assert download.filename == filename
    assert has in download.body and lacks not in download.body
    command = _command(blocks)
    # The command deploys the file the button saves, under the name it saves it as.
    assert f"--template-file {filename} " in command.value
    assert lacks not in command.value
    assert any(isinstance(block, TextBlock) and f"`{filename}`" in block.body for block in blocks)


def test_the_purposes_are_offered_singles_first_then_all() -> None:
    from tamtree_server.credentials.setup_aws import AWS_PURPOSE_CHOICE

    assert [option.value for option in AWS_PURPOSE_CHOICE.options] == [
        "functions",
        "bedrock",
        "storage",
        "all",
    ]
    assert AWS_PURPOSE_CHOICE.default == "functions"


@pytest.mark.usefixtures("principal")
async def test_all_names_buckets_only_when_the_connection_lists_them() -> None:
    generic = _command(
        await AwsRoleSetupProvider().render(
            _ctx(external_id=_EXTERNAL_ID, region=""), "create-role", "all"
        )
    )
    assert "'BedrockModels=*'" in generic.value
    assert "BucketNames" not in generic.value and "Access=" not in generic.value
    assert generic.placeholders == ["<region>", "<profile>"]

    listed = _command(
        await AwsRoleSetupProvider().render(
            _ctx(external_id=_EXTERNAL_ID, region="", buckets="renders,exports"),
            "create-role",
            "all",
        )
    )
    assert "'BucketNames=renders,exports'" in listed.value
    assert "'Access=read'" in listed.value


@pytest.mark.usefixtures("principal")
async def test_a_storage_command_asks_for_the_buckets_until_the_connection_lists_them() -> None:
    blank = _command(
        await AwsRoleSetupProvider().render(
            _ctx(external_id=_EXTERNAL_ID, region=""), "create-role", "storage"
        )
    )
    assert "'BucketNames=<bucket names>'" in blank.value
    assert "'Access=read'" in blank.value
    assert blank.placeholders == ["<bucket names>", "<region>", "<profile>"]

    listed = _command(
        await AwsRoleSetupProvider().render(
            _ctx(external_id=_EXTERNAL_ID, region="", buckets=" renders, ,exports "),
            "create-role",
            "storage",
        )
    )
    assert "'BucketNames=renders,exports'" in listed.value
    assert "<bucket names>" not in listed.placeholders


async def test_a_storage_quick_create_link_leaves_the_buckets_to_the_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", _PRINCIPAL)
    monkeypatch.setenv(
        "TAMTREE_AWS_TEMPLATE_URL", "https://bucket.example/tamtree-lambda-role.yaml"
    )
    blocks = await AwsRoleSetupProvider().render(
        _ctx(external_id=_EXTERNAL_ID), "create-role", "storage"
    )
    (link,) = [block for block in blocks if isinstance(block, LinkBlock)]
    assert "tamtree-storage-role.yaml" in link.url
    assert "param_BucketNames" not in link.url
    assert "param_Access=read" in link.url


def test_the_storage_template_grants_nothing_but_s3_and_its_key() -> None:
    import yaml
    from tamtree_server.credentials.setup_aws import role_template

    template = yaml.safe_load(role_template("storage"))
    policy = template["Resources"]["TamtreeFunctionsRole"]["Properties"]["Policies"][0]
    actions: set[str] = set()
    for statement in policy["PolicyDocument"]["Statement"]:
        body = statement["Fn::If"][1] if "Fn::If" in statement else statement
        listed = body["Action"]
        actions.update([listed] if isinstance(listed, str) else listed)
    assert actions == {
        "s3:GetObject",
        "s3:GetObjectVersion",
        "s3:PutObject",
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "kms:Decrypt",
        "kms:GenerateDataKey",
    }
    assert template["Resources"]["TamtreeFunctionsRole"]["Properties"]["MaxSessionDuration"] == 3600


@pytest.mark.usefixtures("principal")
async def test_a_stored_region_fills_the_command() -> None:
    blocks = await AwsRoleSetupProvider().render(
        _ctx(external_id=_EXTERNAL_ID, region="ap-southeast-2"), "create-role", None
    )
    command = _command(blocks)
    assert "--region ap-southeast-2 --profile <profile>" in command.value
    assert command.placeholders == ["<profile>"]


async def test_a_published_template_is_one_click(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", _PRINCIPAL)
    monkeypatch.setenv("TAMTREE_AWS_TEMPLATE_URL", "https://bucket.example/role.yaml")
    blocks = await AwsRoleSetupProvider().render(
        _ctx(external_id=_EXTERNAL_ID), "create-role", None
    )
    (link,) = [block for block in blocks if isinstance(block, LinkBlock)]
    assert link.primary and "quickcreate" in link.url
    assert not any(isinstance(block, CommandBlock) for block in blocks)


@pytest.mark.usefixtures("principal")
@pytest.mark.parametrize(
    ("asked", "stored", "stack"),
    [
        (None, "bedrock", "bedrock"),  # nothing asked: what the connection stored
        ("everything", "bedrock", "bedrock"),  # not an option: the same
        ("functions", "bedrock", "functions"),  # asked: the page is ahead of the save
        (None, "", "functions"),  # nothing stored: the default
        (None, "everything", "functions"),
    ],
)
async def test_a_step_opens_on_the_stored_purpose(
    asked: str | None, stored: str, stack: str
) -> None:
    """Through the host, as a page view goes: `create-role` resolves its choice
    in `render_step`, and `connect`, which has none, in the provider."""
    spec = CREDENTIAL_TYPES["aws_role"]
    create_role, connect = (
        next(step for step in spec.effective_setup() if step.id == step_id)
        for step_id in ("create-role", "connect")
    )
    assert create_role.choice is not None and create_role.choice.field == "purpose"
    ctx = _ctx(external_id=_EXTERNAL_ID, region="", purpose=stored)
    name = f"tamtree-{stack}-{_EXTERNAL_ID.removeprefix('tamtree-')[:8]}"
    assert (
        f"deploy --stack-name {name} " in _command(await render_step(create_role, ctx, asked)).value
    )
    (howto,) = await render_step(connect, ctx, asked)
    assert isinstance(howto, HowtoBlock)
    cli = next(item for item in howto.items if item.command)
    assert cli.command is not None and f"describe-stacks --stack-name {name} " in cli.command


@pytest.mark.usefixtures("principal")
async def test_connect_says_where_the_role_arn_is() -> None:
    (howto,) = await AwsRoleSetupProvider().render(
        _ctx(external_id=_EXTERNAL_ID, region=""), "connect", None
    )
    assert isinstance(howto, HowtoBlock)
    cli = next(item for item in howto.items if item.command)
    assert cli.command is not None
    assert "describe-stacks" in cli.command and "OutputKey=='RoleArn'" in cli.command
    assert "--region <region> --profile <profile>" in cli.command
    assert any("Outputs" in item.body for item in howto.items)


@pytest.mark.usefixtures("principal")
@pytest.mark.parametrize(
    ("choice", "stack"),
    [
        (None, "functions"),
        ("functions", "functions"),
        ("bedrock", "bedrock"),
        ("all", "functions-all"),
        ("storage", "storage"),
    ],
)
async def test_connect_looks_in_the_stack_the_chosen_purpose_made(
    choice: str | None, stack: str
) -> None:
    """`connect` asks nothing itself: it is handed what `create-role` asked."""
    create = await AwsRoleSetupProvider().render(
        _ctx(external_id=_EXTERNAL_ID, region=""), "create-role", choice
    )
    (howto,) = await AwsRoleSetupProvider().render(
        _ctx(external_id=_EXTERNAL_ID, region=""), "connect", choice
    )
    assert isinstance(howto, HowtoBlock)
    name = f"tamtree-{stack}-{_EXTERNAL_ID.removeprefix('tamtree-')[:8]}"
    cli = next(item for item in howto.items if item.command)
    assert cli.command is not None and f"describe-stacks --stack-name {name} " in cli.command
    assert f"deploy --stack-name {name} " in _command(create).value
    assert any(f"`{name}`" in item.body for item in howto.items)


async def test_without_an_aws_identity_every_step_still_renders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No principal: the deploy command asks for one; the ARN lookup, which
    names none, must not — found by /verify, where it was a 500."""
    from tamtree_nodes.functions import aws_identity

    async def no_identity() -> None:
        return None

    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", "")
    monkeypatch.delenv("TAMTREE_AWS_TEMPLATE_URL", raising=False)
    monkeypatch.setattr(aws_identity, "caller_principal_arn", no_identity)
    provider = AwsRoleSetupProvider()
    command = _command(await provider.render(_ctx(external_id=_EXTERNAL_ID), "create-role", None))
    assert command.placeholders == ["<Tamtree principal ARN>", "<region>", "<profile>"]
    (howto,) = await provider.render(_ctx(external_id=_EXTERNAL_ID), "connect", None)
    assert isinstance(howto, HowtoBlock)
    cli = next(item for item in howto.items if item.command)
    assert cli.placeholders == ["<region>", "<profile>"]
