"""Verified targets: normalizing, coverage, the lapse rule and both verifiers."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from tamtree_engine.targets.rules import (
    LAPSE_AFTER,
    TargetError,
    apply_check,
    covers,
    normalize_value,
    token_matches,
)
from tamtree_engine.targets.verify import (
    DnsVerifier,
    HttpVerifier,
    TargetVerifier,
    VerifyResult,
    verify_target,
)
from tamtree_plugin_sdk.http_client import PinnedEgressTransport

NOW = datetime(2026, 12, 23, tzinfo=UTC)
TOKEN = "tok-abc123"


# -- normalizing -------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("Example.COM", "example.com"),
        ("example.com.", "example.com"),
        ("bücher.example", "xn--bcher-kva.example"),
    ],
)
def test_domain_normalized(raw: str, stored: str) -> None:
    assert normalize_value("domain", raw) == stored


@pytest.mark.parametrize(
    "raw",
    ["https://example.com", "example.com/path", "localhost", "10.0.0.1", "a..b", "ex ample.com"],
)
def test_domain_refused(raw: str) -> None:
    with pytest.raises(TargetError):
        normalize_value("domain", raw)


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("HTTPS://Example.com", "https://example.com/"),
        ("https://example.com:443/app?x=1#top", "https://example.com/app"),
        ("http://example.com:8080/a", "http://example.com:8080/a"),
    ],
)
def test_url_normalized(raw: str, stored: str) -> None:
    assert normalize_value("url", raw) == stored


@pytest.mark.parametrize(
    "raw",
    ["ftp://example.com", "example.com", "https://user:pw@example.com/", "https://127.0.0.1/"],
)
def test_url_refused(raw: str) -> None:
    with pytest.raises(TargetError):
        normalize_value("url", raw)


# -- coverage ----------------------------------------------------------------


def test_domain_covers_itself_not_subdomains_by_default() -> None:
    assert covers("domain", "example.com", False, "example.com")
    assert covers("domain", "example.com", False, "https://example.com/login")
    assert not covers("domain", "example.com", False, "shop.example.com")
    assert not covers("domain", "example.com", False, "notexample.com")


def test_domain_with_subdomains() -> None:
    assert covers("domain", "example.com", True, "https://a.b.example.com/x")
    assert not covers("domain", "example.com", True, "example.com.evil.net")
    assert not covers("domain", "example.com", True, "badexample.com")


def test_url_covers_same_origin_under_its_path() -> None:
    base = "https://example.com/app"
    assert covers("url", base, False, "https://example.com/app")
    assert covers("url", base, False, "https://example.com/app/settings")
    assert not covers("url", base, False, "https://example.com/apple")
    assert not covers("url", base, False, "http://example.com/app")
    assert not covers("url", base, False, "https://example.com:8443/app")
    assert not covers("url", base, False, "example.com")


def test_unparseable_address_is_not_covered() -> None:
    assert not covers("domain", "example.com", True, "https://")


# -- the check outcome -------------------------------------------------------


def test_pass_verifies_and_clears_failures() -> None:
    out = apply_check("pending", 0, None, ok=True, error=None, now=NOW)
    assert (out.state, out.failures, out.verified_at, out.last_error) == ("verified", 0, NOW, None)


def test_pass_keeps_first_verified_at() -> None:
    earlier = NOW - timedelta(days=9)
    out = apply_check("verified", 1, earlier, ok=True, error=None, now=NOW)
    assert (out.state, out.failures, out.verified_at) == ("verified", 0, earlier)


def test_verified_lapses_after_two_failures_in_a_row() -> None:
    assert LAPSE_AFTER == 2
    first = apply_check("verified", 0, NOW, ok=False, error="gone", now=NOW)
    assert (first.state, first.failures, first.last_error) == ("verified", 1, "gone")
    second = apply_check(
        first.state, first.failures, first.verified_at, ok=False, error="gone", now=NOW
    )
    assert (second.state, second.failures) == ("lapsed", 2)


@pytest.mark.parametrize("state", ["pending", "lapsed"])
def test_failure_does_not_move_pending_or_lapsed(state: str) -> None:
    out = apply_check(state, 2, None, ok=False, error="nope", now=NOW)  # type: ignore[arg-type]
    assert (out.state, out.failures, out.last_error) == (state, 2, "nope")


def test_lapsed_verified_again_by_a_pass() -> None:
    out = apply_check("lapsed", 2, NOW - timedelta(days=30), ok=True, error=None, now=NOW)
    assert (out.state, out.failures, out.verified_at) == ("verified", 0, NOW)


@pytest.mark.parametrize(
    ("content", "ok"),
    [
        (TOKEN, True),
        (f"tamtree-verify={TOKEN}\n", True),
        (f'"tamtree-verify={TOKEN}"', True),
        ("v=spf1 -all\n" + TOKEN, True),
        (TOKEN + "x", False),
        ("tamtree-verify=", False),
        ("", False),
    ],
)
def test_token_matches(content: str, ok: bool) -> None:
    assert token_matches(content, TOKEN) is ok


# -- DNS ---------------------------------------------------------------------


def _resolver(records: dict[str, list[str]]):  # type: ignore[no-untyped-def]
    async def resolve(name: str) -> list[str]:
        if name not in records:
            raise LookupError(name)
        return records[name]

    return resolve


async def test_dns_finds_token_in_txt() -> None:
    verifier = DnsVerifier(_resolver({"example.com": ["v=spf1 -all", f"tamtree-verify={TOKEN}"]}))
    assert await verifier.verify("domain", "example.com", TOKEN) == VerifyResult(True)


async def test_dns_wrong_or_missing_record() -> None:
    wrong = DnsVerifier(_resolver({"example.com": ["tamtree-verify=other"]}))
    result = await wrong.verify("domain", "example.com", TOKEN)
    assert not result.ok and "None of the TXT records" in (result.error or "")
    missing = await DnsVerifier(_resolver({})).verify("domain", "example.com", TOKEN)
    assert not missing.ok and "no TXT records" in (missing.error or "")


async def test_dns_for_url_target_reads_its_host() -> None:
    verifier = DnsVerifier(_resolver({"app.example.com": [f"tamtree-verify={TOKEN}"]}))
    assert (await verifier.verify("url", "https://app.example.com/x", TOKEN)).ok


# -- HTTP --------------------------------------------------------------------


def _http(handler) -> HttpVerifier:  # type: ignore[no-untyped-def]
    return HttpVerifier(transport=httpx.MockTransport(handler))


async def test_http_fetches_well_known_on_the_host() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text=TOKEN + "\n")

    assert (await _http(handler).verify("domain", "example.com", TOKEN)).ok
    assert (await _http(handler).verify("url", "http://example.com:8080/app", TOKEN)).ok
    assert seen == [
        "https://example.com/.well-known/tamtree-verify.txt",
        "http://example.com:8080/.well-known/tamtree-verify.txt",
    ]


@pytest.mark.parametrize(
    ("response", "fragment"),
    [
        (httpx.Response(404), "answered 404"),
        (httpx.Response(302, headers={"location": "https://evil.test/"}), "redirects"),
        (httpx.Response(200, text="something else"), "does not contain"),
        (httpx.Response(200, text="x" * 5000), "larger than"),
    ],
)
async def test_http_failures(response: httpx.Response, fragment: str) -> None:
    result = await _http(lambda _: response).verify("domain", "example.com", TOKEN)
    assert not result.ok and fragment in (result.error or "")


async def test_http_refuses_private_hosts() -> None:
    verifier = HttpVerifier(transport=PinnedEgressTransport(block_private=True))
    # An IP literal needs no DNS, so this stays offline.
    result = await verifier.verify("url", "http://127.0.0.1/", TOKEN)
    assert not result.ok and "may not connect" in (result.error or "")


async def test_verify_target_turns_errors_into_failures() -> None:
    class Broken:
        method = "dns"

        async def verify(self, kind: str, value: str, token: str) -> VerifyResult:
            raise RuntimeError("boom")

    verifiers: dict[str, TargetVerifier] = {"dns": Broken()}  # type: ignore[dict-item]
    result = await verify_target(
        verifiers,  # type: ignore[arg-type]
        kind="domain",
        value="example.com",
        method="dns",
        token=TOKEN,
    )
    assert result == VerifyResult(False, "The check failed: RuntimeError.")
    unknown = await verify_target(
        {}, kind="domain", value="example.com", method="http", token=TOKEN
    )
    assert not unknown.ok
