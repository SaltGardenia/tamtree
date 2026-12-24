"""The Toolbox contract's pure helpers (2.17.0)."""

import pytest
from tamtree_plugin_sdk.toolbox import AllowedHost, host_allowed, pinned_image_problem

DIGEST = "sha256:" + "a" * 64


@pytest.mark.parametrize(
    "image",
    [f"projectdiscovery/httpx@{DIGEST}", f"ghcr.io/acme/tool:v1@{DIGEST}", f"tool@{DIGEST}"],
)
def test_pinned_images_pass(image: str) -> None:
    assert pinned_image_problem(image) is None


@pytest.mark.parametrize(
    "image",
    [
        "projectdiscovery/httpx",
        "projectdiscovery/httpx:latest",
        "projectdiscovery/httpx@sha256:abc",
        f"Projectdiscovery/httpx@{DIGEST}",
        f"httpx@{DIGEST} --privileged",
        "",
    ],
)
def test_unpinned_images_are_refused(image: str) -> None:
    assert pinned_image_problem(image) is not None


RULES = [
    AllowedHost(host="example.com", include_subdomains=True),
    AllowedHost(host="app.test.org", ports=(80, 443, 8443)),
]


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("example.com", 443, True),
        ("EXAMPLE.com.", 80, True),
        ("api.example.com", 443, True),
        ("deep.api.example.com", None, True),
        ("badexample.com", 443, False),
        ("example.com.evil.net", 443, False),
        ("example.com", 22, False),
        ("app.test.org", 8443, True),
        ("app.test.org", 8080, False),
        ("sub.app.test.org", 443, False),
        ("93.184.216.34", 443, False),
        ("[::1]", 443, False),
        ("", 443, False),
    ],
)
def test_host_allowed(host: str, port: int | None, expected: bool) -> None:
    assert host_allowed(host, RULES, port) is expected
