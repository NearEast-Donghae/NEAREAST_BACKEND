"""Set the coordinates the team gave for four stations and Mukho harbour."""

from alembic import op

revision = "0007_station_coordinates"
down_revision = "0006_photo_embeddings"
branch_labels = None
depends_on = None

# The same values as FIXED_COORDINATES in neareast_api.db.seed, which sets them on a fresh
# database: there the places are only imported after the migrations have run.
PLACES = {
    "station_mangsang": (37.5873815437722, 129.097276846293),
    "station_mukho": (37.546823983577326, 129.1076923125885),
    "station_chuam": (37.47853608536803, 129.15724669712912),
    "station_mukhohang": (37.5396716735384, 129.112005881076),
    "poi_tourapi_129588": (37.5497974287221, 129.11239125626),
}


def upgrade():
    for placeId, (latitude, longitude) in PLACES.items():
        op.execute(
            f"UPDATE places SET latitude = {latitude}, longitude = {longitude}, "
            f"\"coordinateStatus\" = 'verified' WHERE id = '{placeId}'"
        )


def downgrade():
    # The earlier values are not kept; the coordinates stay.
    pass
