"""Swallowed failures are counted, by a closed
set of sites, and each wired site uses a known name."""

import re
from pathlib import Path

import pytest
import tamtree_server
from prometheus_client import REGISTRY
from tamtree_server.platform.telemetry import SOFT_FAILURE_SITES, record_soft_failure

SERVER = Path(tamtree_server.__file__).parent


def _count(site: str) -> float:
    return REGISTRY.get_sample_value("tamtree_soft_failures_total", {"site": site}) or 0.0


def test_a_site_is_counted() -> None:
    before = _count("money.usage_ledger")
    record_soft_failure("money.usage_ledger")
    assert _count("money.usage_ledger") == before + 1


def test_an_unknown_site_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown soft-failure site"):
        record_soft_failure("made.up")


def test_every_call_names_a_known_site_and_every_site_is_used() -> None:
    used: set[str] = set()
    for path in SERVER.rglob("*.py"):
        for site in re.findall(r'record_soft_failure\("([^"]+)"\)', path.read_text()):
            assert site in SOFT_FAILURE_SITES, f"{path.name}: {site}"
            used.add(site)
    assert used == SOFT_FAILURE_SITES
