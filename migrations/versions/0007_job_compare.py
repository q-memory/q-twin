"""`job.compare` and `job.first_position` (J-02).

`compare`: for an S-8 job, the other packs it compares, `[{project, version}]`, each a version of a project of the
job's own tenant (D-B-5); the job's own project and version come first on S-8's command line, then these, in this
order. Null for every other study. A placeholder until the contract names the field (W-01).

`first_position`: the position the create call answered. A repeated `idempotency_key` returns that first answer
once the job no longer waits.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

SCHEMA = "engine"


def upgrade() -> None:
    op.add_column("job", sa.Column("compare", JSONB), schema=SCHEMA)
    op.add_column("job", sa.Column("first_position", sa.Integer), schema=SCHEMA)


def downgrade() -> None:
    op.drop_column("job", "first_position", schema=SCHEMA)
    op.drop_column("job", "compare", schema=SCHEMA)
