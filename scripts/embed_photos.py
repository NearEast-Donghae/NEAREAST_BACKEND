"""Embeds published photos' descriptions so Neary can search by what a scene is like.

Only new or changed descriptions are embedded, so it is safe and cheap to run again.

    python scripts/embed_photos.py --dry-run
    python scripts/embed_photos.py
"""

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.orm import Session

from neareast_api.core.config import Settings
from neareast_api.core.database import createDatabaseEngine
from neareast_api.core.llm import AiFailure, OpenAiClient
from neareast_api.modules.agent.embeddings import refreshEmbeddings


def main():
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env", override=False)
    parser = argparse.ArgumentParser(
        description="Embed photo descriptions for meaning-based search"
    )
    parser.add_argument("--dry-run", action="store_true", help="count what would be embedded")
    parser.add_argument("--force", action="store_true", help="embed every photo again")
    args = parser.parse_args()
    settings = Settings.fromEnv()
    engine = createDatabaseEngine(settings)
    try:
        with Session(engine) as session, session.begin():
            report = refreshEmbeddings(
                session, OpenAiClient(settings), settings, args.dry_run, args.force
            )
        print(json.dumps(report, ensure_ascii=False, indent=2))
    except AiFailure as failure:
        print(json.dumps({"error": failure.code}), file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
