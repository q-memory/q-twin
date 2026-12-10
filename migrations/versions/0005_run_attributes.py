"""`run.attributes`: the run's root attributes (its header) as JSON, so listing runs opens no result file (J-07).

Every existing row gets `{}`; a rebuild of the index from the files (`engine.run_index.rebuild`) fills them.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

SCHEMA = "engine"


def upgrade() -> None:
    op.add_column("run", sa.Column("attributes", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
                  schema=SCHEMA)


def downgrade() -> None:
    op.drop_column("run", "attributes", schema=SCHEMA)
