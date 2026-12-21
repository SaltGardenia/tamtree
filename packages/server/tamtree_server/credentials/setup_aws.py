"""Credential setup — the `aws_role` setup provider.

An AWS role connection is made in two places. Tamtree generates the External ID
when the connection is saved; the customer then creates a role in their own
account that trusts Tamtree's principal *together with* that id, and pastes the
role's ARN back. This module computes what the customer needs for the AWS half:
the External ID and principal to trust, a one-click CloudFormation link when a
template is published, otherwise the template and a CLI command — and, for the
step that asks for the ARN, the ways to find it.

The step's `choice` (the role's purpose) picks the template, the stack and the
role's name. Lambda functions, Bedrock models and Storage (S3 buckets) each
have a template of their own, holding that purpose's permissions and nothing
else: whoever reviews a Bedrock role before creating it should not read past
Lambda statements that are switched off. A connection holds one role ARN, so a
connection used for more than one needs "All", one role with every purpose's
permissions — not several single-purpose stacks, whose second role could never
be pasted in. All's S3 part is optional: with no `BucketNames` it grants none.

The storage role is named `tamtree-storage-…`, so a broker that assumes roles by
name prefix needs that pattern too. "All" keeps the `tamtree-functions-` prefix
(`tamtree-functions-all-…`), so it needs nothing new.

"Both" (Lambda and Bedrock, `tamtree-functions-bedrock-…`) was the combined
choice until "All" replaced it. A role made from it keeps working: the stored
purpose only decides what this page shows, and a value no longer offered shows
the default.

`/api/credentials/{id}/aws-setup` and `/api/functions/aws/setup` predate setup
steps and stay, answering from the same `aws_role_setup` facts.
"""

from dataclasses import dataclass
from importlib.resources import files
from typing import ClassVar, Literal, get_args
from urllib.parse import quote, urlsplit, urlunsplit

from tamtree_plugin_sdk.credential_setup import (
    CommandBlock,
    DownloadBlock,
    HowtoBlock,
    HowtoItem,
    LinkBlock,
    NoticeBlock,
    SetupBlock,
    SetupChoice,
    SetupChoiceOption,
    SetupContext,
    TextBlock,
    ValueBlock,
)

from tamtree_server.platform.settings import Settings

__all__ = [
    "AWS_PURPOSE_CHOICE",
    "AwsPurpose",
    "AwsRoleSetup",
    "AwsRoleSetupProvider",
    "aws_role_setup",
    "role_template",
    "storage_buckets",
]

AwsPurpose = Literal["functions", "bedrock", "storage", "all"]

# Each purpose's template, as shipped in `assets/aws` and as an operator
# publishes it for quick-create.
_PURPOSE_TEMPLATE: dict[str, str] = {
    "functions": "tamtree-lambda-role.yaml",
    "bedrock": "tamtree-bedrock-role.yaml",
    "storage": "tamtree-storage-role.yaml",
    "all": "tamtree-all-role.yaml",
}
# The parameters a purpose's command names beyond the three every role has.
# `BedrockModels` is spelled out although `*` is its default: it is the one a
# user narrows, and `aws cloudformation deploy` keeps a stack's previous value
# for anything the command leaves unsaid.
_PURPOSE_PARAMS: dict[str, dict[str, str]] = {
    "functions": {},
    "bedrock": {"BedrockModels": "*"},
    # The buckets come from the connection's `buckets` field when it has
    # been filled in, else the user types them (`_BUCKETS`).
    "storage": {"BucketNames": "", "Access": "read"},
    # All names its buckets only when the connection lists them: its S3 part
    # is optional, so the command stays generic rather than asking for any.
    "all": {"BedrockModels": "*", "BucketNames": "", "Access": "read"},
}
# A connection holds one role ARN, so `all` is one role, with a name of its own
# that says what it is for. The name still starts `tamtree-functions-`, so an
# operator's AssumeRole policy written for the Lambda role's prefix matches it.
# It is a different stack from a connection's Lambda one: that role is not
# changed, and the new role's ARN replaces it on the connection.
_PURPOSE_ROLE_NAME = {
    "functions": "functions",
    "bedrock": "bedrock",
    "storage": "storage",
    "all": "functions-all",
}

AWS_PURPOSE_CHOICE = SetupChoice(
    legend="What the role is for",
    default="functions",
    # Stored, so the connection's page keeps naming the template and the stack
    # of the role that was actually made.
    field="purpose",
    options=[
        SetupChoiceOption(
            value="functions",
            label="Lambda functions",
            description="Cloud Function steps call your functions whose names start with tamtree-.",
        ),
        SetupChoiceOption(
            value="bedrock",
            label="Bedrock models",
            description=(
                "Models sign in with this role. Enable each model once in your Bedrock "
                "console first."
            ),
        ),
        SetupChoiceOption(
            value="storage",
            label="Storage (S3 buckets)",
            description="S3 steps read, and optionally write, objects in the buckets you name.",
        ),
        SetupChoiceOption(
            value="all",
            label="All",
            description=(
                "One role for Lambda functions, Bedrock models and, if you name buckets, S3. "
                "It is a new role with its own stack: paste its ARN in step 2, in place of "
                "any role this connection had."
            ),
        ),
    ],
)

# Shown in a command wherever the user must put their own value. The stored
# default region replaces `<region>` when the connection has one; a profile is
# the user's machine's business, so it is always a placeholder.
_REGION = "<region>"
_PROFILE = "<profile>"
_BUCKETS = "<bucket names>"


def role_template(purpose: AwsPurpose = "functions") -> str:
    """The CloudFormation template for an `aws_role` connection's purpose, as
    shipped."""
    return (files("tamtree_server") / "assets" / "aws" / _PURPOSE_TEMPLATE[purpose]).read_text()


def _published_template(url: str, purpose: AwsPurpose) -> str:
    """Where a purpose's template is published. `TAMTREE_AWS_TEMPLATE_URL` is
    the Lambda functions template's URL, used as given; the others are
    published beside it under their own file names."""
    if purpose == "functions":
        return url
    parts = urlsplit(url)
    folder = parts.path.rpartition("/")[0]
    return urlunsplit(
        (parts.scheme, parts.netloc, f"{folder}/{_PURPOSE_TEMPLATE[purpose]}", "", "")
    )


@dataclass(frozen=True)
class AwsRoleSetup:
    """Everything the AWS half of a role connection needs, for one purpose."""

    purpose: AwsPurpose
    #: The name the purpose's template is downloaded and deployed under.
    template_file: str
    external_id: str
    principal_arn: str | None
    template_url: str | None
    quick_create_url: str | None
    stack_name: str
    cli_command: str
    role_arn_command: str
    #: What the user must replace in `cli_command` — and in
    #: `role_arn_command`, which names no principal, `target_placeholders`.
    placeholders: tuple[str, ...]
    target_placeholders: tuple[str, ...]


def _cli_target(region: str) -> tuple[str, tuple[str, ...]]:
    """`--region … --profile …`, and which of the two are still placeholders."""
    region = region.strip()
    flags = f"--region {region or _REGION} --profile {_PROFILE}"
    return flags, ((_PROFILE,) if region else (_REGION, _PROFILE))


async def aws_role_setup(fields: dict[str, str], purpose: AwsPurpose) -> AwsRoleSetup:
    external_id = fields.get("external_id", "")
    settings = Settings()
    principal = settings.aws_principal_arn.strip() or None
    if principal is None:
        from tamtree_nodes.functions.aws_identity import caller_principal_arn

        principal = await caller_principal_arn()
    template_url = settings.aws_template_url.strip() or None
    if template_url:
        template_url = _published_template(template_url, purpose)
    template_file = _PURPOSE_TEMPLATE[purpose]
    # One role and one stack per connection and purpose, named rather than
    # stack-derived: an operator's AssumeRole policy is usually scoped to a
    # `tamtree-*` name prefix, and each connection's role trusts a different
    # External ID, so two connections in one account cannot share a name.
    name = f"tamtree-{_PURPOSE_ROLE_NAME[purpose]}-{external_id.removeprefix('tamtree-')[:8]}"
    extra = dict(_PURPOSE_PARAMS[purpose])
    if "BucketNames" in extra:
        listed = storage_buckets(fields)
        if listed:
            extra["BucketNames"] = listed
        elif purpose == "storage":
            extra["BucketNames"] = _BUCKETS  # required: the user types them in
        else:
            # Optional: leave S3 out of the command (and the bucket settings
            # with it); the template's empty default grants no S3 access.
            extra = {key: value for key, value in extra.items() if key in ("BedrockModels",)}
    quick_create = None
    if template_url and principal:
        quick_create = (
            "https://console.aws.amazon.com/cloudformation/home#/stacks/quickcreate"
            f"?templateURL={quote(template_url, safe='')}"
            f"&stackName={name}"
            f"&param_TamtreePrincipalArn={quote(principal, safe='')}"
            f"&param_ExternalId={quote(external_id, safe='')}"
            f"&param_RoleName={name}"
        ) + "".join(
            # A placeholder is left out: the console asks for it.
            f"&param_{key}={quote(value, safe='')}"
            for key, value in extra.items()
            if value != _BUCKETS
        )
    # Quoted, so a shell does not glob `BedrockModels=*`.
    overrides = "".join(f" '{key}={value}'" for key, value in extra.items())
    target, target_placeholders = _cli_target(fields.get("region", ""))
    placeholders = target_placeholders
    if extra.get("BucketNames") == _BUCKETS:
        placeholders = (_BUCKETS, *placeholders)
    if principal is None:
        placeholders = ("<Tamtree principal ARN>", *placeholders)
    return AwsRoleSetup(
        purpose=purpose,
        template_file=template_file,
        external_id=external_id,
        principal_arn=principal,
        template_url=template_url,
        quick_create_url=quick_create,
        stack_name=name,
        cli_command=(
            f"aws cloudformation deploy --stack-name {name} "
            f"--template-file {template_file} --capabilities CAPABILITY_NAMED_IAM "
            f"--parameter-overrides TamtreePrincipalArn={principal or '<Tamtree principal ARN>'} "
            f"ExternalId={external_id} RoleName={name}{overrides} {target}"
        ),
        role_arn_command=(
            f"aws cloudformation describe-stacks --stack-name {name} "
            "--query \"Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue\" "
            f"--output text {target}"
        ),
        placeholders=placeholders,
        target_placeholders=target_placeholders,
    )


def storage_buckets(fields: dict[str, str]) -> str:
    """A storage connection's `buckets` field as the template's `BucketNames`:
    comma-separated, with no spaces or empty entries."""
    names = [name.strip() for name in fields.get("buckets", "").split(",")]
    return ",".join(name for name in names if name)


def _purpose(choice: str | None, stored: str | None = None) -> AwsPurpose:
    """The purpose asked for, else the connection's stored one, else the default."""
    for value in (choice, stored):
        if value in get_args(AwsPurpose):
            return value  # type: ignore[return-value]
    return AWS_PURPOSE_CHOICE.default  # type: ignore[return-value]


class AwsRoleSetupProvider:
    """`CredentialSetupProvider` for `aws_role`: step `create-role` hands out the
    role's trust details and how to deploy it; step `connect` says where the
    resulting Role ARN is."""

    name: ClassVar[str] = "aws_role"
    credential_types: ClassVar[tuple[str, ...]] = ("aws_role",)

    async def render(self, ctx: SetupContext, step_id: str, choice: str | None) -> list[SetupBlock]:
        if step_id not in ("create-role", "connect"):
            return []
        fields = dict(ctx.public_fields)
        # `connect` asks nothing itself: without a choice handed to it, it
        # follows what `create-role` stored.
        setup = await aws_role_setup(fields, _purpose(choice, fields.get("purpose")))
        if step_id == "create-role":
            return self._create_role(setup)
        return self._connect(setup)

    @staticmethod
    def _create_role(setup: AwsRoleSetup) -> list[SetupBlock]:
        blocks: list[SetupBlock] = [ValueBlock(label="External ID", value=setup.external_id)]
        if setup.principal_arn:
            blocks.append(ValueBlock(label="Tamtree's AWS principal", value=setup.principal_arn))
        else:
            blocks.append(
                NoticeBlock(
                    tone="warn",
                    title="This Tamtree has no AWS identity to share",
                    body=(
                        "Its operator must give it one before a role can trust it: an IAM "
                        "user's AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, or an EC2, ECS "
                        "or EKS role. A role the host gives every server does not count."
                    ),
                )
            )
        if setup.quick_create_url:
            blocks.append(
                LinkBlock(label="Launch in AWS", url=setup.quick_create_url, primary=True)
            )
            blocks.append(
                TextBlock(
                    body=(
                        "Review the stack in the CloudFormation console, tick the IAM "
                        "acknowledgement, and create it. Then go to step 2."
                    )
                )
            )
            return blocks
        blocks += [
            TextBlock(
                body=(
                    "Deploy the template with the AWS CLI, or upload it in the "
                    "CloudFormation console. Run the command from the folder you saved "
                    f"`{setup.template_file}` to."
                )
            ),
            DownloadBlock(
                label="Download template",
                filename=setup.template_file,
                body=role_template(setup.purpose),
                media_type="application/x-yaml",
            ),
            CommandBlock(
                label="CLI command",
                value=setup.cli_command,
                placeholders=list(setup.placeholders),
                note=(
                    "Use the profile of the AWS account the role belongs in, or drop "
                    "--profile to use your default credentials. IAM roles are global, "
                    "so any region works for the stack."
                ),
            ),
        ]
        return blocks

    @staticmethod
    def _connect(setup: AwsRoleSetup) -> list[SetupBlock]:
        return [
            HowtoBlock(
                title="Where to find the Role ARN",
                items=[
                    HowtoItem(
                        title="Launched with the button",
                        body=(
                            f"In the CloudFormation console, open the stack `{setup.stack_name}`, "
                            "then its Outputs tab. Copy the value of RoleArn."
                        ),
                    ),
                    HowtoItem(
                        title="Deployed with the CLI",
                        body="This prints the ARN once the stack is created:",
                        command=setup.role_arn_command,
                        placeholders=list(setup.target_placeholders),
                    ),
                    HowtoItem(
                        title="Using a role you made yourself",
                        body=(
                            "In the IAM console, open Roles and then the role. Its ARN is at "
                            "the top of the Summary. The role must trust Tamtree's principal "
                            "with this connection's External ID, from step 1."
                        ),
                    ),
                ],
            )
        ]
