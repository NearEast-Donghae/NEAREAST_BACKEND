from pathlib import Path
from unittest.mock import Mock

from conftest import register
from sqlalchemy import func, select

from neareast_api.core.config import Settings
from neareast_api.core.storage import MediaStorage
from neareast_api.db.entities import Photo, Place, User
from neareast_api.db.seed import importSeed, readSeed
from neareast_api.modules.agent.ports import AgentResult


def testSeedRepeatDoesNotResetUsersOrEditorialChanges(app, tmp_path):
    seedPath = Path(__file__).resolve().parents[1] / "seeds/catalog.seed.gz"
    storage = MediaStorage(Settings(mediaRoot=tmp_path / "media"))
    with app.state.sessionFactory() as session:
        first = importSeed(session, seedPath, storage)
        session.commit()
        expectedPhotos = first["counts"]["photos"] + 3
        assert session.scalar(select(func.count()).select_from(Photo)) == expectedPhotos
        photo = session.get(Photo, "2907618")
        photo.title = "editorial title"
        session.commit()
        second = importSeed(session, seedPath, storage)
        session.commit()
        assert second["alreadyImported"]
        assert session.get(Photo, "2907618").title == "editorial title"
        assert session.scalar(select(func.count()).select_from(Photo)) == expectedPhotos
        assert session.scalar(select(func.count()).select_from(User)) == 0
        assert session.get(Photo, "3544318").cameraLatitude is None
        # The stations and Mukho harbour carry the coordinates the team gave.
        stations = {
            placeId: session.get(Place, placeId)
            for placeId in (
                "station_mangsang",
                "station_mukho",
                "station_chuam",
                "station_mukhohang",
                "poi_tourapi_129588",
            )
        }
        assert (stations["station_mangsang"].latitude, stations["station_mangsang"].longitude) == (
            37.5873815437722,
            129.097276846293,
        )
        assert round(stations["station_mukho"].latitude, 6) == 37.546824
        assert round(stations["station_chuam"].longitude, 6) == 129.157247
        assert round(stations["station_mukhohang"].latitude, 6) == 37.539672
        assert round(stations["poi_tourapi_129588"].latitude, 6) == 37.549797
        assert {station.coordinateStatus for station in stations.values()} == {"verified"}
    payload, _ = readSeed(seedPath)
    imageKeys = {
        photo["storageKey"] for photo in payload["tables"]["photos"] if photo.get("storageKey")
    }
    assert {path.name for path in (tmp_path / "media").glob("*.jpg")} == imageKeys


def testAgentWindowAndSourcesNeverInventMissingCitations(client, app):
    credentials = register(client)
    conversationId = client.post("/api/v1/conversations", headers=credentials, json={}).json()["id"]
    for position in range(23):
        response = client.post(
            f"/api/v1/conversations/{conversationId}/messages",
            headers=credentials,
            json={"content": f"Context {position}", "clientRequestId": str(position)},
        )
    agent = Mock()
    agent.respond.return_value = AgentResult(
        content="Grounded answer", sourceIds=["missing", "official"]
    )
    app.state.travelAgent = agent
    payload = {"messageId": response.json()["id"]}
    answer = client.post(
        f"/api/v1/conversations/{conversationId}/responses", headers=credentials, json=payload
    )
    assert answer.status_code == 201, answer.text
    assert [source["sourceId"] for source in answer.json()["citations"]] == ["official"]
    history = agent.respond.call_args.kwargs["messages"]
    assert len(history) == 20 and history[-1]["content"] == "Context 22"
    repeated = client.post(
        f"/api/v1/conversations/{conversationId}/responses", headers=credentials, json=payload
    )
    assert repeated.json()["id"] == answer.json()["id"]
    assert agent.respond.call_count == 1


def testS3AdapterUsesTaskRoleAndShortLivedLinks(monkeypatch):
    client = Mock()
    createClient = Mock(return_value=client)
    monkeypatch.setattr("boto3.client", createClient)
    settings = Settings(mediaBackend="s3", s3Bucket="example-private-bucket")
    storage = MediaStorage(settings)
    storage.putImage("sample.jpg", b"image")
    storage.signedUrl("sample.jpg")
    createClient.assert_called_once_with("s3", region_name="ap-northeast-2")
    assert client.put_object.call_args.kwargs["ServerSideEncryption"] == "AES256"
    assert "ACL" not in client.put_object.call_args.kwargs
    assert client.generate_presigned_url.call_args.kwargs["ExpiresIn"] == 60
