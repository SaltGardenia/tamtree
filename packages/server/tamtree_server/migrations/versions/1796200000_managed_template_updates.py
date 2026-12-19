"""Managed templates: what a gallery install wrote, so an update can be offered.

A flow installed from the gallery that ships with this instance is the
workspace's copy, and Tamtree offers newer versions of it. Telling whether the
copy was edited, and showing what changed on each side, needs the base the
install wrote:

- `template_install_resources.base_definition`: the flow's draft as installed;
- `template_install_resources.base_spec`: the package's own flow spec, which a
  newer package version is compared with;
- `template_install_resources.base_hash`: sha256 of `base_definition::text`
  (jsonb's text form is canonical), compared with the current draft's.

`template_installs.auto_update` (off by default) publishes an unedited copy's
update through the normal publish path; `dismissed_version` is a version the
person chose to keep theirs over.

Additive and nullable or defaulted: the previous release never reads them, and
an install from before this has no base, so it offers no update until it is
reinstalled. No new grants: `tamtree_app` already holds UPDATE on both tables
(`0089`), and the worker still reads neither.
"""

from alembic import op

revision = "1796200000"
down_revision = "1796100000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE template_install_resources ADD COLUMN base_definition jsonb")
    op.execute("ALTER TABLE template_install_resources ADD COLUMN base_spec jsonb")
    op.execute("ALTER TABLE template_install_resources ADD COLUMN base_hash text")
    op.execute(
        "ALTER TABLE template_installs ADD COLUMN auto_update boolean NOT NULL DEFAULT false"
    )
    op.execute("ALTER TABLE template_installs ADD COLUMN dismissed_version text")


def downgrade() -> None:
    op.execute("ALTER TABLE template_installs DROP COLUMN IF EXISTS dismissed_version")
    op.execute("ALTER TABLE template_installs DROP COLUMN IF EXISTS auto_update")
    op.execute("ALTER TABLE template_install_resources DROP COLUMN IF EXISTS base_hash")
    op.execute("ALTER TABLE template_install_resources DROP COLUMN IF EXISTS base_spec")
    op.execute("ALTER TABLE template_install_resources DROP COLUMN IF EXISTS base_definition")
