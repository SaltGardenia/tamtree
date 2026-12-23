"""The two ways a workspace proves it controls a Target.

- **DNS:** a TXT record `tamtree-verify=<token>` on the domain itself.
- **HTTP:** the token in `/.well-known/tamtree-verify.txt` on the host.

`TargetVerifier` is internal for now: packs get a public entry-point group
only when one needs a third method. The HTTP check goes through the plugin
SDK's `PinnedEgressTransport`, so it obeys the same egress policy as every
other outbound call (private ranges refused in production, every request
dialled at the IP that was checked) and follows no redirect: the file must be
served by the host itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, Protocol
from urllib.parse import urlsplit

import httpx
from tamtree_plugin_sdk.http_client import EgressPolicyError, PinnedEgressTransport

from tamtree_engine.targets.rules import (
    TOKEN_PREFIX,
    WELL_KNOWN_PATH,
    TargetKind,
    TargetMethod,
    token_matches,
)

__all__ = [
    "DnsVerifier",
    "HttpVerifier",
    "TargetVerifier",
    "VerifyResult",
    "default_verifiers",
    "verify_target",
]

_TIMEOUT: Final = 10.0
_MAX_BODY: Final = 4096

#: `name -> TXT strings`; raises `LookupError` when the name has none.
TxtResolver = Callable[[str], Awaitable[list[str]]]


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    #: Why it failed, in words a member can act on. `None` when it passed.
    error: str | None = None


class TargetVerifier(Protocol):
    method: TargetMethod

    async def verify(self, kind: TargetKind, value: str, token: str) -> VerifyResult: ...


def _host_of(kind: TargetKind, value: str) -> str:
    return value if kind == "domain" else str(urlsplit(value).hostname)


async def _dnspython_txt(name: str) -> list[str]:
    import dns.asyncresolver
    import dns.exception
    import dns.resolver

    try:
        answer = await dns.asyncresolver.resolve(name, "TXT", lifetime=_TIMEOUT)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers) as error:
        raise LookupError(name) from error
    except dns.exception.Timeout as error:
        raise TimeoutError(name) from error
    return [b"".join(record.strings).decode("utf-8", "replace") for record in answer]


class DnsVerifier:
    method: TargetMethod = "dns"

    def __init__(self, resolve: TxtResolver | None = None) -> None:
        self._resolve = resolve or _dnspython_txt

    async def verify(self, kind: TargetKind, value: str, token: str) -> VerifyResult:
        host = _host_of(kind, value)
        try:
            records = await self._resolve(host)
        except LookupError:
            return VerifyResult(
                False, f"{host} has no TXT records yet. DNS changes can take a while to appear."
            )
        except TimeoutError:
            return VerifyResult(
                False, f"The DNS lookup for {host} timed out. Try again in a minute."
            )
        if any(token_matches(record, token) for record in records):
            return VerifyResult(True)
        return VerifyResult(
            False,
            f"None of the TXT records on {host} is {TOKEN_PREFIX}{token}. "
            "DNS changes can take a while to appear.",
        )


class HttpVerifier:
    method: TargetMethod = "http"

    def __init__(
        self,
        *,
        block_private: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._transport = transport or PinnedEgressTransport(block_private=block_private)

    def _url(self, kind: TargetKind, value: str) -> str:
        if kind == "domain":
            return f"https://{value}{WELL_KNOWN_PATH}"
        parts = urlsplit(value)
        return f"{parts.scheme}://{parts.netloc}{WELL_KNOWN_PATH}"

    async def verify(self, kind: TargetKind, value: str, token: str) -> VerifyResult:
        url = self._url(kind, value)
        try:
            async with (
                httpx.AsyncClient(
                    transport=self._transport, timeout=_TIMEOUT, follow_redirects=False
                ) as client,
                client.stream("GET", url) as response,
            ):
                if response.is_redirect:
                    return VerifyResult(
                        False,
                        f"{url} redirects elsewhere. Serve the file from this address itself.",
                    )
                if response.status_code != 200:
                    return VerifyResult(False, f"{url} answered {response.status_code}, not 200.")
                body = b""
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > _MAX_BODY:
                        return VerifyResult(
                            False, f"{url} is larger than a verification file should be."
                        )
        except EgressPolicyError as error:
            return VerifyResult(False, f"Tamtree may not connect to {url}: {error}")
        except httpx.HTTPError as error:
            return VerifyResult(False, f"Could not fetch {url}: {type(error).__name__}.")
        if token_matches(body.decode("utf-8", "replace"), token):
            return VerifyResult(True)
        return VerifyResult(False, f"{url} does not contain the verification token.")


def default_verifiers(*, block_private: bool) -> dict[TargetMethod, TargetVerifier]:
    return {"dns": DnsVerifier(), "http": HttpVerifier(block_private=block_private)}


async def verify_target(
    verifiers: dict[TargetMethod, TargetVerifier],
    *,
    kind: TargetKind,
    value: str,
    method: TargetMethod,
    token: str,
) -> VerifyResult:
    """Run one check. An unexpected error is a failed check with its type
    named, never an exception: a check that cannot run must not verify."""
    verifier = verifiers.get(method)
    if verifier is None:
        return VerifyResult(False, f"Unknown verification method {method!r}.")
    try:
        return await asyncio.wait_for(verifier.verify(kind, value, token), _TIMEOUT * 2)
    except TimeoutError:
        return VerifyResult(False, "The check took too long. Try again in a minute.")
    except Exception as error:
        return VerifyResult(False, f"The check failed: {type(error).__name__}.")
