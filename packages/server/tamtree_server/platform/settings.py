"""Settings — the only module that reads the environment."""

import os
from pathlib import Path
from typing import Any, TypedDict

from pydantic import AliasChoices, Field
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

#: The git hosts a stored credential may be sent to when `TAMTREE_SKILL_CREDENTIAL_HOSTS`
#: is unset — the three the private-repo import was built for. Named here rather
#: than inlined as a default string so the settings test and the API error
#: message quote the same list.
DEFAULT_SKILL_CREDENTIAL_HOSTS = ("github.com", "gitlab.com", "bitbucket.org")


def _env_aliases(field: FieldInfo) -> list[str]:
    """Every environment variable name a field can be read from."""
    alias = field.validation_alias
    if isinstance(alias, AliasChoices):
        return [str(choice) for choice in alias.choices]
    return [str(alias)] if alias else []


class _FileBackedEnvSource(PydanticBaseSettingsSource):
    """Reads any setting from a file named by `<ENV_VAR>_FILE`.

    The point is to keep secrets out of the process environment. A value passed
    as `TAMTREE_ROOT_KEY=...` is visible to anyone who can run `docker inspect`
    and lands in shell history; `TAMTREE_ROOT_KEY_FILE=/run/secrets/root_key`
    leaves only a path there. That is what lets the production Compose overlay
    use `secrets:` — Docker mounts each secret as a file, and this is the half
    that reads it.

    Applies to **every** field, not a curated list of the secret-shaped ones:
    a curated list is a thing to forget to update, and there is no harm in
    supporting the indirection for a log level nobody will ever use it for.

    `<VAR>_FILE` wins over a directly-set `<VAR>`. The two are not meant to be
    combined, and if an operator has set both, honouring the file is the safer
    reading of the intent. Only a trailing newline is stripped — editors add
    those, and a secret's interior whitespace is the operator's business.
    """

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        # Required by the base class, but this source resolves everything in
        # __call__ (one pass over the fields) rather than per field.
        raise NotImplementedError

    def __call__(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for field in self.settings_cls.model_fields.values():
            for alias in _env_aliases(field):
                path = os.environ.get(f"{alias}_FILE")
                if not path:
                    continue
                try:
                    # Keyed by the alias, not the field name: these fields
                    # declare a validation_alias, so that is the name the model
                    # resolves them under.
                    values[alias] = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
                except OSError as exc:
                    # Failing loudly beats booting with a silently empty
                    # secret: an unreadable root key would surface much later
                    # as undecryptable credentials.
                    raise RuntimeError(
                        f"{alias}_FILE is set but {path} could not be read: {exc}"
                    ) from exc
                break
        return values


class PoolSizing(TypedDict):
    """`db.create_engine`'s pool keywords, from `Settings.db_pool`."""

    pool_size: int
    max_overflow: int
    pool_timeout_s: float


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Ahead of `env_settings`, because earlier sources win: `<VAR>_FILE`
        # takes precedence over a directly-set `<VAR>` (see the source's docs).
        return (
            init_settings,
            _FileBackedEnvSource(settings_cls),
            env_settings,
            dotenv_settings,
            file_secret_settings,
        )

    # `database_url` is the
    # **admin/owner** connection — it owns the schema and can create roles, so
    # it is used ONLY by migrations, first-boot bootstrap, and the cross-
    # workspace `tamtree keys|seed|template` CLIs. Every request/activity path
    # connects through a `NOBYPASSRLS` runtime role instead (below), so RLS
    # actually enforces in production rather than being bypassed by a superuser.
    database_url: str = Field(
        default="postgresql+asyncpg://tamtree:tamtree@localhost:5432/tamtree",
        validation_alias=AliasChoices("TAMTREE_DATABASE_URL", "DATABASE_URL"),
    )
    # The api + webhook request role (`tamtree_app`, NOBYPASSRLS). Defaults to
    # the admin URL so a single-superuser dev box still boots; deployments point
    # it at a non-owner login (see deploy/*). The prod boot guard
    # (`require_non_superuser`) refuses to start if this resolves to a
    # superuser/BYPASSRLS role — the guard that stops the RLS-inert regression.
    database_url_runtime: str = Field(default="", validation_alias="TAMTREE_DATABASE_URL_RUNTIME")
    # The Temporal worker role (`tamtree_engine`, NOBYPASSRLS): the combined
    # worker's run/flow/eval/knowledge stores and the crew runner's handed
    # stores all connect through this. Defaults to the admin URL for dev.
    engine_database_url: str = Field(default="", validation_alias="TAMTREE_ENGINE_DATABASE_URL")
    # The ai-worker thread-store connection — the dedicated
    # `tamtree_threads` role that owns the `threads` schema. Only the ai-worker
    # thread pool should ever hold this. Defaults to the admin URL for a
    # single-superuser dev box (the schema owner can always reach it).
    threads_database_url: str = Field(default="", validation_alias="TAMTREE_THREADS_DATABASE_URL")
    redis_url: str = Field(
        default="redis://localhost:6379/0",
        validation_alias=AliasChoices("TAMTREE_REDIS_URL", "REDIS_URL"),
    )
    # The run event streams' Redis connections, per API process. Each open
    # stream holds a connection while it waits for events (and a token stream
    # one more for its subscription); past the cap a new one waits up to
    # `redis_pool_timeout_s` for a free connection instead of opening another,
    # so a burst of open run pages cannot use up the Redis server's clients.
    redis_max_connections: int = Field(
        default=500, ge=1, validation_alias="TAMTREE_REDIS_MAX_CONNECTIONS"
    )
    redis_pool_timeout_s: float = Field(
        default=5, gt=0, validation_alias="TAMTREE_REDIS_POOL_TIMEOUT_S"
    )
    object_store_url: str = Field(
        default="file://.tamtree/objects",  # single-node dev backend
        validation_alias=AliasChoices("TAMTREE_OBJECT_STORE", "OBJECT_STORE"),
    )
    # Set true in any multi-node shape (the Helm/`scale` split).
    # It refuses a `file://` object store at boot — a shared local volume can't
    # back pods on different nodes, so multi-node requires `s3://`.
    multi_node: bool = Field(default=False, validation_alias="TAMTREE_MULTI_NODE")
    # Optional S3-compatible endpoint for the `s3://` object store. Empty ⇒ real
    # AWS S3; set to e.g. http://minio:9000 (MinIO) or an R2/GCS S3 endpoint.
    # Region + credentials come from the standard AWS_* env (boto3 chain).
    s3_endpoint_url: str = Field(
        default="",
        validation_alias=AliasChoices("TAMTREE_S3_ENDPOINT_URL", "AWS_ENDPOINT_URL_S3"),
    )
    s3_region: str = Field(
        default="",
        validation_alias=AliasChoices("TAMTREE_S3_REGION", "AWS_REGION"),
    )
    # Age (days) an orphan `ws/{ws}/binary/{id}` scratch object must
    # exceed before the daily GC sweep reclaims it. Must stay well above the max
    # run/conversation lifetime so a still-live BinaryRef is never reclaimed.
    binary_gc_ttl_days: int = Field(default=30, validation_alias="TAMTREE_BINARY_GC_TTL_DAYS")
    # When on (S3 deployments opt in), asset downloads redirect
    # to a short-TTL presigned S3 URL instead of proxying bytes through the API.
    # Default OFF so self-hosted and `file://` keep the proxy-stream path and
    # no bearer URL is ever minted. The URL is a bearer capability, so the TTL is
    # deliberately short (seconds).
    asset_presign: bool = Field(default=False, validation_alias="TAMTREE_ASSET_PRESIGN")
    asset_url_ttl_s: int = Field(default=300, validation_alias="TAMTREE_ASSET_URL_TTL_S")
    # How long an OAuth authorize may sit unfinished before its `state` is
    # refused at the callback. Ten minutes covers a slow consent screen; an
    # abandoned state should not stay redeemable indefinitely.
    oauth_state_ttl_s: int = Field(default=600, validation_alias="TAMTREE_OAUTH_STATE_TTL_S")
    # How retrieval treats the customer's store. Per
    # stage: a timeout per attempt, retries on transient failures only, and a
    # breaker that stops calling a store that keeps failing. A KB may override
    # the budget under `provider_config["budget"]`.
    retrieval_timeout_s: float = Field(default=10.0, validation_alias="TAMTREE_RETRIEVAL_TIMEOUT_S")
    retrieval_retries: int = Field(default=1, validation_alias="TAMTREE_RETRIEVAL_RETRIES")
    retrieval_backoff_s: float = Field(default=0.2, validation_alias="TAMTREE_RETRIEVAL_BACKOFF_S")
    kb_breaker_failures: int = Field(default=5, validation_alias="TAMTREE_KB_BREAKER_FAILURES")
    kb_breaker_window_s: float = Field(default=60.0, validation_alias="TAMTREE_KB_BREAKER_WINDOW_S")
    kb_breaker_cooldown_s: float = Field(
        default=30.0, validation_alias="TAMTREE_KB_BREAKER_COOLDOWN_S"
    )
    env: str = Field(default="dev", validation_alias="TAMTREE_ENV")
    log_level: str = Field(default="info", validation_alias="TAMTREE_LOG_LEVEL")
    jwt_secret: str = Field(default="", validation_alias="TAMTREE_JWT_SECRET")
    root_key: str = Field(default="", validation_alias="TAMTREE_ROOT_KEY")
    # Root rotation: during a `tamtree keys rotate-root` the operator
    # sets the previous root key here so DEKs still wrapped under it stay
    # decryptable until they are re-wrapped.
    root_key_previous: str = Field(default="", validation_alias="TAMTREE_ROOT_KEY_PREVIOUS")
    # Each engine's connection pool, per process.
    # The API holds two engines (owner and runtime) and the worker one, so a
    # process can open up to 2 x (size + overflow) connections. The budget for a
    # whole deployment is in https://docs.tamtree.io/self-hosting/size-and-cost/sizing/.
    db_pool_size: int = Field(default=5, ge=1, validation_alias="TAMTREE_DB_POOL_SIZE")
    db_max_overflow: int = Field(default=10, ge=0, validation_alias="TAMTREE_DB_MAX_OVERFLOW")
    db_pool_timeout_s: float = Field(default=30, gt=0, validation_alias="TAMTREE_DB_POOL_TIMEOUT_S")
    # Activities one worker runs at once, per task queue. 0 (the default)
    # derives it from the pool: twice its size plus overflow, since an activity
    # holds a connection only while a query runs and spends most of its time on
    # model calls and HTTP. Temporal's own default (100 per queue, with a worker
    # serving up to five queues) could put hundreds of activities on 15
    # connections, which then wait out the pool timeout and fail.
    # `lock_timeout` for migrations, any
    # Postgres interval ("10s", "1min"); "0" waits forever, as before.
    migration_lock_timeout: str = Field(
        default="10s",
        pattern=r"^\d+\s*(ms|s|min|h)?$",
        validation_alias="TAMTREE_MIGRATION_LOCK_TIMEOUT",
    )
    worker_max_concurrent_activities: int = Field(
        default=0, ge=0, validation_alias="TAMTREE_WORKER_MAX_CONCURRENT_ACTIVITIES"
    )
    # Database guardrails, per runtime connection (any Postgres interval; "0"
    # turns one off). Without them one heavy query holds a pool slot for as
    # long as it likes, and a leaked open transaction holds its locks and
    # blocks vacuum forever. The request path (api, webhook) gets a short
    # statement budget; the worker a longer one, since sweeps and ingest run
    # bulk statements. The idle-in-transaction limit is generous on purpose:
    # it exists to end a leaked transaction, not to police a slow one.
    db_statement_timeout: str = Field(
        default="30s",
        pattern=r"^\d+\s*(ms|s|min|h)?$",
        validation_alias="TAMTREE_DB_STATEMENT_TIMEOUT",
    )
    worker_db_statement_timeout: str = Field(
        default="5min",
        pattern=r"^\d+\s*(ms|s|min|h)?$",
        validation_alias="TAMTREE_WORKER_DB_STATEMENT_TIMEOUT",
    )
    db_idle_in_transaction_timeout: str = Field(
        default="5min",
        pattern=r"^\d+\s*(ms|s|min|h)?$",
        validation_alias="TAMTREE_DB_IDLE_IN_TRANSACTION_TIMEOUT",
    )
    # JIT compiles mid-cost OLTP queries (the list pages) for longer than it
    # saves; off unless an operator measures otherwise.
    db_jit: bool = Field(default=False, validation_alias="TAMTREE_DB_JIT")

    def db_session_settings(self, *, worker: bool = False) -> dict[str, str]:
        """The per-connection Postgres settings for a runtime engine
        (`db.create_engine(server_settings=...)`): the request path's when
        `worker` is false, the worker's otherwise."""
        return {
            "statement_timeout": (
                self.worker_db_statement_timeout if worker else self.db_statement_timeout
            ),
            "idle_in_transaction_session_timeout": self.db_idle_in_transaction_timeout,
            "jit": "on" if self.db_jit else "off",
        }

    def worker_activity_concurrency(self) -> int:
        return self.worker_max_concurrent_activities or 2 * (
            self.db_pool_size + self.db_max_overflow
        )

    def db_pool(self) -> "PoolSizing":
        """The pool keywords for `db.create_engine`."""
        return {
            "pool_size": self.db_pool_size,
            "max_overflow": self.db_max_overflow,
            "pool_timeout_s": self.db_pool_timeout_s,
        }

    public_url: str = Field(default="http://localhost:5173", validation_alias="TAMTREE_PUBLIC_URL")
    # The origin webhook links are minted
    # on (resume and test-capture URLs), when webhooks are served from their own
    # host, e.g. `https://hooks.example.com`. Then an authored webhook reply can
    # never run on the studio's origin, whatever its headers. Empty: the studio's
    # own `public_url`, as before.
    webhook_public_url: str = Field(default="", validation_alias="TAMTREE_WEBHOOK_PUBLIC_URL")

    def webhook_url(self) -> str:
        """The base for public webhook links."""
        return self.webhook_public_url or self.public_url

    # The instance-wide mail server's host: used by any workspace whose admin
    # has not set one in Settings -> Email. Empty: none, and a workspace without
    # its own server sends no mail. Needs `TAMTREE_SMTP_FROM_ADDRESS` too.
    smtp_host: str = Field(default="", validation_alias="TAMTREE_SMTP_HOST")
    # The instance mail server's port: 25, 465, 587 or 2525 (and 1025 outside prod).
    smtp_port: int = Field(default=587, validation_alias="TAMTREE_SMTP_PORT")
    # `starttls`, `ssl` or `none`.
    smtp_security: str = Field(default="starttls", validation_alias="TAMTREE_SMTP_SECURITY")
    # Leave empty for a relay that takes mail without signing in.
    smtp_username: str = Field(default="", validation_alias="TAMTREE_SMTP_USERNAME")
    smtp_password: str = Field(default="", validation_alias="TAMTREE_SMTP_PASSWORD")
    # The From address of mail sent through the instance mail server.
    smtp_from_address: str = Field(default="", validation_alias="TAMTREE_SMTP_FROM_ADDRESS")
    smtp_from_name: str = Field(default="Tamtree", validation_alias="TAMTREE_SMTP_FROM_NAME")
    # How often the API looks for approvals and failed runs to email people
    # about (`notifications.py`). 0 turns notification mail off.
    notification_sweep_seconds: float = Field(
        default=30.0, validation_alias="TAMTREE_NOTIFICATION_SWEEP_SECONDS"
    )

    # sheet-records 3b: the Google Cloud project where Tamtree makes one bot
    # (service account) per workspace. Empty ⇒ no "Google (Tamtree bot)"
    # connections; the key of the identity that makes and acts as them is the
    # standard GOOGLE_APPLICATION_CREDENTIALS, read where it is used.
    google_bot_project: str = Field(default="", validation_alias="TAMTREE_GOOGLE_BOT_PROJECT")
    # Wave C (catalog federation): the instance default for the public catalog
    # index. This is only a *default* — the feature is gated by the workspace
    # setting `community_catalog_enabled`, never by the presence of this URL,
    # so shipping a real default here turns nothing on. A workspace may point
    # at its own mirror (`community_catalog_url`), which is how an air-gapped
    # org gets a private catalog without us building one.
    registry_url: str = Field(
        default="https://registry.tamtree.dev/catalog-index.json",
        validation_alias="TAMTREE_REGISTRY_URL",
    )
    # The pinned Tamtree release public key the catalog index is verified
    # against — raw Ed25519, base64. **Empty by default,
    # and an empty key is a hard verification failure, not a bypass**: an
    # instance that cannot verify shows nothing from the index and says why,
    # because falling back to unverified catalog content is the one thing the
    # catalog must never do. Set it to point at a mirror signed by a different key.
    registry_public_key: str = Field(default="", validation_alias="TAMTREE_REGISTRY_PUBLIC_KEY")
    temporal_address: str = Field(
        default="localhost:7233", validation_alias="TAMTREE_TEMPORAL_ADDRESS"
    )
    temporal_namespace_runs: str = Field(
        default="tamtree-runs", validation_alias="TAMTREE_TEMPORAL_NAMESPACE_RUNS"
    )
    temporal_namespace_system: str = Field(
        default="tamtree-system", validation_alias="TAMTREE_TEMPORAL_NAMESPACE_SYSTEM"
    )
    ws_max_concurrent_heavy: int = Field(
        default=4, validation_alias="TAMTREE_WS_MAX_CONCURRENT_HEAVY"
    )
    # Space a crew's model calls on one provider
    # key to this many a minute, across every worker. Unset: no spacing, only
    # the shared cooldown a provider's 429 starts.
    crew_provider_rpm: int | None = Field(
        default=None, ge=1, validation_alias="TAMTREE_CREW_PROVIDER_RPM"
    )
    # The longest one step may run. Save refuses a larger `timeout_s`; the
    # engine clamps a flow stored before the ceiling existed.
    max_step_timeout_s: int = Field(
        default=900, ge=1, validation_alias="TAMTREE_MAX_STEP_TIMEOUT_S"
    )
    egress_block_private: bool | None = Field(
        default=None, validation_alias="TAMTREE_EGRESS_BLOCK_PRIVATE"
    )
    # Cloud Functions on AWS. The principal a customer's role trusts —
    # this Tamtree's own AWS identity. Blank asks STS who we are
    # (GetCallerIdentity), which is right for an IAM user or a role without a
    # path. Pin it for a role with an IAM path (STS's answer drops the path) and
    # on a hosted install, so the published value never drifts.
    aws_principal_arn: str = Field(default="", validation_alias="TAMTREE_AWS_PRINCIPAL_ARN")
    # Where the Lambda functions role template (`tamtree-lambda-role.yaml`) is
    # published for CloudFormation quick-create, which only accepts an S3 URL.
    # The Bedrock and the combined templates are read from the same folder,
    # under their own names. Blank: the setup screen hands out the template
    # body and a CLI command instead of a one-click link.
    aws_template_url: str = Field(default="", validation_alias="TAMTREE_AWS_TEMPLATE_URL")
    # Finding 1: which git hosts may receive a *stored* credential on a
    # private-skill import. The repository URL is editor-supplied and `git clone`
    # does not pass `SafeHttpClient`, so without this an editor can read any
    # `basic_auth` secret in the workspace by importing from a host they run —
    # against a credentials API that deliberately never returns `data`.
    #
    # Comma-separated hostnames; unset means `github.com, gitlab.com,
    # bitbucket.org`. Setting it **replaces** that list rather than extending it,
    # so an operator running a self-hosted GitLab names everything they use. An
    # entry covers its subdomains but never a lookalike (`evil-github.com` does
    # not match `github.com`); `*` disables the check for an instance that would
    # rather manage egress at the network. Raw string + `_effective`, the house
    # pattern: a malformed value degrades to the safe default instead of failing
    # every `Settings()` construction.
    skill_credential_hosts: str = Field(
        default="", validation_alias="TAMTREE_SKILL_CREDENTIAL_HOSTS"
    )
    # Show the operator's `error_reports` capture — traceback and
    # all — under a failed run's banner. **A deployment-level statement about
    # the audience, never a workspace setting**: its meaning is "everyone who
    # can open this UI is an operator", which is true of a dev box and of a
    # single-tenant install, and false of anything multi-tenant. Off, the API
    # holds no connection that can read the table at all (no runtime
    # role has SELECT on it), so the absence of the traceback is structural
    # rather than a formatting decision.
    show_error_details: bool = Field(default=False, validation_alias="TAMTREE_SHOW_ERROR_DETAILS")
    # How long an `error_reports` capture survives the
    # daily sweep. Tracebacks carry tenant data, so they expire rather
    # than accumulate; handed to the worker's `EngineSettings` at boot, since
    # the engine never reads the environment itself.
    error_report_retention_days: int = Field(
        default=90, validation_alias="TAMTREE_ERROR_REPORT_RETENTION_DAYS"
    )
    # Step suspension: the longest a step may wait for a callback or a
    # poll (seconds). Refused at save above this, and capped again when a
    # worker mints the resume token. Handed to `EngineSettings.max_suspend_s`.
    max_suspend_s: float = Field(
        default=7 * 24 * 3600, gt=0, validation_alias="TAMTREE_MAX_SUSPEND_S"
    )
    # The largest callback `POST /webhook/resume/{token}` accepts.
    # Bigger results go to the object store (the envelope's `data_urls.out`).
    resume_max_bytes: int = Field(
        default=10 * 1024 * 1024, gt=0, validation_alias="TAMTREE_RESUME_MAX_BYTES"
    )
    # Callbacks one client address may send to the resume route per
    # minute, across every token (0 = off). A per-token limit cannot bound a
    # flood of made-up tokens; this does. It keys on the address uvicorn
    # reports, which is only the caller's behind a proxy listed in
    # `forwarded_allow_ips` — otherwise every callback shares the proxy's.
    resume_ip_rate_per_min: int = Field(
        default=120, ge=0, validation_alias="TAMTREE_RESUME_IP_RATE_PER_MIN"
    )
    # Whose `X-Forwarded-For` the api and webhook roles believe: uvicorn's
    # `forwarded_allow_ips` (comma-separated addresses or CIDRs, or `*`).
    # Behind a reverse proxy it must name the proxy, or `request.client` is the
    # proxy for everyone and each per-address limit (login, resume) becomes one
    # shared bucket. `*` is right only where nothing but the proxy can reach the
    # roles: the prod compose overlay, and Helm with its NetworkPolicy.
    forwarded_allow_ips: str = Field(
        default="127.0.0.1", validation_alias="TAMTREE_FORWARDED_ALLOW_IPS"
    )
    # Plugin author kit. Directory of plugin checkouts editable-
    # installed at boot — dev-only; a prod boot with this set refuses to start
    # (the allowlist must not be bypassable).
    dev_plugins_dir: str = Field(default="", validation_alias="TAMTREE_DEV_PLUGINS_DIR")
    # Comma-separated boot allowlist of plugin manifest names; empty =
    # all installed plugins allowed.
    plugins_allowed: str = Field(default="", validation_alias="TAMTREE_PLUGINS_ALLOWED")
    # A plugin that crashes on load is
    # quarantined and boot continues. `true` makes such a crash stop boot again.
    # False in every image, production included. A refused
    # plugin (manifest, permission, contract) stops boot either way.
    plugins_strict: bool = Field(default=False, validation_alias="TAMTREE_PLUGINS_STRICT")
    # The registered `MemoryStore` agent memory uses —
    # `pgvector` (built in), or a memory-service plugin's name. Read by the API
    # and the worker alike (`memorystores.configured_store_name`).
    memory_store: str = Field(default="pgvector", validation_alias="TAMTREE_MEMORY_STORE")
    # Observability. OTel traces are OFF by default (no
    # phone-home): a run only leaves the box when the operator names an
    # exporter. Standard OTEL_* env vars are honoured as aliases.
    otel_traces_exporter: str = Field(
        default="",
        validation_alias=AliasChoices("TAMTREE_OTEL_TRACES_EXPORTER", "OTEL_TRACES_EXPORTER"),
    )
    otel_exporter_otlp_endpoint: str = Field(
        default="",
        validation_alias=AliasChoices(
            "TAMTREE_OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT"
        ),
    )
    otel_service_name: str = Field(
        default="tamtree",
        validation_alias=AliasChoices("TAMTREE_OTEL_SERVICE_NAME", "OTEL_SERVICE_NAME"),
    )
    # Prometheus `/metrics` is always served by the API (pull-based, local — no
    # egress). The worker has no HTTP server of its own, so it starts a metrics
    # server only when a port is set (0 ⇒ off).
    metrics_port: int = Field(default=0, validation_alias="TAMTREE_METRICS_PORT")
    # Production image: directory of the built studio SPA. When set (and
    # the directory exists) the API serves it as the
    # api service's static frontend. Unset in dev/tests, where Vite serves the SPA.
    static_dir: str | None = Field(default=None, validation_alias="TAMTREE_STATIC_DIR")
    # The built embeddable widget IIFE (`@tamtree/widget` →
    # `dist/tamtree-widget.iife.js`). When set (and the file exists) the API
    # serves it at `GET /widget.js` so a customer's embed snippet has a real,
    # cacheable source. Unset in dev/tests (build + point this at it to embed).
    widget_bundle_path: str | None = Field(default=None, validation_alias="TAMTREE_WIDGET_BUNDLE")
    # Hard cap on a single widget chat upload (an untrusted
    # channel). Over this the upload endpoint returns 413 before storing a byte.
    widget_max_upload_bytes: int = Field(
        default=5 * 1024 * 1024, validation_alias="TAMTREE_WIDGET_MAX_UPLOAD_BYTES"
    )
    # Hard cap on one webhook delivery's body (live and test-capture
    # ingress). Over this the route answers 413; a declared Content-Length is
    # refused before a byte is read, and a streamed body is cut off at the cap.
    webhook_max_body_bytes: int = Field(
        default=5 * 1024 * 1024, ge=1, validation_alias="TAMTREE_WEBHOOK_MAX_BODY_BYTES"
    )
    # Requests per minute one widget serves across all its visitors — the
    # ceiling above each visitor's own `rate_limit_rpm`.
    widget_max_rpm: int = Field(default=600, ge=1, validation_alias="TAMTREE_WIDGET_MAX_RPM")
    # Sign-ups per client IP per hour, counted in Redis across replicas
    # (none without Redis — fail-open, like the `/v1` key limiter). 0 turns
    # it off. Invite redemptions count too: each one is an Argon2id hash.
    register_max_per_ip_per_hour: int = Field(
        default=10, ge=0, validation_alias="TAMTREE_REGISTER_MAX_PER_IP_PER_HOUR"
    )
    # Login attempts per client IP per minute,
    # whatever the email, checked before any password is hashed. The per-email
    # throttle alone let a client that varied the email make the server hash
    # (64 MiB, three passes) as fast as it could send. Counted in Redis across
    # replicas, and in this process when Redis is down (never no limit). 0 off.
    login_max_per_ip_per_minute: int = Field(
        default=30, ge=0, validation_alias="TAMTREE_LOGIN_MAX_PER_IP_PER_MINUTE"
    )
    # The template gallery + `seed --dev` corpus live in `examples/`. From a
    # source checkout it resolves relative to the package; the production image
    # ships the corpus and sets this so a `--no-editable` install (where the
    # package lands in site-packages) still finds it.
    examples_dir: str = Field(default="", validation_alias="TAMTREE_EXAMPLES_DIR")
    # Concurrent-run quota: the instance-wide default cap applied when
    # `workspaces.max_concurrent_runs` is NULL. Kept as a raw string so a
    # malformed value degrades to unlimited (fail-open) instead of failing
    # every `Settings()` construction — parse via the `_effective` helper.
    default_max_concurrent_runs: str = Field(
        default="", validation_alias="TAMTREE_DEFAULT_MAX_CONCURRENT_RUNS"
    )
    # Polling triggers (per-workspace cap): the max number of
    # active polling triggers a workspace may register, and the floor on their
    # poll interval — one tenant's chatty triggers must not starve another's.
    max_polling_triggers_per_workspace: int = Field(
        default=50, validation_alias="TAMTREE_MAX_POLLING_TRIGGERS_PER_WORKSPACE"
    )
    min_poll_interval_minutes: int = Field(
        default=1, validation_alias="TAMTREE_MIN_POLL_INTERVAL_MINUTES"
    )
    # Mirror: cap the poll response body the worker will read (10 MB).
    max_poll_response_bytes: int = Field(
        default=10 * 1024 * 1024, validation_alias="TAMTREE_MAX_POLL_RESPONSE_BYTES"
    )
    # The self-hosted core lets any member create workspaces; a hosted
    # install may turn this off.
    # Off also makes sign-up invite-only: `POST /api/auth/register` without an
    # invite returns 403.
    allow_workspace_create: bool = Field(
        default=True, validation_alias="TAMTREE_ALLOW_WORKSPACE_CREATE"
    )
    # Sign-up without an invite is open
    # only for the instance's first account (first-run bootstrap). After that a
    # stranger who can reach the instance cannot make a workspace of their own
    # unless the operator opts in here (and `allow_workspace_create` is on).
    # Members still create workspaces through `POST /api/workspaces`.
    allow_open_signup: bool = Field(default=False, validation_alias="TAMTREE_ALLOW_OPEN_SIGNUP")
    # Gallery templates a new workspace starts with, comma-separated; empty
    # for none (`templates/starters.py`).
    starter_workflows: str = Field(
        default="data-stamper,lead-qualifier,content-outline-crew",
        validation_alias="TAMTREE_STARTER_WORKFLOWS",
    )
    # Who may declare the instance's plugin set (`declare:plugins`, an
    # instance-wide act). Owners of the first workspace always may; these
    # emails (comma-separated) may too, as owners of any workspace.
    instance_operators: str = Field(default="", validation_alias="TAMTREE_INSTANCE_OPERATORS")

    # Sign-in through identity providers the operator configures for the whole
    # install (`login_providers.py`). Each block is optional; a provider shows
    # on the login page only when its client id and secret are both set. None
    # of them opens sign-up: see `login_accounts.py` for who gets an account.
    auth_google_client_id: str = Field(default="", validation_alias="TAMTREE_AUTH_GOOGLE_CLIENT_ID")
    auth_google_client_secret: str = Field(
        default="", validation_alias="TAMTREE_AUTH_GOOGLE_CLIENT_SECRET"
    )
    # Optional: only accounts of this Google Workspace domain (the `hd` claim).
    auth_google_hosted_domain: str = Field(
        default="", validation_alias="TAMTREE_AUTH_GOOGLE_HOSTED_DOMAIN"
    )
    auth_github_client_id: str = Field(default="", validation_alias="TAMTREE_AUTH_GITHUB_CLIENT_ID")
    auth_github_client_secret: str = Field(
        default="", validation_alias="TAMTREE_AUTH_GITHUB_CLIENT_SECRET"
    )
    # GitHub Enterprise Server, e.g. `https://github.example.com`. Empty: github.com.
    auth_github_base_url: str = Field(default="", validation_alias="TAMTREE_AUTH_GITHUB_BASE_URL")
    auth_gitlab_client_id: str = Field(default="", validation_alias="TAMTREE_AUTH_GITLAB_CLIENT_ID")
    auth_gitlab_client_secret: str = Field(
        default="", validation_alias="TAMTREE_AUTH_GITLAB_CLIENT_SECRET"
    )
    # A self-managed GitLab sets its own address here.
    auth_gitlab_issuer: str = Field(
        default="https://gitlab.com", validation_alias="TAMTREE_AUTH_GITLAB_ISSUER"
    )
    auth_microsoft_client_id: str = Field(
        default="", validation_alias="TAMTREE_AUTH_MICROSOFT_CLIENT_ID"
    )
    auth_microsoft_client_secret: str = Field(
        default="", validation_alias="TAMTREE_AUTH_MICROSOFT_CLIENT_SECRET"
    )
    # `organizations` (work and school accounts), `common`, `consumers`, or a tenant id.
    auth_microsoft_tenant: str = Field(
        default="organizations", validation_alias="TAMTREE_AUTH_MICROSOFT_TENANT"
    )
    # One generic OpenID Connect issuer (Okta, Keycloak, Auth0, Cognito, …).
    auth_oidc_issuer: str = Field(default="", validation_alias="TAMTREE_AUTH_OIDC_ISSUER")
    auth_oidc_client_id: str = Field(default="", validation_alias="TAMTREE_AUTH_OIDC_CLIENT_ID")
    auth_oidc_client_secret: str = Field(
        default="", validation_alias="TAMTREE_AUTH_OIDC_CLIENT_SECRET"
    )
    auth_oidc_scopes: str = Field(
        default="openid email profile", validation_alias="TAMTREE_AUTH_OIDC_SCOPES"
    )
    auth_oidc_label: str = Field(
        default="Single sign-on", validation_alias="TAMTREE_AUTH_OIDC_LABEL"
    )
    # `example.com=<workspace id>:editor,other.org=<workspace id>:viewer`: a
    # provider sign-in with a verified email at that domain and no account yet
    # joins that workspace with that role.
    auth_domain_map: str = Field(default="", validation_alias="TAMTREE_AUTH_DOMAIN_MAP")

    def instance_operator_emails(self) -> frozenset[str]:
        return frozenset(
            email.strip().lower() for email in self.instance_operators.split(",") if email.strip()
        )

    # `self_host` runs Code nodes in the shared-worker
    # subprocess sandbox; `hosted` multi-tenant refuses subprocess code
    # execution (it requires the per-tool pod runtime). The Run Code endpoint
    # gates on this now; Phase 2 extends the refusal to
    # `SubprocessToolRuntime` itself. Anything other than `hosted` is self-host.
    deployment_profile: str = Field(
        default="self_host", validation_alias="TAMTREE_DEPLOYMENT_PROFILE"
    )

    def is_hosted_profile(self) -> bool:
        """True only for the hosted multi-tenant profile (refusal)."""
        return self.deployment_profile.strip().lower() == "hosted"

    def code_run_available(self) -> bool:
        """Whether this deployment can run `code_run` at all. Code
        execution is built into the app and runs in its own sandbox on every
        deployment profile; it never depends on the App Runtime. Kept as the
        one rule the engine, the editor's hint and the crew's availability
        check share, so a future deployment switch has one place to go."""
        return True

    def app_runtime_reconcile_configured(self) -> bool:
        """True when settings alone say App Runtimes exist here, so the reconcile
        Schedule is needed whatever `workspace_runtimes` holds:
        hosted (per-workspace runtimes, the floor), a single self-host
        endpoint, or a chart this deployment installs runtimes from. Otherwise
        it is needed only while a runtime row exists; see
        `sync_app_runtime_schedule`."""
        return bool(
            self.is_hosted_profile()
            or (self.app_runtime_endpoint or "").strip()
            or (self.app_runtime_chart or "").strip()
        )

    # When set, Code steps dispatch to the App
    # Runtime agent at this address (`GrpcWorkspaceRuntime`) instead of to the
    # worker's own subprocess sandbox. One address for the whole deployment is
    # the *self-host* shape — a Compose profile running one agent container
    # beside the app, where every workspace is the same tenant. Hosted
    # multi-tenant reads a per-workspace endpoint from `workspace_runtimes`
    # instead, so setting this there would put every tenant in one pod — the
    # boot refuses it outright rather than letting it look configured.
    app_runtime_endpoint: str | None = Field(
        default=None, validation_alias="TAMTREE_APP_RUNTIME_ENDPOINT"
    )

    # Where the built-in code executor answers
    # (`tamtree code-executor`, the `code-exec` service). When set, every code
    # step goes there and nowhere else; unreachable means the step fails. Unset,
    # code runs in this process's own sandbox, which outside dev must itself
    # have network isolation or code steps fail.
    code_executor_url: str | None = Field(
        default=None, validation_alias="TAMTREE_CODE_EXECUTOR_URL"
    )

    # The Toolbox agent (`tamtree toolbox-agent`, the `toolbox` service;
    # capability packs B1). Unset, Run tool steps fail with a sentence saying
    # the Toolbox runtime is not installed: there is no in-process fallback,
    # because the agent is the only process allowed a container substrate. The
    # token is the agent's bearer secret; set it on both sides.
    toolbox_url: str | None = Field(default=None, validation_alias="TAMTREE_TOOLBOX_URL")
    toolbox_token: str = Field(default="", validation_alias="TAMTREE_TOOLBOX_TOKEN", repr=False)

    # Edge ⑦'s client identity (external-runtime batch 3). All three or
    # none: the platform CA that signs runtime pods, and this process's own
    # certificate and key, which the pod's mTLS sidecar requires. A hosted
    # deployment refuses to boot without them — dialing a tenant's executor in
    # plaintext is not a degraded mode, it is a different security posture.
    app_runtime_ca_file: str = Field(default="", validation_alias="TAMTREE_APP_RUNTIME_CA_FILE")
    app_runtime_cert_file: str = Field(default="", validation_alias="TAMTREE_APP_RUNTIME_CERT_FILE")
    app_runtime_key_file: str = Field(default="", validation_alias="TAMTREE_APP_RUNTIME_KEY_FILE")

    # How the reconciler actuates the cluster. Empty `chart` means it does not:
    # it still probes and records observed state, which is the self-host and
    # dev shape where something else (Compose, a human, an operator) owns the
    # pod's lifecycle. Hosted sets all of these.
    #
    # A deployment that installs no chart derives no address either, so in that
    # shape the pod's address is registered by an operator — `tamtree
    # app-runtime register --workspace <id> --endpoint <target>` — and the
    # reconciler probes what it is given. Operator-side, not a tenant route:
    # where a workspace's code executes is the deployment's answer, the same
    # way `TAMTREE_APP_RUNTIME_ENDPOINT` is for the single-tenant shape.
    app_runtime_namespace: str = Field(
        default="tamtree-runtimes", validation_alias="TAMTREE_APP_RUNTIME_NAMESPACE"
    )
    app_runtime_chart: str = Field(default="", validation_alias="TAMTREE_APP_RUNTIME_CHART")
    # Batch 5: the shared egress gateway's chart. Empty means this deployment
    # has no gateway, and tenant runtimes are installed without one — their
    # egress is DNS and nothing else, which is the workspace-runtime chart's own
    # default and the safe direction to be wrong in. Set, the reconciler renders
    # every workspace's `code_egress_policies` bound into one Envoy release and
    # points each pod at its own listener there.
    app_runtime_egress_chart: str = Field(
        default="", validation_alias="TAMTREE_APP_RUNTIME_EGRESS_CHART"
    )
    # The chart for one pinned App version's pod, installed once per
    # `(app_id, version)` a flow still pins. Empty means this deployment runs no
    # App pods, and an App step then fails at the forwarding hop with "this
    # App's runtime is not running yet" — which is the honest answer for a
    # deployment that never installed one, and the same shape of absence the
    # builder and the gateway express.
    app_runtime_app_chart: str = Field(default="", validation_alias="TAMTREE_APP_RUNTIME_APP_CHART")
    # The kernel boundary both runtime charts are installed with — the workspace
    # runtime's pod and every App pod, from one value, because two settings for
    # one boundary is how the two come to disagree about it.
    #
    # `gvisor` is the default and the hosted shape: the hosted isolation floor is
    # met, `code_node` lifts for an entitled workspace, and a cluster without a
    # `gvisor` RuntimeClass refuses to create the pods at all — loudly, at
    # admission, which is the right way to find out.
    #
    # Empty is an operator's declaration that this cluster is single-tenant.
    # Both charts then omit `runtimeClassName`, the pods run on the host kernel,
    # the agents report `runtime_class: ""` and `isolation_shortfall()` refuses
    # the `code_node` lift on every workspace — so a Code step is refused
    # exactly as before, while a published App, deployed by an admin into a pod
    # with the very same posture, runs. On a genuinely multi-tenant deployment
    # this removes the kernel boundary *between tenants' App pods*, which is why
    # it is a deliberate setting with a safe default rather than a fallback.
    app_runtime_runtime_class: str = Field(
        default="gvisor", validation_alias="TAMTREE_APP_RUNTIME_RUNTIME_CLASS"
    )
    # Where the platform's own pods live — the gateway is installed here, and
    # tenant runtimes' egress NetworkPolicy selects it by this namespace. Not
    # `app_runtime_namespace`: that one is the *tenants'* namespace, and putting
    # a component every tenant dials inside it would make "reachable from a
    # tenant pod" the property of a namespace rather than of one policy.
    app_runtime_control_plane_namespace: str = Field(
        default="tamtree", validation_alias="TAMTREE_APP_RUNTIME_CONTROL_PLANE_NAMESPACE"
    )
    app_runtime_image_digest: str = Field(
        default="", validation_alias="TAMTREE_APP_RUNTIME_IMAGE_DIGEST"
    )
    # Canary-by-workspace (Pipeline A stage 8, batch 4). A release sets both
    # digests; workspaces on the `canary` channel roll onto this one straight
    # away, and everyone else waits until it has been healthy there for the soak
    # window below. Empty means no canary is in flight, which is the steady
    # state — the pair is only ever different during a rollout.
    #
    # Setting the stable digest to something that is *not* the current canary is
    # unconstrained on purpose: that is what a rollback is, and a rollback that
    # has to soak for a day is not one.
    app_runtime_canary_digest: str = Field(
        default="", validation_alias="TAMTREE_APP_RUNTIME_CANARY_DIGEST"
    )
    # The plan's 24 hours, settable because "clean canary metrics" is a judgement
    # whose window belongs to whoever is on call, not to this file. `0` promotes
    # immediately, which is the self-host and staging shape where the canary
    # fleet and the whole fleet are the same one workspace.
    app_runtime_canary_soak_hours: float = Field(
        default=24.0, validation_alias="TAMTREE_APP_RUNTIME_CANARY_SOAK_HOURS"
    )
    app_runtime_helm_bin: str = Field(
        default="helm", validation_alias="TAMTREE_APP_RUNTIME_HELM_BIN"
    )
    # How the reconciler reads a runtime's mTLS Secret — key names,
    # never values. Shelled for the same reason `helm` is: one kubeconfig, one
    # RBAC, no second authentication path to keep in step with the first.
    app_runtime_kubectl_bin: str = Field(
        default="kubectl", validation_alias="TAMTREE_APP_RUNTIME_KUBECTL_BIN"
    )
    # **A security parameter, not a polling preference** (see the 1787519060
    # migration): the isolation floor is read from the pod's last health report,
    # so a runtime that stops meeting it keeps admitting work for at most this
    # long. Shortening it costs one gRPC call per runtime per interval.
    app_runtime_health_interval_s: int = Field(
        default=60, validation_alias="TAMTREE_APP_RUNTIME_HEALTH_INTERVAL_S"
    )
    # How long a runtime may sit in `provisioning` before the reconciler calls
    # it `failed` and stops retrying. Long enough for an image pull on a cold
    # node, short enough that a workspace is not told "starting…" for an hour.
    app_runtime_provision_timeout_s: int = Field(
        default=600, validation_alias="TAMTREE_APP_RUNTIME_PROVISION_TIMEOUT_S"
    )
    # How long a dispatch waits for a scaled-to-zero runtime to come back
    # before failing the step. Generous, because a cold node has an image to
    # pull, and bounded, because holding a worker slot until the step's own
    # timeout tells the user nothing.
    app_runtime_wake_timeout_s: int = Field(
        default=90, validation_alias="TAMTREE_APP_RUNTIME_WAKE_TIMEOUT_S"
    )

    # --- Pipeline B: building tenant App images (batch 6) ----------------
    #
    # All five together are what makes a deployment able to build Apps at all;
    # any of them missing leaves published versions queued as `pending` rather
    # than failing them, because a publisher must not have to republish over our
    # configuration. See the runtime repo's `docs/app-pipeline.md`.
    #

    # The builder ships with the runtime, not with the product: a path to
    # `deploy/build/build_app.py` in a `tamtree-runtime` checkout or in the
    # worker image, shelled the way `helm` already is.
    app_build_builder_bin: str = Field(default="", validation_alias="TAMTREE_APP_BUILD_BUILDER_BIN")
    # Where the BuildKit daemon is. The build runs there, not in this worker —
    # the worker holds the decision and waits.
    app_build_buildkit_addr: str = Field(
        default="", validation_alias="TAMTREE_APP_BUILD_BUILDKIT_ADDR"
    )
    # Where App images are pushed. **Never a public index** — an App image is a
    # tenant's source code in a layer — so this is an in-cluster registry, and
    # the tenant fence is the `ws/<workspace>/` prefix the builder writes under.
    app_build_registry: str = Field(default="", validation_alias="TAMTREE_APP_BUILD_REGISTRY")

    def app_builder_configured(self) -> bool:
        """True when this deployment can build App images: a builder, a BuildKit
        address and a registry, all three. The one condition behind both the
        worker's builder (`build_app_build_reconciler`) and whether the api
        installs the build sweep at all, so the two cannot drift."""
        return bool(
            (self.app_build_builder_bin or "").strip()
            and (self.app_build_buildkit_addr or "").strip()
            and (self.app_build_registry or "").strip()
        )

    # The same registry, named as it is reachable from outside the cluster. One
    # registry, two vantages: BuildKit pushes using the name above, and
    # *everything else* reads with this one — the supply-chain scanners, the
    # image GC, and the **kubelet**, which is the one that is easy to get wrong.
    # A kubelet is not a pod: its resolver is the node's, so an in-cluster
    # Service name that BuildKit pushes to perfectly well is a name the node
    # cannot look up, and every App pod would be `ErrImagePull` forever. Left
    # empty where one name works from both sides, which is every registry with
    # real DNS and no laptop.
    app_build_external_registry: str = Field(
        default="", validation_alias="TAMTREE_APP_BUILD_EXTERNAL_REGISTRY"
    )
    # The agent image App images are built *on*, as `repository@sha256:…`. It
    # must be the build the fleet's runtimes are actually running: an App image
    # based on a different agent than the pod that will serve it is a version
    # skew nothing else would catch. `app_runtime_image_digest` is what the
    # reconciler installs, and the builder refuses to run when the two disagree
    # — so a release sets both from the same manifest, once.
    app_build_base_image: str = Field(default="", validation_alias="TAMTREE_APP_BUILD_BASE_IMAGE")
    # A laptop cluster's registry speaks plain HTTP. Explicit rather than
    # inferred: a production push that silently downgraded to HTTP because a
    # hostname looked local would be exactly the wrong default.
    app_build_insecure_registry: bool = Field(
        default=False, validation_alias="TAMTREE_APP_BUILD_INSECURE_REGISTRY"
    )
    # A build is a package install and a few layers pushed to a registry. The
    # sweep's activity timeout is the outer bound; this one makes a wedged
    # BuildKit fail as a build rather than as a lost worker slot.
    app_build_timeout_s: int = Field(default=900, validation_alias="TAMTREE_APP_BUILD_TIMEOUT_S")
    # How many times one version may run out of `app_build_timeout_s`
    # before it is failed with a reason, rather than requeued as our fault. Only
    # timeouts count — a builder that cannot start at all is an outage, retried.
    app_build_max_timeouts: int = Field(
        default=3, ge=1, validation_alias="TAMTREE_APP_BUILD_MAX_TIMEOUTS"
    )
    # How many of one workspace's App versions may wait for a build at
    # once. A publish past it is refused (429) until the queue drains; an
    # unchanged republish is never refused.
    app_build_max_pending: int = Field(
        default=20, ge=1, validation_alias="TAMTREE_APP_BUILD_MAX_PENDING"
    )
    # How many App versions one workspace may have deployed as pods at
    # once. Past it, the deployment sweep installs the newest published pins
    # first and logs what it left out.
    app_deploy_max_versions: int = Field(
        default=25, ge=1, validation_alias="TAMTREE_APP_DEPLOY_MAX_VERSIONS"
    )
    # The GC's half of the seam: `deploy/build/registry_gc.py`, same repo, same
    # subprocess-and-JSON shape. Absent means images are never collected, which
    # is a real (if untidy) deployment and better than a half-configured sweep
    # deleting what it could not verify.
    app_build_reaper_bin: str = Field(default="", validation_alias="TAMTREE_APP_BUILD_REAPER_BIN")
    # How often App images are collected. Hourly: the sweep lists the registry's
    # whole catalog, and nothing downstream cares whether a superseded image
    # lingers for another fifty minutes.
    app_image_gc_interval_s: int = Field(
        default=3600, validation_alias="TAMTREE_APP_IMAGE_GC_INTERVAL_S"
    )
    # How often the build sweep runs as a backstop. A publish starts a sweep
    # itself, so this catches what that missed: a version whose
    # packages were still resolving when its sweep ran, or a kick that never
    # landed. 120 s bounds that wait; it was 30 s when the tick was the only
    # way a build started. Nothing about it is a security parameter.
    app_build_interval_s: int = Field(default=120, validation_alias="TAMTREE_APP_BUILD_INTERVAL_S")

    # Per-workspace Run Code rate limit (noisy-neighbour guard): requests/minute
    # for the in-editor test-code endpoint. Env-overridable.
    code_run_rate_per_min: int = Field(default=20, validation_alias="TAMTREE_CODE_RUN_RATE_PER_MIN")

    # Per-workspace AI codegen cap. Lower than Run Code's, because
    # each call spends provider money rather than local CPU.
    code_gen_rate_per_min: int = Field(default=10, validation_alias="TAMTREE_CODE_GEN_RATE_PER_MIN")

    # Per-workspace cap on skill drafting (`/api/skills/generate` + `/refine`).
    # Same reasoning and same default as the codegen cap: each call buys
    # provider tokens, so the ceiling is lower than a local-CPU one.
    skill_gen_rate_per_min: int = Field(
        default=10, validation_alias="TAMTREE_SKILL_GEN_RATE_PER_MIN"
    )

    # Which folders on this server a knowledge base may index —
    # colon-separated absolute paths, the shape `PATH` already taught everyone.
    # **Empty is the default, and means the `local_volume` source does not
    # register at all**, so an operator who never sets this has no filesystem
    # source to reason about rather than one that exists and refuses everything.
    #
    # A real `Settings` field read by core, deliberately: `local_volume` is core
    # , so it never goes through `registry.host.setting()` and is not a
    # declared plugin setting. Contrast the fastembed plugin's cache directory, which
    # *is* one — a plugin cannot read this file, and that is the distinction.
    # Parsed and resolved by `tamtree_nodes.local_volume.parse_volume_roots`.
    kb_volume_roots: str = Field(default="", validation_alias="TAMTREE_KB_VOLUME_ROOTS")

    def runtime_database_url(self) -> str:
        """The api/webhook request connection: the non-owner
        `tamtree_app` role in deployment, falling back to the admin URL when
        unset so a single-superuser dev box still boots."""
        return self.database_url_runtime or self.database_url

    def worker_database_url(self) -> str:
        """The Temporal worker connection: the non-owner
        `tamtree_engine` role in deployment, falling back to the admin URL."""
        return self.engine_database_url or self.database_url

    def thread_pool_url(self) -> str:
        """The ai-worker thread-store connection: the dedicated
        `tamtree_threads` role in deployment, falling back to the admin URL for
        a single-superuser dev box."""
        return self.threads_database_url or self.database_url

    def egress_block_private_effective(self) -> bool:
        """Default: block private ranges in prod, allow in dev/Compose."""
        if self.egress_block_private is not None:
            return self.egress_block_private
        return self.env == "prod"

    def skill_credential_hosts_effective(self) -> list[str]:
        """The git hosts allowed to receive a stored credential.

        Closed by default and closed on a malformed value: an unset or
        all-whitespace setting is the built-in list, never "anything". The three
        defaults are the hosts the feature was built for; `*` is the documented
        way out for an instance that constrains egress elsewhere."""
        entries = [entry.strip() for entry in self.skill_credential_hosts.split(",")]
        return [entry for entry in entries if entry] or list(DEFAULT_SKILL_CREDENTIAL_HOSTS)

    def default_max_concurrent_runs_effective(self) -> int | None:
        """The instance default concurrent-run cap, or None for
        unlimited (unset / non-integer / <= 0 all mean unlimited)."""
        try:
            cap = int(self.default_max_concurrent_runs)
        except ValueError:
            return None
        return cap if cap > 0 else None


# `Settings()` re-reads and re-validates the
# whole environment (about 0.6 ms), and some paths built one per request (the
# run-admission gate). `current_settings()` keeps the last instance and builds
# a new one only when the environment changed, so a test that sets a variable,
# or an operator's `TAMTREE_*` change in a long-lived shell, is still seen.
_current: tuple[int, Settings] | None = None


def current_settings() -> Settings:
    global _current
    fingerprint = hash(frozenset(os.environ.items()))
    if _current is None or _current[0] != fingerprint:
        _current = (fingerprint, Settings())
    return _current[1]
