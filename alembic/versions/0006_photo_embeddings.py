"""Store one meaning vector per published photo for search by what a scene is like."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_photo_embeddings"
down_revision = "0005_agent_turns"
branch_labels = None
depends_on = None


def upgrade():
    document = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.create_table(
        "photo_embeddings",
        sa.Column("photoId", sa.String(100), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column("textHash", sa.String(64), nullable=False),
        sa.Column("vector", document, nullable=False),
        sa.Column("createdAt", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["photoId"],
            ["photos.id"],
            name=op.f("fk_photo_embeddings_photoId_photos"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("photoId", name=op.f("pk_photo_embeddings")),
    )


def downgrade():
    op.drop_table("photo_embeddings")
