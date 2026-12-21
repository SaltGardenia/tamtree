"""The audit log, written inside the caller's transaction.

`record_audit(conn, ctx, action=..., target_type=..., target_id=...)` writes one
row. An extension audits every mutation an owner should be able to find later,
with a dotted verb under its own prefix (`observability.connector.create`).
"""

from tamtree_server.audit.writer import record_audit

__all__ = ["record_audit"]
