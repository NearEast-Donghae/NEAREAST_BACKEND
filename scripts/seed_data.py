import argparse
import json
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.orm import Session

from neareast_api.core.config import Settings
from neareast_api.core.database import createDatabaseEngine
from neareast_api.core.storage import MediaStorage
from neareast_api.db.seed import importSeed


def main():
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env", override=False)
    parser = argparse.ArgumentParser(
        description="Import public catalog, metadata and existing photos"
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    settings = Settings.fromEnv()
    engine = createDatabaseEngine(settings)
    try:
        with Session(engine) as session, session.begin():
            report = importSeed(
                session, root / "seeds/catalog.seed.gz", MediaStorage(settings), args.dry_run
            )
        print(json.dumps(report, ensure_ascii=False))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
