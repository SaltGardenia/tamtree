"""Operator commands: seed, search reindex, key rotation, App Runtime
registration, pricing refresh, captured errors.
"""

import argparse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from tamtree_server.runs.error_store import StoredErrorReport


def _rotate_keys(keys_command: str, workspace_id: str | None) -> int:
    """`tamtree keys rotate-root` re-wraps every DEK under the
    current `TAMTREE_ROOT_KEY` (with `TAMTREE_ROOT_KEY_PREVIOUS` still set);
    `tamtree keys rotate-dek --workspace <id>` mints a fresh DEK and
    re-encrypts that workspace's credentials. Both are idempotent/resumable."""
    import asyncio

    from tamtree_server.auth.crypto import (
        EnvelopeCrypto,
        resolve_previous_root_key,
        resolve_root_key,
    )
    from tamtree_server.db import create_engine
    from tamtree_server.platform.settings import Settings

    settings = Settings()
    crypto = EnvelopeCrypto(
        resolve_root_key(settings), previous_root_key=resolve_previous_root_key(settings)
    )

    async def _run() -> None:
        engine = create_engine(settings.database_url)
        try:
            if keys_command == "rotate-root":
                count = await crypto.rotate_root(engine)
                print(f"re-wrapped {count} data-encryption key(s) under the current root key")
                # Account-wide secrets (the second factor) sit under the root key itself.
                resealed = await crypto.reseal_account_secrets(engine)
                print(f"re-sealed {resealed} second-factor secret(s) under the current root key")
            else:
                assert workspace_id is not None
                count = await crypto.rotate_dek(engine, workspace_id)
                print(
                    f"rotated the DEK for workspace {workspace_id};"
                    f" re-encrypted {count} credential(s)"
                )
        finally:
            await engine.dispose()

    asyncio.run(_run())
    return 0


def _normalise_runtime_endpoint(raw: str) -> str:
    """An operator's `--endpoint` as a gRPC target, or `SystemExit`.

    A gRPC target is not a URL, and the mistake this catches is the one every
    operator makes first: pasting `https://host:8443` because everything else
    they configure takes a URL. Left alone it dials a name literally spelled
    `https` and fails minutes later inside a resolver, so it is refused here
    with the shape it wanted.

    `dns:///` is added when no scheme is given, for the reason
    `runtime_endpoint()` uses it: gRPC re-resolves a `dns:` target on reconnect,
    and a pod that is rolled keeps its Service name but not its address.
    """
    target = raw.strip()
    if not target:
        raise SystemExit("--endpoint is empty")
    if target.startswith(("http://", "https://")):
        raise SystemExit(
            f"--endpoint {raw!r} is a URL; a gRPC target has no scheme "
            f"(try {target.split('://', 1)[1]!r})"
        )
    if "://" in target:
        # A scheme means the operator has already chosen a resolver — `dns:`,
        # `ipv4:`, `unix:` — and knows the address shape it wants. Nothing here
        # improves on that, so it is passed through.
        return target
    if ":" not in target.rsplit("]", 1)[-1]:
        raise SystemExit(f"--endpoint {raw!r} names no port; the agent listens on one")
    return f"dns:///{target}"


def _app_runtime_register(args: "argparse.Namespace") -> int:
    """`tamtree app-runtime register` — point a workspace's runtime row at a pod
    this control plane did not install (external-runtime).

    The gap it fills: with `TAMTREE_APP_RUNTIME_CHART` unset the reconciler
    provisions nothing and derives no address, so it parks the row at
    `provisioning` saying *"this deployment does not provision App Runtimes and
    none is registered"* — and until now nothing could register one. That is the
    documented self-host shape (`https://docs.tamtree.io/reference/env-vars/`), where Compose, an
    operator or another controller owns the pod's lifecycle.

    **Operator-side on purpose, not a tenant route.** Where a workspace's code
    executes is the deployment's answer, not the tenant's: a workspace able to
    write this field could point its own Code steps at a pod it controls, or at
    another tenant's. `TAMTREE_APP_RUNTIME_ENDPOINT` is the same fact for the
    single-tenant shape and is likewise an operator's setting.

    The status is reset to `requested` rather than left alone, because a new
    address is an unprobed one: admission reads `status`, and dispatching to an
    endpoint nobody has asked `Health` yet is exactly the trust this command
    exists to withhold. The next reconcile probes it and marks it `ready` or
    says why not — the ordinary path a requested runtime already takes.
    """
    import asyncio
    import sys

    from sqlalchemy import text
    from tamtree_kernel.hooks import WorkspaceContext

    from tamtree_server.apps.runtime import STATUS_DEPROVISIONING, STATUS_REQUESTED, load_runtime
    from tamtree_server.audit.writer import record_audit
    from tamtree_server.db import create_engine
    from tamtree_server.db.tenant import set_tenant
    from tamtree_server.platform.settings import Settings

    settings = Settings()
    if settings.app_runtime_chart.strip():
        # Refused rather than allowed to win, because it *would* win:
        # `_converge` reads `runtime.endpoint or self._endpoint_for(...)`, so a
        # registered address silently shadows the Service of the pod this
        # deployment goes on installing and rolling. Two runtimes, one row, and
        # the chart's is the one nobody is watching.
        raise SystemExit(
            "TAMTREE_APP_RUNTIME_CHART is set: this deployment provisions App Runtimes and "
            "derives their addresses. A registered endpoint would shadow the pod it installs."
        )
    endpoint = _normalise_runtime_endpoint(args.endpoint)
    workspace_id = args.workspace.strip()

    async def _run() -> int:
        engine = create_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                await set_tenant(conn, workspace_id)
                existing = await load_runtime(conn, workspace_id)
                if existing is None:
                    # Not created here: the runtime row is a tenant's ask and
                    # the entitlement gate is on that route. An operator who
                    # wants one for a workspace that never asked is describing
                    # a plan change, not an address.
                    print(
                        f"workspace {workspace_id} has no App Runtime row; "
                        "ask for one first (POST /api/app-runtime)",
                        file=sys.stderr,
                    )
                    return 1
                if existing.status == STATUS_DEPROVISIONING:
                    print(
                        f"workspace {workspace_id} is giving its App Runtime back; "
                        "registering an address would resurrect it",
                        file=sys.stderr,
                    )
                    return 1
                await conn.execute(
                    text(
                        "UPDATE workspace_runtimes SET endpoint = :endpoint,"
                        " status = :status, status_reason = NULL,"
                        # The provisioning patience runs off `status_since`, and
                        # a row that sat unaddressed for an hour must not be
                        # declared failed the moment it finally has one.
                        " status_since = now(), updated_at = now()"
                        " WHERE workspace_id = :ws"
                    ),
                    {"ws": workspace_id, "endpoint": endpoint, "status": STATUS_REQUESTED},
                )
                await record_audit(
                    conn,
                    WorkspaceContext(
                        workspace_id=workspace_id,
                        principal="system:cli",
                        role=None,
                        scopes=[],
                    ),
                    action="app_runtime.endpoint_registered",
                    target_type="app_runtime",
                    target_id=workspace_id,
                    metadata={"from": existing.endpoint, "to": endpoint},
                )
        finally:
            await engine.dispose()
        print(
            f"workspace {workspace_id} now points at {endpoint};"
            " the next reconcile probes it and records what it finds"
        )
        return 0

    return asyncio.run(_run())


def _pricing_refresh(days: int) -> int:
    """`tamtree pricing refresh` — pull today's public catalog rates into
    `model_pricing` for the models this deployment actually uses.

    A command rather than a background loop on purpose. Workers pin litellm's
    cost map so a start is never a network call (`pin_catalog`), which trades a
    startup dependency for staleness; this is where an operator buys the
    freshness back, on a cron they own, at a moment they chose. Rates a person
    typed are never touched — see `pricing_refresh`.
    """
    import asyncio

    from tamtree_server.db import create_engine
    from tamtree_server.models.pricing_refresh import refresh_catalog_pricing
    from tamtree_server.platform.settings import Settings

    settings = Settings()

    async def _run() -> int:
        engine = create_engine(settings.database_url)
        try:
            result = await refresh_catalog_pricing(engine, days=days)
        finally:
            await engine.dispose()
        print(result.summary())
        return 0

    return asyncio.run(_run())


def _parse_since(value: str) -> "datetime":
    """`--since` as an operator types it: `2h`, `7d`, `90m`, a bare number of
    days, or an ISO timestamp. Relative wins the coin toss on ambiguity because
    triage is nearly always "since the incident started", not "since a date"."""
    from datetime import UTC, datetime, timedelta

    raw = value.strip()
    units = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
    if raw and raw[-1].lower() in units and raw[:-1].replace(".", "", 1).isdigit():
        amount = float(raw[:-1])
        return datetime.now(UTC) - timedelta(**{units[raw[-1].lower()]: amount})
    if raw.replace(".", "", 1).isdigit():
        return datetime.now(UTC) - timedelta(days=float(raw))
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise SystemExit(
            f"--since {value!r} is neither a window (2h, 7d, 30) nor an ISO timestamp"
        ) from None
    # A bare date is a wall-clock instant to whoever typed it; UTC is the only
    # timezone this process can honestly assume for it.
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _format_report(report: "StoredErrorReport") -> str:
    """`tamtree errors show` — the whole capture, traceback last.

    Coordinates first: whoever is reading this arrived with a ref off a support
    ticket and needs to know *which run, in which workspace* before any of the
    Python means anything."""
    import json

    fields = [
        ("ref", report.ref),
        ("captured", report.created_at.isoformat()),
        ("code", report.code),
        ("category", report.category),
        ("workspace", report.workspace_id or "—"),
        ("run", report.run_id or "—"),
        ("activity", report.activity or "—"),
        ("attempt", str(report.attempt)),
        ("exception", report.exception_class),
    ]
    width = max(len(label) for label, _ in fields)
    lines = [f"{label.rjust(width)}  {value}" for label, value in fields]
    lines += ["", report.message]
    if report.context:
        lines += ["", "context:", json.dumps(report.context, indent=2, default=str)]
    lines += ["", report.traceback.rstrip()]
    return "\n".join(lines)


def _format_report_row(report: "StoredErrorReport") -> str:
    """One report per line for triage. The message is cut to its first line: a
    list is for spotting the shape of an incident, and `show` is one paste away
    for any row that looks like it."""
    when = report.created_at.strftime("%Y-%m-%d %H:%M:%S")
    head = report.message.strip().splitlines()[0] if report.message.strip() else ""
    if len(head) > 60:
        head = f"{head[:59]}…"
    run = (report.run_id or "—")[:8]
    return f"{when}  {report.ref}  {report.code:<28}  run={run}  {head}"


def _errors(args: "argparse.Namespace") -> int:
    """`tamtree errors show <ref>` / `tamtree errors list …` — the
    operator's side of a failure the tenant only ever saw sanitized.

    A CLI rather than an HTTP endpoint on purpose: these rows hold tracebacks,
    tracebacks hold tenant data, and no runtime role can read the table at all
    (migration 0083). Shell access to the owner connection *is* the
    authorization here, and that is exactly the audience an `ERR-` reference
    was minted for.
    """
    import asyncio
    import sys

    from tamtree_server.db import create_engine
    from tamtree_server.platform.settings import Settings
    from tamtree_server.runs.error_store import PostgresErrorReportReader

    # Parsed before connecting: a typo'd window should be a usage error, not a
    # database round-trip that then rejects it.
    since = _parse_since(args.since) if getattr(args, "since", None) else None

    async def _run() -> int:
        engine = create_engine(Settings().database_url)
        try:
            reader = PostgresErrorReportReader(engine)
            if args.errors_command == "show":
                report = await reader.get(args.ref)
                if report is None:
                    # Not a crash of ours: a ref can legitimately be gone,
                    # swept by the retention pass.
                    print(
                        f"no report for {args.ref} — check the reference, or it may"
                        " have passed the retention window",
                        file=sys.stderr,
                    )
                    return 1
                print(_format_report(report))
                return 0
            reports = await reader.search(
                workspace_id=args.workspace,
                run_id=args.run,
                category=args.category,
                since=since,
                limit=args.limit,
            )
            if not reports:
                print("no reports matched")
                return 0
            for report in reports:
                print(_format_report_row(report))
            return 0
        finally:
            await engine.dispose()

    return asyncio.run(_run())


def _search_reindex(kind: str | None) -> int:
    """Rebuild the global search index from scratch, for every
    workspace (`tamtree search reindex [--kind flow]`). Triggers keep it
    current; this is for a restore, a botched hand edit, or a changed kind.
    Runs as the owner URL, like `db upgrade`."""
    import asyncio

    from tamtree_server.db import create_engine
    from tamtree_server.knowledge.search_index import reindex_all
    from tamtree_server.platform.settings import Settings

    settings = Settings()

    async def _run() -> dict[str, int]:
        engine = create_engine(settings.database_url)
        try:
            return await reindex_all(engine, kind)
        finally:
            await engine.dispose()

    written = asyncio.run(_run())
    total = sum(written.values())
    print(f"reindexed {total} search rows across {len(written)} workspace(s)")
    return 0


def _seed(ollama: bool, ask_evals: bool = False) -> int:
    """Dev fixtures. The prod refusal runs before anything connects
    (boot-refusal pattern) — the acceptance is a non-zero exit."""
    import asyncio
    import sys

    from tamtree_server.platform.settings import Settings

    settings = Settings()
    if settings.env == "prod":
        print(
            "tamtree seed is dev/test only — refusing under TAMTREE_ENV=prod",
            file=sys.stderr,
        )
        return 2

    from tamtree_kernel import PluginRegistry

    from tamtree_server.ask.seed_evals import seed_ask_evals
    from tamtree_server.db import create_engine
    from tamtree_server.plugins.boot import install_dev_plugins
    from tamtree_server.templates.seed import seed_dev

    # Same dev-plugin install the API and worker do before discovery. Without
    # it, a seed that races a running stack's reinstall (after `uv sync` has
    # stripped the out-of-lock dev plugins) sees a plugin's entry point but
    # cannot import its package, and the registry refuses it.
    install_dev_plugins(settings)
    registry = PluginRegistry()
    registry.discover()

    async def _run() -> None:
        engine = create_engine(settings.database_url)
        try:
            await seed_dev(engine, registry, ollama=ollama)
            if ask_evals:
                await seed_ask_evals(engine)
        finally:
            await engine.dispose()

    asyncio.run(_run())
    return 0


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree seed`, `search`, `keys`, `app-runtime`, `pricing` and `errors`."""
    seed = subparsers.add_parser("seed", help="install idempotent dev fixtures")
    seed.add_argument("--dev", action="store_true", required=True, help="confirm dev seeding")
    seed.add_argument("--ollama", action="store_true", help="also add a local Ollama profile")
    seed.add_argument(
        "--ask-evals",
        action="store_true",
        help="also add the Ask behaviour eval suite and the agents and tools it uses",
    )

    search = subparsers.add_parser("search", help="the global search index (search-box)")
    search_sub = search.add_subparsers(dest="search_command", required=True)
    search_reindex = search_sub.add_parser(
        "reindex", help="rebuild the search index from scratch for every workspace"
    )
    from tamtree_server.knowledge.search_index import SEARCH_KINDS

    search_reindex.add_argument(
        "--kind", default=None, choices=sorted(SEARCH_KINDS), help="rebuild one kind only"
    )

    keys = subparsers.add_parser("keys", help="credential key rotation")
    keys_sub = keys.add_subparsers(dest="keys_command", required=True)
    keys_sub.add_parser("rotate-root", help="re-wrap all DEKs under the current root key")
    rotate_dek = keys_sub.add_parser("rotate-dek", help="rotate one workspace's DEK")
    rotate_dek.add_argument("--workspace", required=True, help="workspace id to rotate")

    app_runtime = subparsers.add_parser(
        "app-runtime",
        help="operator control of a workspace's App Runtime",
    )
    app_runtime_sub = app_runtime.add_subparsers(dest="app_runtime_command", required=True)
    ar_register = app_runtime_sub.add_parser(
        "register",
        help="point a workspace's runtime at a pod this control plane did not install",
    )
    ar_register.add_argument("--workspace", required=True, help="workspace id")
    ar_register.add_argument(
        "--endpoint",
        required=True,
        help="the agent's gRPC target, e.g. runtime.internal:8443 (no scheme)",
    )

    pricing = subparsers.add_parser("pricing", help="the model price book")
    pricing_sub = pricing.add_subparsers(dest="pricing_command", required=True)
    pricing_refresh = pricing_sub.add_parser(
        "refresh", help="write today's public catalog rates into model_pricing"
    )
    pricing_refresh.add_argument(
        "--days",
        type=int,
        default=90,
        help="how far back to look for models this deployment has called (default 90)",
    )

    errors = subparsers.add_parser("errors", help="operator lookup for captured run failures")
    errors_sub = errors.add_subparsers(dest="errors_command", required=True)
    errors_show = errors_sub.add_parser(
        "show", help="print the full capture an ERR- reference resolves to"
    )
    errors_show.add_argument("ref", help="the ERR- reference off the run banner or support ticket")
    errors_list = errors_sub.add_parser("list", help="triage: recent captures, newest first")
    errors_list.add_argument("--workspace", default=None, help="workspace id to scope to")
    errors_list.add_argument("--run", default=None, help="run id — one run's whole retry history")
    errors_list.add_argument(
        "--category",
        default=None,
        choices=["workflow", "resource", "platform", "transient"],
        help="taxonomy category (platform = ours to fix)",
    )
    errors_list.add_argument(
        "--since", default=None, help="window (2h, 7d, 30 = days) or an ISO timestamp"
    )
    errors_list.add_argument("--limit", type=int, default=20, help="rows to print (default 20)")
