from conftest import register

from neareast_api.db.entities import Photo, PhotoPlace, PhotoTag, Place, Tag


def addPhoto(session, photoId, caption, tagIds, placeId, status="published", ownerId=None):
    session.add(
        Photo(
            id=photoId,
            title=photoId,
            imageUrl=f"https://example.org/{photoId}.jpg",
            rightsStatus="licensed",
            publicationStatus=status,
            ownerId=ownerId,
            aiMetadata={"caption": caption},
        )
    )
    session.flush()
    for tagId in tagIds:
        session.add(PhotoTag(photoId=photoId, tagId=tagId, confidence=0.8))
    session.add(PhotoPlace(photoId=photoId, placeId=placeId, relation="subject", confidence=0.9))


def seedStations(app):
    with app.state.sessionFactory() as session:
        session.add_all(
            [
                Tag(id="detail", name="디테일", dimension="composition"),
                Place(id="mukho", name="묵호역", kind="station"),
                Place(id="chuam", name="추암역", kind="station"),
                Place(id="donghae", name="동해역", kind="station"),
            ]
        )
        session.flush()
        addPhoto(session, "mukho-sign", "묵호역 승강장의 파란 역명판 간판 클로즈업", ["rail", "detail"], "mukho")
        addPhoto(session, "mukho-train", "묵호역 승강장에 정차한 코레일 열차 전경", ["rail"], "mukho")
        addPhoto(session, "chuam-sign", "추암역 파란 역명판 간판 클로즈업", ["rail", "detail"], "chuam")
        addPhoto(session, "donghae-sign", "동해역 역명판 간판과 승강장", ["rail", "detail"], "donghae")
        addPhoto(session, "beach", "고요한 바다와 모래사장", ["sea", "calm"], "beach")
        addPhoto(session, "draft-sign", "동해역 파란 역명판 간판 클로즈업", ["rail", "detail"], "donghae", "draft")
        session.commit()


def testSimilarPhotosFollowSceneNotPlace(client, app):
    seedStations(app)
    response = client.get("/api/v1/similar-photos?photoId=mukho-sign")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    ids = [item["photo"]["id"] for item in items]
    # A sign at another station is closer than a train at the same station.
    assert ids.index("chuam-sign") < ids.index("mukho-train")
    assert ids.index("donghae-sign") < ids.index("mukho-train")
    assert "mukho-sign" not in ids and "draft-sign" not in ids
    first = items[0]
    assert first["photo"]["id"] == "chuam-sign" and first["samePlace"] is False
    assert first["sharedTagIds"][0] == "rail"
    assert next(item for item in items if item["photo"]["id"] == "mukho-train")["samePlace"]
    # A photo sharing no tag and no caption wording is not recommended at all.
    assert "beach" not in ids


def testSimilarPhotosCombineSeedsAndCapSamePlace(client, app):
    seedStations(app)
    with app.state.sessionFactory() as session:
        for number in range(4):
            addPhoto(session, f"chuam-sign-{number}", "추암역 파란 역명판 간판 클로즈업", ["rail", "detail"], "chuam")
        session.commit()
    items = client.get(
        "/api/v1/similar-photos?photoId=mukho-sign&photoId=donghae-sign&limit=10"
    ).json()["items"]
    places = [place["placeId"] for item in items for place in item["photo"]["places"]]
    # Five matching signs exist at 추암역; one place must not fill the list.
    assert places.count("chuam") == 2


def testSimilarPhotosHideOthersPrivatePhotos(client, app):
    seedStations(app)
    credentials = register(client)
    assert client.get("/api/v1/similar-photos?photoId=draft-sign").status_code == 404
    assert client.get("/api/v1/similar-photos?photoId=missing", headers=credentials).status_code == 404
    assert client.get("/api/v1/similar-photos").status_code == 422
