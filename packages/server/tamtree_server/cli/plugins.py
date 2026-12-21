"""`tamtree extension eject` and `tamtree plugin`."""

import argparse
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tamtree_plugin_sdk.plugin_manifest import PluginManifest


_MANIFEST_SKIP_SEGMENTS = frozenset({".venv", "site-packages", "build", "dist", "__pycache__"})


def _find_and_validate_manifest(path: Path) -> "PluginManifest":
    """Locate the plugin's `tamtree-plugin.toml` under `path` (shallowest match,
    skipping venv/build trees) and validate it against the schema."""
    from tamtree_plugin_sdk.plugin_manifest import PluginManifest

    candidates = [
        candidate
        for candidate in sorted(path.rglob("tamtree-plugin.toml"))
        if not _MANIFEST_SKIP_SEGMENTS & set(candidate.parts)
    ]
    if not candidates:
        raise FileNotFoundError(f"no tamtree-plugin.toml found under {path}")
    manifest_path = min(candidates, key=lambda candidate: len(candidate.parts))
    text = manifest_path.read_text(encoding="utf-8")
    return PluginManifest.from_toml(text, source=str(manifest_path))


def _run_pytest(tests_dir: Path, cwd: Path, env: dict[str, str]) -> int:
    """Run pytest as a subprocess so the plugin's own pytest config (rootdir,
    asyncio_mode) applies and the run is isolated from the tamtree process."""
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(tests_dir), "-q"], cwd=str(cwd), env=env
    )
    return result.returncode


def _extension_eject(args: "argparse.Namespace") -> int:
    """`tamtree extension eject`: a declarative extension, converted
    into the code-tier package `tamtree new` scaffolds — pre-filled, and one-way.

    Two sources for the spec, because a declarative extension legitimately lives
    in two places: `--file` reads the resource YAML a git-sync'd or packaged
    extension *is* on disk, and `--workspace` reads the row an installed one is
    in the database. Same renderer either way, so the two cannot produce
    different packages from the same spec.
    """
    import sys

    from tamtree_server.plugins.eject import render_eject, spec_from_resource_file
    from tamtree_server.plugins.scaffold import ScaffoldError

    if bool(args.file) == bool(args.workspace):
        print(
            "tamtree extension eject: pass exactly one of --file <spec.yaml> or --workspace <id>",
            file=sys.stderr,
        )
        return 2

    try:
        if args.file:
            path = Path(args.file)
            if not path.is_file():
                print(f"cannot eject: no such file {path}", file=sys.stderr)
                return 2
            spec = spec_from_resource_file(path.read_text())
        else:
            spec = _installed_declarative_spec(args.workspace, args.family, args.name)
        files = render_eject(spec, family=args.family, name=args.name)
    except ScaffoldError as exc:
        print(f"cannot eject: {exc}", file=sys.stderr)
        return 2

    root = Path(args.out or args.name).resolve()
    if root.exists() and any(root.iterdir()):
        print(f"cannot eject: {root} exists and is not empty", file=sys.stderr)
        return 2
    for rel, content in sorted(files.items()):
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)
    print(f"ejected {args.family} extension {args.name!r} to {root}")
    print("this conversion is one-way — see README.md before retiring the resource")
    print(f"next: cd {root.name} && uv sync && tamtree plugin test .")
    return 0


def _installed_declarative_spec(workspace_id: str, family: str, name: str) -> dict[str, Any]:
    """The stored spec for one installed declarative extension.

    Read through `declarative_extension_rows`, the same workspace-scoped query
    the inventory and the engine use — so `eject` cannot see a row a user could
    not, even running on the server's own host."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from tamtree_server.platform.settings import Settings
    from tamtree_server.plugins.declarative import declarative_extension_rows
    from tamtree_server.plugins.scaffold import ScaffoldError
    from tamtree_server.plugins.scaffold_extension import family_group

    group = family_group(family)

    async def read() -> dict[str, Any]:
        engine = create_async_engine(Settings().runtime_database_url())
        try:
            rows = await declarative_extension_rows(engine, workspace_id, group)
        finally:
            await engine.dispose()
        spec = rows.get(name)
        if spec is None:
            raise ScaffoldError(
                f"no declarative {family} extension named {name!r} in workspace "
                f"{workspace_id} (installed: {sorted(rows) or 'none'})"
            )
        return spec

    return asyncio.run(read())


def _plugin(args: "argparse.Namespace") -> int:
    """`tamtree plugin test [path]`: validate the manifest, then
    run the plugin's contract tests with the plugin dir on PYTHONPATH so the
    package imports without an install. Exit 2 = invalid/missing manifest;
    otherwise pytest's exit code."""
    import sys

    from tamtree_plugin_sdk.plugin_manifest import PluginManifestError

    path = Path(args.path).resolve()
    try:
        manifest = _find_and_validate_manifest(path)
    except (PluginManifestError, FileNotFoundError) as exc:
        print(f"plugin manifest invalid: {exc}", file=sys.stderr)
        return 2
    print(
        f"manifest OK: {manifest.name} {manifest.version} (contracts sdk {manifest.contracts.sdk})"
    )
    tests_dir = path / "tests" if (path / "tests").is_dir() else path
    env = {**os.environ}
    env["PYTHONPATH"] = str(path) + os.pathsep + env.get("PYTHONPATH", "")
    print(f"running contract tests in {tests_dir} ...")
    return _run_pytest(tests_dir, path, env)


def _plugin_export_requirements(args: "argparse.Namespace") -> int:
    """`tamtree plugin export-requirements`: render the declared plugin
    set as the file the image build installs.

    The one source of truth is the `plugin_set` table; this file is its rendering
    and is never hand-edited. `--check` is the drift gate: it renders and
    compares without writing, so CI (or an operator about to build) finds out
    that the committed file disagrees with the declaration *before* shipping an
    image whose contents nobody declared.
    """
    import asyncio
    import sys

    from tamtree_server.db import create_engine
    from tamtree_server.platform.settings import Settings
    from tamtree_server.plugins.plugin_set import read_declared_plugin_set, render_requirements_file

    settings = Settings()

    async def _render() -> str:
        # The owner URL: this is an operator command run beside the deployment,
        # like `db upgrade` and `keys rotate-root`, not a request-path read.
        engine = create_engine(settings.database_url)
        try:
            return render_requirements_file(await read_declared_plugin_set(engine))
        finally:
            await engine.dispose()

    rendered = asyncio.run(_render())
    if args.out is None:
        if args.check:
            print("tamtree plugin export-requirements: --check needs --out", file=sys.stderr)
            return 2
        sys.stdout.write(rendered)
        return 0

    target = Path(args.out)
    if args.check:
        current = target.read_text(encoding="utf-8") if target.is_file() else ""
        if current == rendered:
            print(f"{target}: matches the declared plugin set")
            return 0
        print(
            f"{target}: does not match the declared plugin set — it is generated,"
            " not hand-edited. Re-run without --check to regenerate it, then rebuild"
            " the image.",
            file=sys.stderr,
        )
        return 1
    target.write_text(rendered, encoding="utf-8")
    print(f"wrote {target}")
    return 0


def _plugin_rollout(args: "argparse.Namespace") -> int:
    """`tamtree plugin rollout`: has the declared plugin set actually
    reached the running processes?

    Reads the same two tables the admin API's rollout view does, over the
    database rather than over HTTP: this is the command a `make` target and a CD
    step call, and neither has a studio session to authenticate with. Exit 1
    while divergent, so `--wait` composes into a script that must not proceed.
    """
    import asyncio
    import time

    from tamtree_server.db import create_engine
    from tamtree_server.platform.settings import Settings
    from tamtree_server.plugins.plugin_set import read_boot_reports, read_declared_plugin_set

    settings = Settings()

    async def _poll() -> bool:
        engine = create_engine(settings.database_url)
        deadline = time.monotonic() + (args.timeout if args.wait else 0.0)
        try:
            while True:
                declared = await read_declared_plugin_set(engine)
                reports = await read_boot_reports(engine)
                revision = "none" if declared.revision is None else str(declared.revision)
                print(f"declared: revision {revision}  hash {declared.set_hash[:12]}")
                if declared.requirements:
                    for line in declared.requirements:
                        print(f"  {line}")
                if not reports:
                    print("components: none have reported a boot yet")
                for report in reports:
                    converged = report.set_hash == declared.set_hash
                    mark = "converged" if converged else "DIVERGED"
                    print(
                        f"  {report.component:<10} {mark:<10} hash {report.set_hash[:12]}"
                        f"  booted {report.booted_at.isoformat(timespec='seconds')}"
                    )
                    if not converged and report.requirements != declared.requirements:
                        print(f"    running: {', '.join(report.requirements) or '(none)'}")
                # No reports is *not* converged: nothing has confirmed anything.
                done = bool(reports) and all(r.set_hash == declared.set_hash for r in reports)
                if done or time.monotonic() >= deadline:
                    return done
                await asyncio.sleep(args.interval)
        finally:
            await engine.dispose()

    converged = asyncio.run(_poll())
    print("rollout: converged" if converged else "rollout: NOT converged")
    return 0 if converged else 1


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree extension` and `tamtree plugin`."""
    extension = subparsers.add_parser("extension", help="declarative-extension tools")
    extension_sub = extension.add_subparsers(dest="extension_command", required=True)
    eject = extension_sub.add_parser(
        "eject", help="convert a declarative extension into a code-tier plugin (one-way)"
    )
    eject.add_argument(
        "--family", required=True, help="extension family, e.g. 'knowledge_sources' or 'nodes'"
    )
    eject.add_argument(
        "--name", required=True, help="the extension's name (its `kind`), e.g. 'acme-tickets'"
    )
    eject.add_argument(
        "--file", default=None, help="read the spec from a resource YAML instead of the workspace"
    )
    eject.add_argument(
        "--workspace", default=None, help="workspace id whose installed extension to eject"
    )
    eject.add_argument("--out", default=None, help="target directory (default: ./<name>)")

    plugin = subparsers.add_parser("plugin", help="plugin authoring tools and rollout ops")
    plugin_sub = plugin.add_subparsers(dest="plugin_command", required=True)
    plugin_test = plugin_sub.add_parser(
        "test", help="validate the manifest and run the SDK contract tests"
    )
    plugin_test.add_argument(
        "path", nargs="?", default=".", help="plugin directory (default: current dir)"
    )
    plugin_export = plugin_sub.add_parser(
        "export-requirements",
        help="render the declared plugin set as the image build's requirements file",
    )
    plugin_export.add_argument(
        "--out", default=None, help="write to this path (default: print to stdout)"
    )
    plugin_export.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if --out disagrees with the declared set (drift gate; writes nothing)",
    )
    plugin_rollout = plugin_sub.add_parser(
        "rollout", help="report which components are running the declared plugin set"
    )
    plugin_rollout.add_argument(
        "--wait", action="store_true", help="poll until every component has converged"
    )
    plugin_rollout.add_argument(
        "--timeout", type=float, default=180.0, help="max seconds to wait (default 180)"
    )
    plugin_rollout.add_argument(
        "--interval", type=float, default=3.0, help="seconds between polls (default 3)"
    )
