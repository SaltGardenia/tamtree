"""CLI contexts (`login`, `use`, `context`) and Git-style sync
(`pull`, `push`, `diff`), with the helpers other remote commands share.
"""

import argparse
import base64
import io
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx


_SYNC_DIRS = ("flows", "agents", "skills", "policies", "models", "personas", "knowledge")


def _sync_config_path() -> "Path":
    from pathlib import Path

    root = os.environ.get("TAMTREE_CONFIG_DIR")
    return (Path(root) if root else Path.home() / ".tamtree") / "config.json"


def _report_http_error(error: "httpx.HTTPStatusError") -> int:
    """Render an instance's structured error envelope (code/message/detail);
    fall back to the bare HTTP status when the body isn't JSON."""
    import sys

    try:
        body = error.response.json()
        if isinstance(body.get("error"), dict):
            body = body["error"]  # Envelope: {"error": {code, message, detail}}
        code = body.get("code", "error")
        message = body.get("message", error.response.text)
        print(f"error ({code}): {message}", file=sys.stderr)
        if body.get("detail"):
            print(f"  {body['detail']}", file=sys.stderr)
    except ValueError:
        print(f"error: HTTP {error.response.status_code}", file=sys.stderr)
    return 1


def _local_snapshot(source: "Path") -> dict[str, bytes]:
    """The push/diff local file walk: every file under the `_SYNC_DIRS` subtrees,
    keyed by its POSIX path relative to `source`."""
    snapshot: dict[str, bytes] = {}
    for directory in _SYNC_DIRS:
        base = source / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file():
                snapshot[path.relative_to(source).as_posix()] = path.read_bytes()
    return snapshot


def _login(args: "argparse.Namespace") -> int:
    """`tamtree login <url> [--context NAME]` — store an instance URL +
    API key as a named context (default: `default`) and switch to it. The key goes
    to the OS keyring when one is available, else a 0600 config file — never echoed,
    never written to the project directory."""
    from tamtree_server.cli import contexts

    key = args.key or os.environ.get("TAMTREE_API_KEY") or input("API key (ttk_...): ").strip()
    if not key:
        raise SystemExit("an API key is required")
    name = args.context or "default"
    used_keyring = contexts.set_login(name, args.url, key, workspace=args.workspace)
    where = "the OS keyring" if used_keyring else f"{contexts.config_dir()}/config.yaml (0600)"
    print(f"logged in to {args.url.rstrip('/')} as context {name!r} — key stored in {where}")
    return 0


def _use(args: "argparse.Namespace") -> int:
    """`tamtree use <name>` — set the current context (like `kubectl config use-context`)."""
    from tamtree_server.cli import contexts

    contexts.use(args.name)
    print(f"switched to context {args.name!r}")
    return 0


def _context_ls(args: "argparse.Namespace") -> int:
    """`tamtree context ls` — list contexts; the current one is marked with `*`."""
    from tamtree_server.cli import contexts

    current, ctxs = contexts.list_contexts()
    if not ctxs:
        print("no contexts — run `tamtree login <url> --context <name>`")
        return 0
    for name, entry in ctxs.items():
        marker = "*" if name == current else " "
        ws = f"  workspace={entry['workspace']}" if entry.get("workspace") else ""
        print(f"{marker} {name}\t{entry.get('url', '')}{ws}")
    return 0


def _sync(args: "argparse.Namespace") -> int:
    """`tamtree login|pull|push` — Git sync over HTTP against a running
    instance with a scoped API key (the dev→staging→prod promotion path). The
    endpoints (`/v1/sync/export|import`) require the key's `admin` scope."""
    import sys
    import zipfile
    from pathlib import Path

    import httpx

    from tamtree_server.cli import contexts

    ctx = contexts.resolve(getattr(args, "context", None))
    base_url, api_key = ctx.url, ctx.api_key
    headers = {"Authorization": f"Bearer {api_key}"}

    try:
        with httpx.Client(base_url=base_url, headers=headers, timeout=60.0) as client:
            if args.sync_command == "pull":
                target = Path(args.dir)
                response = client.get("/v1/sync/export")
                response.raise_for_status()
                target.mkdir(parents=True, exist_ok=True)
                count = 0
                with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                    for name in archive.namelist():
                        # the server already rejects unsafe paths on export;
                        # normalize defensively before writing to disk
                        safe = os.path.normpath(name)
                        if safe.startswith(("..", "/")) or os.path.isabs(safe):
                            raise SystemExit(f"refusing unsafe path in archive: {name!r}")
                        out = target / safe
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_bytes(archive.read(name))
                        count += 1
                print(f"pulled {count} file(s) into {target}/")
                return 0

            if args.sync_command == "diff":
                from tamtree_server.flows.git_sync import compute_sync_diff, parse_snapshot_zip

                source = Path(args.dir)
                local = _local_snapshot(source)
                if not local:
                    raise SystemExit(
                        f"no resource files found under {source}/ (expected {_SYNC_DIRS})"
                    )
                response = client.get("/v1/sync/export")
                response.raise_for_status()
                diff = compute_sync_diff(parse_snapshot_zip(response.content), local)
                for path in diff.added:
                    print(f"+ {path} — new, a push will create it")
                for path in diff.changed:
                    print(f"~ {path} — changed, a push will update it")
                for path in diff.remote_only:
                    print(f"! {path} — only on the instance (a push never deletes)")
                if not diff.added and not diff.changed:
                    print(
                        "up to date — a push would change nothing"
                        f" ({len(diff.unchanged)} file(s) unchanged)"
                    )
                    return 0
                print(
                    f"a push would create {len(diff.added)} and update"
                    f" {len(diff.changed)} resource file(s)"
                )
                return 1

            # push
            source = Path(args.dir)
            snapshot = _local_snapshot(source)
            if not snapshot:
                raise SystemExit(f"no resource files found under {source}/ (expected {_SYNC_DIRS})")
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for name in sorted(snapshot):
                    archive.writestr(name, snapshot[name])
            body = {"data_base64": base64.b64encode(buffer.getvalue()).decode("ascii")}
            response = client.post("/v1/sync/import", json=body)
            response.raise_for_status()
            report = response.json()
            created = sum(len(names) for names in report.get("created", {}).values())
            updated = sum(len(names) for names in report.get("updated", {}).values())
            print(
                f"pushed {len(snapshot)} file(s): {created} created, {updated} updated — as drafts"
            )
            return 0
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {base_url}: {error}", file=sys.stderr)
        return 1


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree login`, `use`, `context`, `pull`, `push` and `diff`."""
    login = subparsers.add_parser("login", help="store an instance URL + API key as a context")
    login.add_argument("url", help="base URL of the Tamtree instance, e.g. https://tamtree.example")
    login.add_argument("--key", default=None, help="API key (else $TAMTREE_API_KEY or prompt)")
    login.add_argument(
        "--context", default=None, help="context name to store under (default: 'default')"
    )
    login.add_argument("--workspace", default=None, help="default workspace for this context")
    use_p = subparsers.add_parser("use", help="switch the current CLI context")
    use_p.add_argument("name", help="context name to make current")
    context_p = subparsers.add_parser("context", help="manage CLI contexts")
    context_sub = context_p.add_subparsers(dest="context_command", required=True)
    context_sub.add_parser("ls", help="list contexts (current marked with *)")
    pull = subparsers.add_parser("pull", help="fetch the workspace's config as YAML")
    pull.add_argument("--dir", default="tamtree-workspace", help="target directory")
    pull.add_argument("--context", default=None, help="CLI context to target (else current)")
    push = subparsers.add_parser("push", help="upsert local YAML into the workspace as drafts")
    push.add_argument("--dir", default="tamtree-workspace", help="source directory")
    push.add_argument("--context", default=None, help="CLI context to target (else current)")
    diff = subparsers.add_parser("diff", help="show what a push would change on the instance")
    diff.add_argument("--dir", default="tamtree-workspace", help="source directory")
    diff.add_argument("--context", default=None, help="CLI context to target (else current)")
