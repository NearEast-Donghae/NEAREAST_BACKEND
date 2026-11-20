"""Applies the rows a reviewer accepted in the scene review sheet to the database.

python scripts/apply_ai_tags.py --dry-run
python scripts/apply_ai_tags.py
"""

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.orm import Session

from neareast_api.core.config import Settings
from neareast_api.core.database import createDatabaseEngine
from neareast_api.modules.enrichment.scene import applyReviewedSheet, readSheet

DEFAULT_SHEET = "data/photos/ai_tags_review.csv"


def main():
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env", override=False)
    parser = argparse.ArgumentParser(description="Apply accepted scene analysis rows")
    parser.add_argument("--input", default=str(root / DEFAULT_SHEET), help="review sheet path")
    parser.add_argument("--dry-run", action="store_true", help="count and validate without writing")
    args = parser.parse_args()
    sheet = Path(args.input)
    if not sheet.exists():
        print(json.dumps({"error": "sheet_not_found", "path": str(sheet)}), file=sys.stderr)
        return 1
    rows = readSheet(sheet)
    engine = createDatabaseEngine(Settings.fromEnv())
    try:
        with Session(engine) as session, session.begin():
            report = applyReviewedSheet(session, rows, args.dry_run)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        engine.dispose()
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
