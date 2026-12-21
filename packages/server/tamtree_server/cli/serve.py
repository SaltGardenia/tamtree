"""`tamtree api` and `tamtree webhook`: the uvicorn processes."""

import argparse
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass


def _run_api(host: str, port: int, reload: bool) -> None:
    _serve("tamtree_server.platform.app:app", host, port, reload)


def _run_webhook(host: str, port: int, reload: bool) -> None:
    _serve("tamtree_server.webhooks.app:webhook_app", host, port, reload)


#: Extra folders `--reload` watches, separated by `os.pathsep`. Development
#: only: an application extension checked out beside the core lives
#: outside the working directory, which is all uvicorn watches by default.
RELOAD_DIRS_ENV = "TAMTREE_RELOAD_DIRS"


def _reload_dirs(reload: bool, environ: dict[str, str] | None = None) -> list[str] | None:
    """The folders `--reload` watches: the working directory plus any named in
    `TAMTREE_RELOAD_DIRS`. `None` (uvicorn's default, the working directory)
    when reload is off or nothing extra is named."""
    env = os.environ if environ is None else environ
    extra = [d for d in env.get(RELOAD_DIRS_ENV, "").split(os.pathsep) if d.strip()]
    if not reload or not extra:
        return None
    return [os.getcwd(), *extra]


def _serve(app: str, host: str, port: int, reload: bool) -> None:
    """One HTTP role, believing `X-Forwarded-For` only from the configured
    proxies (`TAMTREE_FORWARDED_ALLOW_IPS`), so `request.client` is the caller
    rather than the proxy."""
    import uvicorn

    from tamtree_server.platform.settings import Settings

    uvicorn.run(
        app,
        host=host,
        port=port,
        reload=reload,
        reload_dirs=_reload_dirs(reload),
        proxy_headers=True,
        forwarded_allow_ips=Settings().forwarded_allow_ips,
    )


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree api` and `tamtree webhook`."""
    api = subparsers.add_parser("api", help="run the REST + SSE API")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8000)
    api.add_argument("--reload", action="store_true")

    webhook = subparsers.add_parser("webhook", help="run the thin webhook trigger ingress")
    webhook.add_argument("--host", default="127.0.0.1")
    webhook.add_argument("--port", type=int, default=8001)
    webhook.add_argument("--reload", action="store_true")
