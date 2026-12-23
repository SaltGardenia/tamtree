"""Who stopped a run: `runs.stopped_by`.

A cancelled run said why only when the engine stopped it (`runs.error`
carries `budget_exceeded` or `superseded`); a person pressing Stop, or an API
key calling `POST /v1/runs/{id}/cancel`, left nothing on the run. The audit
log named them, but the run detail could not.

`stopped_by` is the principal that asked (`user:<id>`, the API key's
principal), or `budget` / `system` for the engine's own stops. Null on every
run that was not stopped, and on runs from before this.

Additive and nullable: the previous release never reads it. The cancel route
writes it as the API role, which holds only column grants on `runs`, so it
gets UPDATE on this one column (as `end_user_id` did, `1789900000`). The
worker's role already holds UPDATE on the whole table (`0002`).
"""

from alembic import op

revision = "1796300000"
down_revision = "1796200000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE runs ADD COLUMN stopped_by text"
        " CHECK (char_length(stopped_by) BETWEEN 1 AND 200)"
    )
    op.execute("GRANT UPDATE (stopped_by) ON runs TO tamtree_app")


def downgrade() -> None:
    op.execute("REVOKE UPDATE (stopped_by) ON runs FROM tamtree_app")
    op.execute("ALTER TABLE runs DROP COLUMN IF EXISTS stopped_by")
