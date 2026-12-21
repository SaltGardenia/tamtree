"""`tamtree template`: package, validate and install template packages."""

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tamtree_server.templates.package_io import PackageGrants


def _render_grants(grants: "PackageGrants") -> str:
    """The consent summary as something an operator reads in a terminal.

    Endpoints first, deliberately: where a package sends tenant data is the
    trust decision, and the credentials and additions are detail beside it.
    """
    lines = ["", "This package will be able to:"]
    for endpoint in grants.endpoints:
        suffix = "  (you supply this address)" if endpoint.user_supplied else ""
        lines.append(f"  • call {endpoint.host}{suffix}")
        lines.append(f"      for: {', '.join(endpoint.resources)}")
    for credential in grants.credentials:
        lines.append(f"  • use a {credential.type!r} credential")
        lines.append(f"      for: {', '.join(credential.resources)}")
    for addition in grants.adds:
        lines.append(f"  • add the {addition.kind} {addition.name!r} (v{addition.version})")
    return "\n".join([*lines, ""])


def _parse_mappings(pairs: list[str], flag: str) -> dict[str, str]:
    mappings: dict[str, str] = {}
    for pair in pairs:
        slot, _, value = pair.partition("=")
        if not slot or not value:
            raise SystemExit(f"{flag} expects slot=id, got {pair!r}")
        mappings[slot] = value
    return mappings


def _validate_package(source: "Path", *, verbose: bool = True) -> list[str]:
    """Run every gate the import path runs over one package, offline.

    Returns the problems found, empty when the package is good. Deliberately
    does *not* stop at the first failure: an author paying one round trip per
    defect is the behaviour that made this work expensive, so every gate
    runs and the whole list comes back at once."""
    from tamtree_engine.graph import validate_flow
    from tamtree_kernel import FlowDefinition, PluginRegistry

    from tamtree_server.templates.package_io import (
        TemplateError,
        check_plugin_requirements,
        derive_package_grants,
        lint_external_slot_refs,
        load_package_dir,
        package_to_zip,
        parse_package_zip,
        referenced_model_slots,
        scan_package_for_secrets,
    )

    problems: list[str] = []

    def say(line: str) -> None:
        if verbose:
            print(line)

    def check[T](label: str, fn: "Callable[[], T]") -> T | None:
        try:
            value = fn()
        except TemplateError as error:
            problems.append(f"{label}: ({error.code}) {error.message}")
            say(f"  FAIL  {label}: ({error.code}) {error.message}")
            # `detail` is where the scanner and the slot lint put the per-file
            # findings; the message alone says a package is bad, not where.
            for line in error.detail if isinstance(error.detail, list) else []:
                say(f"          {line}")
            return None
        except Exception as error:  # a plugin/registry fault is still the author's answer
            problems.append(f"{label}: {type(error).__name__}: {error}")
            say(f"  FAIL  {label}: {type(error).__name__}: {error}")
            return None
        say(f"  ok    {label}")
        return value

    package = check(
        "parse (manifest, resources, specs)",
        lambda: (
            load_package_dir(source) if source.is_dir() else parse_package_zip(source.read_bytes())
        ),
    )
    if package is None:
        return problems  # nothing downstream is meaningful without a parsed package

    meta = package.manifest.metadata
    say(f"  {meta.name} {meta.version} — {len(package.resources)} resource(s)")

    check("secret scan", lambda: scan_package_for_secrets(package))
    check("external slot refs", lambda: lint_external_slot_refs(package))

    registry = PluginRegistry()
    registry.discover()
    check("plugin requirements", lambda: check_plugin_requirements(package, registry))
    manifests = {name: impl.manifest for name, impl in registry.nodes().items()}

    for path, resource in package.resources:
        if resource.kind != "Flow":
            continue
        check(
            f"flow {resource.metadata.name!r} ({path})",
            lambda resource=resource: validate_flow(  # type: ignore[misc]
                FlowDefinition.model_validate(resource.spec), manifests
            ),
        )

    # The UI import goes through a zip, so validating a directory that never
    # survives being zipped and read back is validating the wrong artifact.
    def _round_trip() -> None:
        again = parse_package_zip(package_to_zip(package))
        scan_package_for_secrets(again)
        lint_external_slot_refs(again)

    check("zip round-trip", _round_trip)

    grants = check("grants", lambda: derive_package_grants(package))
    if verbose and grants is not None and not grants.is_empty():
        # Not a failure — the installer is asked to consent to these. Printing
        # them is the only way an author sees what they are asking for.
        print()
        print(_render_grants(grants))

    used = sorted(referenced_model_slots(package))
    if verbose and used:
        # A gallery import posts no model bindings, so a slot a resource
        # actually binds to makes one-click import impossible. Loud here rather
        # than a 422 the author only meets after publishing. A slot merely
        # *declared* in `requires.models` is fine — that is catalog metadata,
        # and install no longer demands a binding for it.
        print()
        print(
            f"  note  model slot(s) {used} are bound by a resource — this package"
            " needs `--model SLOT=PROFILE_ID` to install, and cannot be"
            " installed one-click from the gallery"
        )
    return problems


async def _cli_object_store(settings: Any, workspace_id: str) -> Any:
    """The workspace-bound object store a template export reads carried asset
    bytes from, and an install writes them to. Built
    the way `serve` builds it; `None` when the deployment configures none, in
    which case only a package that carries files is refused."""
    from tamtree_engine import WorkspaceObjectStore

    from tamtree_server.platform.objectstore import build_object_store

    if not getattr(settings, "object_store_url", ""):
        return None
    store = build_object_store(
        settings.object_store_url,
        multi_node=settings.multi_node,
        s3_endpoint_url=settings.s3_endpoint_url,
        s3_region=settings.s3_region,
    )
    return WorkspaceObjectStore(store, workspace_id)


def _template_validate(args: "argparse.Namespace") -> int:
    """`tamtree template validate <dir|zip>` / `--gallery` — every check the
    import path runs, offline and before a database is involved.

    Every one of these functions already existed and was already covered by
    tests; what did not exist was a supported way to compose them. A template
    author's only options were to install against a live database and see what
    happened, or hand-assemble the internals into a throwaway script — which is
    how all five package defects behind this check were eventually found,
    one at a time, after they had shipped.

    `--gallery` is the operator surface: `list_gallery` and the catalog both
    skip a template that fails to parse (correctly — one broken example must
    not take the page down), and now log a warning when they do. This is where
    an operator gets the list back, rather than inferring it from an absence."""
    import sys
    from pathlib import Path

    from tamtree_server.templates.api import gallery_dir

    if getattr(args, "gallery", False):
        root = gallery_dir()
        if not root.is_dir():
            print(f"error: no gallery directory at {root}", file=sys.stderr)
            return 1
        directories = sorted(p for p in root.iterdir() if p.is_dir())
        print(f"validating {len(directories)} bundled template(s) in {root}")
        failed: list[str] = []
        for directory in directories:
            problems = _validate_package(directory, verbose=False)
            if problems:
                failed.append(directory.name)
                print(f"  INVALID  {directory.name}")
                for problem in problems:
                    print(f"             {problem}")
            else:
                print(f"  ok       {directory.name}")
        print()
        if failed:
            print(
                f"{len(failed)} of {len(directories)} template(s) could not be loaded:"
                f" {', '.join(failed)}",
                file=sys.stderr,
            )
            return 1
        print(f"ALL {len(directories)} BUNDLED TEMPLATES VALID")
        return 0

    if not args.package:
        print("error: give a package path, or --gallery", file=sys.stderr)
        return 1
    source = Path(args.package)
    if not source.exists():
        print(f"error: no such package {source}", file=sys.stderr)
        return 1

    print(f"validating {source}")
    problems = _validate_package(source)
    print()
    if problems:
        print(f"INVALID — {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print("VALID")
    return 0


def _template(args: "argparse.Namespace") -> int:
    """`tamtree template package|install|validate` — the CLI ends of the
     pipeline. `package` and `install` run against the database directly
    (same access model as `tamtree seed`); `validate` needs no database and is
    dispatched before one is opened."""
    if args.template_command == "validate":
        return _template_validate(args)

    import asyncio
    import sys
    from pathlib import Path

    from tamtree_kernel import PluginRegistry

    from tamtree_server.db import create_engine
    from tamtree_server.db.tenant import set_tenant
    from tamtree_server.platform.settings import Settings
    from tamtree_server.templates.export import export_flow_package
    from tamtree_server.templates.install import install_template_package
    from tamtree_server.templates.package_io import (
        TemplateError,
        derive_package_grants,
        load_package_dir,
        package_to_zip,
        parse_package_zip,
    )

    registry = PluginRegistry()
    registry.discover()
    settings = Settings()

    async def _run() -> int:
        engine = create_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                await set_tenant(conn, args.workspace)
                if args.template_command == "package":
                    raw_version = str(args.version)
                    version: str | int = int(raw_version) if raw_version.isdigit() else raw_version
                    if version not in ("published", "draft") and not isinstance(version, int):
                        print(
                            "--version must be 'published', 'draft' or a version number",
                            file=sys.stderr,
                        )
                        return 1
                    package = await export_flow_package(
                        conn,
                        registry,
                        args.flow,
                        version=version,
                        provenance=True,
                        instance=settings.public_url,
                        include_evals=args.include_evals,
                        store=await _cli_object_store(settings, args.workspace),
                    )
                    data = package_to_zip(package)
                    out = Path(args.output or f"{package.manifest.metadata.name}-template.zip")
                    out.write_bytes(data)
                    for warning in package.warnings:
                        print(f"warning: {warning}", file=sys.stderr)
                    stamped = package.manifest.metadata.source
                    exported = f"v{stamped.version}" if stamped and stamped.version else "draft"
                    print(f"packaged {package.manifest.metadata.name} ({exported}) -> {out}")
                else:  # install
                    source = Path(args.package)
                    package = (
                        load_package_dir(source)
                        if source.is_dir()
                        else parse_package_zip(source.read_bytes())
                    )
                    grants = derive_package_grants(package)
                    if not grants.is_empty():
                        # The same consent surface the API enforces, in the
                        # place a self-hoster actually installs from. Printed
                        # rather than summarized: the operator is the installer
                        # here, and there is no UI to show it to them.
                        print(_render_grants(grants))
                        if not args.accept_grants:
                            print(
                                "refusing to install without --accept-grants —"
                                " review the above first",
                                file=sys.stderr,
                            )
                            return 1
                    plan = None
                    if args.update:
                        # Promote mode — every collision that offers
                        # `update` takes it, exactly as the wizard's default.
                        from tamtree_server.templates.collisions import resolve_dispositions

                        plan = await resolve_dispositions(
                            conn, args.workspace, package, {}, mode="promote"
                        )
                    result = await install_template_package(
                        conn,
                        args.workspace,
                        registry,
                        package,
                        credential_map=_parse_mappings(args.credential, "--credential"),
                        model_map=_parse_mappings(args.model, "--model"),
                        plan=plan,
                        store=await _cli_object_store(settings, args.workspace),
                    )
                    updated = sorted(slug for kind, slug in result.updated if kind == "Flow")
                    print(
                        f"installed {package.manifest.metadata.name}:"
                        f" {len(result.flows)} flow(s), {len(result.agents)} agent(s),"
                        f" {len(result.skills)} skill(s) — all as drafts"
                        + (f"; new draft on {', '.join(updated)}" if updated else "")
                    )
                    if result.package_sets:
                        print(
                            f"{len(result.package_sets)} Code package set(s) are waiting to"
                            " resolve — open each flow and save it, or run it from the app"
                        )
            return 0
        finally:
            await engine.dispose()

    try:
        return asyncio.run(_run())
    except TemplateError as error:
        print(f"error ({error.code}): {error.message}", file=sys.stderr)
        if error.detail:
            print(f"  {error.detail}", file=sys.stderr)
        return 1


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree template`."""
    template = subparsers.add_parser("template", help="template packages")
    template_sub = template.add_subparsers(dest="template_command", required=True)
    package = template_sub.add_parser("package", help="export a flow + closure as a template zip")
    package.add_argument("flow", help="flow id to export")
    package.add_argument("--workspace", required=True, help="workspace id the flow lives in")
    package.add_argument("-o", "--output", default=None, help="output zip path")
    package.add_argument(
        "--version",
        default="published",
        help="which version to export: published (default; falls back to the draft"
        " with a warning when never published), draft, or a version number",
    )
    package.add_argument(
        "--include-evals",
        action="store_true",
        help="carry the evaluation suites that gate the flow, with their cases"
        " (they can hold real data — secret-scanned like the rest)",
    )
    template_validate = template_sub.add_parser(
        "validate",
        help="check a package offline — every gate import runs, without a database",
    )
    template_validate.add_argument(
        "package",
        nargs="?",
        default=None,
        help="path to a template zip or unpacked directory",
    )
    template_validate.add_argument(
        "--gallery",
        action="store_true",
        help="validate every bundled example instead — which templates the"
        " gallery is silently skipping, and why",
    )
    install = template_sub.add_parser("install", help="install a template package as drafts")
    install.add_argument("package", help="path to a template zip or unpacked directory")
    install.add_argument("--workspace", required=True, help="workspace id to install into")
    install.add_argument(
        "--credential",
        action="append",
        default=[],
        metavar="SLOT=CREDENTIAL_ID",
        help="bind a credential slot (repeatable)",
    )
    install.add_argument(
        "--model",
        action="append",
        default=[],
        metavar="SLOT=MODEL_PROFILE_ID",
        help="bind a model slot (repeatable)",
    )
    install.add_argument(
        "--update",
        action="store_true",
        help="promote: write a new draft onto the flow an earlier install of this"
        " workflow created (matched by provenance, then name) instead of adding a copy",
    )
    install.add_argument(
        "--accept-grants",
        action="store_true",
        help=(
            "confirm what the package will be able to do (external endpoints, "
            "credentials, extensions it adds). Required only when there is "
            "something to confirm"
        ),
    )
