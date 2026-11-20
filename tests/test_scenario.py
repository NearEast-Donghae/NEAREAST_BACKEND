import io

from conftest import register
from PIL import Image
from sqlalchemy import select

from neareast_api.db.entities import AuthSession, Photo, PhotoSave, User


def testAccountIsolationAndLogout(client, app):
    credentials = register(client)
    assert client.get("/api/v1/users/me").status_code == 401
    profile = client.get("/api/v1/users/me", headers=credentials).json()
    assert "passwordHash" not in profile
    with app.state.sessionFactory() as session:
        assert session.scalar(select(User)).passwordHash.startswith("$argon2id$")
        assert session.scalar(select(AuthSession)).tokenHash not in credentials["Authorization"]
    assert (
        client.post(
            "/api/v1/users",
            json={
                "email": "PERSON@example.com",
                "nickname": "duplicate",
                "password": "valid-password",
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/v1/sessions", json={"email": "person@example.com", "password": "wrong-password"}
        ).status_code
        == 401
    )
    assert client.delete("/api/v1/sessions/current", headers=credentials).status_code == 204
    assert client.get("/api/v1/users/me", headers=credentials).status_code == 401


def testAccountDeletionRemovesOwnDataAndKeepsOthers(client, app):
    credentials = register(client)
    other = register(client, email="other@example.com")
    assert client.delete("/api/v1/users/me").status_code == 401
    imageBytes = io.BytesIO()
    Image.new("RGB", (32, 32), "navy").save(imageBytes, "JPEG")
    upload = client.post(
        "/api/v1/photos",
        headers=credentials,
        data={"title": "내 사진", "rightsConfirmed": "true"},
        files={"file": ("photo.jpg", imageBytes.getvalue(), "image/jpeg")},
    )
    assert upload.status_code == 201, upload.text
    photoId = upload.json()["id"]
    stored = app.state.settings.mediaRoot / (photoId + ".jpg")
    assert stored.exists()
    for headers in (credentials, other):
        saved = client.put("/api/v1/users/me/saved-photos/sea-photo", headers=headers)
        assert saved.status_code == 204

    assert client.delete("/api/v1/users/me", headers=credentials).status_code == 204
    assert client.get("/api/v1/users/me", headers=credentials).status_code == 401
    login = client.post(
        "/api/v1/sessions", json={"email": "person@example.com", "password": "valid-password"}
    )
    assert login.status_code == 401
    assert not stored.exists()
    with app.state.sessionFactory() as session:
        # An upload must never survive as an ownerless (catalog) photo.
        assert session.get(Photo, photoId) is None
        assert session.get(Photo, "sea-photo") is not None
        assert [user.email for user in session.scalars(select(User))] == ["other@example.com"]
        assert len(session.scalars(select(PhotoSave)).all()) == 1
    assert client.get("/api/v1/users/me", headers=other).status_code == 200
    # The address is free again for a new account.
    register(client)


def testValidationDoesNotEchoPasswords(client):
    response = client.post(
        "/api/v1/users", json={"email": "bad", "nickname": "test", "password": "secret"}
    )
    assert response.status_code == 422
    assert "secret" not in response.text


def testOnboardingRecommendationAndExplicitRequest(client):
    credentials = register(client)
    selected = client.put(
        "/api/v1/users/me/onboarding",
        headers=credentials,
        json={"photoIds": ["sea-photo", "sea-photo"]},
    )
    assert selected.status_code == 200, selected.text
    assert selected.json()["photoIds"] == ["sea-photo"]
    recommendations = client.get(
        "/api/v1/users/me/photo-recommendations", headers=credentials
    ).json()["items"]
    assert recommendations[0]["id"] == "sea-photo"
    requested = client.get(
        "/api/v1/users/me/photo-recommendations?tagId=rail", headers=credentials
    ).json()["items"]
    assert [photo["id"] for photo in requested] == ["rail-photo"]
    assert (
        client.put(
            "/api/v1/users/me/preferences",
            headers=credentials,
            json={"preferences": [{"tagId": "sea", "weight": 0}]},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/v1/users/me/onboarding", headers=credentials, json={"photoIds": ["rail-photo"]}
        ).status_code
        == 200
    )
    preferences = client.get("/api/v1/users/me/preferences", headers=credentials).json()["items"]
    assert any(item["origin"] == "explicit" and item["tagId"] == "sea" for item in preferences)


def testPublicCatalogAndIdempotentPersonalLibrary(client):
    first = register(client)
    second = register(client, "second@example.com")
    assert client.get("/api/v1/photos").json()["total"] == 2
    assert client.get("/api/v1/photos/review-photo").status_code == 404
    assert client.get("/api/v1/photos/review-photo/image").status_code == 404
    for _ in range(2):
        assert client.put("/api/v1/photos/sea-photo/likes/me", headers=first).status_code == 204
        assert (
            client.put("/api/v1/users/me/saved-photos/sea-photo", headers=first).status_code == 204
        )
    photo = client.get("/api/v1/photos/sea-photo", headers=first).json()
    assert photo["likeCount"] == 1 and photo["liked"] and photo["saved"]
    # Saving twice counts once, and everyone sees how many people saved it.
    assert photo["saveCount"] == 1
    assert client.put("/api/v1/users/me/saved-photos/sea-photo", headers=second).status_code == 204
    assert client.get("/api/v1/photos/sea-photo").json()["saveCount"] == 2
    # The most saved photo leads the popular order, whatever was added last.
    popular = client.get("/api/v1/photos?sort=popular").json()["items"]
    assert popular[0]["id"] == "sea-photo" and popular[0]["saveCount"] > popular[1]["saveCount"]
    assert (
        client.delete("/api/v1/users/me/saved-photos/sea-photo", headers=second).status_code == 204
    )
    assert client.get("/api/v1/photos/sea-photo").json()["saveCount"] == 1
    assert client.get("/api/v1/users/me/saved-photos", headers=second).json()["items"] == []
    assert len(client.get("/api/v1/users/me/saved-photos", headers=first).json()["items"]) == 1
    assert client.delete("/api/v1/photos/sea-photo/likes/me", headers=first).status_code == 204
    assert client.get("/api/v1/photos/sea-photo").json()["likeCount"] == 0
    assert client.put("/api/v1/users/me/saved-places/beach", headers=first).status_code == 204
    assert len(client.get("/api/v1/users/me/saved-places", headers=first).json()["items"]) == 1
    assert client.get("/api/v1/places?west=129").status_code == 422
    assert client.get("/api/v1/places?west=129&east=130&south=37&north=38").json()["total"] == 1


def testPhotoUploadMetadataPublicationAndOwnership(client):
    owner = register(client)
    stranger = register(client, "other@example.com")
    imageBytes = io.BytesIO()
    Image.new("RGB", (32, 24), "blue").save(imageBytes, "JPEG")
    uploaded = client.post(
        "/api/v1/photos",
        headers=owner,
        data={"title": "동해", "rightsConfirmed": "true"},
        files={"file": ("photo.jpg", imageBytes.getvalue(), "image/jpeg")},
    )
    assert uploaded.status_code == 201, uploaded.text
    photo = uploaded.json()
    assert photo["width"] == 32 and photo["publicationStatus"] == "draft"
    photoId = photo["id"]
    ownDrafts = client.get("/api/v1/photos?mine=true&publicationStatus=draft", headers=owner)
    assert ownDrafts.status_code == 200 and ownDrafts.json()["total"] == 1
    assert ownDrafts.json()["items"][0]["id"] == photoId
    assert client.get("/api/v1/photos?mine=true", headers=stranger).json()["total"] == 0
    assert client.get("/api/v1/photos?mine=true").status_code == 401
    assert client.get("/api/v1/photos?publicationStatus=draft").status_code == 422
    assert client.get(f"/api/v1/photos/{photoId}").status_code == 404
    assert client.get(photo["imageUrl"], headers=owner).status_code == 200
    assert client.get("/api/v1/photos?collection=community", headers=owner).json()["items"] == []
    assert client.get(photo["imageUrl"], headers=stranger).status_code == 404
    assert (
        client.patch(
            f"/api/v1/photos/{photoId}", headers=stranger, json={"title": "hijack"}
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/v1/photos/{photoId}", headers=owner, json={"cameraLatitude": 37.5}
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/api/v1/photos/{photoId}", headers=owner, json={"publicationStatus": None}
        ).status_code
        == 422
    )
    published = client.patch(
        f"/api/v1/photos/{photoId}",
        headers=owner,
        json={
            "cameraLatitude": 37.5,
            "cameraLongitude": 129.1,
            "tagIds": ["sea"],
            "subjectPlaceIds": ["beach"],
            "publicationStatus": "published",
        },
    )
    assert published.status_code == 200, published.text
    assert published.json()["locationStatus"] == "approximate"
    assert client.get(photo["imageUrl"]).status_code == 200
    assert (
        client.get("/api/v1/photos?mine=true&publicationStatus=published", headers=owner).json()[
            "total"
        ]
        == 1
    )
    assert client.delete(f"/api/v1/photos/{photoId}", headers=owner).status_code == 204
    assert client.get(photo["imageUrl"]).status_code == 404
    assert (
        client.get("/api/v1/photos?mine=true&publicationStatus=hidden", headers=owner).json()[
            "total"
        ]
        == 1
    )
    assert (
        client.get("/api/v1/photos?mine=true&publicationStatus=hidden", headers=stranger).json()[
            "total"
        ]
        == 0
    )
    invalid = client.post(
        "/api/v1/photos",
        headers=owner,
        data={"title": "bad", "rightsConfirmed": "true"},
        files={"file": ("fake.jpg", b"not an image", "image/jpeg")},
    )
    assert invalid.status_code == 415


def testConversationPlanOwnershipAndOptimisticUpdate(client):
    owner = register(client)
    stranger = register(client, "other@example.com")
    conversation = client.post(
        "/api/v1/conversations",
        headers=owner,
        json={"travelConditions": {"transportMode": "car", "preferredTagIds": ["sea"]}},
    )
    assert conversation.status_code == 201, conversation.text
    conversationId = conversation.json()["id"]
    message = {
        "content": "바다 사진 찍고 싶어",
        "photoIds": ["sea-photo"],
        "clientRequestId": "request-1",
    }
    first = client.post(
        f"/api/v1/conversations/{conversationId}/messages", headers=owner, json=message
    )
    again = client.post(
        f"/api/v1/conversations/{conversationId}/messages", headers=owner, json=message
    )
    assert first.status_code == 201 and first.json()["id"] == again.json()["id"]
    assert (
        client.post(
            f"/api/v1/conversations/{conversationId}/messages",
            headers=owner,
            json={**message, "content": "changed"},
        ).status_code
        == 409
    )
    assert (
        client.get(f"/api/v1/conversations/{conversationId}/messages", headers=stranger).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/conversations/{conversationId}/responses",
            headers=owner,
            json={"messageId": first.json()["id"]},
        ).status_code
        == 503
    )
    payload = {
        "title": "동해 출사",
        "conversationId": conversationId,
        "conditions": {"transportMode": "car", "requiredPlaceIds": ["beach"]},
        "stops": [{"placeId": "beach", "photoId": "sea-photo", "isRequired": True}],
    }
    result = client.post("/api/v1/plans", headers=owner, json=payload)
    assert result.status_code == 201, result.text
    plan = result.json()
    assert plan["verificationStatus"] == "unverified" and plan["transportMode"] == "car"
    assert plan["stops"][0]["placeSnapshot"]["name"] == "해변"
    assert client.get(f"/api/v1/plans/{plan['id']}", headers=stranger).status_code == 404
    replacement = {
        **payload,
        "expectedRevision": 1,
        "conditions": {"transportMode": "public_transit"},
    }
    updated = client.put(f"/api/v1/plans/{plan['id']}", headers=owner, json=replacement)
    assert updated.status_code == 200 and updated.json()["revision"] == 2
    assert (
        client.put(f"/api/v1/plans/{plan['id']}", headers=owner, json=replacement).status_code
        == 409
    )
    assert (
        client.delete(f"/api/v1/conversations/{conversationId}", headers=owner).status_code == 204
    )
    assert client.get(f"/api/v1/plans/{plan['id']}", headers=owner).json()["conversationId"] is None


def testRejectInvalidPlansAndUnauthorizedClaims(client):
    credentials = register(client)
    for conditions in [
        {"transportMode": "flight"},
        {"startsAt": "2026-11-20T15:00:00+09:00", "endsAt": "2026-11-20T10:00:00+09:00"},
        {"preferredTagIds": ["sea"], "excludedTagIds": ["sea"]},
        {"requiredPlaceIds": ["missing"]},
    ]:
        response = client.post(
            "/api/v1/plans", headers=credentials, json={"title": "test", "conditions": conditions}
        )
        assert response.status_code == 422, response.text
    assert (
        client.post(
            "/api/v1/plans",
            headers=credentials,
            json={"title": "test", "verificationStatus": "verified"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/plans", headers=credentials, json={"title": "optional transport"}
        ).status_code
        == 201
    )
