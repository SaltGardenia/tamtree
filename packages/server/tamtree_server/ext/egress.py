"""The operator's egress policy, for a URL a tenant supplies.

The check itself is `tamtree_plugin_sdk.http_client.check_egress_host`; these
answer the two settings it is called with, so an extension applies the same
policy as the core without reading the core's settings.
"""

from tamtree_server.platform.settings import Settings

__all__ = ["block_private", "https_required"]


def block_private() -> bool:
    """Whether private, loopback, link-local and metadata addresses are refused:
    the operator's `TAMTREE_EGRESS_BLOCK_PRIVATE`, by default on in production."""
    return Settings().egress_block_private_effective()


def https_required() -> bool:
    """Whether a tenant-supplied endpoint must be https: in production."""
    return Settings().env == "prod"
