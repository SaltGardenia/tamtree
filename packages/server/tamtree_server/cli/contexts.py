"""Named CLI contexts (``~/.tamtree/config.yaml``).

Like ``kubectl``/``gh``, the CLI keeps named **contexts** — each an instance URL,
an optional default workspace, and an API key. ``local`` is just another context;
the local Compose instance is not special-cased. Every remote-facing verb
(``push``/``pull``/``diff``/``run``/``validate``) takes ``--context``; ``tamtree use``
switches the default.

**Key storage.** A key never lands in the project directory and is never printed.
When an OS keyring is available it is stored there (service ``tamtree``, username =
context name) and the config file records only ``keyring: true``; otherwise it is
written inline into ``config.yaml`` with ``0600`` permissions. Set
``TAMTREE_CONTEXT_KEYRING=off`` to force the file path (the CI/test posture — the
real Keychain is never touched).

**Back-compat (append-only).** An earlier single-context ``config.json`` (written by
the old ``tamtree login``) is still honored when ``config.yaml`` has no matching
context, so existing logins keep working without a re-login.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

_SERVICE = "tamtree"
_KEYRING_OFF = {"0", "off", "false", "no"}
_ConfigData = dict[str, Any]


def config_dir() -> Path:
    """The directory holding ``config.yaml`` (and the legacy ``config.json``).
    Honors ``$TAMTREE_CONFIG_DIR`` so tests never touch a developer's real home."""
    root = os.environ.get("TAMTREE_CONFIG_DIR")
    return Path(root) if root else Path.home() / ".tamtree"


def _config_path() -> Path:
    return config_dir() / "config.yaml"


def _legacy_path() -> Path:
    return config_dir() / "config.json"


# -- OS keyring (optional, lazy) ------------------------------------------------


def _keyring() -> ModuleType | None:
    """Return the ``keyring`` module when a usable backend is present, else None.
    ``TAMTREE_CONTEXT_KEYRING=off`` forces None (file fallback) so tests and CI
    never write to the real OS keychain."""
    if os.environ.get("TAMTREE_CONTEXT_KEYRING", "").strip().lower() in _KEYRING_OFF:
        return None
    try:
        import keyring
        from keyring.backends.fail import Keyring as _FailKeyring

        backend = keyring.get_keyring()
    except Exception:
        return None
    return None if isinstance(backend, _FailKeyring) else keyring


def _keyring_set(name: str, key: str) -> bool:
    kr = _keyring()
    if kr is None:
        return False
    try:
        kr.set_password(_SERVICE, name, key)
    except Exception:
        return False
    return True


def _keyring_get(name: str) -> str | None:
    kr = _keyring()
    if kr is None:
        return None
    try:
        secret = kr.get_password(_SERVICE, name)
    except Exception:
        return None
    return None if secret is None else str(secret)


def _keyring_delete(name: str) -> None:
    kr = _keyring()
    if kr is None:
        return
    with contextlib.suppress(Exception):
        kr.delete_password(_SERVICE, name)


# -- store ----------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedContext:
    """A context resolved to what a request needs: the target URL, its API key,
    and the default workspace (may be None)."""

    name: str
    url: str
    api_key: str
    workspace: str | None = None


def _load() -> _ConfigData:
    path = _config_path()
    if not path.exists():
        return {}
    loaded = yaml.safe_load(path.read_text()) or {}
    if not isinstance(loaded, dict):
        raise SystemExit(f"{path} is not a valid context file")
    return loaded


def _save(data: _ConfigData) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    path.chmod(0o600)  # may hold an inline key when no keyring is available


def set_login(name: str, url: str, key: str, workspace: str | None = None) -> bool:
    """Create or update a context and make it current. Returns True if the key was
    stored in the OS keyring, False if it fell back to the (0600) config file."""
    data = _load()
    contexts = data.setdefault("contexts", {})
    entry = dict(contexts.get(name) or {})
    entry["url"] = url.rstrip("/")
    if workspace is not None:
        entry["workspace"] = workspace
    used_keyring = _keyring_set(name, key)
    if used_keyring:
        entry["keyring"] = True
        entry.pop("key", None)
    else:
        entry["key"] = key
        entry.pop("keyring", None)
    contexts[name] = entry
    data["current-context"] = name  # logging in switches to the context
    _save(data)
    return used_keyring


def use(name: str) -> None:
    """Set the current context (errors if it does not exist)."""
    data = _load()
    if name not in (data.get("contexts") or {}):
        raise SystemExit(f"unknown context {name!r} — run `tamtree login <url> --context {name}`")
    data["current-context"] = name
    _save(data)


def list_contexts() -> tuple[str | None, dict[str, _ConfigData]]:
    """(current-context name, {name: {url, workspace?}}) for `tamtree context ls`."""
    data = _load()
    return data.get("current-context"), dict(data.get("contexts") or {})


def _key_for(name: str, entry: _ConfigData) -> str:
    """The API key for a stored context: inline field, else the OS keyring."""
    if entry.get("key"):
        return str(entry["key"])
    if entry.get("keyring"):
        secret = _keyring_get(name)
        if not secret:
            raise SystemExit(
                f"context {name!r} keeps its key in the OS keyring, which isn't readable here"
                f" — re-run `tamtree login <url> --context {name}`"
            )
        return secret
    return ""


def _resolve_entry(name: str, entry: _ConfigData) -> ResolvedContext:
    url = str(entry.get("url") or "").rstrip("/")
    if not url:
        raise SystemExit(
            f"context {name!r} has no url — re-run `tamtree login <url> --context {name}`"
        )
    env = os.environ.get("TAMTREE_API_KEY")
    api_key = env or _key_for(name, entry)
    if not api_key:
        raise SystemExit(
            f"no API key for context {name!r} — run `tamtree login` or set $TAMTREE_API_KEY"
        )
    workspace = entry.get("workspace")
    return ResolvedContext(name=name, url=url, api_key=api_key, workspace=workspace)


def _legacy() -> ResolvedContext | None:
    """The earlier single-context ``config.json`` ({base_url, api_key}), synthesized
    into a context named ``default`` so existing logins keep working."""
    path = _legacy_path()
    if not path.exists():
        return None
    loaded = json.loads(path.read_text())
    url = str(loaded.get("base_url") or "").rstrip("/")
    if not url:
        return None
    env = os.environ.get("TAMTREE_API_KEY")
    api_key = env or str(loaded.get("api_key") or "")
    if not api_key:
        return None
    return ResolvedContext(name="default", url=url, api_key=api_key, workspace=None)


def resolve(name: str | None) -> ResolvedContext:
    """Resolve a context for a command:

    1. an explicit ``--context NAME`` (error if unknown);
    2. else the current context from ``config.yaml``;
    3. else the legacy ``config.json`` login (back-compat);
    4. else "not logged in".

    ``$TAMTREE_API_KEY`` overrides the resolved key throughout (CI / ad-hoc)."""
    data = _load()
    contexts = data.get("contexts") or {}
    if name is not None:
        if name not in contexts:
            raise SystemExit(
                f"unknown context {name!r} — run `tamtree login <url> --context {name}`"
            )
        return _resolve_entry(name, contexts[name])
    current = data.get("current-context")
    if current and current in contexts:
        return _resolve_entry(current, contexts[current])
    legacy = _legacy()
    if legacy is not None:
        return legacy
    raise SystemExit("not logged in — run `tamtree login <url>` first")


def delete_key(name: str) -> None:
    """Best-effort removal of a context's keyring entry (for uninstall/rotation)."""
    _keyring_delete(name)
