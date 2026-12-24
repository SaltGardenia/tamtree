"""`tamtree` CLI: `tamtree api [--reload]`, `tamtree db upgrade`,
`tamtree worker [--queues ...] [--namespace ...]`,
`tamtree run <flow.json>`, `tamtree seed --dev [--ollama]`,
`tamtree webhook` (thin trigger ingress).

Orchestrator/batch service roles land with their features.

One module per command group; this package holds the parser, `main` and
the console-script entry point. `build_parser` stays importable from here:
the docs site generates the CLI reference from it.
"""

import argparse

from tamtree_server.cli import (
    admin,
    apps,
    db,
    develop,
    evals,
    plugins,
    remote,
    runs,
    serve,
    supervisor,
    templates,
    worker,
)
from tamtree_server.cli.admin import (
    _app_runtime_register,
    _errors,
    _pricing_refresh,
    _rotate_keys,
    _search_reindex,
    _seed,
)
from tamtree_server.cli.apps import _app
from tamtree_server.cli.db import (
    _db_top_queries,
    _db_upgrade,
    _db_upgrade_extension,
    _provision_roles,
)
from tamtree_server.cli.develop import _compile, _dev, _new, _validate
from tamtree_server.cli.evals import _eval_run, _replay
from tamtree_server.cli.plugins import (
    _extension_eject,
    _plugin,
    _plugin_export_requirements,
    _plugin_rollout,
)
from tamtree_server.cli.remote import _context_ls, _login, _sync, _use
from tamtree_server.cli.runs import _chat, _run
from tamtree_server.cli.serve import _run_api, _run_webhook
from tamtree_server.cli.supervisor import _run_all
from tamtree_server.cli.templates import _template
from tamtree_server.cli.worker import (
    _run_code_executor,
    _run_toolbox_agent,
    _run_toolbox_proxy,
    _run_worker,
)

# Each group adds its own sub-parsers, in the order `--help` lists them.
_REGISTRARS = (
    serve.add_parsers,
    db.add_parsers,
    supervisor.add_parsers,
    worker.add_parsers,
    runs.add_run_parser,
    admin.add_parsers,
    templates.add_parsers,
    apps.add_parsers,
    remote.add_parsers,
    develop.add_parsers,
    runs.add_chat_parser,
    develop.add_dev_parser,
    evals.add_parsers,
    plugins.add_parsers,
)


def build_parser() -> argparse.ArgumentParser:
    """The whole `tamtree` argparse tree.

    Separate from `main` so it can be *inspected* rather than only executed:
    `scripts/gen_docs_reference.py` walks it to generate
    `https://docs.tamtree.io/reference/cli/`, which is what keeps the published CLI reference
    from drifting away from the parser. Tests can also parse argv without
    running a command."""
    parser = argparse.ArgumentParser(prog="tamtree")
    subparsers = parser.add_subparsers(dest="command", required=True)
    # In the order `tamtree --help` and the CLI reference list them.
    for register in _REGISTRARS:
        register(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:  # noqa: C901, PLR0912
    args = build_parser().parse_args(argv)
    if args.command == "api":
        _run_api(args.host, args.port, args.reload)
    elif args.command == "webhook":
        _run_webhook(args.host, args.port, args.reload)
    elif args.command == "db" and args.db_command == "upgrade":
        code = _db_upgrade()
        if code != 0 or args.core_only:
            return code
        return _db_upgrade_extension()
    elif args.command == "db" and args.db_command == "provision-roles":
        _provision_roles()
    elif args.command == "db" and args.db_command == "top-queries":
        return _db_top_queries(args.limit, args.order_by)
    elif args.command == "all":
        return _run_all()
    elif args.command == "code-executor":
        _run_code_executor(args.address)
    elif args.command == "toolbox-agent":
        _run_toolbox_agent(args.address)
    elif args.command == "toolbox-proxy":
        _run_toolbox_proxy()
    elif args.command == "worker":
        _run_worker(
            [q.strip() for q in args.queues.split(",") if q.strip()],
            args.namespace,
            debug=args.debug,
        )
    elif args.command == "run":
        return _run(args)
    elif args.command == "seed":
        return _seed(args.ollama, args.ask_evals)
    elif args.command == "search" and args.search_command == "reindex":
        return _search_reindex(args.kind)
    elif args.command == "keys":
        return _rotate_keys(args.keys_command, getattr(args, "workspace", None))
    elif args.command == "app-runtime":
        return _app_runtime_register(args)
    elif args.command == "pricing" and args.pricing_command == "refresh":
        return _pricing_refresh(args.days)
    elif args.command == "errors":
        return _errors(args)
    elif args.command == "template":
        return _template(args)
    elif args.command == "app":
        return _app(args)
    elif args.command == "login":
        return _login(args)
    elif args.command == "use":
        return _use(args)
    elif args.command == "context":
        return _context_ls(args)
    elif args.command in ("pull", "push", "diff"):
        args.sync_command = args.command
        return _sync(args)
    elif args.command == "new":
        return _new(args)
    elif args.command == "compile":
        return _compile(args)
    elif args.command == "validate":
        return _validate(args)
    elif args.command == "dev":
        return _dev(args)
    elif args.command == "chat":
        return _chat(args)
    elif args.command == "eval":
        return _eval_run(args)
    elif args.command == "replay":
        return _replay(args)
    elif args.command == "extension":
        return _extension_eject(args)
    elif args.command == "plugin" and args.plugin_command == "export-requirements":
        return _plugin_export_requirements(args)
    elif args.command == "plugin" and args.plugin_command == "rollout":
        return _plugin_rollout(args)
    elif args.command == "plugin":
        return _plugin(args)
    return 0


ENV_FILE = ".env"


def _load_env_file(path: str = ENV_FILE) -> bool:
    """Load a working-directory `.env` into the environment, filling in only
    what the environment left unset (`override=False`).

    `.env.example` and `https://docs.tamtree.io/get-started/try-it/` both tell an operator
    to create this
    file, and until this existed nothing read it: `Settings` declares no
    `env_file`, the `Makefile` never sourced one, and `uv run` does not load one
    by default. A bare-metal `TAMTREE_ROOT_KEY` therefore went unseen and
    `resolve_root_key` fell through to its ephemeral dev branch — so every
    restart (including every `--reload`) silently orphaned every stored
    credential, and the api and worker ran on *different* keys at the same time.

    `override=False` is what keeps this invisible to a real deployment: Compose's
    `environment:`, a Helm Secret and `TAMTREE_ROOT_KEY_FILE` are all real
    environment, so they still win. The runtime image copies named paths into
    `/app` and never the repo root, so no `.env` exists there to read.
    """
    from dotenv import load_dotenv

    return load_dotenv(path, override=False)


def run(argv: list[str] | None = None) -> int:
    """Console-script entry point (`tamtree`), and the only caller of
    `_load_env_file`.

    Deliberately a wrapper rather than the top of `main`: the test suite calls
    `main` directly in ~55 places, and a developer's `.env` steering tests that
    pass in CI is exactly the class of failure this whole change exists to
    remove.
    """
    _load_env_file()
    return main(argv)
