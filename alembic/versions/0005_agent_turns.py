"""Keep Neary's conversation state and run chat turns as tracked jobs."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_agent_turns"
down_revision = "0004_walk_transport"
branch_labels = None
depends_on = None

# The full name as created in 0002; op.f() keeps the naming convention from prefixing it again.
KIND_CONSTRAINT = "ck_ai_jobs_kind"


def upgrade():
    document = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.add_column(
        "conversations", sa.Column("agentState", document, nullable=False, server_default="{}")
    )
    op.drop_constraint(op.f(KIND_CONSTRAINT), "ai_jobs", type_="check")
    op.create_check_constraint(
        op.f(KIND_CONSTRAINT), "ai_jobs", "kind IN ('photo_metadata','travel_plan','agent_turn')"
    )


def downgrade():
    op.execute("DELETE FROM ai_jobs WHERE kind = 'agent_turn'")
    op.drop_constraint(op.f(KIND_CONSTRAINT), "ai_jobs", type_="check")
    op.create_check_constraint(
        op.f(KIND_CONSTRAINT), "ai_jobs", "kind IN ('photo_metadata','travel_plan')"
    )
    op.drop_column("conversations", "agentState")
