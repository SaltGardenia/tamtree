"""(rule 3.6.1): nothing outside the policy modules decides
access from a role name or a key's scopes.

Every decision goes through `Authz` (`authz.can` / `authz.require`), which reads
grants, never `ctx.role`. This is a deliberately simple static scan, modelled
on `test_no_unscoped_tenant_mutation.py`: its job is to fail when a *new* role
or scope read appears, so its author either routes it through `Authz` or adds
it to `ALLOWED` below with a reason a reviewer can check.

Reading the role to **record** it (audit metadata, building `MeOut`) is not a
decision and is allow-listed. So is comparing a **target** member's role, which
is data about the target, not about the caller.
"""

import re
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2]

#: The only modules that may turn a role or scopes into a decision.
POLICY_MODULES: frozenset[str] = frozenset(
    {
        "server/tamtree_server/auth/permissions.py",
        "server/tamtree_server/auth/authz.py",
        "server/tamtree_server/auth/key_scopes.py",
    }
)

#: A read of the caller's role or scopes, or the deleted role-ladder helpers.
CALLER_READ = re.compile(
    r"\b(ctx|context)\.(role|scopes)\b|\bROLE_ORDER\b|\brole_at_least\b|\brequire_role\b"
    r"|_(ADMIN|EDITOR|OWNER)_ROLES\b"
)

#: Any `.role` compared with a member role name (`x.role == "owner"`,
#: `role in {"admin", ...}`). Step kinds (`node.role == "agent"`) never match.
ROLE_COMPARISON = re.compile(
    r"\brole\)?\s*(==|!=|\bnot in\b|\bin\b)\s*[(\[{]?\s*['\"](viewer|editor|admin|owner)['\"]"
)

#: (path under `packages/`, a regex the line must match, why it is not a decision).
ALLOWED: tuple[tuple[str, str, str], ...] = (
    (
        "server/tamtree_server/auth/session.py",
        r"policy, context\.workspace_id, .*context\.role",
        "feeds the role to the authorization policy (`resolve_grants`), which decides",
    ),
    (
        "server/tamtree_server/auth/session.py",
        r"role=ctx\.role or \"\"",
        "builds `MeOut.role` for display",
    ),
    (
        "server/tamtree_server/auth/session.py",
        r"role=context\.role or \"\"",
        "builds `MeOut.role` for display",
    ),
    (
        "server/tamtree_server/auth/account_api.py",
        r"role=ctx\.role or \"\"",
        "builds `MeOut.role` for display, and re-mints the caller's own session unchanged",
    ),
    (
        "server/tamtree_server/auth/mfa.py",
        r"role=ctx\.role or \"\"",
        "re-mints the caller's own session unchanged after the second factor turns on or off",
    ),
    ("server/tamtree_server/audit/writer.py", r"\"actor_role\": ctx\.role", "audit metadata"),
    ("server/tamtree_server/audit/sweep.py", r"\"role\": ctx\.role", "denial audit metadata"),
    (
        "server/tamtree_server/workspaces/api.py",
        r"metadata=\{\"role\": ctx\.role\}",
        "audit metadata",
    ),
    ("server/tamtree_server/workspaces/api.py", r"\"role\": ctx\.role,", "audit metadata"),
    (
        "server/tamtree_server/workspaces/api.py",
        r"str\(current\.role\) == \"owner\" and body\.role != \"owner\"",
        "the last-owner guard reads the *target* member's role (data, not a permission)",
    ),
    (
        "server/tamtree_server/workspaces/api.py",
        r"^if str\(current\.role\) == \"owner\":$",
        "the last-owner guard on removal reads the *target* member's role",
    ),
)


def _sources() -> list[Path]:
    return sorted(
        path
        for path in PACKAGES.glob("*/tamtree_*/**/*.py")
        if "/tests/" not in path.as_posix() and "/migrations/" not in path.as_posix()
    )


def _hits() -> list[tuple[str, int, str]]:
    hits: list[tuple[str, int, str]] = []
    for path in _sources():
        rel = path.relative_to(PACKAGES).as_posix()
        if rel in POLICY_MODULES:
            continue
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            code = line.split("#", 1)[0]
            if CALLER_READ.search(code) or ROLE_COMPARISON.search(code):
                hits.append((rel, number, line.strip()))
    return hits


def _allowed(rel: str, line: str) -> bool:
    return any(rel == path and re.search(pattern, line) for path, pattern, _ in ALLOWED)


def test_the_scan_sees_the_source_tree() -> None:
    rels = {path.relative_to(PACKAGES).as_posix() for path in _sources()}
    assert rels >= POLICY_MODULES
    assert "server/tamtree_server/flows/studio.py" in rels


def test_no_role_or_scope_decisions_outside_the_policy_modules() -> None:
    offending = [
        f"{rel}:{number}: {line}" for rel, number, line in _hits() if not _allowed(rel, line)
    ]
    assert not offending, (
        "Decide from permissions (`authz.can` / `authz.require`), not from the role or "
        "scopes; or, if this only records the role, add it to ALLOWED with a reason:\n"
        + "\n".join(offending)
    )


def test_every_allow_list_entry_is_still_used() -> None:
    hits = _hits()
    stale = [
        (path, pattern)
        for path, pattern, _ in ALLOWED
        if not any(rel == path and re.search(pattern, line) for rel, _, line in hits)
    ]
    assert not stale, f"Remove allow-list entries that match nothing: {stale}"
