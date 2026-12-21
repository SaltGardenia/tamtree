"""Credential types — the built-in set behind `/api/credentials`.

The **specs** moved to `tamtree_kernel.credential_types` so a plugin can
contribute its own type without a core commit; they are re-exported here so no
import breaks and both names refer to the same class. What stays is the built-in
vocabulary — `CREDENTIAL_TYPES` — and its LiteLLM glue, which are shipped content
rather than contracts.
"""

from collections.abc import Iterable

from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.credential_setup import CredentialSetupStep, TextBlock, ValueBlock
from tamtree_plugin_sdk.credential_types import CredentialFieldSpec, CredentialTypeSpec

from tamtree_server.credentials.setup_aws import AWS_PURPOSE_CHOICE

__all__ = [
    "AWS_SIGV4_RUNTIME_KEYS",
    "CREDENTIAL_TYPES",
    "CredentialFieldSpec",
    "CredentialTypeClash",
    "CredentialTypeSpec",
    "aws_credential_params",
    "merged_credential_types",
    "oauth_type_spec",
    "refuse_credential_type_clashes",
]


class CredentialTypeClash(RuntimeError):
    """Two contributors declare the same credential type name."""


# The subset of a decrypted `aws_sigv4` payload that becomes LiteLLM per-call
# params. An older payload may still carry the retired `aws_role_arn`
# and `aws_external_id`; they are ignored — a role is an `aws_role` connection.
AWS_SIGV4_RUNTIME_KEYS = (
    "aws_access_key_id",
    "aws_secret_access_key",
    "aws_session_token",
    "aws_region_name",
)


def aws_credential_params(payload: dict[str, str]) -> dict[str, str]:
    """The runtime SigV4 params from a decrypted `aws_sigv4` payload: the
    four LiteLLM keys, empties dropped, anything else ignored."""
    return {key: payload[key] for key in AWS_SIGV4_RUNTIME_KEYS if payload.get(key)}


CREDENTIAL_TYPES: dict[str, CredentialTypeSpec] = {
    "api_key": CredentialTypeSpec(
        type="api_key",
        display_name="API key",
        description="A secret token sent as a header or query parameter.",
        auth_kind="api_key",
        fields=[
            CredentialFieldSpec(name="api_key", label="API key", secret=True),
            CredentialFieldSpec(
                name="header_name",
                label="Header name",
                secret=False,
                required=False,
                placeholder="Authorization",
            ),
            CredentialFieldSpec(
                name="test_url",
                label="Test URL (optional)",
                secret=False,
                required=False,
                placeholder="https://api.example.com/health",
            ),
        ],
        test_url_field="test_url",
    ),
    "aws_sigv4": CredentialTypeSpec(
        type="aws_sigv4",
        # The same keys serve Cloud Function steps on AWS Lambda — the
        # workspace-configured path, needing no AWS identity on the Tamtree host.
        display_name="AWS access keys",
        description=(
            "Per-workspace AWS access keys, for Bedrock models and for Cloud Function "
            "steps that call AWS Lambda. For Lambda, the keys need lambda:ListFunctions "
            "and lambda:InvokeFunction."
        ),
        auth_kind="api_key",
        fields=[
            CredentialFieldSpec(
                name="aws_access_key_id",
                label="AWS access key ID",
                secret=False,
                placeholder="AKIA...",
            ),
            CredentialFieldSpec(
                name="aws_secret_access_key", label="AWS secret access key", secret=True
            ),
            CredentialFieldSpec(
                name="aws_session_token",
                label="AWS session token",
                secret=True,
                required=False,
            ),
            CredentialFieldSpec(
                name="aws_region_name",
                label="AWS region",
                secret=False,
                required=False,
                placeholder="us-east-1",
            ),
        ],
    ),
    "basic_auth": CredentialTypeSpec(
        type="basic_auth",
        display_name="Basic auth",
        description="Username and password for HTTP basic authentication.",
        auth_kind="basic",
        fields=[
            CredentialFieldSpec(name="username", label="Username", secret=False),
            CredentialFieldSpec(name="password", label="Password", secret=True),
            CredentialFieldSpec(
                name="test_url",
                label="Test URL (optional)",
                secret=False,
                required=False,
            ),
        ],
        test_url_field="test_url",
    ),
    # user-profile: a mail server Tamtree sends through. Settings → Email stores
    # the workspace's own one as a credential of this type (`mailer.py`).
    "smtp": CredentialTypeSpec(
        type="smtp",
        display_name="Mail server (SMTP)",
        description="An SMTP server Tamtree sends email through.",
        auth_kind="basic",
        fields=[
            CredentialFieldSpec(name="host", label="Host", secret=False),
            CredentialFieldSpec(name="port", label="Port", secret=False),
            CredentialFieldSpec(name="security", label="Security", secret=False),
            CredentialFieldSpec(name="username", label="Username", secret=False, required=False),
            CredentialFieldSpec(name="password", label="Password", secret=True, required=False),
        ],
    ),
    # The secret a webhook trigger checks inbound deliveries against. Never
    # sent anywhere — `auth_kind="api_key"` with no `api_key` field contributes
    # no outbound header — only read by the ingress (`webhook.py`).
    "webhook_secret": CredentialTypeSpec(
        type="webhook_secret",
        display_name="Webhook signing secret",
        description=(
            "A shared secret the sender uses to sign each webhook delivery, so "
            "Tamtree can refuse requests that did not come from them."
        ),
        auth_kind="api_key",
        fields=[CredentialFieldSpec(name="secret", label="Signing secret", secret=True)],
    ),
    "bearer": CredentialTypeSpec(
        type="bearer",
        display_name="Bearer token",
        description="A bearer token sent in the Authorization header.",
        auth_kind="bearer",
        fields=[
            CredentialFieldSpec(name="token", label="Token", secret=True),
            CredentialFieldSpec(
                name="test_url",
                label="Test URL (optional)",
                secret=False,
                required=False,
            ),
        ],
        test_url_field="test_url",
    ),
    # The key behind the built-in `web_search` tool. A workspace
    # holding one of these has web search set up; Tavily's own `search`
    # provider (`tamtree_ai.providers.search`) reads `api_key`.
    "tavily": CredentialTypeSpec(
        type="tavily",
        display_name="Tavily API key",
        description=(
            "Web search for agents (the built-in web_search tool). The free tier"
            " covers 1,000 searches a month; get a key at tavily.com."
        ),
        auth_kind="api_key",
        fields=[CredentialFieldSpec(name="api_key", label="API key", secret=True)],
    ),
    "oauth2": CredentialTypeSpec(
        type="oauth2",
        display_name="OAuth2",
        description="Connect via OAuth 2.0 authorization code flow with managed redirect.",
        auth_kind="oauth2",
        fields=[
            CredentialFieldSpec(name="client_id", label="Client ID", secret=False),
            CredentialFieldSpec(name="client_secret", label="Client secret", secret=True),
            CredentialFieldSpec(name="authorize_url", label="Authorize URL", secret=False),
            CredentialFieldSpec(name="token_url", label="Token URL", secret=False),
            CredentialFieldSpec(
                name="scopes",
                label="Scopes",
                secret=False,
                required=False,
                placeholder="read write",
            ),
            CredentialFieldSpec(
                name="test_url",
                label="Userinfo URL (optional)",
                secret=False,
                required=False,
                placeholder="https://api.example.com/user",
            ),
        ],
        test_url_field="test_url",
    ),
}

_CONNECTOR_TYPES: dict[str, CredentialTypeSpec] = {
    "slack_api": CredentialTypeSpec(
        type="slack_api",
        display_name="Slack API",
        description="Bot or user OAuth token for the Slack Web API.",
        auth_kind="bearer",
        fields=[CredentialFieldSpec(name="token", label="Token", secret=True)],
    ),
    "github_api": CredentialTypeSpec(
        type="github_api",
        display_name="GitHub API",
        description="Personal access token or OAuth token for GitHub REST API.",
        auth_kind="bearer",
        fields=[CredentialFieldSpec(name="token", label="Token", secret=True)],
    ),
    "telegram_bot": CredentialTypeSpec(
        type="telegram_bot",
        display_name="Telegram bot",
        description="Bot token from BotFather.",
        auth_kind="bearer",
        fields=[CredentialFieldSpec(name="token", label="Bot token", secret=True)],
    ),
    "notion_api": CredentialTypeSpec(
        type="notion_api",
        display_name="Notion integration",
        description="Internal integration secret for the Notion API.",
        auth_kind="bearer",
        fields=[CredentialFieldSpec(name="token", label="Integration secret", secret=True)],
    ),
    "google_api": CredentialTypeSpec(
        type="google_api",
        display_name="Google API",
        description="OAuth2 access to Google APIs (Gmail, Sheets, …).",
        auth_kind="oauth2",
        fields=[
            CredentialFieldSpec(name="client_id", label="Client ID", secret=False),
            CredentialFieldSpec(name="client_secret", label="Client secret", secret=True),
            CredentialFieldSpec(
                name="authorize_url",
                label="Authorize URL",
                secret=False,
                placeholder="https://accounts.google.com/o/oauth2/v2/auth",
            ),
            CredentialFieldSpec(
                name="token_url",
                label="Token URL",
                secret=False,
                placeholder="https://oauth2.googleapis.com/token",
            ),
            CredentialFieldSpec(
                name="scopes",
                label="Scopes",
                secret=False,
                required=False,
                placeholder="https://www.googleapis.com/auth/spreadsheets",
            ),
        ],
    ),
    # Moved into core from the shortvideo plugin, with its
    # shape unchanged so every key already saved keeps working: one secret
    # field holding the whole key file, because the credential form's inputs
    # strip the PEM's newlines on paste and the JSON file keeps them escaped.
    "google_service_account": CredentialTypeSpec(
        type="google_service_account",
        display_name="Google service account",
        description=(
            "The whole JSON key file downloaded from a Google Cloud service account. "
            "Google Sheets steps read the sheets shared with its email (it ends in "
            ".iam.gserviceaccount.com); other steps use it for Google Cloud APIs such "
            "as Text-to-Speech. Grant it the narrowest role that works, in a project "
            "used for nothing else."
        ),
        auth_kind="api_key",
        fields=[
            CredentialFieldSpec(
                name="service_account_json",
                label="Service account key (JSON)",
                secret=True,
                required=True,
                # Not a JSON sample: the key file's type/service-account pair
                # is what image secret scanners match as a leaked GCP key.
                placeholder="Paste the JSON key file you downloaded from Google Cloud",
            ),
        ],
    ),
    # sheet-records 3b: a service account Tamtree makes for this workspace in
    # the operator's bot project, and acts as when a step needs it — no key is
    # stored or pasted. The email is written on create (`ensure_workspace_bot`)
    # and derived from the workspace id, so the worker can refuse one that is
    # not this workspace's. One bot per workspace, whatever the connection count.
    "google_workspace_bot": CredentialTypeSpec(
        type="google_workspace_bot",
        display_name="Google (Tamtree bot)",
        description=(
            "A Google account Tamtree makes for this workspace. Share a sheet with its "
            "email as an Editor and your Google Sheets steps can use it. Nothing to "
            "download or paste. Available where whoever runs Tamtree has set it up."
        ),
        auth_kind="api_key",
        fields=[
            CredentialFieldSpec(
                name="client_email",
                label="Bot email",
                secret=False,
                generated=True,
            ),
        ],
        setup=[
            CredentialSetupStep(
                id="share",
                title="Share your sheet with the bot",
                description=(
                    "Open the sheet in Google Sheets, choose Share, and add this address "
                    "as an Editor. Do the same for every sheet your steps use."
                ),
                blocks=[
                    ValueBlock(label="Bot email", value="{client_email}"),
                    TextBlock(
                        body=(
                            "The bot can open only the sheets shared with it. A new bot can "
                            "take a minute before Google lets Tamtree use it."
                        )
                    ),
                ],
            ),
            CredentialSetupStep(
                id="test",
                title="Test the connection",
                description="Tamtree asks Google for a token as the bot.",
                action="test",
            ),
        ],
    ),
    "aws_s3": CredentialTypeSpec(
        type="aws_s3",
        display_name="AWS S3 (and S3-compatible)",
        description="Access key pair for S3 or any S3-compatible object store.",
        auth_kind="api_key",
        fields=[
            CredentialFieldSpec(name="access_key_id", label="Access key ID", secret=False),
            CredentialFieldSpec(name="secret_access_key", label="Secret access key", secret=True),
            CredentialFieldSpec(
                name="region",
                label="Region",
                secret=False,
                required=False,
                placeholder="us-east-1",
            ),
            # The S3 nodes have always read this — `_s3_endpoint` in
            # `tamtree_nodes.connectors.launch` builds the client against it and
            # validates it for egress — but it was never declared, so the form
            # could not collect it and a non-AWS store was unreachable through
            # the UI. Declaring it is what makes MinIO, Ceph and the rest
            # configurable; the code path it feeds is unchanged.
            CredentialFieldSpec(
                name="endpoint_url",
                label="Endpoint URL",
                secret=False,
                required=False,
                placeholder="https://s3.amazonaws.com (blank) — or http://minio:9000",
            ),
        ],
    ),
    "postgres": CredentialTypeSpec(
        type="postgres",
        display_name="Postgres",
        description="Database connection for read-only SELECT queries.",
        auth_kind="basic",
        fields=[
            CredentialFieldSpec(name="host", label="Host", secret=False),
            CredentialFieldSpec(name="port", label="Port", secret=False, required=False),
            CredentialFieldSpec(name="database", label="Database", secret=False),
            CredentialFieldSpec(name="username", label="Username", secret=False),
            CredentialFieldSpec(name="password", label="Password", secret=True),
        ],
    ),
    # One endpoint the Cloud Function step calls. The token and the
    # signature only ever go to this URL's own host (the `https` provider
    # refuses any other origin and does not follow redirects).
    "https_function": CredentialTypeSpec(
        type="https_function",
        display_name="HTTPS function",
        description=(
            "A function endpoint the Cloud Function step calls. Each request is signed "
            "with Standard Webhooks when a signing secret is set."
        ),
        auth_kind="bearer",
        fields=[
            CredentialFieldSpec(
                name="url",
                label="Endpoint URL",
                secret=False,
                placeholder="https://fn.example.com/run",
            ),
            CredentialFieldSpec(
                name="signing_secret",
                label="Signing secret",
                secret=True,
                required=False,
                placeholder="whsec_…",
            ),
            CredentialFieldSpec(
                name="token",
                label="Bearer token (optional)",
                secret=True,
                required=False,
            ),
            # Whether a callback to a waiting step must carry a valid
            # Standard Webhooks signature made with the signing secret. On
            # whenever a secret is set, unless this says "no".
            CredentialFieldSpec(
                name="require_signed_callbacks",
                label="Require signed callbacks (yes/no)",
                secret=False,
                required=False,
                placeholder="yes",
            ),
        ],
    ),
    # A knowledge base on the core `http` provider. Same
    # shape as `https_function` and for the same reason: the URL is on the
    # credential, so the token and the signature only ever go to its origin.
    "knowledge_http": CredentialTypeSpec(
        type="knowledge_http",
        display_name="Knowledge service (HTTP)",
        description=(
            "A service that stores and searches your knowledge, speaking Tamtree's "
            "knowledge HTTP contract. Requests are signed with Standard Webhooks when "
            "a signing secret is set."
        ),
        auth_kind="bearer",
        fields=[
            CredentialFieldSpec(
                name="url",
                label="Service URL",
                secret=False,
                placeholder="https://knowledge.example.com",
            ),
            CredentialFieldSpec(
                name="token",
                label="Bearer token (optional)",
                secret=True,
                required=False,
            ),
            CredentialFieldSpec(
                name="signing_secret",
                label="Signing secret (optional)",
                secret=True,
                required=False,
                placeholder="whsec_…",
            ),
        ],
    ),
    # A role in the customer's AWS account that Tamtree assumes — no
    # keys stored. The ExternalId is generated per connection and never
    # editable, which is what makes it a confused-deputy guard rather than a
    # password: a second connection pointing at the same role gets a different
    # id, and the role's trust policy only matches the one it was given.
    "aws_role": CredentialTypeSpec(
        type="aws_role",
        display_name="AWS role",
        description=(
            "A role in your AWS account that Tamtree assumes to call your Lambda "
            "functions or Bedrock models, or to use your S3 buckets. No access keys "
            "are stored."
        ),
        auth_kind="api_key",
        fields=[
            # Required to finish setup, not to save: it is collected by the
            # `connect` step, after the save that generates the External ID the
            # role's trust policy needs. Until then the connection is listed as
            # "Finish setup", and its Test and any call refuse it.
            CredentialFieldSpec(
                name="role_arn",
                label="Role ARN",
                secret=False,
                masked=True,
                required=True,
                placeholder="arn:aws:iam::123456789012:role/tamtree-functions",
            ),
            CredentialFieldSpec(
                name="external_id",
                label="External ID",
                secret=False,
                generated=True,
            ),
            CredentialFieldSpec(
                name="region",
                label="Default region",
                secret=False,
                required=False,
                placeholder="us-east-1",
            ),
            # Storage roles only: the buckets the role was made for. The Test
            # checks each, and the setup command fills `BucketNames` from it.
            # Like `purpose`, it grants nothing; the role's own policy does.
            CredentialFieldSpec(
                name="buckets",
                label="S3 buckets (storage roles only)",
                secret=False,
                required=False,
                placeholder="renders,exports",
            ),
            # What `create-role` was last set to (`AWS_PURPOSE_CHOICE.field`):
            # which template and stack the connection's page names. It records
            # what was chosen, and grants nothing — the role's own policy does.
            CredentialFieldSpec(
                name="purpose",
                label="What the role is for",
                secret=False,
                required=False,
            ),
        ],
        # The save is the boundary. The region is known before anything exists
        # in AWS, so the new form asks for it, and the commands the next steps
        # hand out already carry it; the Role ARN cannot exist until the role
        # does, so it waits for `connect`.
        setup=[
            CredentialSetupStep(
                id="region",
                title="Region",
                description=(
                    "Where your Lambda functions run, or where your Bedrock models are "
                    "called. The setup commands use it too. You can leave it empty and "
                    "choose later."
                ),
                stage="create",
                fields=["region"],
            ),
            CredentialSetupStep(
                id="create-role",
                title="Create the role in AWS",
                description=(
                    "Tamtree calls your Lambda functions or Bedrock models, or uses your S3 "
                    "buckets, through a role in your account. The role trusts Tamtree only "
                    "together with this connection's External ID."
                ),
                provider="aws_role",
                choice=AWS_PURPOSE_CHOICE,
            ),
            CredentialSetupStep(
                id="connect",
                title="Connect the role",
                description=(
                    "Paste the ARN of the role you created. For a storage role, also list "
                    "its buckets, separated by commas."
                ),
                fields=["role_arn", "buckets"],
                provider="aws_role",
            ),
            CredentialSetupStep(
                id="test",
                title="Test the connection",
                description=(
                    "Tamtree assumes the role, and checks that the role refuses Tamtree "
                    "without this connection's External ID."
                ),
                action="test",
            ),
        ],
    ),
}

CREDENTIAL_TYPES.update(_CONNECTOR_TYPES)


def merged_credential_types(
    registry: PluginRegistry | None = None,
    *,
    declarative: Iterable[CredentialTypeSpec] = (),
) -> dict[str, CredentialTypeSpec]:
    """The full credential-type vocabulary: built-in, then contributed.

    Ordering is built-ins first so the shipped types stay at the top of the
    picker; contributions follow in registration order. Nothing overwrites
    anything — `refuse_credential_type_clashes` has already made a clash a boot
    failure, so a merge here can never be the place a type is silently shadowed.
    """
    merged = dict(CREDENTIAL_TYPES)
    if registry is not None:
        merged.update(registry.credential_types())
    for spec in declarative:
        merged[spec.type] = spec
    return merged


def oauth_type_spec(
    type_name: str,
    registry: PluginRegistry | None = None,
    *,
    declarative: Iterable[CredentialTypeSpec] = (),
) -> CredentialTypeSpec | None:
    """The spec for `type_name` when it is an OAuth2 type, else `None`.

    The single gate for every OAuth surface (authorize, callback, refresh,
    status, probe, outbound headers). OAuth is a property of the spec's
    `auth_kind`, **not** of the type being named `oauth2` — `google_api` ships
    built-in and a plugin may contribute `linkedin_api`, both `auth_kind`
    `oauth2` with names of their own. Keying on the name left those half-wired:
    connectable in the picker, 422 on authorize.
    """
    spec = merged_credential_types(registry, declarative=declarative).get(type_name)
    if spec is None or spec.auth_kind != "oauth2":
        return None
    return spec


def refuse_credential_type_clashes(registry: PluginRegistry) -> None:
    """Stop the boot if a plugin contributes a type name that already exists.

    The registry refuses plugin-vs-plugin clashes itself; this is the other half
    — plugin-vs-built-in. Deliberately not last-write-wins, and deliberately
    asymmetric with knowledge sources, where code *does* win a clash: a source
    has a privilege ordering to appeal to, a credential type does not. Shadowing
    one would store a user's secret in a differently-shaped record than the form
    they filled in, so the ambiguity has to stop the boot.
    """
    contributors = registry.credential_type_plugins()
    for name in sorted(set(registry.credential_types()) & set(CREDENTIAL_TYPES)):
        raise CredentialTypeClash(
            f"plugin {contributors.get(name, '?')!r} contributes credential type {name!r}, "
            "which is already a built-in type — refused at boot. Rename the contributed "
            "type; a shadowed credential type would store a secret in the wrong shape."
        )
