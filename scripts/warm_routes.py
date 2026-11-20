import argparse
import json
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.orm import Session

from neareast_api.core.config import Settings
from neareast_api.core.database import createDatabaseEngine
from neareast_api.modules.planning.preview import warmWalkingRoutes


def main():
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env", override=False)
    parser = argparse.ArgumentParser(
        description="Store TMAP walking routes between photographed places so trips need no live calls"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="count the pairs without calling TMAP"
    )
    parser.add_argument("--limit", type=int, help="stop after this many TMAP calls (daily quota)")
    parser.add_argument("--pause", type=float, default=0.3, help="seconds between TMAP calls")
    args = parser.parse_args()
    settings = Settings.fromEnv()
    engine = createDatabaseEngine(settings)
    try:
        with Session(engine) as session, session.begin():
            report = warmWalkingRoutes(
                session, settings, args.dry_run, args.limit, lambda: time.sleep(args.pause)
            )
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        engine.dispose()
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
