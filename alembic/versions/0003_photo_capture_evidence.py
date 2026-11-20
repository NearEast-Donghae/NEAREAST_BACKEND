"""Preserve partial capture dates, local times and AI estimates separately."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_photo_capture"
down_revision = "0002_ai_planning"
branch_labels = None
depends_on = None


def upgrade():
    document = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.add_column("photos", sa.Column("capturedDate", sa.String(10)))
    op.add_column("photos", sa.Column("capturedTime", sa.String(20)))
    op.add_column("photos", sa.Column("capturedTimezone", sa.String(40)))
    op.add_column("photos", sa.Column("captureEvidence", document, nullable=False, server_default="{}"))
    op.add_column("photos", sa.Column("aiMetadata", document, nullable=False, server_default="{}"))


def downgrade():
    for name in ["aiMetadata", "captureEvidence", "capturedTimezone", "capturedTime", "capturedDate"]:
        op.drop_column("photos", name)
