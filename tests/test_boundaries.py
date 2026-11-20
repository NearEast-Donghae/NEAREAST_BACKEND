from datetime import timedelta

from conftest import register
from sqlalchemy import select

from neareast_api.db.base import utcNow
from neareast_api.db.entities import AuthSession, Event


def testPasswordWhitespaceIsSignificant(client):
    register(client, password="  significant spaces  ")
    response = client.post(
        "/api/v1/sessions", json={"email": "person@example.com", "password": "significant spaces"}
    )
    assert response.status_code == 401


def testSessionExpiryAndCommunityIsolation(client, app):
    credentials = register(client)
    with app.state.sessionFactory() as session, session.begin():
        token = session.scalar(select(AuthSession))
        token.expiresAt = utcNow() - timedelta(seconds=1)
    assert client.get("/api/v1/users/me", headers=credentials).status_code == 401
    assert client.get("/api/v1/photos?collection=community").json()["total"] == 0


def testEventsExcludeUnconfirmedExpiredAndCancelled(client, app):
    now = utcNow()
    with app.state.sessionFactory() as session, session.begin():
        for identifier, status, validUntil in [
            ("fresh", "confirmed", now + timedelta(days=1)),
            ("expired", "confirmed", now - timedelta(days=1)),
            ("cancelled", "cancelled", now + timedelta(days=1)),
            ("unknown", "unconfirmed", now + timedelta(days=1)),
        ]:
            session.add(
                Event(
                    id=identifier,
                    title=identifier,
                    startsAt=now,
                    endsAt=now + timedelta(days=2),
                    status=status,
                    verifiedAt=now,
                    validUntil=validUntil,
                )
            )
    response = client.get("/api/v1/events")
    assert response.status_code == 200, response.text
    assert [event["id"] for event in response.json()["items"]] == ["fresh"]


def testChunkedOversizeRequestRejectedBeforeParsing(client):
    def chunks():
        for _ in range(12):
            yield b"x" * 1048576

    response = client.post(
        "/api/v1/photos", content=chunks(), headers={"Content-Type": "application/octet-stream"}
    )
    assert response.status_code == 413
