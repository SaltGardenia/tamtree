"""Object-store composition: `TAMTREE_OBJECT_STORE` → an engine
`ObjectStore`.

- `file://<path>` — the single-node dev/Compose backend (relative paths resolve
  against the working directory). Restricted to single-node: the API
  and every worker must share the volume, so it is **refused in a multi-node
  deployment** (`TAMTREE_MULTI_NODE=true`, the Helm/`scale` shape).
- `s3://<bucket>[/<prefix>]` — the production/multi-node backend, any
  S3-compatible endpoint (AWS S3, GCS, R2, MinIO) via `TAMTREE_S3_ENDPOINT_URL`.

The two are interchangeable behind the engine `ObjectStore` protocol, so no
caller changes when an operator switches backends.
"""

from pathlib import Path

from tamtree_engine import FileObjectStore, ObjectStore

__all__ = ["build_object_store"]


def build_object_store(
    url: str,
    *,
    multi_node: bool = False,
    s3_endpoint_url: str = "",
    s3_region: str = "",
) -> ObjectStore:
    if url.startswith("file://"):
        if multi_node:
            # A shared local filesystem cannot back more than one
            # node. Refuse at boot rather than corrupt runs by having pods read
            # each other's absent files — the multi-node path needs S3.
            raise ValueError(
                f"file:// object store {url!r} cannot be used in a multi-node deployment "
                "(TAMTREE_MULTI_NODE=true): configure an S3-compatible "
                "TAMTREE_OBJECT_STORE=s3://<bucket>[/<prefix>]"
            )
        return FileObjectStore(Path(url.removeprefix("file://")))
    if url.startswith("s3://"):
        from tamtree_server.platform.s3store import S3ObjectStore

        return S3ObjectStore.from_url(url, endpoint_url=s3_endpoint_url, region=s3_region)
    raise ValueError(
        f"unsupported object store URL {url!r} (expected file://<path> or s3://<bucket>[/<prefix>])"
    )
