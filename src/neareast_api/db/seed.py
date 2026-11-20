import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import insert as postgresInsert
from sqlalchemy.dialects.sqlite import insert as sqliteInsert

from neareast_api.db.base import utcNow
from neareast_api.db.entities import SeedRelease
from neareast_api.db.metadata import metadata

SEED_TABLES = frozenset(
    {
        "tags",
        "sources",
        "places",
        "place_tags",
        "place_sources",
        "photos",
        "photo_tags",
        "photo_places",
    }
)
MAX_SEED_BYTES = 64 * 1024 * 1024
PHOTO_UPDATE_FIELDS = frozenset(
    {
        "capturedAt",
        "capturedAtText",
        "capturedAtPrecision",
        "capturedDate",
        "capturedTime",
        "capturedTimezone",
        "captureEvidence",
        "cameraLatitude",
        "cameraLongitude",
        "locationStatus",
        "locationMethod",
        "locationAccuracyMeters",
        "locationSourceUrl",
        "locationCheckedAt",
        "locationText",
        "cameraMetadata",
        "aiMetadata",
        "description",
        "rawMetadata",
        "storageKey",
        "contentHash",
        "imageUrl",
        "thumbnailUrl",
        "mimeType",
        "fileSize",
        "width",
        "height",
        "publicationStatus",
        "rightsStatus",
        "licenseName",
        "licenseUrl",
        "attribution",
    }
)


def readSeed(seedPath):
    with gzip.open(seedPath, "rb") as stream:
        rawBytes = stream.read(MAX_SEED_BYTES + 1)
    if len(rawBytes) > MAX_SEED_BYTES:
        raise ValueError("Seed exceeds size limit")
    envelope = json.loads(rawBytes)
    payload = envelope["payload"]
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    checksum = hashlib.sha256(encoded).hexdigest()
    if checksum != envelope["sha256"] or payload.get("format") not in {
        "neareast-photo-seed-v1",
        "neareast-photo-seed-v2",
    }:
        raise ValueError("Invalid seed format or checksum")
    if set(payload["tables"]) - SEED_TABLES:
        raise ValueError("Seed contains private or unsupported tables")
    for photo in payload["tables"].get("photos", []):
        if photo.get("ownerId"):
            raise ValueError("Seed cannot contain user-owned photos")
    return payload, checksum


def restoreDateTimes(table, values):
    values = dict(values)
    for column in table.columns:
        if isinstance(column.type, DateTime) and isinstance(values.get(column.name), str):
            values[column.name] = datetime.fromisoformat(values[column.name].replace("Z", "+00:00"))
            if values[column.name].tzinfo is not None:
                values[column.name] = values[column.name].astimezone(timezone.utc)
    return values


# Positions given by the team: four stations and Mukho harbour (poi_tourapi_129588). The seed has
# none for three of the stations, and without one a station cannot start or end a route.
# The same values are in migration 0007.
FIXED_COORDINATES = {
    "station_mangsang": (37.5873815437722, 129.097276846293),
    "station_mukho": (37.546823983577326, 129.1076923125885),
    "station_chuam": (37.47853608536803, 129.15724669712912),
    "station_mukhohang": (37.5396716735384, 129.112005881076),
    "poi_tourapi_129588": (37.5497974287221, 129.11239125626),
}


def applyFixedCoordinates(session):
    from neareast_api.db.entities import Place

    for placeId, (latitude, longitude) in FIXED_COORDINATES.items():
        place = session.get(Place, placeId)
        if place is not None:
            place.latitude, place.longitude, place.coordinateStatus = (
                latitude,
                longitude,
                "verified",
            )


def applyPhotoUpdates(session, updates):
    from neareast_api.db.entities import Photo

    changed, conflicts = set(), []

    def matches(actual, expected):
        if isinstance(actual, datetime) and isinstance(expected, datetime):
            actual = actual.replace(tzinfo=timezone.utc) if actual.tzinfo is None else actual
            expected = (
                expected.replace(tzinfo=timezone.utc) if expected.tzinfo is None else expected
            )
        return actual == expected

    for change in updates:
        photo = session.get(Photo, change["id"])
        if photo is None or photo.ownerId is not None:
            raise ValueError("Photo metadata updates must target existing catalog photos")
        expected = restoreDateTimes(Photo.__table__, change["expected"])
        values = restoreDateTimes(Photo.__table__, change["values"])
        if set(values) != set(expected) or set(values) - PHOTO_UPDATE_FIELDS:
            raise ValueError("Unsupported photo enrichment fields")
        if all(matches(getattr(photo, key), value) for key, value in values.items()):
            continue
        if not all(
            matches(getattr(photo, key), value) or matches(getattr(photo, key), values[key])
            for key, value in expected.items()
        ):
            conflicts.append(
                {
                    "photoId": photo.id,
                    "group": change.get("group"),
                    "reason": "existing_editorial_value_preserved",
                }
            )
            continue
        for key, value in values.items():
            setattr(photo, key, value)
        changed.add(photo.id)
    session.flush()
    return {"updatedPhotos": len(changed), "preservedEdits": conflicts}


def importSeed(session, seedPath, storage, dryRun=False):
    seedPath = Path(seedPath)
    payload, checksum = readSeed(seedPath)
    existing = session.get(SeedRelease, payload["releaseId"])
    if existing and existing.checksum != checksum:
        raise ValueError("A release ID cannot be reused with changed content")
    counts = {name: len(rows) for name, rows in payload["tables"].items()}
    for photo in payload["tables"].get("photos", []):
        storageKey = photo.get("storageKey")
        if not storageKey:
            continue
        if Path(storageKey).name != storageKey:
            raise ValueError("Invalid seed image path")
        imageBytes = (seedPath.parent / "images" / storageKey).read_bytes()
        if hashlib.sha256(imageBytes).hexdigest() != photo["contentHash"]:
            raise ValueError("Seed image checksum mismatch")
        if not dryRun:
            storage.putImage(storageKey, imageBytes)
    if dryRun:
        return {"dryRun": True, "alreadyImported": bool(existing), "counts": counts}
    insert = postgresInsert if session.bind.dialect.name == "postgresql" else sqliteInsert
    for table in metadata.sorted_tables:
        if table.name not in SEED_TABLES:
            continue
        for original in payload["tables"].get(table.name, []):
            values = restoreDateTimes(table, original)
            if set(values) - set(table.columns.keys()):
                raise ValueError(f"Unknown columns in {table.name}")
            # Re-running a seed never overwrites later moderation or editorial corrections.
            session.execute(insert(table).values(**values).on_conflict_do_nothing())
    applyFixedCoordinates(session)
    updateReport = applyPhotoUpdates(session, payload.get("photoUpdates", []))
    if not existing:
        session.add(
            SeedRelease(
                id=payload["releaseId"], checksum=checksum, counts=counts, importedAt=utcNow()
            )
        )
    session.flush()
    return {
        "releaseId": payload["releaseId"],
        "alreadyImported": bool(existing),
        "counts": counts,
        **updateReport,
    }
