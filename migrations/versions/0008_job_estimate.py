"""`job.estimate_s` (BUG-B01).

The seconds the engine estimated for the job when it was queued (`studies.registry.job_seconds`, with this
engine's cores and host factor), kept beside `run_s` so an estimate far from the real time can be seen. Null for a
job queued before, by the operator's command, or of a study or size with no constants.
"""
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

SCHEMA = "engine"


def upgrade() -> None:
    op.add_column("job", sa.Column("estimate_s", sa.Float), schema=SCHEMA)


def downgrade() -> None:
    op.drop_column("job", "estimate_s", schema=SCHEMA)
