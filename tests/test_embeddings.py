# ruff: noqa: F811 - the catalog and context fixtures are imported from test_agent and used as arguments
import httpx
import pytest
from sqlalchemy import select
from test_agent import (  # noqa: F401
    ScriptedClient,
    catalog,
    context,
    ids,
    photos,
    register,
    say,
    startConversation,
)

from neareast_api.core import llm as llmModule
from neareast_api.core.config import Settings
from neareast_api.core.llm import AiFailure, OpenAiClient
from neareast_api.db.ai_entities import PhotoEmbedding
from neareast_api.db.entities import Photo, PhotoPlace
from neareast_api.modules.agent.embeddings import (
    QueryEmbedder,
    embeddingText,
    placeNameRules,
    refreshEmbeddings,
    textHash,
    unit,
)
from neareast_api.modules.agent.search import (
    getIndex,
    meaningScores,
    searchPhotos,
    similarByMeaning,
)
from neareast_api.modules.agent.tools import runTool

DIMENSIONS = 64
SETTINGS = Settings(
    openaiApiKey="sk-test", embeddingModel="test-embedding", embeddingDimensions=DIMENSIONS
)
KEY = ("test-embedding", DIMENSIONS)
# One axis per idea, so a test can say exactly how alike two things are.
SUNRISE, ALLEY, RAIL, SEA, SIGN = range(5)


def vector(**weights):
    axes = {"sunrise": SUNRISE, "alley": ALLEY, "rail": RAIL, "sea": SEA, "sign": SIGN}
    values = [0.0] * DIMENSIONS
    for name, weight in weights.items():
        values[axes[name]] = weight
    return list(unit(values))


class FakeEmbeddings:
    """Embeds a text by the ideas its words name; counts what it was asked."""

    WORDS = {
        "일출": "sunrise",
        "해돋이": "sunrise",
        "골목": "alley",
        "열차": "rail",
        "승강장": "rail",
        "바다": "sea",
        "파도": "sea",
        "역명판": "sign",
        "간판": "sign",
    }

    def __init__(self, fails=None):
        self.requests, self.fails = [], fails

    def embed(self, texts, model, dimensions, timeoutSeconds=None):
        self.requests.append({"texts": list(texts), "model": model, "dimensions": dimensions})
        if self.fails:
            raise AiFailure(self.fails)
        vectors = []
        for text in texts:
            weights = {}
            for word, idea in self.WORDS.items():
                if word in text:
                    weights[idea] = weights.get(idea, 0) + 1.0
            vectors.append(vector(**weights) if weights else [0.0] * (dimensions - 1) + [1.0])
        return {"vectors": vectors, "tokens": 7 * len(texts)}


def embedCatalog(session, settings=SETTINGS):
    report = refreshEmbeddings(session, FakeEmbeddings(), settings)
    session.commit()
    return report


def testEmbeddedTextKeepsWhatAPlaceIsAndDropsItsName(catalog):
    with catalog.state.sessionFactory() as session:
        rules = placeNameRules(
            ["묵호등대", "묵호역", "논골담길", "천곡황금박쥐동굴", "무릉계곡", "한섬"]
        )
        photo = Photo(
            aiMetadata={
                "caption": "강원도 동해시 묵호 등대와 논골담길 너머로 해가 뜨는 묵호역 근처 풍경",
                "scene": {
                    "description": "언덕 위 등대가 보인다.",
                    "elements": ["등대", "바다"],
                    "mood": ["고요함"],
                    "timeOfDay": "골든아워",
                    "weather": "불명",
                    "reviewStatus": "accepted",
                },
            }
        )
        text = embeddingText(photo, ["등대", "일출"], rules)
        # "묵호 등대" is written with a space in the caption and is still recognised.
        assert text == (
            "등대 와 골목길 너머로 해가 뜨는 기차역 근처 풍경 언덕 위 등대가 보인다. "
            "키워드: 등대, 일출, 바다, 고요함, 골든아워"
        )
        assert "묵호" not in text and "동해" not in text and "불명" not in text
        # A scene nobody has accepted yet does not shape what the photo is found by.
        pending = Photo(
            aiMetadata={
                "caption": "등대",
                "scene": {"description": "검토 전 설명", "elements": ["눈"]},
            }
        )
        assert embeddingText(pending, [], rules) == "등대"
        cave = Photo(description="천곡황금박쥐동굴 내부 조명", aiMetadata={})
        assert embeddingText(cave, [], rules) == "동굴 내부 조명"
        # Two-letter names are too easily ordinary words to be removed.
        assert (
            embeddingText(Photo(description="한섬 바닷가", aiMetadata={}), [], rules)
            == "한섬 바닷가"
        )
        assert embeddingText(Photo(aiMetadata={}), [], rules) == ""
        assert session is not None


def testRefreshEmbedsOnlyNewOrChangedDescriptions(catalog):
    with catalog.state.sessionFactory() as session:
        preview = refreshEmbeddings(session, FakeEmbeddings(), SETTINGS, dryRun=True)
        # Two fixture photos have no description, but their tags still say something about them.
        assert (preview["photos"], preview["withoutText"], preview["toEmbed"]) == (15, 0, 15)
        assert session.scalar(select(PhotoEmbedding)) is None
        client = FakeEmbeddings()
        first = refreshEmbeddings(session, client, SETTINGS)
        session.commit()
        assert (first["embedded"], first["upToDate"], first["tokens"]) == (15, 0, 105)
        assert "키워드: 고요함, 바다" in client.requests[0]["texts"]
        assert len(client.requests) == 1 and client.requests[0]["model"] == "test-embedding"
        stored = session.get(PhotoEmbedding, "station-sign")
        assert (stored.model, stored.dimensions, len(stored.vector)) == ("test-embedding", 64, 64)
        # Stored as a unit vector, so comparing two photos is a plain dot product.
        assert sum(value * value for value in stored.vector) == pytest.approx(1, abs=1e-3)
        assert "묵호역" not in client.requests[0]["texts"][0] + "".join(client.requests[0]["texts"])
        assert session.get(PhotoEmbedding, "hidden-draft") is None

        again = FakeEmbeddings()
        second = refreshEmbeddings(session, again, SETTINGS)
        assert (second["embedded"], second["upToDate"]) == (0, 15) and again.requests == []

        changed = session.get(Photo, "valley-rock")
        changed.aiMetadata = {"caption": "계곡 바위 위로 떠오르는 일출"}
        session.get(Photo, "chuam-beach").publicationStatus = "hidden"
        session.commit()
        third = FakeEmbeddings()
        report = refreshEmbeddings(session, third, SETTINGS)
        session.commit()
        assert (report["embedded"], report["removed"]) == (1, 1)
        assert third.requests[0]["texts"] == ["계곡 바위 위로 떠오르는 일출 키워드: 계곡"]
        assert session.get(PhotoEmbedding, "chuam-beach") is None
        assert session.get(PhotoEmbedding, "valley-rock").textHash == textHash(
            "계곡 바위 위로 떠오르는 일출 키워드: 계곡", "test-embedding", 64
        )
        forced = FakeEmbeddings()
        assert refreshEmbeddings(session, forced, SETTINGS, force=True)["embedded"] == 14
        # Another model means every vector is recomputed: old and new cannot be compared.
        other = SETTINGS.model_copy(update={"embeddingModel": "other-model"})
        assert refreshEmbeddings(session, FakeEmbeddings(), other, dryRun=True)["toEmbed"] == 14


def testFailedEmbeddingRunKeepsFinishedBatches(catalog, monkeypatch):
    from neareast_api.modules.agent import embeddings as module

    monkeypatch.setattr(module, "EMBEDDING_BATCH", 5)

    class FailsOnThirdBatch(FakeEmbeddings):
        def embed(self, texts, model, dimensions, timeoutSeconds=None):
            if len(self.requests) == 2:
                raise AiFailure("openai_quota_or_rate_limit")
            return super().embed(texts, model, dimensions, timeoutSeconds)

    with catalog.state.sessionFactory() as session:
        with pytest.raises(AiFailure):
            refreshEmbeddings(session, FailsOnThirdBatch(), SETTINGS)
        session.commit()
        assert len(session.scalars(select(PhotoEmbedding)).all()) == 10
        assert refreshEmbeddings(session, FakeEmbeddings(), SETTINGS)["embedded"] == 5


def testPhotoIsFoundByMeaningWithoutSharingAWord(catalog):
    with catalog.state.sessionFactory() as session:
        embedCatalog(session)
        index = getIndex(session)
        # "여명" is in no caption and names no tag; only its meaning points at the sunrise photos.
        byWords = searchPhotos(index, query="여명")
        assert byWords["items"] == [] and byWords["usedMeaning"] is False
        dawn = {"key": KEY, "vector": unit(vector(sunrise=1.0))}
        byMeaning = searchPhotos(index, query="여명", semantic=dawn)
        assert {item["photoId"] for item in byMeaning["items"]} == {
            "harbor-dawn",
            "chotdae-sunrise",
        }
        assert byMeaning["usedMeaning"] is True
        scores = meaningScores(index, dawn)
        assert scores["chotdae-sunrise"] > 0.9 and scores["nongol-alley"] == 0.0
        # Vectors made by another model are never mixed in.
        foreign = {"key": ("other-model", DIMENSIONS), "vector": dawn["vector"]}
        assert searchPhotos(index, query="여명", semantic=foreign)["items"] == []
        # Without a phrase there is nothing to compare meanings with.
        assert searchPhotos(index, tagIds=["rail"], semantic=dawn)["usedMeaning"] is False


def testWeakMeaningOnlyReordersPhotosThatAlreadyMatch(catalog):
    with catalog.state.sessionFactory() as session:
        embedCatalog(session)
        index = getIndex(session)
        # A faint lean towards the alley photos: too weak to bring in photos on its own.
        faint = {"key": KEY, "vector": unit(vector(alley=0.15, sign=0.98))}
        assert meaningScores(index, faint)["nongol-alley"] < 0.45
        found = searchPhotos(index, query="우주선", semantic=faint)
        assert [item["photoId"] for item in found["items"]] == ["station-sign"]
        # "열차" matches by word and tag; the sign's meaning lifts the sign photo to the top.
        plain = [item["photoId"] for item in searchPhotos(index, query="열차")["items"]]
        signFirst = {"key": KEY, "vector": unit(vector(sign=1.0))}
        lifted = [
            item["photoId"]
            for item in searchPhotos(index, query="열차", semantic=signFirst)["items"]
        ]
        assert set(lifted) == set(plain) and lifted[0] == "station-sign"


def testSimilarPhotosFollowMeaningAndSpreadAcrossPlaces(catalog):
    with catalog.state.sessionFactory() as session:
        for number in range(3):
            photoId = f"chotdae-dawn-{number}"
            session.add(
                Photo(
                    id=photoId,
                    title="일출",
                    imageUrl="https://example.org/x.jpg",
                    rightsStatus="licensed",
                    publicationStatus="published",
                    aiMetadata={"caption": "바위 사이로 떠오르는 일출"},
                )
            )
            session.flush()
            session.add(PhotoPlace(photoId=photoId, placeId="chotdae", relation="subject"))
        session.commit()
        embedCatalog(session)
        index = getIndex(session)
        similar = similarByMeaning(index, ["harbor-dawn"], KEY, 5)
        found = [item["photoId"] for item in similar]
        # Four sunrise photos exist at the rock; two is the most one place may take.
        assert found[0].startswith("chotdae") and "harbor-dawn" not in found
        assert sum(photoId.startswith("chotdae") for photoId in found) == 2
        assert similar[0]["samePlace"] is False
        boats = next(item for item in similar if item["photoId"] == "harbor-boats")
        assert boats["samePlace"] is True and "sea" in boats["sharedTagIds"]
        assert similarByMeaning(index, ["not-a-photo"], KEY, 5) is None
        assert similarByMeaning(index, ["harbor-dawn"], ("other-model", 64), 5) is None


def testSearchToolAsksForAnEmbeddingOnlyWhenTheCatalogHasThem(context):
    embedder = QueryEmbedder(SETTINGS, FakeEmbeddings())
    context.settings, context.embedder = SETTINGS, embedder
    # No photo has been embedded yet: the phrase is not sent anywhere.
    assert ids(runTool(context, "search_photos", photos(query="해돋이"))) != []
    assert embedder.client.requests == []
    embedCatalog(context.session)
    context.index = getIndex(context.session)
    found = runTool(context, "search_photos", photos(query="해돋이 풍경"))
    assert set(ids(found)) == {"harbor-dawn", "chotdae-sunrise"}
    assert embedder.client.requests[-1]["texts"] == ["해돋이 풍경"]
    runTool(context, "search_photos", photos(near="묵호항", query="해돋이 풍경"))
    # Asked twice, embedded once.
    assert len(embedder.client.requests) == 1
    runTool(context, "search_photos", photos(tagIds=["sea"]))
    assert len(embedder.client.requests) == 1
    similar = runTool(context, "similar_photos", {"photoIds": ["harbor-dawn"], "limit": 3})
    assert ids(similar)[0] == "chotdae-sunrise" and context.cards[-1]["title"] == "닮은 장면"


def testSearchStillWorksWhenThePhraseCannotBeEmbedded(context):
    embedCatalog(context.session)
    context.index = getIndex(context.session)
    context.settings = SETTINGS
    context.embedder = QueryEmbedder(SETTINGS, FakeEmbeddings(fails="openai_timeout"))
    found = runTool(context, "search_photos", photos(query="해돋이"))
    # The tag named by the word still finds them.
    assert set(ids(found)) == {"harbor-dawn", "chotdae-sunrise"}
    assert QueryEmbedder(Settings(), FakeEmbeddings())("해돋이") is None
    assert QueryEmbedder(SETTINGS, FakeEmbeddings())("   ") is None


def testQueryEmbedderRemembersRecentPhrases(monkeypatch):
    from neareast_api.modules.agent import embeddings as module

    monkeypatch.setattr(module, "QUERY_CACHE_SIZE", 2)
    client = FakeEmbeddings()
    embedder = QueryEmbedder(SETTINGS, client)
    first = embedder("일출  바다")
    assert embedder("일출 바다") == first and len(client.requests) == 1
    assert sum(value * value for value in first) == pytest.approx(1)
    embedder("골목")
    embedder("열차")
    embedder("일출 바다")
    # The oldest phrase was pushed out and is embedded again.
    assert len(client.requests) == 4


def testTurnsSearchByMeaningThroughTheApplicationsEmbedder(client, catalog):
    catalog.state.settings = SETTINGS.model_copy(
        update={"mediaRoot": catalog.state.settings.mediaRoot}
    )
    with catalog.state.sessionFactory() as session:
        embedCatalog(session)
    fake = FakeEmbeddings()
    catalog.state.agentEmbedder = QueryEmbedder(SETTINGS, fake)
    catalog.state.agentClient = ScriptedClient(
        [("search_photos", photos(query="해돋이 풍경"))], "일출 사진을 찾았어요."
    )
    credentials = register(client)
    conversationId = startConversation(client, credentials)
    turn = say(client, credentials, conversationId, "해돋이 풍경 보여줘", "r1").json()
    done = client.get(
        f"/api/v1/conversations/{conversationId}/turns/{turn['turnId']}", headers=credentials
    ).json()
    shown = {item["photoId"] for item in done["message"]["attachments"][0]["items"]}
    assert shown == {"harbor-dawn", "chotdae-sunrise"} and fake.requests[0]["texts"] == [
        "해돋이 풍경"
    ]


def testIndexIsRebuiltWhenEmbeddingsArrive(catalog):
    with catalog.state.sessionFactory() as session:
        before = getIndex(session)
        assert not before.embeddings
        embedCatalog(session)
        after = getIndex(session)
        assert after is not before and len(after.embeddings[KEY]) == 15
        session.get(Photo, "station-sign").publicationStatus = "hidden"
        session.commit()
        # A vector whose photo is no longer public is not loaded.
        assert "station-sign" not in getIndex(session).embeddings[KEY]


def testEmbeddingRequestAndResponse(monkeypatch):
    sent = []

    def post(url, **options):
        sent.append((url, options))
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0, 0.0]},
                    {"index": 0, "embedding": [1.0, 0.0, 0.0]},
                ],
                "usage": {"total_tokens": 12},
            },
        )

    monkeypatch.setattr(llmModule.httpx, "post", post)
    client = OpenAiClient(Settings(openaiApiKey="sk-test"))
    result = client.embed(["첫째", "둘째"], "embedding-model", 3, timeoutSeconds=4)
    # Returned in the order asked for, whatever order the provider answered in.
    assert result == {"vectors": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], "tokens": 12}
    url, options = sent[0]
    assert url.endswith("/v1/embeddings") and options["timeout"] == 4
    assert options["json"] == {
        "model": "embedding-model",
        "input": ["첫째", "둘째"],
        "dimensions": 3,
        "encoding_format": "float",
    }
    with pytest.raises(AiFailure) as shape:
        client.embed(["하나"], "embedding-model", 3)
    assert shape.value.code == "openai_embedding_shape_mismatch"
    with pytest.raises(AiFailure) as missing:
        OpenAiClient(Settings()).embed(["하나"], "m", 3)
    assert missing.value.code == "openai_key_missing"
    monkeypatch.setattr(
        llmModule.httpx, "post", lambda url, **options: httpx.Response(429, json={})
    )
    with pytest.raises(AiFailure) as limited:
        client.embed(["하나"], "m", 3)
    assert limited.value.code == "openai_quota_or_rate_limit"
