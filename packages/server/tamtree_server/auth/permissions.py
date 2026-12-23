"""The permission catalogue: one vocabulary for roles and API-key scopes.

Every access decision is about a permission named here.
The four fixed roles are sets of these names; an API key's scopes are a subset
of them (the ones marked `v1_scope`). Nothing else decides access: a role name
is data, and the catalogue is the vocabulary (see `authz.py` for how a grant is
evaluated).

Each permission has a **kind** (ruling of the authz-framework plan):

- `workspace`: held on the whole workspace or not at all. Every write to a
  shared resource (agents, credentials, settings, …) is this kind.
- `project`: may also be held on one project only, through a grant the
  enterprise policy supplies. A project grant confers only project-kind names.

The default role table reproduces the role ladder this replaced exactly; the
golden snapshot (`tests/fixtures/authz_snapshot.json`) and
`test_authz_snapshot.py` prove it.

**Extension.** `register_permissions` adds names (and, optionally, gives them
to the fixed roles from a minimum role upward, so the four sets stay nested).
A name it marks `v1_scope` is also an API-key scope, for the extension's own
API routes; `api_scopes()` lists the core's and the extension's together, and
`CORE_API_SCOPES` the core's alone. It raises once `freeze()` has run, which
`create_app` does. Any in-process code can import this module, so the freeze,
not the import path, is the guard.
"""

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal

__all__ = [
    "ANY_MEMBER",
    "CATALOGUE",
    "CORE_API_SCOPES",
    "FIXED_ROLES",
    "IMPLIED",
    "ROLE_PERMISSIONS",
    "Catalogue",
    "CatalogueFrozenError",
    "Permission",
    "PermissionKind",
    "api_scopes",
    "expand",
    "freeze",
    "is_frozen",
    "register_permissions",
]

PermissionKind = Literal["workspace", "project"]

#: The fixed roles, lowest first. `none` (no permissions) is not on the ladder.
FIXED_ROLES: Final = ("viewer", "editor", "admin", "owner")

#: Route-table sentinel: any member of the workspace, including role `none`.
#: Not a permission and never grantable.
ANY_MEMBER: Final = "*member"


@dataclass(frozen=True)
class Permission:
    name: str  # "verb:resource"
    kind: PermissionKind
    area: str  # grouping for a role editor
    description: str  # one plain sentence
    v1_scope: bool = False  # offered as an API-key scope


class CatalogueFrozenError(RuntimeError):
    """`register_permissions` after `freeze()`."""


def _core(
    name: str, kind: PermissionKind, area: str, min_role: str, description: str, *, v1: bool = False
) -> tuple[Permission, str]:
    return Permission(name, kind, area, description, v1), min_role


# (permission, lowest fixed role that holds it). The first 14 are the `/v1`
# API-key scopes, in the order `V1_SCOPES` has always listed them: the OpenAPI
# document and the key-minting screen show that order, and `/v1` is
# append-only. `admin` is the key wildcard ("everything my creator
# holds", `authz.key_grants`); as a permission it is held by admin and owner,
# which keeps the mint-time ceiling where it was.
_CORE: tuple[tuple[Permission, str], ...] = (
    # -- the /v1 scopes ---------------------------------------------------------
    _core(
        "run:flow",
        "project",
        "Runs",
        "editor",
        "Start, test, cancel and answer runs and conversations.",
        v1=True,
    ),
    _core(
        "read:runs",
        "project",
        "Runs",
        "viewer",
        "See runs, traces, conversations, feedback and eval results.",
        v1=True,
    ),
    _core(
        "write:flows",
        "project",
        "Flows",
        "editor",
        "Publish, activate, roll back, move and delete flows; manage gates, widgets and callbacks.",
        v1=True,
    ),
    _core(
        "read:usage",
        "workspace",
        "Insights",
        "viewer",
        "See spend, usage and activity rollups across the workspace.",
        v1=True,
    ),
    _core("read:assets", "project", "Assets", "viewer", "See and download assets.", v1=True),
    _core("read:apps", "workspace", "Apps", "viewer", "See apps and their versions.", v1=True),
    _core("publish:app", "workspace", "Apps", "editor", "Publish and sync app versions.", v1=True),
    _core(
        "read:workspace",
        "project",
        "Content",
        "viewer",
        "See flows, agents, skills, knowledge, models, settings and the catalogue.",
        v1=True,
    ),
    _core(
        "draft:flows",
        "project",
        "Flows",
        "editor",
        "Create and edit flow drafts, use step assistants, restore draft history.",
        v1=True,
    ),
    _core(
        "write:skills",
        "workspace",
        "Content",
        "editor",
        "Create, edit, import and restore skills.",
        v1=True,
    ),
    _core(
        "write:credentials",
        "workspace",
        "Content",
        "editor",
        "Create, set up, test and delete credentials, never reading a secret.",
        v1=True,
    ),
    _core(
        "write:settings",
        "workspace",
        "Administration",
        "admin",
        "Configure the workspace: models, budgets, plugins, runtimes, observability, retention.",
        v1=True,
    ),
    _core(
        "manage:keys",
        "workspace",
        "Administration",
        "admin",
        "Mint, list and revoke API keys.",
        v1=True,
    ),
    _core(
        "admin",
        "workspace",
        "Administration",
        "admin",
        "On an API key: everything the key's creator holds.",
        v1=True,
    ),
    # -- content ------------------------------------------------------------------
    _core(
        "write:assets", "project", "Assets", "editor", "Upload, edit, delete and restore assets."
    ),
    _core(
        "write:agents",
        "workspace",
        "Content",
        "editor",
        "Create, edit and delete agents and personas.",
    ),
    _core(
        "write:knowledge",
        "workspace",
        "Content",
        "editor",
        "Create and maintain knowledge bases, documents and vector-store connections.",
    ),
    _core(
        "write:evals",
        "workspace",
        "Quality",
        "editor",
        "Create and edit eval suites and cases; turn guardrail events into cases.",
    ),
    _core(
        "write:templates",
        "workspace",
        "Content",
        "editor",
        "Import templates, and publish to or unpublish from the workspace catalogue.",
    ),
    _core(
        "manage:templates",
        "workspace",
        "Content",
        "admin",
        "Unpublish anyone's template and configure the community registry.",
    ),
    _core(
        "organize:workspace",
        "workspace",
        "Content",
        "editor",
        "Create, rename and delete projects and tags.",
    ),
    _core(
        "override:edit-lock",
        "project",
        "Flows",
        "admin",
        "Take over a flow someone else is editing.",
    ),
    # -- governance ---------------------------------------------------------------
    _core(
        "write:tools",
        "workspace",
        "Governance",
        "admin",
        "Change tool safety flags, and add, approve and sync MCP servers.",
    ),
    _core(
        "write:policies",
        "workspace",
        "Governance",
        "editor",
        "Write advisory policies and generate guardrail summaries.",
    ),
    _core(
        "enforce:policies",
        "workspace",
        "Governance",
        "admin",
        "Create, change or delete mandatory policies.",
    ),
    _core(
        "write:guardrails",
        "workspace",
        "Governance",
        "admin",
        "Configure guardrail detectors, drift detection and the judge.",
    ),
    _core(
        "write:targets",
        "workspace",
        "Governance",
        "admin",
        "Add, verify and remove the domains and URLs this workspace may scan.",
    ),
    _core("read:audit", "workspace", "Governance", "admin", "Read the audit log."),
    _core("erase:data", "workspace", "Governance", "admin", "Erase an end user's data."),
    # -- end users ----------------------------------------------------------------
    _core(
        "read:end-users",
        "workspace",
        "End users",
        "viewer",
        "See end users and what agents remember about them.",
    ),
    _core(
        "manage:end-users",
        "workspace",
        "End users",
        "editor",
        "Create and merge end users; edit and delete memories.",
    ),
    # -- administration -----------------------------------------------------------
    _core(
        "manage:members",
        "workspace",
        "Administration",
        "admin",
        "Invite, add, change and remove members below admin.",
    ),
    _core(
        "grant:admin",
        "workspace",
        "Administration",
        "owner",
        "Grant, change or remove the admin and owner roles.",
    ),
    _core("delete:workspace", "workspace", "Administration", "owner", "Delete the workspace."),
    _core(
        "declare:plugins",
        "workspace",
        "Administration",
        "owner",
        "Declare the plugin set the instance runs.",
    ),
)

#: Scopes that carry others. `write:flows` predates the split into reading,
#: drafting and publishing, and its routes (list, get, save) moved to the
#: narrower scopes; implying them keeps every existing key and CI job working.
#: Moved unchanged from `key_scopes.IMPLIED_SCOPES`.
IMPLIED: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "write:flows": ("draft:flows", "read:workspace"),
        "draft:flows": ("read:workspace",),
        "write:skills": ("read:workspace",),
        "write:credentials": ("read:workspace",),
        "write:settings": ("read:workspace",),
    }
)


def expand(names: Iterable[str]) -> list[str]:
    """`names` plus everything they imply, first occurrence order kept."""
    out: list[str] = []
    pending = list(names)
    while pending:
        name = pending.pop(0)
        if name in out:
            continue
        out.append(name)
        pending.extend(IMPLIED.get(name, ()))
    return out


class Catalogue:
    """The permission names and the fixed-role table, closed by `freeze()`.

    One process-wide instance backs the module-level `CATALOGUE`,
    `ROLE_PERMISSIONS` and functions; tests build their own."""

    def __init__(self, core: Iterable[tuple[Permission, str]] = _CORE) -> None:
        self._perms: dict[str, Permission] = {}
        self._roles: dict[str, set[str]] = {role: set() for role in (*FIXED_ROLES, "none")}
        self._role_views: dict[str, frozenset[str]] = {}
        self._frozen = False
        self._add(core)
        self.permissions: Mapping[str, Permission] = MappingProxyType(self._perms)
        self.roles: Mapping[str, frozenset[str]] = MappingProxyType(self._role_views)

    @property
    def frozen(self) -> bool:
        return self._frozen

    def freeze(self) -> None:
        """Close the catalogue. Idempotent."""
        self._frozen = True

    def register(self, perms: Iterable[Permission], *, min_role: str | None = None) -> None:
        """Add permissions. With `min_role`, every fixed role from it upward
        holds them; without, only a custom role can (enterprise). Raises after
        `freeze()` and on a duplicate name. A `v1_scope` permission is an
        API-key scope for the extension's own API routes (mounted under
        `/v1/x/{name}`); the core's scopes stay the ones it was built with
        (`CORE_API_SCOPES`)."""
        if self._frozen:
            raise CatalogueFrozenError("the permission catalogue is frozen")
        perms = list(perms)
        if min_role is not None and min_role not in FIXED_ROLES:
            raise ValueError(f"unknown fixed role {min_role!r}")
        self._add((perm, min_role) for perm in perms)

    def _withdraw(self, names: Iterable[str]) -> None:
        """Remove names (tests swapping the installed extension only)."""
        for name in names:
            self._perms.pop(name, None)
            for held in self._roles.values():
                held.discard(name)
        for role, names_held in self._roles.items():
            self._role_views[role] = frozenset(names_held)

    def _add(self, rows: Iterable[tuple[Permission, str | None]]) -> None:
        rows = list(rows)
        names = [perm.name for perm, _ in rows]
        clash = sorted({n for n in names if n in self._perms or names.count(n) > 1})
        if clash:
            raise ValueError(f"duplicate permission names: {clash}")
        for perm, min_role in rows:
            if perm.name == ANY_MEMBER or (":" not in perm.name and perm.name != "admin"):
                raise ValueError(f"{perm.name!r} is not a 'verb:resource' permission name")
            if perm.kind not in ("workspace", "project"):
                raise ValueError(f"{perm.name!r}: unknown kind {perm.kind!r}")
            self._perms[perm.name] = perm
            if min_role is not None:
                for role in FIXED_ROLES[FIXED_ROLES.index(min_role) :]:
                    self._roles[role].add(perm.name)
        for role, names_held in self._roles.items():
            self._role_views[role] = frozenset(names_held)


_DEFAULT = Catalogue()

#: Every permission, by name. A live read-only view: names registered before
#: `freeze()` appear in it.
CATALOGUE: Mapping[str, Permission] = _DEFAULT.permissions

#: The fixed roles' permission sets, plus `none` (empty). A live read-only view.
ROLE_PERMISSIONS: Mapping[str, frozenset[str]] = _DEFAULT.roles


def api_scopes() -> tuple[str, ...]:
    """Every API-key scope in the process catalogue, now: the core's in their
    fixed order, then any an application extension registered."""
    return tuple(name for name, perm in CATALOGUE.items() if perm.v1_scope)


#: The core's own API-key scopes, read before any extension can register.
CORE_API_SCOPES: Final = api_scopes()


def register_permissions(perms: Iterable[Permission], *, min_role: str | None = None) -> None:
    """Add permissions to the process catalogue (see `Catalogue.register`)."""
    _DEFAULT.register(perms, min_role=min_role)


def freeze() -> None:
    """Close the process catalogue; `create_app` calls this."""
    _DEFAULT.freeze()


def is_frozen() -> bool:
    """Whether `freeze()` has run: extension registration is closed."""
    return _DEFAULT.frozen


def _withdraw_permissions(names: Iterable[str]) -> None:
    """Tests only: remove an extension's names (`authz._swap_extension_authorization`)."""
    _DEFAULT._withdraw(names)


@contextmanager
def _unfrozen() -> Iterator[None]:
    """Tests only: reopen the process catalogue for the length of a block."""
    was = _DEFAULT._frozen
    _DEFAULT._frozen = False
    try:
        yield
    finally:
        _DEFAULT._frozen = was
