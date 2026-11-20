import gzip
import hashlib
import json

from sqlalchemy import select

from neareast_api.core.config import Settings
from neareast_api.core.storage import MediaStorage
from neareast_api.db.entities import Photo
from neareast_api.db.seed import importSeed


def writeRelease(path, releaseId, description, expected):
    payload = {
        "format": "neareast-photo-seed-v2",
        "releaseId": releaseId,
        "tables": {
            "photos": [
                {
                    "id": "enrichment-photo",
                    "title": "Original",
                    "imageUrl": "https://example.org/photo.jpg",
                    "description": description,
                }
            ]
        },
        "photoUpdates": [
            {
                "id": "enrichment-photo",
                "group": "description",
                "expected": {"description": expected},
                "values": {"description": description},
            }
        ],
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        json.dump({"payload": payload, "sha256": hashlib.sha256(encoded).hexdigest()}, stream)


def testSeedEnrichmentUpgradesExistingWithoutOverwritingEdits(app, tmp_path):
    path = tmp_path / "catalog.seed.gz"
    storage = MediaStorage(Settings(mediaRoot=tmp_path / "images"))
    with app.state.sessionFactory() as session:
        writeRelease(path, "first", "Original source", None)
        importSeed(session, path, storage)
        session.commit()
        photo = session.get(Photo, "enrichment-photo")
        photo.title = "Editorial title"
        session.commit()
        writeRelease(path, "enriched", "Enriched source", "Original source")
        result = importSeed(session, path, storage)
        session.commit()
        assert result["updatedPhotos"] == 1
        assert photo.description == "Enriched source"
        assert photo.title == "Editorial title"
        assert importSeed(session, path, storage)["updatedPhotos"] == 0
        session.commit()
        photo.description = "Manually corrected"
        session.commit()
        result = importSeed(session, path, storage)
        assert len(result["preservedEdits"]) == 1
        assert photo.description == "Manually corrected"
        assert len(session.scalars(select(Photo).where(Photo.id == photo.id)).all()) == 1
