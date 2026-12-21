"""Workspace egress policy for Code nodes.

 lets a Code node declare `network: off | allowlist(hosts) | full`. That is
the *author's* choice; this module is the workspace bound it has to fit inside,
so `full` is something an admin grants rather than something a flow author helps
themselves to.

Two rules, both deliberately narrow:

- `full` requires `allow_full` on the workspace policy.
- Every host on a node's allowlist must be covered by `allowed_hosts` (exact
  match or a subdomain of a listed suffix).

**No policy row means unrestricted.** Introducing the bound must not break
workflows that already run; a workspace that wants it sets it. `off` is never
checked — refusing to reach anything needs no permission.
"""

from __future__ import annotations

from typing import NamedTuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

__all__ = ["EgressPolicy", "PolicyViolation", "check_egress", "load_policy"]


class PolicyViolation(Exception):
    """The node asked for egress the workspace policy does not permit. Carries a
    message written for the person editing the flow, not the operator."""


class EgressPolicy(NamedTuple):
    allowed_hosts: tuple[str, ...]
    allow_full: bool

    @property
    def restricts_hosts(self) -> bool:
        return bool(self.allowed_hosts)


#: What a workspace gets before anyone sets a policy: the earlier behaviour.
UNRESTRICTED = EgressPolicy(allowed_hosts=(), allow_full=True)


async def load_policy(conn: AsyncConnection) -> EgressPolicy:
    """Read this workspace's policy. The connection is already workspace-scoped
    (`app.workspace_id` is set by the caller's `_tx`), so RLS — not a WHERE
    clause we could forget — is what keeps another tenant's policy invisible."""
    row = (
        await conn.execute(text("SELECT allowed_hosts, allow_full FROM code_egress_policies"))
    ).first()
    if row is None:
        return UNRESTRICTED
    return EgressPolicy(
        allowed_hosts=tuple(h.strip().lower() for h in (row.allowed_hosts or []) if h.strip()),
        allow_full=bool(row.allow_full),
    )


def _covered(host: str, allowed: tuple[str, ...]) -> bool:
    # Suffix match, same shape as the runtime's own allowlist check, so a host
    # the policy permits is a host the sandbox will actually let through.
    return any(host == entry or host.endswith("." + entry) for entry in allowed)


def check_egress(policy: EgressPolicy, network: str, hosts: list[str]) -> None:
    """Raise `PolicyViolation` if this node's egress exceeds the workspace bound."""
    if network == "off":
        return
    if network == "full":
        if not policy.allow_full:
            raise PolicyViolation(
                "This workspace does not allow full internet access from code steps. "
                "Choose 'Only these websites' and list the ones you need."
            )
        return
    if network == "allowlist":
        if not hosts:
            raise PolicyViolation(
                "Add at least one website, or switch this step to 'No internet access'."
            )
        if not policy.restricts_hosts:
            return
        blocked = [host for host in hosts if not _covered(host, policy.allowed_hosts)]
        if blocked:
            permitted = ", ".join(policy.allowed_hosts)
            raise PolicyViolation(
                f"This workspace does not allow code steps to reach {', '.join(blocked)}. "
                f"Allowed: {permitted}."
            )
        return
    raise PolicyViolation(f"unknown internet access setting {network!r}")
