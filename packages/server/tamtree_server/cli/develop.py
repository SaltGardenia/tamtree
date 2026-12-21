"""Code-first authoring: `new`, `compile`, `validate`, `dev`."""

import argparse
import base64
import io
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from tamtree_server.cli.remote import (
    _SYNC_DIRS,
    _local_snapshot,
    _report_http_error,
    _sync_config_path,
)

if TYPE_CHECKING:
    import httpx


def _new(args: "argparse.Namespace") -> int:
    """`tamtree new tool --mcp <name>` / `new crew --python <name>`
    / `new plugin|extension --family <family>`: scaffold a
    project. Refuses to overwrite an existing non-empty directory. Exit 2 = bad
    name, unsupported kind flag, wrong tier for the family, or occupied
    target."""
    import functools
    import sys

    from tamtree_server.plugins.scaffold import (
        ScaffoldError,
        render_mcp_tool_scaffold,
        render_python_crew_scaffold,
    )
    from tamtree_server.plugins.scaffold_extension import (
        render_declarative_extension_scaffold,
        render_plugin_scaffold,
    )

    render: Callable[[str], dict[str, str]]
    if args.new_command == "tool":
        if not args.mcp:
            print("tamtree new tool: pass --mcp (the only tool kind today)", file=sys.stderr)
            return 2
        render, kind, hint = render_mcp_tool_scaffold, "MCP tool", "uv sync && uv run pytest"
    elif args.new_command == "crew":
        if not args.python:
            print("tamtree new crew: pass --python (the only crew kind today)", file=sys.stderr)
            return 2
        render, kind, hint = render_python_crew_scaffold, "crew", "uv sync && tamtree compile"
    elif args.new_command == "plugin":
        render = functools.partial(render_plugin_scaffold, family=args.family)
        kind, hint = f"{args.family} plugin", "uv sync && tamtree plugin test ."
    else:  # extension
        if not args.declarative:
            print(
                "tamtree new extension: pass --declarative (the code tier is `tamtree new plugin`)",
                file=sys.stderr,
            )
            return 2
        render = functools.partial(render_declarative_extension_scaffold, family=args.family)
        kind, hint = f"declarative {args.family} extension", "tamtree template validate ."

    try:
        files = render(args.name)
    except ScaffoldError as exc:
        print(f"cannot scaffold: {exc}", file=sys.stderr)
        return 2

    root = Path(args.dir or args.name).resolve()
    if root.exists() and any(root.iterdir()):
        print(f"cannot scaffold: {root} exists and is not empty", file=sys.stderr)
        return 2
    for rel, content in sorted(files.items()):
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)
    print(f"scaffolded {kind} {args.name!r} in {root}")
    print(f"next: cd {root.name} && {hint}")
    return 0


def _compile(args: "argparse.Namespace") -> int:
    """`tamtree compile [path]`: compile a code project's flows to
    `dist/`. Runs the authoring compiler in a **subprocess** — `tamtree_server`
    must not import `tamtree_authoring` (import-linter Rule 6: no service depends
    on author code), so compilation crosses a process boundary. The only artifact
    that outlives the subprocess is the static YAML it writes under `dist/`."""
    import subprocess
    import sys

    root = Path(args.path).resolve()
    result = subprocess.run(
        [sys.executable, "-m", "tamtree_authoring", "compile", str(root)],
        check=False,
    )
    return result.returncode


def _collect_flow_files(root: "Path") -> list["Path"]:
    """Resolve the validate target to the compiled flow YAML files to check:
    a single file passes through; a code project validates its committed
    `dist/flows/*.yaml`; a plain Git-sync tree validates `flows/*.yaml`."""
    if root.is_file():
        return [root]
    for candidate in (root / "dist" / "flows", root / "flows"):
        if candidate.is_dir():
            return sorted(candidate.glob("*.yaml"))
    return []


def _resolve_target_key(base_url: str) -> str:
    """The API key for `validate --against <url>` (stub — to be replaced with
    named contexts): `$TAMTREE_API_KEY`, else the `tamtree login` key stored for
    exactly that URL. A key for a *different* instance is never reused silently."""
    import json

    env = os.environ.get("TAMTREE_API_KEY")
    if env:
        return env
    config_path = _sync_config_path()
    if config_path.exists():
        config = json.loads(config_path.read_text())
        if str(config.get("base_url", "")).rstrip("/") == base_url:
            return str(config["api_key"])
    raise SystemExit(
        f"no API key for {base_url} — run `tamtree login {base_url}` first or set $TAMTREE_API_KEY"
    )


def _diagnose_flow(
    name: str, doc: object, target_api_version: str, target_versions: dict[str, int]
) -> list[str]:
    """Per-flow validate diagnostics: the envelope's `apiVersion` must be one the
    target speaks, and every node's `type` must exist on the target at a manifest
    version >= its pin (manifests are append-only within a major, so a newer target
    still runs an older pin — but never the reverse)."""
    if not isinstance(doc, dict):
        return [f"{name}: not a resource document (expected apiVersion/kind/metadata/spec)"]
    issues: list[str] = []
    api_version = doc.get("apiVersion")
    if api_version != target_api_version:
        issues.append(
            f"{name}: apiVersion {api_version!r} — the target speaks {target_api_version!r}"
        )
    spec = doc.get("spec")
    nodes = spec.get("nodes", []) if isinstance(spec, dict) else []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_type = node.get("type")
        node_id = node.get("id", "?")
        pin = node.get("type_version", 1)
        if node_type not in target_versions:
            issues.append(
                f"{name}: node {node_id!r} type {node_type!r} is not installed on the target"
            )
        elif target_versions[node_type] < pin:
            issues.append(
                f"{name}: node {node_id!r} ({node_type}) pinned at v{pin} "
                f"but the target has only v{target_versions[node_type]}"
            )
    return issues


def _validate(args: "argparse.Namespace") -> int:
    """`tamtree validate --against <url>`: check a compiled flow's node
    `type_version` pins and `apiVersion` against a target instance's registry
    before a push, reporting per-node diagnostics. Reads only the static compiled
    YAML — never the author's Python — so it needs no `tamtree_authoring` import."""
    import sys

    import httpx
    import yaml

    root = Path(args.path)
    files = _collect_flow_files(root)
    if not files:
        raise SystemExit(f"nothing to validate at {root} — compile first with `tamtree compile`?")

    if getattr(args, "context", None):
        from tamtree_server.cli import contexts

        ctx = contexts.resolve(args.context)
        base_url, target_key = ctx.url, ctx.api_key
    elif args.against:
        base_url = args.against.rstrip("/")
        target_key = _resolve_target_key(base_url)
    else:
        raise SystemExit("provide a target: --context <name> or --against <url>")
    headers = {"Authorization": f"Bearer {target_key}"}
    try:
        with httpx.Client(base_url=base_url, headers=headers, timeout=30.0) as client:
            response = client.get("/v1/node-types")
            response.raise_for_status()
            catalog = response.json()
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {base_url}: {error}", file=sys.stderr)
        return 1

    target_api_version = str(catalog["api_version"])
    target_versions = {str(item["type"]): int(item["version"]) for item in catalog["items"]}

    diagnostics: list[str] = []
    for path in files:
        doc = yaml.safe_load(path.read_text())
        diagnostics.extend(_diagnose_flow(path.name, doc, target_api_version, target_versions))

    if not diagnostics:
        print(
            f"validated {len(files)} flow(s) against {base_url} — "
            "every node pin resolves and apiVersion matches"
        )
        return 0
    for issue in diagnostics:
        print(issue, file=sys.stderr)
    print(
        f"\n{len(diagnostics)} problem(s) — as pinned these flow(s) will not run on {base_url}",
        file=sys.stderr,
    )
    return 1


def _fetch_catalog(client: "httpx.Client") -> "tuple[str, dict[str, int]]":
    """The target's node registry as (apiVersion grammar, {type: version}) — the
    same `/v1/node-types` view `tamtree validate` uses, factored for `tamtree dev`."""
    response = client.get("/v1/node-types")
    response.raise_for_status()
    catalog = response.json()
    versions = {str(item["type"]): int(item["version"]) for item in catalog["items"]}
    return str(catalog["api_version"]), versions


def _dev_watch_root(source: "Path") -> "Path":
    """What `tamtree dev` watches and pushes: a code project's compiled `dist/`
    (where its flows land), else the Git-sync tree at its own root."""
    dist = source / "dist"
    return dist if (dist / "flows").is_dir() else source


def _dev_fingerprint(root: "Path") -> "dict[str, float]":
    """(relative path -> mtime) over the pushable resource files — the change
    signal the poll loop debounces on."""
    return {name: (root / name).stat().st_mtime for name in _local_snapshot(root)}


def _dev_sync_once(client: "httpx.Client", root: "Path") -> "tuple[int, list[str]]":
    """One dev pass: validate the tree's flows against the target, and push the
    whole tree as drafts only if they are clean. Returns (files pushed, errors);
    a non-empty error list means nothing was pushed."""
    import zipfile

    import yaml

    snapshot = _local_snapshot(root)
    if not snapshot:
        return 0, [f"no resource files under {root}/ (expected {_SYNC_DIRS})"]
    api_version, versions = _fetch_catalog(client)
    errors: list[str] = []
    for name, data in snapshot.items():
        if not (name.startswith("flows/") and name.endswith((".yaml", ".yml"))):
            continue
        try:
            doc = yaml.safe_load(data)
        except yaml.YAMLError as exc:
            errors.append(f"{name}: invalid YAML — {exc}")
            continue
        errors.extend(_diagnose_flow(name, doc, api_version, versions))
    if errors:
        return 0, errors
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(snapshot):
            archive.writestr(name, snapshot[name])
    body = {"data_base64": base64.b64encode(buffer.getvalue()).decode("ascii")}
    response = client.post("/v1/sync/import", json=body)
    response.raise_for_status()
    return len(snapshot), []


def _dev(args: "argparse.Namespace") -> int:
    """`tamtree dev [dir]`: the inner loop against a live workspace —
    watch a Git-sync tree (or a code project's `dist/`), and on every change
    validate the flows against the context and live-push them as drafts. Debounced
    by the poll interval; validation failures print the plain-language errors and
    keep watching (never a partial push). `--once` runs a single pass for CI."""
    import sys
    import time

    import httpx

    from tamtree_server.cli import contexts

    ctx = contexts.resolve(args.context)
    root = _dev_watch_root(Path(args.dir))
    headers = {"Authorization": f"Bearer {ctx.api_key}"}

    def _sync(client: httpx.Client) -> bool:
        try:
            pushed, errors = _dev_sync_once(client, root)
        except httpx.HTTPStatusError as error:
            _report_http_error(error)
            return False
        except httpx.HTTPError as error:
            print(f"error: could not reach {ctx.url}: {error}", file=sys.stderr)
            return False
        if errors:
            for issue in errors:
                print(f"  ✗ {issue}", file=sys.stderr)
            print(f"{len(errors)} problem(s) — not pushed; still watching", file=sys.stderr)
            return False
        print(f"pushed {pushed} file(s) to context {ctx.name!r} as drafts")
        return True

    with httpx.Client(base_url=ctx.url, headers=headers, timeout=60.0) as client:
        if args.once:
            return 0 if _sync(client) else 1
        print(f"watching {root}/ → context {ctx.name!r} ({ctx.url}); Ctrl-C to stop")
        _sync(client)
        prev = _dev_fingerprint(root)
        try:
            while True:
                time.sleep(args.interval)
                current = _dev_fingerprint(root)
                if current != prev:
                    prev = current
                    _sync(client)
        except KeyboardInterrupt:
            print("\nstopped watching")
    return 0


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree new`, `compile` and `validate`."""
    new = subparsers.add_parser("new", help="scaffold a project")
    new_sub = new.add_subparsers(dest="new_command", required=True)
    new_tool = new_sub.add_parser("tool", help="scaffold a custom-tool project")
    new_tool.add_argument("name", help="project/distribution name, e.g. 'orders-mcp'")
    new_tool.add_argument(
        "--mcp", action="store_true", help="render an MCP-server project (the Cloud tool path)"
    )
    new_tool.add_argument("--dir", default=None, help="target directory (default: ./<name>)")
    new_crew = new_sub.add_parser("crew", help="scaffold a code-first crew project")
    new_crew.add_argument("name", help="project/distribution name, e.g. 'support-crew'")
    new_crew.add_argument(
        "--python", action="store_true", help="render a Python authoring project (the only kind)"
    )
    new_crew.add_argument("--dir", default=None, help="target directory (default: ./<name>)")
    # The two extension tiers. Which families accept which tier comes from
    # the capability matrix, so the choices are not enumerated here — asking
    # for a family/tier pair the matrix forbids is refused with its reason.
    new_plugin = new_sub.add_parser("plugin", help="scaffold a code-tier extension")
    new_plugin.add_argument("name", help="distribution name, e.g. 'acme-tickets'")
    new_plugin.add_argument(
        "--family", required=True, help="extension family, e.g. 'knowledge_sources'"
    )
    new_plugin.add_argument("--dir", default=None, help="target directory (default: ./<name>)")
    new_extension = new_sub.add_parser("extension", help="scaffold a declarative-tier extension")
    new_extension.add_argument("name", help="extension name, e.g. 'acme-tickets'")
    new_extension.add_argument(
        "--declarative", action="store_true", help="render YAML (the only extension tier here)"
    )
    new_extension.add_argument(
        "--family", required=True, help="extension family, e.g. 'knowledge_sources'"
    )
    new_extension.add_argument("--dir", default=None, help="target directory (default: ./<name>)")

    compile_cmd = subparsers.add_parser("compile", help="compile a code project's flows to dist/")
    compile_cmd.add_argument("path", nargs="?", default=".", help="project root (default: cwd)")

    validate = subparsers.add_parser(
        "validate", help="check a compiled flow's node pins + apiVersion against a target"
    )
    validate.add_argument(
        "path",
        nargs="?",
        default=".",
        help="project root (validates dist/flows/), a flows/ dir, or a single flow YAML file",
    )
    validate.add_argument(
        "--against",
        default=None,
        metavar="URL",
        help="target instance URL — uses your `tamtree login` key for it, or $TAMTREE_API_KEY",
    )
    validate.add_argument(
        "--context",
        default=None,
        help="CLI context to validate against (alternative to --against)",
    )


def add_dev_parser(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree dev`."""
    dev = subparsers.add_parser("dev", help="watch a workspace tree; validate + live-push drafts")
    dev.add_argument(
        "dir", nargs="?", default=".", help="Git-sync tree or code project root (default: cwd)"
    )
    dev.add_argument("--context", default=None, help="CLI context to push to (else current)")
    dev.add_argument(
        "--interval", type=float, default=1.0, help="poll seconds / debounce (default 1.0)"
    )
    dev.add_argument("--once", action="store_true", help="one validate+push pass, then exit (CI)")
