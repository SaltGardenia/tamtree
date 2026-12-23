"""capability packs B2: verified targets.

A Target is a domain or URL a workspace has proved it controls, by a DNS TXT
record or a file under `/.well-known/`. Steps that probe or scan a host act
only on one a `verified` Target covers. The daily re-check (engine role)
lapses a Target after two failures in a row.

`value` is stored normalized (lowercase ASCII host; a URL without query or
fragment), so `(workspace_id, kind, value)` is unique. `include_subdomains`
is allowed only with DNS verification: a file on one host proves nothing
about its siblings. `intrusive` (off by default, changed by admins, audited)
and `pacing` are read by the steps that scan; nothing else uses them yet.

RLS template. The app role manages Targets; the engine role reads them and
may update only the columns a check writes.
"""

from alembic import op

revision = "1796400000"
down_revision = "1796300000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE targets (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
          kind text NOT NULL CHECK (kind IN ('domain', 'url')),
          value text NOT NULL CHECK (length(value) BETWEEN 1 AND 2048),
          include_subdomains boolean NOT NULL DEFAULT false,
          method text NOT NULL CHECK (method IN ('dns', 'http')),
          token text NOT NULL,
          state text NOT NULL DEFAULT 'pending'
            CHECK (state IN ('pending', 'verified', 'lapsed')),
          failures integer NOT NULL DEFAULT 0 CHECK (failures >= 0),
          last_error text,
          verified_at timestamptz,
          last_checked_at timestamptz,
          intrusive boolean NOT NULL DEFAULT false,
          pacing text NOT NULL DEFAULT 'gentle' CHECK (pacing IN ('gentle', 'standard')),
          created_by uuid REFERENCES users(id) ON DELETE SET NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (workspace_id, kind, value),
          CHECK (NOT include_subdomains OR (kind = 'domain' AND method = 'dns'))
        )
        """
    )
    # RLS template (tenant_isolation on workspace_id, ENABLE + FORCE).
    op.execute("ALTER TABLE targets ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE targets FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON targets USING "
        "(workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::uuid)"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON targets TO tamtree_app")
    op.execute("GRANT SELECT ON targets TO tamtree_engine")
    op.execute(
        "GRANT UPDATE (state, failures, last_error, verified_at, last_checked_at, updated_at)"
        " ON targets TO tamtree_engine"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS targets")
