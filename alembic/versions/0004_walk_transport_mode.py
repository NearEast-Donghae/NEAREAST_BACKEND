"""Allow walking as a trip's transport mode."""
from alembic import op

revision = "0004_walk_transport"
down_revision = "0003_photo_capture"
branch_labels = None
depends_on = None

# The full name as created in 0001; op.f() keeps the naming convention from prefixing it again.
CONSTRAINT = "ck_travel_plans_transport_mode"


def upgrade():
    op.drop_constraint(op.f(CONSTRAINT), "travel_plans", type_="check")
    op.create_check_constraint(
        op.f(CONSTRAINT), "travel_plans", "\"transportMode\" IN ('public_transit','car','walk')"
    )


def downgrade():
    op.execute("UPDATE travel_plans SET \"transportMode\" = 'car' WHERE \"transportMode\" = 'walk'")
    op.drop_constraint(op.f(CONSTRAINT), "travel_plans", type_="check")
    op.create_check_constraint(
        op.f(CONSTRAINT), "travel_plans", "\"transportMode\" IN ('public_transit','car')"
    )
