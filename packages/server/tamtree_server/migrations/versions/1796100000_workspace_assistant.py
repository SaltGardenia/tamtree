"""Workspace Assistant: Ask's main agent, and its topic sessions.

`assistants` is one main agent per (workspace, user, scope). It runs as a crew
flow of its own (`flow_id`), generated from this row: the lead's instructions,
and the agents and flow tools it may hand work to. `scope` is `user` today;
`team` is reserved for an assistant a whole team shares, so adding one later
needs no rename. `agent_ids` / `tool_ids` NULL means "everything published
that the user may use", resolved on every message, so a newly published agent
shows up without an edit.

`flows.owner_kind = 'assistant'` marks those generated flows, so the Workflows
list, search and Git sync leave them out. Set at insert only; no app-role
UPDATE grant is needed.

`assistant_sessions` is one topic: a conversation on the assistant's flow, with
a title and, once closed, a summary.

Additive: the previous release never reads any of it.
"""

from alembic import op

revision = "1796100000"
down_revision = "1796000000"
branch_labels = None
depends_on = None


def _rls(table: str) -> None:
    # RLS template (tenant_isolation on workspace_id, ENABLE + FORCE).
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} USING "
        "(workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::uuid)"
    )
    # Studio runs as `tamtree_engine`; the app role as the other runtimes do.
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO tamtree_app, tamtree_engine")


def upgrade() -> None:
    op.execute(
        "ALTER TABLE flows ADD COLUMN owner_kind text NULL CHECK (owner_kind IN ('assistant'))"
    )
    op.execute(
        """
        CREATE TABLE assistants (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
          user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          scope text NOT NULL DEFAULT 'user' CHECK (scope IN ('user', 'team')),
          flow_id uuid NOT NULL REFERENCES flows(id) ON DELETE CASCADE,
          instructions text NOT NULL DEFAULT '',
          model_profile text,
          model_tier text,
          agent_ids uuid[],
          tool_ids uuid[],
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (workspace_id, user_id, scope)
        )
        """
    )
    _rls("assistants")
    op.execute(
        """
        CREATE TABLE assistant_sessions (
          id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
          assistant_id uuid NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
          conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
          title text NOT NULL DEFAULT 'New topic',
          summary text,
          status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
          created_at timestamptz NOT NULL DEFAULT now(),
          last_active_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX assistant_sessions_recent_idx"
        " ON assistant_sessions (assistant_id, last_active_at DESC)"
    )
    _rls("assistant_sessions")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS assistant_sessions")
    op.execute("DROP TABLE IF EXISTS assistants")
    op.execute("ALTER TABLE flows DROP COLUMN IF EXISTS owner_kind")
