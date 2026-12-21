"""`tamtree app`: deployable Apps, published and run locally."""

import argparse
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import httpx


# -- `tamtree app` -----------------------------------------------------


#: Files never worth uploading as App source. A publish is a build context, and
#: a `.venv` or a `.git` in it is megabytes the builder will not read.
_APP_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".tamtree",
}


def _app_client(args: "argparse.Namespace") -> "httpx.Client":
    """An HTTP client bound to the current context, for the `/v1` App surface.

    `/v1` and not `/api`: a CLI holds a `ttk_…` key, never a browser session,
    which is the whole reason those routes exist.
    """
    import httpx

    from tamtree_server.cli import contexts

    ctx = contexts.resolve(getattr(args, "context", None))
    return httpx.Client(
        base_url=ctx.url,
        headers={"Authorization": f"Bearer {ctx.api_key}"},
        timeout=httpx.Timeout(10.0, read=60.0),
    )


def _app_fail(response: "httpx.Response") -> int:
    """Print the server's own sentence rather than a status code.

    Every refusal on this surface is written for the publisher — "this
    workspace's plan does not include the App Runtime", "an app named 'abc'
    already exists" — and replacing that with `HTTP 402` would throw away the
    only part a caller can act on.
    """
    try:
        error = response.json()["error"]
        print(f"{error.get('code', 'error')}: {error.get('message', response.text)}")
    except Exception:  # a non-envelope body is still worth showing
        print(f"HTTP {response.status_code}: {response.text[:400]}")
    return 1


def _app_collect(root: "Path") -> dict[str, str]:
    """The App's tree as `{relative path: base64}`, which is what a publish takes.

    Walked from the folder the author names, so `main.py` at its root is
    `main.py` in the image — the layout the calling convention assumes. Skips
    the directories that are never source; refuses an empty tree here rather
    than letting the server explain it in a 422.

    **Symlinks are skipped, not followed**, the same rule `apps_git._collect`
    applies to a clone: a link is a path out of the tree the author meant to
    publish, and following one turns `tamtree app publish .` into a way to read
    a file off the publisher's laptop into an image.
    """
    import base64

    if not root.is_dir():
        raise SystemExit(f"{root} is not a directory")
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(root)
        if set(rel.parts) & _APP_SKIP_DIRS or rel.name.startswith("."):
            continue
        files[str(rel)] = base64.b64encode(path.read_bytes()).decode()
    if not files:
        raise SystemExit(f"no files to publish under {root}")
    return files


#: What the manifest is called at the root of an App's tree, in the order they
#: are looked for. The same two names `apps_git.MANIFEST_NAMES` accepts on a
#: clone: an App published from a laptop and the same App published from its
#: repository must not need two different files to say the same thing.
_APP_MANIFEST_NAMES = ("tamtree.yaml", "tamtree.yml")


def _app_manifest(
    root: "Path", entrypoints: list[str] | None, *, require_entrypoints: bool = True
) -> dict[str, Any]:
    """The App's `tamtree.yaml`, with `--entrypoint` overriding its entrypoints.

    The manifest is where **packages** are declared, and they are the reason
    this reads a file rather than building a dict from flags: an App with
    dependencies cannot be published by flags alone, and the first version of
    this command could not publish one at all. `cpu_millis`, `memory_mb` and
    `timeout_s` ride along the same way; the server validates all of it and
    answers in the author's language, so nothing is checked twice here.

    `--entrypoint` stays because the common App is one file and no manifest, and
    making that case write YAML to say one word would be a poor trade.
    """
    import yaml

    manifest: dict[str, Any] = {}
    found: str | None = None
    for name in _APP_MANIFEST_NAMES:
        path = root / name
        if not path.is_file():
            continue
        try:
            loaded = yaml.safe_load(path.read_text())
        except (UnicodeDecodeError, yaml.YAMLError) as error:
            raise SystemExit(f"{name} is not valid YAML: {error}") from error
        if not isinstance(loaded, dict):
            raise SystemExit(f"{name} must be a mapping of manifest keys")
        manifest, found = dict(loaded), name
        break
    if entrypoints:
        manifest["entrypoints"] = list(entrypoints)
    if not require_entrypoints:
        # `tamtree app run` selects one of the declared entrypoints rather than
        # declaring one, so it reads the manifest as written and decides for
        # itself: an App with no manifest is run by `--entrypoint` alone, and an
        # App with one refuses a name it does not declare — the pod's own
        # refusal, arriving before the code runs instead of after.
        return manifest
    if not manifest.get("entrypoints"):
        raise SystemExit(
            f"no entrypoints — pass --entrypoint NAME, or declare them in a "
            f"{_APP_MANIFEST_NAMES[0]} at the root of {root}"
            + (f" ({found} declares none)" if found else "")
        )
    return manifest


def _app_ls(args: "argparse.Namespace") -> int:
    """`tamtree app ls` — the workspace's Apps and their latest version."""
    with _app_client(args) as client:
        response = client.get("/v1/apps")
    if response.status_code != 200:
        return _app_fail(response)
    apps = response.json()
    if not apps:
        print("no apps — create one with `tamtree app create <slug>`")
        return 0
    width = max(len(a["slug"]) for a in apps)
    for app in apps:
        latest = app["latest_version"]
        print(
            f"{app['slug']:<{width}}  {app['language']:<10}  "
            f"{'v' + str(latest) if latest else '(no versions)':<14}  {app['id']}"
        )
    return 0


def _app_create(args: "argparse.Namespace") -> int:
    """`tamtree app create <slug>` — register a deployable unit (admin scope)."""
    body = {
        "slug": args.slug,
        "name": args.name or args.slug,
        "language": args.language,
        "source_kind": "cli",
    }
    if args.description:
        body["description"] = args.description
    with _app_client(args) as client:
        response = client.post("/v1/apps", json=body)
    if response.status_code != 201:
        return _app_fail(response)
    app = response.json()
    print(f"created app {app['slug']!r} ({app['language']}) — {app['id']}")
    return 0


def _app_versions(args: "argparse.Namespace") -> int:
    """`tamtree app versions <app-id>` — published versions, newest first."""
    with _app_client(args) as client:
        response = client.get(f"/v1/apps/{args.app}/versions")
    if response.status_code != 200:
        return _app_fail(response)
    versions = response.json()
    if not versions:
        print("no versions published yet")
        return 0
    for version in versions:
        digest = (version.get("image_digest") or "")[:19]
        reason = version.get("status_reason") or ""
        print(
            f"v{version['version']:<4} {version['status']:<9} {digest:<20} "
            f"{version.get('label') or ''} {reason}".rstrip()
        )
    return 0


def _app_publish(args: "argparse.Namespace") -> int:
    """`tamtree app publish <app-id> <dir> [--entrypoint NAME]`."""
    from pathlib import Path

    with _app_client(args) as client:
        return _app_publish_core(
            client,
            args.app,
            Path(args.directory).expanduser(),
            entrypoints=args.entrypoint,
            label=args.label,
            wait=args.wait,
            timeout_s=args.timeout,
        )


def _app_publish_core(
    client: "httpx.Client",
    app_id: str,
    root: "Path",
    *,
    entrypoints: list[str] | None,
    label: str | None = None,
    wait: bool = False,
    timeout_s: float = 300.0,
    sleep: "Callable[[float], None]" = time.sleep,
) -> int:
    """Collect a tree, publish it, and optionally poll the build out.

    Publishing returns as soon as the version is recorded — the build is a
    sweep, so a version lands `pending` and becomes `ready` when Pipeline B has
    an image for it. `--wait` polls that out rather than making the caller do
    it, because "published" and "runnable" are the two states people confuse.

    Factored from `_app_publish` so tests drive it over a MockTransport with an
    injected `sleep`, the way `_eval_run_core` is driven.
    """
    files = _app_collect(root)
    manifest = _app_manifest(root, entrypoints)
    # The calling convention has exactly one entry module, and finding out at
    # build time costs a round trip through a queue. Which one it is follows the
    # manifest's `language` where it declares one; where it does not, the App
    # record holds the language and this client does not, so either name passes
    # and the server has the last word.
    wanted = {"python": ["main.py"], "javascript": ["main.js"]}.get(
        str(manifest.get("language") or ""), ["main.py", "main.js"]
    )
    if not any(name in files for name in wanted):
        raise SystemExit(
            f"{root} has no {' or '.join(wanted)} at its root — "
            "entrypoints are top-level functions in that file"
        )
    body: dict[str, object] = {"manifest": manifest, "files": files}
    if label:
        body["label"] = label
    response = client.post(f"/v1/apps/{app_id}/versions", json=body)
    if response.status_code != 201:
        return _app_fail(response)
    version = response.json()
    if not version["created"]:
        # Identical bytes were already published. Said plainly because this is
        # the normal outcome of wiring publish to every push.
        print(f"v{version['version']} already carries these bytes ({version['status']})")
        return 0
    print(
        f"published v{version['version']} — {version['status']} "
        f"({len(files)} file{'s' if len(files) != 1 else ''})"
    )
    if not wait:
        return 0
    return _app_wait(client, app_id, version["version"], timeout_s=timeout_s, sleep=sleep)


def _app_wait(
    client: "httpx.Client",
    app_id: str,
    version: int,
    *,
    timeout_s: float,
    sleep: "Callable[[float], None]" = time.sleep,
) -> int:
    """Poll one version until it leaves `pending`/`building`, or time out.

    A timeout is *not* a failure of the publish: the row is real and the sweep
    will get to it. Exit 0 with a sentence saying so, rather than a non-zero
    that would fail a CI step for a queue being busy.
    """
    deadline = time.monotonic() + timeout_s
    last = ""
    while time.monotonic() < deadline:
        response = client.get(f"/v1/apps/{app_id}/versions")
        if response.status_code != 200:
            return _app_fail(response)
        rows = [v for v in response.json() if v["version"] == version]
        if not rows:
            print(f"v{version} is no longer listed")
            return 1
        row = rows[0]
        status = row["status"]
        if status != last:
            print(f"  {status}")
            last = status
        if status == "ready":
            print(f"v{version} ready — {row['image_digest']}")
            return 0
        if status == "failed":
            print(f"v{version} failed — {row.get('status_reason') or 'no reason recorded'}")
            return 1
        sleep(2.0)
    print(
        f"v{version} still {last or 'pending'} after {timeout_s:.0f}s — "
        f"check with `tamtree app versions {app_id}`"
    )
    return 0


def _app_json_arg(raw: str, flag: str) -> "Any":
    """A JSON argument, inline or `@path` — the shape `--input` already uses."""
    import json
    from pathlib import Path

    text = raw
    if raw.startswith("@"):
        path = Path(raw[1:]).expanduser()
        if not path.is_file():
            raise SystemExit(f"{flag}: no such file {str(path)!r}")
        text = path.read_text()
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        source = f"{raw[1:]!r}" if raw.startswith("@") else flag
        raise SystemExit(f"{flag}: {source} is not valid JSON: {error}") from error


def _app_run_items(args: "argparse.Namespace") -> list["Any"]:
    """The fixture items, as the step would receive them.

    Two flags because there are two things an author means. `--items` is the
    wire shape — a JSON array of `{"json": …}` envelopes, passed through
    untouched, which is what a saved fixture from a real run looks like.
    `--item` is one payload, wrapped, because writing `{"json": {…}}` by hand to
    try a function twice is the kind of ceremony that stops people trying.

    The default is one empty item rather than none: an App that ignores its
    items should still run when someone types the shortest possible command,
    and a step is never handed an empty list by the engine.
    """
    if args.items is not None:
        payload = _app_json_arg(args.items, "--items")
        if not isinstance(payload, list):
            raise SystemExit(
                '--items must be a JSON array of {"json": {...}} envelopes — '
                "for one bare payload use --item"
            )
        return payload
    if not args.item:
        return [{"json": {}}]
    items = []
    for one in args.item:
        payload = _app_json_arg(one, "--item")
        if not isinstance(payload, dict):
            raise SystemExit(f"--item must be a JSON object, got {type(payload).__name__}")
        items.append({"json": payload})
    return items


def _app_run_language(files: dict[str, str], manifest: dict[str, "Any"]) -> str:
    """Which language this tree is, on a laptop where nothing has told us.

    In production the App *record* holds the language — it is fixed at creation
    and a publish that disagreed with it is refused. A local run has no record,
    so the manifest has the first word and the tree the second. A tree holding
    both entry modules is ambiguous rather than "probably Python": it is one
    line in `tamtree.yaml` to say which, and guessing wrong would run the other
    file under a sandbox that cannot import it.
    """
    declared = str(manifest.get("language") or "")
    if declared in ("python", "javascript"):
        return declared
    if declared:
        raise SystemExit(f"{declared!r} is not a language an App can be written in")
    found = [name for name in ("main.py", "main.js") if name in files]
    if len(found) == 1:
        return "python" if found[0] == "main.py" else "javascript"
    if not found:
        raise SystemExit(
            "no main.py or main.js at the root of this tree — entrypoints are "
            "top-level functions in that file"
        )
    raise SystemExit(
        "this tree has both main.py and main.js — say which in tamtree.yaml "
        "(`language: python`), because the App record that would normally "
        "answer this does not exist locally"
    )


def _app_run_entrypoint(args: "argparse.Namespace", manifest: dict[str, "Any"]) -> str:
    """Which function to call — and it has to be one the manifest declares.

    The App pod checks the same thing before it `getattr`s a name off the
    author's module, and it is checked here for the same reason rather than
    because a local run is dangerous: a name that runs locally and is refused
    on publish is the exact surprise this command exists to prevent.
    """
    declared = [str(name) for name in manifest.get("entrypoints") or ()]
    wanted = args.entrypoint or (declared[0] if len(declared) == 1 else "")
    if not wanted:
        raise SystemExit(
            "which entrypoint? this App declares " + ", ".join(declared) + " — pass --entrypoint"
            if declared
            else "no entrypoints — pass --entrypoint NAME, or declare them in tamtree.yaml"
        )
    if declared and wanted not in declared:
        raise SystemExit(
            f"this App does not expose {wanted!r} — declared entrypoints are "
            + (", ".join(declared) or "none")
        )
    return wanted


def _app_run(args: "argparse.Namespace") -> int:
    """`tamtree app run <dir> [--entrypoint NAME]` — this App, on this machine.

    The point of the command is parity, so almost nothing here is its own
    behaviour: the tree is collected by the collector a publish uses, laid out
    the way an App image lays it out, called through the shim
    `tamtree_exec.app_calling` generates for the App pod, and run by the same
    `run_code` under the same confinement. What comes back is wrapped
    into items by the rule the Code node applies (`code.py`), so what this
    prints is what the step downstream would receive.

    The three honest differences from a hosted run, none of them silent:

    * **Packages are not installed.** A published App gets the closure the
      control plane locked, from an image; a laptop has no resolver and no
      lockfile, so an App that declares packages is refused unless
      `--site-packages` names a directory that already has them.
    * **Egress is not the workspace's.** A hosted step leaves through the
      allowlist its policy renders; here it is this machine's network, or none
      with `--no-network`.
    * **The sandbox is this host's.** The sandbox policy downgrades where the platform has
      no namespaces — a Mac, notably — exactly as the self-hosted subprocess
      driver does, and for the same reason.
    """
    import asyncio
    import base64
    import json
    import sys
    import tempfile
    from pathlib import Path

    from tamtree_exec.app_calling import SOURCE_DIR, app_paths, render_call
    from tamtree_exec.code_execution import ExecLimits, run_code
    from tamtree_plugin_sdk import Item

    root = Path(args.directory).expanduser()
    files = _app_collect(root)
    manifest = _app_manifest(root, None, require_entrypoints=False)
    language = _app_run_language(files, manifest)
    entrypoint = _app_run_entrypoint(args, manifest)
    module = "main.py" if language == "python" else "main.js"
    if module not in files:
        raise SystemExit(
            f"{root} has no {module} at its root — entrypoints are top-level functions in that file"
        )
    if args.site_packages and language != "python":
        # It maps onto `PYTHONPATH` and nothing else. Accepting it here would
        # satisfy the packages check below while granting the App nothing, and
        # the App would then fail on its first import with Deno's error rather
        # than ours.
        raise SystemExit("--site-packages is Python's; this App is JavaScript")
    packages = manifest.get("packages") or []
    if packages:
        named = ", ".join(
            str(entry.get("name", entry)) if isinstance(entry, dict) else str(entry)
            for entry in packages
        )
        if language != "python":
            raise SystemExit(
                f"this App declares packages ({named}) and a local run has no module cache "
                "to put them in — publish the App and let the build lock them"
            )
        if not args.site_packages:
            raise SystemExit(
                f"this App declares packages ({named}) and a local run installs none — "
                "point --site-packages at a directory that already has them (a virtualenv's "
                "site-packages will do), or publish the App and let the build lock them"
            )
    items = _app_run_items(args)
    inputs = _app_json_arg(args.inputs, "--inputs") if args.inputs else {}
    variables = _app_json_arg(args.variables, "--variables") if args.variables else {}
    for name, value in (("--inputs", inputs), ("--variables", variables)):
        if not isinstance(value, dict):
            raise SystemExit(f"{name} must be a JSON object")

    with tempfile.TemporaryDirectory(prefix="tamtree-app-run-") as tmp:
        # The image's layout, on a laptop: the App's tree under `src/`, which is
        # where the shim looks. Written from the *collected* files rather than
        # read in place, so what runs is what a publish would have sent — the
        # dotfiles, symlinks and skip-directories are already gone.
        source = Path(tmp) / SOURCE_DIR
        for relative, encoded in files.items():
            target = source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(base64.b64decode(encoded))
        site_packages = (
            str(Path(args.site_packages).expanduser().resolve()) if args.site_packages else None
        )
        execution = asyncio.run(
            run_code(
                code=render_call(root=tmp, language=language, entrypoint=entrypoint),
                language=language,
                items=items,
                inputs=inputs,
                variables=variables,
                limits=ExecLimits(
                    timeout_s=int(args.timeout or manifest.get("timeout_s") or 60),
                    memory_mb=int(manifest.get("memory_mb") or 512),
                    network="off" if args.no_network else "full",
                ),
                paths=app_paths(root=tmp, language=language, site_packages=site_packages),
            )
        )

    # Logs on stderr, items on stdout: `tamtree app run … | jq` is the shape
    # people will reach for, and a print() in the App must not end up inside
    # the JSON they piped.
    for line in execution.logs:
        print(line, file=sys.stderr)
    if not execution.ok:
        print(execution.error or "the step failed", file=sys.stderr)
        return 1
    outputs = []
    for raw in execution.items:
        if not isinstance(raw, dict):
            print("this App returned something that is not a list of objects", file=sys.stderr)
            return 1
        # `code.py`'s line, verbatim and through the same model, so what is
        # printed is the document the hosted step stores rather than something
        # that merely agrees with it: bare dicts are wrapped, an envelope the
        # author built themselves is left alone, and `Item` supplies the rest of
        # the shape (`binary: null`) that a saved fixture round-trips through.
        outputs.append(Item.model_validate(raw if "json" in raw else {"json": raw}))
    # `by_alias` because the model's field is `json_` and the wire name is
    # `json` — the alias is what a stored step document holds and what an author
    # would feed back in as a fixture.
    printable = [item.model_dump(mode="json", by_alias=True) for item in outputs]
    print(json.dumps(printable, indent=2, default=str))
    return 0


def _app(args: "argparse.Namespace") -> int:
    """`tamtree app <ls|create|publish|run|versions>` dispatch."""
    return {
        "ls": _app_ls,
        "create": _app_create,
        "publish": _app_publish,
        "run": _app_run,
        "versions": _app_versions,
    }[args.app_command](args)


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree app`."""
    app_p = subparsers.add_parser("app", help="deployable Apps: publish code the App node runs")
    app_sub = app_p.add_subparsers(dest="app_command", required=True)

    app_ls = app_sub.add_parser("ls", help="list this workspace's Apps")
    app_ls.add_argument("--context", help="CLI context to use (default: current)")

    app_create = app_sub.add_parser("create", help="register a deployable unit (admin)")
    app_create.add_argument("slug", help="url-safe name, unique in the workspace")
    app_create.add_argument("--name", help="display name (default: the slug)")
    app_create.add_argument("--language", default="python", choices=("python", "javascript"))
    app_create.add_argument("--description")
    app_create.add_argument("--context", help="CLI context to use (default: current)")

    app_publish = app_sub.add_parser("publish", help="publish a directory as an immutable version")
    app_publish.add_argument("app", help="app id")
    app_publish.add_argument("directory", help="the App's source tree (main.py at its root)")
    app_publish.add_argument(
        "--entrypoint",
        action="append",
        help=(
            "a top-level function in main.py an App node may call; repeatable. "
            "Overrides tamtree.yaml, which is also where packages are declared"
        ),
    )
    app_publish.add_argument("--label", help="a human note on this version")
    app_publish.add_argument(
        "--wait", action="store_true", help="poll until the build is ready or failed"
    )
    app_publish.add_argument(
        "--timeout", type=float, default=300.0, help="seconds to wait with --wait (default 300)"
    )
    app_publish.add_argument("--context", help="CLI context to use (default: current)")

    app_run = app_sub.add_parser(
        "run", help="run this App on this machine, the way the App pod would"
    )
    app_run.add_argument("directory", help="the App's source tree (main.py at its root)")
    app_run.add_argument(
        "--entrypoint",
        help=(
            "the function to call. Optional when tamtree.yaml declares exactly one; "
            "a name it does not declare is refused here as it would be on the pod"
        ),
    )
    app_run.add_argument(
        "--items",
        help=(
            'the step\'s items as a JSON array of {"json": ...} envelopes, '
            "inline or @file (default: one empty item)"
        ),
    )
    app_run.add_argument(
        "--item",
        action="append",
        help="one item's payload as a JSON object, wrapped in an envelope for you; repeatable",
    )
    app_run.add_argument("--inputs", help="the step's inputs as a JSON object, inline or @file")
    app_run.add_argument(
        "--variables", help="the run's variables as a JSON object, inline or @file"
    )
    app_run.add_argument(
        "--site-packages",
        help=(
            "a directory holding this App's dependencies. A local run installs none — "
            "point this at a virtualenv's site-packages, or publish and let the build lock them"
        ),
    )
    app_run.add_argument(
        "--no-network",
        action="store_true",
        help="run with egress off. A local run is not bounded by the workspace's allowlist",
    )
    app_run.add_argument(
        "--timeout", type=float, help="seconds before the step is killed (default: the manifest's)"
    )

    app_versions = app_sub.add_parser("versions", help="list an App's published versions")
    app_versions.add_argument("app", help="app id")
    app_versions.add_argument("--context", help="CLI context to use (default: current)")
