"""Describes published photos with the vision model and writes a review sheet.

Nothing is written to the database. Review the sheet, mark rows in the `accepted` column, then
run scripts/apply_ai_tags.py.

    python scripts/analyze_photos.py --limit 30
"""

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.orm import Session

from neareast_api.core.config import Settings
from neareast_api.core.database import createDatabaseEngine
from neareast_api.core.llm import AiFailure, OpenAiClient
from neareast_api.core.storage import MediaStorage
from neareast_api.modules.enrichment.scene import (
    analyzeScene,
    photoPositions,
    readSheet,
    recordedFacts,
    reviewRow,
    spreadSample,
    writeSheet,
)

DEFAULT_SHEET = "data/photos/ai_tags_review.csv"


def loadImage(storage, storageKey):
    if storage.client is not None:
        body = storage.client.get_object(
            Bucket=storage.settings.s3Bucket, Key=storage.settings.s3Prefix + storageKey
        )["Body"]
        return body.read()
    return storage.localPath(storageKey).read_bytes()


def main():
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env", override=False)
    parser = argparse.ArgumentParser(description="Analyze photo scenes into a review sheet")
    parser.add_argument("--limit", type=int, help="photos to analyze in this run (default: all)")
    parser.add_argument("--output", default=str(root / DEFAULT_SHEET), help="review sheet path")
    parser.add_argument("--workers", type=int, default=4, help="parallel model calls")
    parser.add_argument("--force", action="store_true", help="analyze photos already in the sheet")
    parser.add_argument(
        "--base-url", default="http://localhost:8020", help="site address for image links"
    )
    args = parser.parse_args()
    settings = Settings.fromEnv()
    sheet = Path(args.output)
    existing = readSheet(sheet)
    # Rows already in the sheet keep the reviewer's marks and edits; they are not analyzed again.
    kept = [] if args.force else existing
    done = {row["photoId"] for row in kept}
    storage = MediaStorage(settings)
    engine = createDatabaseEngine(settings)
    try:
        with Session(engine) as session:
            photos = spreadSample(session, args.limit, skip=done)
            positions = photoPositions(session, [photo.id for photo in photos])
            jobs = [
                (photo, recordedFacts(photo, positions.get(photo.id)), photo.storageKey)
                for photo in photos
            ]
    finally:
        engine.dispose()

    def analyze(job):
        photo, facts, storageKey = job
        try:
            analysis, usage = analyzeScene(OpenAiClient(settings), loadImage(storage, storageKey))
        except AiFailure as failure:
            return photo.id, None, failure.code
        except OSError:
            return photo.id, None, "image_unreadable"
        return (
            photo.id,
            reviewRow(photo, analysis, usage, facts, settings.aiModel, args.base_url),
            None,
        )

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        results = list(pool.map(analyze, jobs))
    rows = [row for _photoId, row, _error in results if row]
    failed = [{"photoId": photoId, "error": error} for photoId, _row, error in results if error]
    writeSheet(sheet, kept + rows)
    inputTokens = sum(row["inputTokens"] for row in rows)
    outputTokens = sum(row["outputTokens"] for row in rows)
    print(
        json.dumps(
            {
                "sheet": str(sheet),
                "model": settings.aiModel,
                "analyzed": len(rows),
                "alreadyInSheet": len(kept),
                "failed": failed,
                "fromExifTime": sum(row["timeOfDaySource"] == "exif" for row in rows),
                "seasonFromRecord": sum(row["seasonSource"] != "ai" for row in rows),
                "inputTokens": inputTokens,
                "outputTokens": outputTokens,
                "tokensPerPhoto": round((inputTokens + outputTokens) / len(rows)) if rows else 0,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
