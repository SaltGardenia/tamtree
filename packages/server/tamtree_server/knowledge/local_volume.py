"""Registration for the `local_volume` knowledge source.

The source itself is in `tamtree_nodes.local_volume` — a mounted filesystem is
core, vendor-free capability. What lives here is the half that needs
`Settings`: reading `TAMTREE_KB_VOLUME_ROOTS`, resolving it, and registering the
source **only if a usable root survives**.

That conditional registration is the entire "hidden when unset" mechanism. With
no roots the source is absent from `GET /api/extensions?family=knowledge_sources`,
so the add-document form never offers it and an ingest of such a document fails
with "no knowledge source for kind" — one mechanism for which sources exist,
rather than a capability flag that has to agree with the registry.

Registered through `tamtree.plugins` like the pgvector adapter and the envelope
credential provider, and for the same reason: an entry point pointing straight at
the class would be loaded unconditionally with no arguments, and there would be
nowhere to inject the roots or to decline.
"""

import logging

from tamtree_plugin_sdk import PluginRegistrar
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES

from tamtree_server.platform.settings import Settings

__all__ = ["register"]

logger = logging.getLogger(__name__)


def register(registry: PluginRegistrar) -> None:
    """Register `local_volume`, or nothing at all.

    `Settings()` is constructed here rather than handed in because `register`
    takes only the registry and this is a pure environment read — there is
    no boot-time state to thread, unlike the engine the pgvector adapters need.

    The environment read comes *before* the `tamtree_nodes` import, and that
    order is load-bearing: this module is an entry point, so plugin discovery
    imports it on every boot, including the kernel-only one where the
    plugin package is not installed. Unset roots must cost nothing there — and
    an operator who *did* ask for volume roots on a kernel-only install gets the
    ImportError they have earned, rather than a source that silently vanishes.
    """
    configured = Settings().kb_volume_roots.strip()
    if not configured:
        return
    from tamtree_nodes.local_volume import LocalVolumeKnowledgeSource, parse_volume_roots

    roots = parse_volume_roots(configured)
    if not roots:
        return
    logger.info(
        "local_volume knowledge source enabled for %d root(s): %s",
        len(roots),
        ", ".join(str(root) for root in roots),
    )
    registry.register(
        GROUP_KNOWLEDGE_SOURCES,
        LocalVolumeKnowledgeSource.name,
        LocalVolumeKnowledgeSource(roots=roots),
    )
