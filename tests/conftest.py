import os
from uuid import uuid4

import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from neareast_api.core.config import Settings
from neareast_api.db.entities import Photo, PhotoTag, Place, Source, Tag
from neareast_api.db.metadata import metadata
from neareast_api.db.url import buildDatabaseUrl
from neareast_api.main import createApp


@pytest.fixture
def databaseEngine():
    if os.environ.get("NEAREAST_TEST_POSTGRES") == "1":
        load_dotenv(".env", override=False)
        settings = Settings.fromEnv()
        adminEngine = create_engine(buildDatabaseUrl(settings))
        schemaName = "test_photo_" + uuid4().hex
        with adminEngine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schemaName}"'))
        engine = create_engine(
            buildDatabaseUrl(settings), connect_args={"options": f"-c search_path={schemaName}"}
        )
        try:
            yield engine
        finally:
            engine.dispose()
            with adminEngine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schemaName}" CASCADE'))
            adminEngine.dispose()
    else:
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )

        @event.listens_for(engine, "connect")
        def enableForeignKeys(connection, record):
            connection.execute("PRAGMA foreign_keys=ON")

        yield engine
        engine.dispose()


@pytest.fixture
def app(tmp_path, databaseEngine):
    engine = databaseEngine
    metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        session.add_all(
            [
                Tag(id="sea", name="바다", dimension="subject"),
                Tag(id="rail", name="철도", dimension="subject"),
                Tag(id="calm", name="고요함", dimension="mood"),
                Source(
                    id="official",
                    provider="fixture",
                    title="Official photo",
                    url="https://example.org/photo",
                ),
                Place(
                    id="beach",
                    name="해변",
                    kind="beach",
                    latitude=37.5,
                    longitude=129.1,
                    coordinateStatus="approximate",
                ),
                Place(id="station", name="역", kind="station"),
            ]
        )
        session.flush()
        session.add_all(
            [
                Photo(
                    id="sea-photo",
                    sourceId="official",
                    title="바다",
                    imageUrl="https://example.org/sea.jpg",
                    rightsStatus="licensed",
                    publicationStatus="published",
                ),
                Photo(
                    id="rail-photo",
                    title="열차",
                    imageUrl="https://example.org/rail.jpg",
                    rightsStatus="licensed",
                    publicationStatus="published",
                ),
                Photo(
                    id="review-photo", title="검토 전", imageUrl="https://example.org/review.jpg"
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                PhotoTag(photoId="sea-photo", tagId="sea"),
                PhotoTag(photoId="sea-photo", tagId="calm"),
                PhotoTag(photoId="rail-photo", tagId="rail"),
            ]
        )
    return createApp(Settings(mediaRoot=tmp_path / "uploads"), databaseEngine=engine)


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


def register(client, email="person@example.com", password="valid-password"):
    result = client.post(
        "/api/v1/users", json={"email": email, "nickname": "출사", "password": password}
    )
    assert result.status_code == 201, result.text
    login = client.post("/api/v1/sessions", json={"email": email, "password": password})
    assert login.status_code == 201, login.text
    return {"Authorization": "Bearer " + login.json()["accessToken"]}
