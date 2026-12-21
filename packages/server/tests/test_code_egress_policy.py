"""Completion: the workspace egress policy bounds what a Code node may ask
for.

The per-node level is the *author's* choice; these tests are about the bound an
admin sets around it. Pure-function tests here; the endpoint and save-path wiring
are covered in `test_studio_code.py`.
"""

import pytest
from tamtree_server.code.egress import (
    UNRESTRICTED,
    EgressPolicy,
    PolicyViolation,
    check_egress,
)

pytestmark = pytest.mark.code_security

OPEN_HOSTS = EgressPolicy(allowed_hosts=("example.com", "api.partner.io"), allow_full=False)


def test_off_needs_no_permission() -> None:
    # Refusing to reach anything is never something to authorise.
    check_egress(EgressPolicy(allowed_hosts=("nothing.example",), allow_full=False), "off", [])


def test_no_policy_row_leaves_behaviour_unchanged() -> None:
    # Introducing the table must not break flows that already run, so an absent
    # policy is unrestricted rather than deny-all.
    check_egress(UNRESTRICTED, "full", [])
    check_egress(UNRESTRICTED, "allowlist", ["anything.example"])


def test_full_is_refused_when_the_workspace_forbids_it() -> None:
    with pytest.raises(PolicyViolation, match="does not allow full internet access"):
        check_egress(OPEN_HOSTS, "full", [])


def test_full_is_allowed_when_the_workspace_permits_it() -> None:
    check_egress(EgressPolicy(allowed_hosts=("example.com",), allow_full=True), "full", [])


def test_listed_hosts_within_the_policy_are_allowed() -> None:
    check_egress(OPEN_HOSTS, "allowlist", ["example.com", "api.partner.io"])


def test_subdomains_of_a_permitted_host_are_allowed() -> None:
    # Same suffix rule the runtime applies, so a host the policy permits is a
    # host the sandbox will actually let through.
    check_egress(OPEN_HOSTS, "allowlist", ["eu.api.partner.io"])


def test_a_host_outside_the_policy_is_refused_and_named() -> None:
    with pytest.raises(PolicyViolation) as excinfo:
        check_egress(OPEN_HOSTS, "allowlist", ["example.com", "evil.test"])
    message = str(excinfo.value)
    assert "evil.test" in message  # says which one, not just "denied"
    assert "example.com" in message  # and what is allowed instead


def test_a_lookalike_suffix_does_not_slip_through() -> None:
    # "notexample.com" ends with "example.com" as a *string*; the check is on
    # label boundaries, not string suffixes.
    with pytest.raises(PolicyViolation):
        check_egress(OPEN_HOSTS, "allowlist", ["notexample.com"])


def test_an_empty_allowlist_is_refused_as_a_mistake() -> None:
    # Selecting "only these websites" and listing none is almost certainly an
    # unfinished edit, not an intent to deny everything.
    with pytest.raises(PolicyViolation, match="Add at least one website"):
        check_egress(UNRESTRICTED, "allowlist", [])


def test_an_unknown_level_is_refused() -> None:
    with pytest.raises(PolicyViolation, match="unknown internet access setting"):
        check_egress(UNRESTRICTED, "sometimes", [])
