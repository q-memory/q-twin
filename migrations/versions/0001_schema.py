"""The schema `engine`. Its tables arrive with the tasks that need them."""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS engine")


def downgrade() -> None:
    pass  # the schema stays: dropping it would drop every table of the engine
