"""A knowledge base can read an existing collection (knowledge indexing
Phase 6, ADR D3 attached collections).

`mode` is `managed` (every knowledge base so far: Tamtree makes, writes and
rebuilds its collection) or `attached` (it reads a collection someone else
made, through a field mapping, and never writes to it). `attached` holds that
collection's name and the mapping: `collection`, `vector`, `text_field`,
`id_field`, `title_field`, `uri_field`, `metadata_fields`. It is null unless
the base is attached.

Additive, with a default every existing row already satisfies; the previous
release never reads either column.
"""

from alembic import op

revision = "1796500000"
down_revision = "1796400000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE knowledge_bases"
        " ADD COLUMN mode text NOT NULL DEFAULT 'managed'"
        " CONSTRAINT knowledge_bases_mode_check CHECK (mode IN ('managed', 'attached'))"
    )
    op.execute("ALTER TABLE knowledge_bases ADD COLUMN attached jsonb")
    # An attached base names its collection; a managed one has none to name.
    op.execute(
        "ALTER TABLE knowledge_bases ADD CONSTRAINT knowledge_bases_attached_shape_check"
        " CHECK ((mode = 'attached') = (attached IS NOT NULL))"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE knowledge_bases DROP CONSTRAINT IF EXISTS knowledge_bases_attached_shape_check"
    )
    op.execute("ALTER TABLE knowledge_bases DROP COLUMN IF EXISTS attached")
    op.execute("ALTER TABLE knowledge_bases DROP COLUMN IF EXISTS mode")
