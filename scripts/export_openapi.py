import json
from pathlib import Path

from sqlalchemy import create_engine

from neareast_api.core.config import Settings
from neareast_api.main import createApp


def main():
    engine = create_engine("sqlite://")
    try:
        app = createApp(Settings(), databaseEngine=engine)
        destination = Path(__file__).resolve().parents[1] / "docs/openapi.json"
        destination.write_text(
            json.dumps(app.openapi(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"Exported {len(app.openapi()['paths'])} API paths")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
