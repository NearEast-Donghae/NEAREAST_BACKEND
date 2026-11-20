import base64
import io
import json
from datetime import datetime

import httpx
import pytest
from PIL import Image
from sqlalchemy import select

from neareast_api.core import llm as llmModule
from neareast_api.core.config import Settings
from neareast_api.core.llm import OpenAiClient, strictSchema
from neareast_api.db.entities import Photo, PhotoPlace, PhotoTag, Place, Tag
from neareast_api.modules.enrichment.scene import (
    CSV_COLUMNS,
    INSTRUCTIONS,
    SceneAnalysis,
    analysisImage,
    analyzeScene,
    applyReviewedSheet,
    mark,
    photoPositions,
    readSheet,
    recordedFacts,
    reviewRow,
    spreadSample,
    timeOfDayAt,
    writeSheet,
)
from neareast_api.modules.planning.lighting import KST


def jpegWithMetadata(size=(2000, 1000)):
    image = Image.new("RGB", size, "navy")
    exif = Image.Exif()
    exif[0x010F] = "CameraMaker"
    exif[0x0132] = "2024:01:05 07:40:00"
    exif[0x8825] = {1: "N", 2: (37.0, 33.0, 0.0), 3: "E", 4: (129.0, 7.0, 0.0)}
    output = io.BytesIO()
    image.save(output, "JPEG", exif=exif, comment=b"secret note")
    return output.getvalue()


def scene(**overrides):
    values = {
        "description": "방파제 너머로 해가 낮게 떠 있고 어선이 정박해 있다.",
        "timeOfDay": "낮",
        "timeOfDayConfidence": 0.8,
        "season": "여름",
        "seasonConfidence": 0.4,
        "weather": "맑음",
        "weatherConfidence": 0.9,
        "elements": ["바다", "방파제", "배"],
        "mood": ["고요함"],
        **overrides,
    }
    return SceneAnalysis(**values)


class FakeVision:
    def __init__(self, result=None):
        self.result, self.calls = result or scene(), []
        self.lastUsage = {"inputTokens": 0, "outputTokens": 0}

    def generate(
        self,
        responseModel,
        instructions,
        context,
        imageUrl=None,
        imageDetail="high",
        temperature=None,
    ):
        self.calls.append(
            {
                "temperature": temperature,
                "model": responseModel,
                "instructions": instructions,
                "context": context,
                "imageUrl": imageUrl,
                "imageDetail": imageDetail,
            }
        )
        self.lastUsage = {"inputTokens": 520, "outputTokens": 110}
        return self.result


def addPhoto(session, photoId, placeId=None, **fields):
    session.add(
        Photo(
            id=photoId,
            title=photoId,
            imageUrl=f"https://example.org/{photoId}.jpg",
            storageKey=f"{photoId}.jpg",
            rightsStatus="licensed",
            publicationStatus="published",
            **fields,
        )
    )
    session.flush()
    if placeId:
        session.add(PhotoPlace(photoId=photoId, placeId=placeId, relation="subject"))


@pytest.fixture
def session(app):
    with app.state.sessionFactory() as session:
        for tagId, name, dimension in (
            ("harbor", "항구", "subject"),
            ("boat", "배", "subject"),
            ("winter", "겨울", "season"),
            ("summer", "여름", "season"),
            ("day", "낮", "time"),
            ("night", "야경", "time"),
        ):
            session.add(Tag(id=tagId, name=name, dimension=dimension))
        session.add(
            Place(id="harbor", name="묵호항", kind="poi", latitude=37.5503, longitude=129.1125)
        )
        session.flush()
        addPhoto(
            session,
            "exif-dawn",
            "harbor",
            capturedDate="2024-01-05",
            capturedTime="07:40:00",
            captureEvidence={"method": "image_exif"},
        )
        addPhoto(
            session,
            "month-only",
            "harbor",
            capturedDate="2023-08",
            captureEvidence={"method": "kto_capture_month"},
        )
        addPhoto(session, "no-record", "beach")
        session.commit()
        yield session


def testAnalysisImageCarriesNoMetadataAndIsSmall():
    original = jpegWithMetadata()
    assert Image.open(io.BytesIO(original)).getexif()[0x010F] == "CameraMaker"
    cleaned = analysisImage(original)
    image = Image.open(io.BytesIO(cleaned))
    assert image.format == "JPEG" and image.mode == "RGB"
    assert max(image.size) == 768 and image.size == (768, 384)
    assert len(image.getexif()) == 0 and "comment" not in image.info
    assert b"CameraMaker" not in cleaned and b"secret note" not in cleaned
    # A phone photo stored sideways is shown to the model upright.
    sideways = Image.new("RGB", (400, 200), "white")
    exif = Image.Exif()
    exif[0x0112] = 6
    output = io.BytesIO()
    sideways.save(output, "JPEG", exif=exif)
    assert Image.open(io.BytesIO(analysisImage(output.getvalue()))).size == (200, 400)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        ("2026-06-21T00:30", "밤"),
        ("2026-06-21T03:30", "새벽"),
        ("2026-06-21T05:10", "골든아워"),
        ("2026-06-21T08:00", "아침"),
        ("2026-06-21T11:30", "낮"),
        ("2026-06-21T17:30", "낮"),
        ("2026-06-21T19:30", "골든아워"),
        ("2026-06-21T20:15", "블루아워"),
        ("2026-06-21T21:30", "밤"),
        # In midwinter 17:05 is already golden hour and 07:00 is still before sunrise.
        ("2026-12-21T07:00", "새벽"),
        ("2026-12-21T08:00", "골든아워"),
        ("2026-12-21T17:05", "골든아워"),
        ("2026-12-21T17:30", "블루아워"),
        ("2026-12-21T18:00", "밤"),
    ],
)
def testTimeOfDayFollowsTheSunNotTheClock(moment, expected):
    local = datetime.fromisoformat(moment).replace(tzinfo=KST)
    assert timeOfDayAt(local, 37.52, 129.11) == expected


def testRecordedCaptureDataGivesTimeOnlyFromExifAndSeasonFromAnyDate(session):
    exif = recordedFacts(session.get(Photo, "exif-dawn"), (37.5503, 129.1125))
    # 07:40 on 5 January: the sun is just rising.
    assert exif == {"exifTimeOfDay": "골든아워", "recordedSeason": "겨울", "seasonSource": "exif"}
    month = recordedFacts(session.get(Photo, "month-only"))
    assert month == {"exifTimeOfDay": "", "recordedSeason": "여름", "seasonSource": "recorded_date"}
    assert recordedFacts(session.get(Photo, "no-record")) == {
        "exifTimeOfDay": "",
        "recordedSeason": "",
        "seasonSource": "",
    }
    # A provider's date with a clock time is not EXIF: its time of day is not trusted.
    provider = Photo(
        capturedDate="2024-10-03", capturedTime="12:00:00", captureEvidence={"method": "provider"}
    )
    assert recordedFacts(provider)["exifTimeOfDay"] == ""
    assert recordedFacts(provider)["recordedSeason"] == "가을"
    assert recordedFacts(Photo(capturedDate="2024", captureEvidence={}))["recordedSeason"] == ""
    broken = Photo(
        capturedDate="2024-02-30", capturedTime="10:00:00", captureEvidence={"method": "image_exif"}
    )
    assert recordedFacts(broken)["exifTimeOfDay"] == ""


def testOnlyCleanPixelsReachTheModelAtLowDetail():
    client = FakeVision()
    analysis, usage = analyzeScene(client, jpegWithMetadata())
    call = client.calls[0]
    assert call["imageDetail"] == "low" and call["model"] is SceneAnalysis
    assert call["temperature"] == 0
    # No title, place or capture data is sent along: the model cannot copy a place name.
    assert call["context"] == {"task": "scene_analysis"}
    sent = base64.b64decode(call["imageUrl"].removeprefix("data:image/jpeg;base64,"))
    assert b"CameraMaker" not in sent and len(Image.open(io.BytesIO(sent)).getexif()) == 0
    assert "보이지 않으면 불명" in INSTRUCTIONS
    assert "일출·일몰 구분하지 말고 골든아워로" in INSTRUCTIONS
    assert "장소 이름을 추측하지 않는다" in INSTRUCTIONS
    assert analysis.timeOfDay == "낮" and usage == {"inputTokens": 520, "outputTokens": 110}


def testSchemaFixesEveryValueToItsVocabulary():
    schema = strictSchema(SceneAnalysis)
    properties = schema["properties"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(properties)
    assert properties["timeOfDay"]["enum"] == [
        "새벽",
        "아침",
        "낮",
        "골든아워",
        "블루아워",
        "밤",
        "불명",
    ]
    assert properties["season"]["enum"] == ["봄", "여름", "가을", "겨울", "불명"]
    assert properties["weather"]["enum"] == ["맑음", "구름", "흐림", "비", "눈", "안개", "불명"]
    # Elements and moods are free text in the schema; the vocabulary is enforced afterwards.
    assert properties["elements"]["items"] == {"type": "string"}
    assert "elements 목록: 바다, 해변, 파도" in INSTRUCTIONS and "간판" in INSTRUCTIONS
    assert "mood 목록: 고요함, 시간의 흔적" in INSTRUCTIONS
    with pytest.raises(ValueError):
        scene(timeOfDay="일출")


def testWordsOffTheVocabularyAreDroppedNotForcedOntoALookalike(session):
    # "파라솔" and "기와" are not on the list. They must vanish, not turn into "파도" or "기차".
    analysis = scene(
        elements=["건물", "파라솔", " 나무 ", "기와", "건물", "하늘", "산", "구름", "길", "간판"],
        mood=["평화로움", "생활감", "고요함", "활기참"],
    )
    usage = {"inputTokens": 1, "outputTokens": 1}
    row = reviewRow(
        session.get(Photo, "no-record"), analysis, usage, recordedFacts(Photo()), "m", "x"
    )
    assert row["elements"] == "건물; 나무; 하늘; 산; 구름; 길"
    assert row["mood"] == "생활감; 고요함"


def testExifValueIsUsedAndTheModelsAnswerIsKeptBeside(session):
    photo = session.get(Photo, "exif-dawn")
    facts = recordedFacts(photo, (37.5503, 129.1125))
    usage = {"inputTokens": 520, "outputTokens": 110}
    row = reviewRow(photo, scene(), usage, facts, "gpt-4.1-mini", "http://localhost:8020/")
    assert (row["timeOfDay"], row["timeOfDaySource"]) == ("골든아워", "exif")
    assert (row["aiTimeOfDay"], row["aiTimeOfDayConfidence"]) == ("낮", 0.8)
    assert (row["season"], row["seasonSource"]) == ("겨울", "exif")
    assert (row["aiSeason"], row["aiSeasonConfidence"]) == ("여름", 0.4)
    assert row["imageLink"] == "http://localhost:8020/api/v1/photos/exif-dawn/image"
    assert row["elements"] == "바다; 방파제; 배" and row["mood"] == "고요함"
    assert row["accepted"] == "" and row["inputTokens"] == 520
    plain = reviewRow(
        session.get(Photo, "no-record"), scene(), usage, recordedFacts(Photo()), "m", "x"
    )
    assert (plain["timeOfDay"], plain["timeOfDaySource"]) == ("낮", "ai")
    assert (plain["season"], plain["seasonSource"], plain["recordedSeason"]) == ("여름", "ai", "")
    clipped = reviewRow(
        photo, scene(timeOfDayConfidence=1.7, weatherConfidence=-2), usage, facts, "m", "x"
    )
    assert clipped["aiTimeOfDayConfidence"] == 1.0 and clipped["weatherConfidence"] == 0.0


def testSheetSurvivesExcelAndKeepsReviewersMarks(tmp_path, session):
    sheet = tmp_path / "photos" / "ai_tags_review.csv"
    assert readSheet(sheet) == []
    usage = {"inputTokens": 1, "outputTokens": 2}
    row = reviewRow(
        session.get(Photo, "month-only"), scene(), usage, recordedFacts(Photo()), "m", "x"
    )
    writeSheet(sheet, [{**row, "accepted": "y", "note": "좋음, 그대로"}])
    raw = sheet.read_bytes()
    # The byte-order mark is what makes Excel read the Korean text as UTF-8.
    assert raw.startswith(b"\xef\xbb\xbf") and raw.decode("utf-8-sig").splitlines()[0] == ",".join(
        CSV_COLUMNS
    )
    loaded = readSheet(sheet)
    assert loaded[0]["accepted"] == "y" and loaded[0]["note"] == "좋음, 그대로"
    assert loaded[0]["elements"] == "바다; 방파제; 배" and loaded[0]["photoId"] == "month-only"


def testSampleVisitsEveryPlaceBeforeRepeatingAndSkipsDonePhotos(session):
    for number in range(3):
        addPhoto(session, f"harbor-extra-{number}", "harbor")
    session.commit()
    order = [photo.id for photo in spreadSample(session, 4)]
    # The harbor has the most photos and goes first; the single beach photo follows at once.
    assert order[0] == "exif-dawn" and "no-record" in order[:2]
    assert len(spreadSample(session, None)) == 6
    remaining = [photo.id for photo in spreadSample(session, None, skip={"exif-dawn", "no-record"})]
    assert "exif-dawn" not in remaining and len(remaining) == 4
    # Drafts and photos without a stored file are never sent to the model.
    session.add(Photo(id="draft", title="d", imageUrl="x", storageKey="draft.jpg"))
    session.add(
        Photo(
            id="remote",
            title="r",
            imageUrl="x",
            rightsStatus="licensed",
            publicationStatus="published",
        )
    )
    session.commit()
    assert {"draft", "remote"}.isdisjoint(photo.id for photo in spreadSample(session, None))
    assert photoPositions(session, ["exif-dawn", "no-record"])["exif-dawn"] == (37.5503, 129.1125)


def sheetRow(photoId, accepted, **overrides):
    return {
        "accepted": accepted,
        "photoId": photoId,
        "description": "방파제 너머로 해가 낮게 떠 있다.",
        "timeOfDay": "골든아워",
        "timeOfDaySource": "exif",
        "aiTimeOfDay": "낮",
        "aiTimeOfDayConfidence": "0.8",
        "exifTimeOfDay": "골든아워",
        "season": "겨울",
        "seasonSource": "exif",
        "aiSeason": "여름",
        "aiSeasonConfidence": "0.4",
        "recordedSeason": "겨울",
        "weather": "맑음",
        "weatherConfidence": "0.9",
        "elements": "바다; 방파제; 배; 간판",
        "mood": "고요함",
        "model": "gpt-4.1-mini",
        "analyzedAt": "2026-11-21T10:00:00+00:00",
        **overrides,
    }


def testMarksAreReadGenerously():
    for text in ("y", " Y ", "yes", "TRUE", "1", "o", "ㅇ", "승인", "✓"):
        assert mark({"accepted": text}) == "accepted"
    for text in ("n", "X", "false", "0", "거절"):
        assert mark({"accepted": text}) == "rejected"
    assert mark({"accepted": ""}) == "unreviewed" and mark({}) == "unreviewed"
    assert mark({"accepted": "나중에"}) == "unclear"


def testOnlyAcceptedRowsReachTheDatabase(session):
    session.add(PhotoTag(photoId="exif-dawn", tagId="harbor", confidence=0.3, provenance="curated"))
    session.commit()
    rows = [
        sheetRow("exif-dawn", "y"),
        sheetRow("month-only", "x"),
        sheetRow("no-record", ""),
        sheetRow("no-record", "보류"),
    ]
    preview = applyReviewedSheet(session, rows, dryRun=True)
    assert (preview["applied"], preview["tagLinksAdded"]) == (1, 0)
    assert "scene" not in (session.get(Photo, "exif-dawn").aiMetadata or {})

    report = applyReviewedSheet(session, rows)
    session.commit()
    assert (report["rows"], report["accepted"], report["rejected"], report["unreviewed"]) == (
        4,
        1,
        1,
        1,
    )
    assert report["unclearMarks"] == [{"photoId": "no-record", "accepted": "보류"}]
    assert report["acceptanceRate"] == 0.5 and report["errors"] == []
    stored = session.get(Photo, "exif-dawn").aiMetadata["scene"]
    assert (stored["timeOfDay"], stored["timeOfDaySource"]) == ("골든아워", "exif")
    assert (stored["season"], stored["seasonSource"]) == ("겨울", "exif")
    # The model's own answers stay on record next to the values in use.
    assert stored["ai"] == {
        "timeOfDay": "낮",
        "timeOfDayConfidence": 0.8,
        "season": "여름",
        "seasonConfidence": 0.4,
        "weatherConfidence": 0.9,
    }
    assert (
        stored["elements"] == ["바다", "방파제", "배", "간판"]
        and stored["reviewStatus"] == "accepted"
    )
    tags = {
        relation.tagId: (relation.confidence, relation.provenance)
        for relation in session.scalars(select(PhotoTag).where(PhotoTag.photoId == "exif-dawn"))
    }
    assert tags == {
        # Already linked by an editor: left exactly as it was.
        "harbor": (0.3, "curated"),
        "sea": (0.7, "ai_scene_reviewed"),
        "boat": (0.7, "ai_scene_reviewed"),
        "calm": (0.7, "ai_scene_reviewed"),
        # The season is a recorded fact, so it is stronger than a reviewed impression.
        "winter": (0.95, "ai_scene_reviewed"),
    }
    assert report["tagLinksAdded"] == 4
    for photoId in ("month-only", "no-record"):
        assert "scene" not in (session.get(Photo, photoId).aiMetadata or {})
        assert session.scalars(select(PhotoTag).where(PhotoTag.photoId == photoId)).all() == []
    again = applyReviewedSheet(session, rows)
    assert (again["applied"], again["tagLinksAdded"]) == (1, 0)


def testReviewerCorrectionsAreUsedAndBadCellsAreRefused(session):
    session.get(Photo, "no-record").aiMetadata = {"caption": "이전 설명"}
    session.commit()
    rows = [
        # The reviewer disagreed with both the model and the EXIF-derived value.
        sheetRow(
            "no-record", "y", timeOfDay="낮", season="여름", seasonSource="ai", recordedSeason=""
        ),
        sheetRow("exif-dawn", "y", timeOfDay="일출"),
        sheetRow("month-only", "y", elements="바다; 우주선", mood="고요함; 따뜻함; 쓸쓸함"),
        sheetRow("ghost", "y"),
        sheetRow("month-only", "y", description="  "),
    ]
    report = applyReviewedSheet(session, rows)
    session.commit()
    assert report["accepted"] == 5 and report["applied"] == 1
    assert report["errors"] == [
        {"photoId": "exif-dawn", "problems": ["timeOfDay='일출'"]},
        {
            "photoId": "month-only",
            "problems": ["elements='우주선'", "mood='고요함; 따뜻함; 쓸쓸함'"],
        },
        {"photoId": "ghost", "problems": ["photo_not_found"]},
        {"photoId": "month-only", "problems": ["description=''"]},
    ]
    stored = session.get(Photo, "no-record").aiMetadata
    assert stored["caption"] == "이전 설명"
    # The reviewer put back what the model said: it is the model's value, whatever the sheet's
    # source column still says. Nobody recorded the season, so that is the model's too.
    assert (stored["scene"]["timeOfDay"], stored["scene"]["timeOfDaySource"]) == ("낮", "ai")
    assert (stored["scene"]["season"], stored["scene"]["seasonSource"]) == ("여름", "ai")
    tags = {
        relation.tagId: relation.confidence
        for relation in session.scalars(select(PhotoTag).where(PhotoTag.photoId == "no-record"))
    }
    assert tags["summer"] == 0.4 and tags["day"] == 0.8
    changed = applyReviewedSheet(session, [sheetRow("no-record", "y", timeOfDay="밤", season="봄")])
    assert changed["applied"] == 1
    scene = session.get(Photo, "no-record").aiMetadata["scene"]
    assert (scene["timeOfDaySource"], scene["seasonSource"]) == ("reviewer", "reviewer")
    assert applyReviewedSheet(session, [])["acceptanceRate"] is None


def testVisionCallSendsRequestedDetailAndRecordsUsage(monkeypatch):
    sent = []

    def post(url, **options):
        sent.append(options["json"])
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": scene().model_dump_json()}],
                    }
                ],
                "usage": {"input_tokens": 612, "output_tokens": 97},
            },
        )

    monkeypatch.setattr(llmModule.httpx, "post", post)
    client = OpenAiClient(Settings(openaiApiKey="sk-test"))
    analysis, usage = analyzeScene(client, jpegWithMetadata())
    image = sent[0]["input"][0]["content"][1]
    assert image["type"] == "input_image" and image["detail"] == "low"
    assert sent[0]["model"] == "gpt-4.1-mini" and sent[0]["text"]["format"]["strict"] is True
    assert sent[0]["temperature"] == 0
    assert json.loads(sent[0]["input"][0]["content"][0]["text"]) == {"task": "scene_analysis"}
    assert usage == {"inputTokens": 612, "outputTokens": 97} and analysis.weather == "맑음"
    # Existing callers that pass nothing still get the detailed view.
    client.generate(SceneAnalysis, "x", {}, imageUrl="data:image/jpeg;base64,AAAA")
    assert sent[1]["input"][0]["content"][1]["detail"] == "high"
    assert "temperature" not in sent[1]


def testCorrectedReviewWithdrawsEarlierAutomaticTags(session):
    session.add(Tag(id="rail", name="철도", dimension="subject")) if session.get(
        Tag, "rail"
    ) is None else None
    session.add(Tag(id="detail", name="디테일", dimension="composition"))
    session.flush()
    for tagId, provenance in (
        ("rail", "ai_image"),
        ("detail", "ai_image"),
        ("harbor", "source_keyword"),
        ("night", "ai_image"),
    ):
        session.add(
            PhotoTag(photoId="no-record", tagId=tagId, confidence=0.6, provenance=provenance)
        )
    session.commit()

    def tagsOf(photoId):
        return {
            relation.tagId: relation.provenance
            for relation in session.scalars(select(PhotoTag).where(PhotoTag.photoId == photoId))
        }

    # The reviewer accepted a scene with a boat on the sea in daylight: no train, not at night.
    first = applyReviewedSheet(
        session,
        [
            sheetRow(
                "no-record",
                "y",
                timeOfDay="낮",
                aiTimeOfDay="낮",
                exifTimeOfDay="",
                elements="바다; 배",
                mood="",
            )
        ],
    )
    session.commit()
    assert first["tagLinksRemoved"] == 2 and first["embeddingsNeedRefresh"] is True
    assert tagsOf("no-record") == {
        # Composition is not something the scene review speaks about.
        "detail": "ai_image",
        # The source's own keyword stays even though the review did not mention a harbor.
        "harbor": "source_keyword",
        "sea": "ai_scene_reviewed",
        "boat": "ai_scene_reviewed",
        "day": "ai_scene_reviewed",
        "winter": "ai_scene_reviewed",
    }
    # On a second look the boat was a rock: the earlier reviewed tag goes as well.
    second = applyReviewedSheet(
        session,
        [
            sheetRow(
                "no-record",
                "y",
                timeOfDay="낮",
                aiTimeOfDay="낮",
                exifTimeOfDay="",
                elements="바다",
                mood="",
            )
        ],
    )
    session.commit()
    assert second["tagLinksRemoved"] == 1 and "boat" not in tagsOf("no-record")
    preview = applyReviewedSheet(
        session, [sheetRow("no-record", "y", elements="", mood="")], dryRun=True
    )
    assert preview["tagLinksRemoved"] == 0 and preview["embeddingsNeedRefresh"] is False
    assert "sea" in tagsOf("no-record")
