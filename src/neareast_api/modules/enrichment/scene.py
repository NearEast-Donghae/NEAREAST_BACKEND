"""Scene analysis of catalog photos: what is visible, never where it is.

The model's answers go to a review sheet (CSV). Nothing reaches the database until a person
marks a row accepted. A recorded capture time is a fact and outranks what the model sees.
"""

import base64
import csv
import io
import re
from datetime import datetime
from typing import Literal, get_args
from zoneinfo import ZoneInfo

from astral import Observer
from astral.sun import elevation, noon
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from neareast_api.core.repository import insertOnce
from neareast_api.db.base import utcNow
from neareast_api.db.entities import Photo, PhotoPlace, PhotoTag, Place, Tag
from neareast_api.modules.planning.lighting import KST

TimeOfDay = Literal["새벽", "아침", "낮", "골든아워", "블루아워", "밤", "불명"]
Season = Literal["봄", "여름", "가을", "겨울", "불명"]
Weather = Literal["맑음", "구름", "흐림", "비", "눈", "안개", "불명"]
Element = Literal[
    "바다", "해변", "파도", "항구", "방파제", "배", "등대", "바위", "절벽", "계곡", "폭포", "산",
    "숲", "나무", "꽃", "하늘", "구름", "해", "눈", "골목", "계단", "벽화", "지붕", "건물", "시장",
    "간판", "역", "기차", "철길", "다리", "길", "동굴", "사찰", "조형물", "사람", "불빛",
]  # fmt: skip
Mood = Literal[
    "고요함", "시간의 흔적", "생활감", "선명함", "따뜻함", "쓸쓸함", "웅장함", "활기참", "청량함",
    "신비로움",
]  # fmt: skip
UNKNOWN = "불명"
MAX_ELEMENTS, MAX_MOODS = 6, 2

# Which catalog tag a reviewed value becomes. Values without a tag stay in aiMetadata.scene.
TIME_TAGS = {"아침": "day", "낮": "day", "블루아워": "bluehour", "밤": "night"}
SEASON_TAGS = {"봄": "spring", "여름": "summer", "가을": "autumn", "겨울": "winter"}
ELEMENT_TAGS = {
    "바다": "sea", "해변": "sea", "파도": "sea", "항구": "harbor", "방파제": "harbor",
    "배": "boat", "등대": "lighthouse", "바위": "rock", "절벽": "rock", "계곡": "valley",
    "폭포": "valley", "산": "mountain", "숲": "forest", "나무": "forest", "골목": "alley",
    "계단": "alley", "지붕": "alley", "시장": "market", "역": "rail", "기차": "rail",
    "철길": "rail", "동굴": "cave", "사람": "people",
}  # fmt: skip
MOOD_TAGS = {"고요함": "calm", "시간의 흔적": "nostalgic", "생활감": "everyday", "선명함": "vivid"}
SEASON_BY_MONTH = {
    12: "겨울", 1: "겨울", 2: "겨울", 3: "봄", 4: "봄", 5: "봄",
    6: "여름", 7: "여름", 8: "여름", 9: "가을", 10: "가을", 11: "가을",
}  # fmt: skip
# Evidence methods that mean the time was read from the image file itself.
EXIF_METHODS = {"image_exif", "commons_exif"}
# Used when a photo is not linked to a place; the sun differs by seconds across the city.
DONGHAE_CENTRE = (37.52, 129.11)
MORNING_ENDS_HOUR = 11
REVIEWED_TAG_CONFIDENCE = 0.7
RECORDED_FACT_CONFIDENCE = 0.95
# detail "low" shows the model at most 512 px; a larger upload only costs bandwidth.
ANALYSIS_IMAGE_PIXELS = 768
PROVENANCE = "ai_scene_reviewed"
# Tags an earlier automatic analysis attached. A reviewed scene is the better word on the things
# it covers, so these are withdrawn when the review no longer supports them. Tags from the
# source's own keywords or from an editor are never touched.
SUPERSEDED_PROVENANCES = {"ai_image", PROVENANCE}
REVIEWABLE_TAGS = {
    *TIME_TAGS.values(),
    *SEASON_TAGS.values(),
    *ELEMENT_TAGS.values(),
    *MOOD_TAGS.values(),
}

INSTRUCTIONS = (
    "동해에서 찍은 사진 한 장을 보고, 화면에 실제로 보이는 것만 기록한다. "
    "보이지 않으면 불명: 판단할 근거가 화면에 없으면 '불명'으로 답하고 confidence를 0.3 이하로 준다. "
    "일출·일몰 구분하지 말고 골든아워로: 해가 낮게 떠 빛이 따뜻하면 아침인지 저녁인지 따지지 않고 "
    "'골든아워'로 답한다. 골든아워는 해가 지평선 가까이 보이거나 하늘과 사물이 주황빛으로 물들었을 "
    "때만 고른다. 그늘이나 나무 아래의 어두운 빛은 골든아워가 아니다. "
    "해가 뜨기 직전이나 진 직후의 푸른 빛은 '블루아워'다. 밝은 대낮의 빛이면 '낮'으로 답하고, "
    "'아침'은 길고 옅은 그림자나 아침 안개처럼 이른 시간의 근거가 분명할 때만 고른다. "
    "실내이거나 하늘이 보이지 않아 시간대·계절·날씨를 알 수 없으면 '불명'이다. "
    "description은 한국어 1~2문장으로 장면을 묘사한다. 장소 이름을 추측하지 않는다: 지명, 역 이름, "
    "상호를 쓰지 않고, 사진 속 글자를 읽어 옮기지도 않는다. "
    "elements는 description에 쓴 대상 가운데 화면에서 큰 자리를 차지하는 것만 아래 목록의 낱말 그대로 "
    f"고른다. 보통 2~4개이고 많아도 {MAX_ELEMENTS}개다. 목록에 없는 대상은 넣지 않는다. 칸을 채우려고 넣지 "
    "않는다: 물이 보이지 않으면 바다·파도·계곡을 넣지 않고, 사람이 보이지 않으면 사람을 넣지 않는다. "
    f"mood는 장면에서 가장 뚜렷한 느낌을 아래 목록의 낱말 그대로 1개, 많아도 {MAX_MOODS}개 고른다. "
    "뚜렷하지 않으면 빈 목록으로 둔다. 사람이 없다는 이유만으로 쓸쓸함을 고르지 않는다. "
    "confidence는 0~1이다.\n"
    "elements 목록: " + ", ".join(get_args(Element)) + "\n"
    "mood 목록: " + ", ".join(get_args(Mood))
)

CSV_COLUMNS = [
    "accepted", "photoId", "imageLink", "description",
    "timeOfDay", "timeOfDaySource", "aiTimeOfDay", "aiTimeOfDayConfidence", "exifTimeOfDay",
    "season", "seasonSource", "aiSeason", "aiSeasonConfidence", "recordedSeason",
    "weather", "weatherConfidence", "elements", "mood",
    "capturedDate", "capturedTime", "model", "analyzedAt", "inputTokens", "outputTokens", "note",
]  # fmt: skip
ACCEPT_MARKS = {"y", "yes", "true", "1", "o", "ok", "v", "✓", "✔", "accepted", "예", "ㅇ", "승인"}
REJECT_MARKS = {"n", "no", "false", "0", "x", "✗", "rejected", "아니오", "ㄴ", "거절"}
LIST_SEPARATOR = "; "


class SceneAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str
    timeOfDay: TimeOfDay
    timeOfDayConfidence: float
    season: Season
    seasonConfidence: float
    weather: Weather
    weatherConfidence: float
    # Plain strings on purpose. When these were fixed to the vocabulary, a word the model wanted
    # that is not on the list came out as the listed word sharing its first letter ("파라솔" as
    # "파도", "기와" as "기차"). Off-list words are dropped afterwards instead.
    elements: list[str]
    mood: list[str]


def confidence(value):
    return round(min(max(float(value), 0.0), 1.0), 2)


def analysisImage(imageBytes):
    """A small copy of the picture with every piece of embedded metadata removed."""
    with Image.open(io.BytesIO(imageBytes)) as original:
        upright = ImageOps.exif_transpose(original).convert("RGB")
    upright.thumbnail((ANALYSIS_IMAGE_PIXELS, ANALYSIS_IMAGE_PIXELS))
    # Pixels only: a fresh image carries no EXIF, GPS, ICC profile or comment.
    clean = Image.new("RGB", upright.size)
    clean.paste(upright)
    output = io.BytesIO()
    clean.save(output, "JPEG", quality=85)
    return output.getvalue()


def timeOfDayAt(moment, latitude, longitude):
    """The light at a recorded moment, from the sun's position rather than the clock alone."""
    observer = Observer(latitude=latitude, longitude=longitude)
    height = elevation(observer, moment)
    beforeNoon = moment < noon(observer, date=moment.date(), tzinfo=moment.tzinfo)
    if height < -18:
        return "밤"
    if height < -6:
        # The sky lightens before dawn; after dusk the same angle is simply night.
        return "새벽" if beforeNoon else "밤"
    if height < -4:
        return "블루아워"
    if height < 6:
        return "골든아워"
    return "아침" if beforeNoon and moment.hour < MORNING_ENDS_HOUR else "낮"


def recordedFacts(photo, position=None):
    """Time of day and season that follow from the photo's recorded capture data."""
    facts = {"exifTimeOfDay": "", "recordedSeason": "", "seasonSource": ""}
    date = photo.capturedDate or ""
    fromExif = (photo.captureEvidence or {}).get("method") in EXIF_METHODS
    month = re.match(r"^\d{4}-(\d{2})", date)
    if month and 1 <= int(month.group(1)) <= 12:
        facts["recordedSeason"] = SEASON_BY_MONTH[int(month.group(1))]
        facts["seasonSource"] = "exif" if fromExif else "recorded_date"
    if fromExif and photo.capturedTime and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        try:
            zone = ZoneInfo(photo.capturedTimezone) if photo.capturedTimezone else KST
            moment = datetime.fromisoformat(f"{date}T{photo.capturedTime}").replace(tzinfo=zone)
            facts["exifTimeOfDay"] = timeOfDayAt(moment, *(position or DONGHAE_CENTRE))
        except ValueError:
            pass
    return facts


def onVocabulary(words, allowed, limit):
    """The words that are on the list, in order, without repeats."""
    return [word for word in dict.fromkeys(item.strip() for item in words) if word in allowed][
        :limit
    ]


def analyzeScene(client, imageBytes):
    """Asks the model about one picture. Only pixels are sent: no title, place or capture data."""
    encoded = base64.b64encode(analysisImage(imageBytes)).decode()
    result = client.generate(
        SceneAnalysis,
        INSTRUCTIONS,
        {"task": "scene_analysis"},
        imageUrl="data:image/jpeg;base64," + encoded,
        imageDetail="low",
        # The same picture should be described the same way each time it is analyzed.
        temperature=0,
    )
    return result, dict(client.lastUsage)


def reviewRow(photo, analysis, usage, facts, model, baseUrl):
    """One line of the review sheet: the effective value, where it came from, and both inputs."""
    aiTime, aiSeason = analysis.timeOfDay, analysis.season
    return {
        "accepted": "",
        "photoId": photo.id,
        "imageLink": f"{baseUrl.rstrip('/')}/api/v1/photos/{photo.id}/image",
        "description": " ".join(analysis.description.split()),
        "timeOfDay": facts["exifTimeOfDay"] or aiTime,
        "timeOfDaySource": "exif" if facts["exifTimeOfDay"] else "ai",
        "aiTimeOfDay": aiTime,
        "aiTimeOfDayConfidence": confidence(analysis.timeOfDayConfidence),
        "exifTimeOfDay": facts["exifTimeOfDay"],
        "season": facts["recordedSeason"] or aiSeason,
        "seasonSource": facts["seasonSource"] or "ai",
        "aiSeason": aiSeason,
        "aiSeasonConfidence": confidence(analysis.seasonConfidence),
        "recordedSeason": facts["recordedSeason"],
        "weather": analysis.weather,
        "weatherConfidence": confidence(analysis.weatherConfidence),
        "elements": LIST_SEPARATOR.join(
            onVocabulary(analysis.elements, get_args(Element), MAX_ELEMENTS)
        ),
        "mood": LIST_SEPARATOR.join(onVocabulary(analysis.mood, get_args(Mood), MAX_MOODS)),
        "capturedDate": photo.capturedDate or "",
        "capturedTime": photo.capturedTime or "",
        "model": model,
        "analyzedAt": utcNow().isoformat(timespec="seconds"),
        "inputTokens": usage["inputTokens"],
        "outputTokens": usage["outputTokens"],
        "note": "",
    }


def readSheet(path):
    if not path.exists():
        return []
    # utf-8-sig: the sheet is written with a byte-order mark so that Excel shows Korean.
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def writeSheet(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in CSV_COLUMNS})


def spreadSample(session, limit, skip=()):
    """Published photos in an order that visits every place before returning to the first."""
    places = {}
    for photoId, placeId in session.execute(
        select(PhotoPlace.photoId, PhotoPlace.placeId).order_by(
            PhotoPlace.confidence.desc(), PhotoPlace.placeId
        )
    ):
        places.setdefault(photoId, placeId)
    queues = {}
    for photo in session.scalars(
        select(Photo)
        .where(Photo.publicationStatus == "published", Photo.storageKey.is_not(None))
        .order_by(Photo.id)
    ):
        if photo.id not in skip:
            queues.setdefault(places.get(photo.id) or "", []).append(photo)
    ordered = []
    rounds = sorted(queues.values(), key=lambda queue: (-len(queue), queue[0].id))
    while rounds and (limit is None or len(ordered) < limit):
        for queue in rounds:
            ordered.append(queue.pop(0))
        rounds = [queue for queue in rounds if queue]
    return ordered if limit is None else ordered[:limit]


def photoPositions(session, photoIds):
    """Where each photo's main place is, for the sun calculation."""
    positions = {}
    for photoId, latitude, longitude in session.execute(
        select(PhotoPlace.photoId, Place.latitude, Place.longitude)
        .join(Place, Place.id == PhotoPlace.placeId)
        .where(PhotoPlace.photoId.in_(photoIds), Place.latitude.is_not(None))
        .order_by(PhotoPlace.confidence.desc())
    ):
        positions.setdefault(photoId, (latitude, longitude))
    return positions


def mark(row):
    value = (row.get("accepted") or "").strip().lower()
    if value in ACCEPT_MARKS:
        return "accepted"
    if value in REJECT_MARKS:
        return "rejected"
    return "unreviewed" if not value else "unclear"


def listed(text):
    return [item.strip() for item in re.split(r"[;,]", text or "") if item.strip()]


def reviewedScene(row):
    """The reviewed values of an accepted row, or the reason the row cannot be applied.

    The reviewer may have corrected any cell, so every value is checked against its vocabulary.
    """
    scene, problems = {}, []
    for field, allowed in (("timeOfDay", TimeOfDay), ("season", Season), ("weather", Weather)):
        value = (row.get(field) or "").strip()
        if value not in get_args(allowed):
            problems.append(f"{field}={value!r}")
        scene[field] = value
    for field, allowed, limit in (("elements", Element, MAX_ELEMENTS), ("mood", Mood, MAX_MOODS)):
        values = list(dict.fromkeys(listed(row.get(field))))
        unknown = [value for value in values if value not in get_args(allowed)]
        if unknown or len(values) > limit:
            problems.append(f"{field}={LIST_SEPARATOR.join(unknown or values)!r}")
        scene[field] = values
    scene["description"] = " ".join((row.get("description") or "").split())
    if not scene["description"]:
        problems.append("description=''")
    return scene, problems


def sceneTags(scene, timeWeight, seasonWeight, knownTagIds):
    """Catalog tags a reviewed scene stands for, with how sure each one is."""
    weights = [
        (TIME_TAGS.get(scene["timeOfDay"]), timeWeight),
        (SEASON_TAGS.get(scene["season"]), seasonWeight),
        *((ELEMENT_TAGS.get(element), REVIEWED_TAG_CONFIDENCE) for element in scene["elements"]),
        *((MOOD_TAGS.get(mood), REVIEWED_TAG_CONFIDENCE) for mood in scene["mood"]),
    ]
    tags = {}
    for tagId, weight in weights:
        if tagId in knownTagIds:
            tags[tagId] = max(weight, tags.get(tagId, 0))
    return tags


def number(text):
    try:
        return confidence(text)
    except (TypeError, ValueError):
        return None


def applyReviewedSheet(session, rows, dryRun=False):
    """Writes accepted rows to the catalog; everything else is only counted."""
    report = {
        "dryRun": dryRun,
        "rows": len(rows),
        "accepted": 0,
        "rejected": 0,
        "unreviewed": 0,
        "unclearMarks": [],
        "applied": 0,
        "tagLinksAdded": 0,
        "tagLinksRemoved": 0,
        "errors": [],
    }
    tagIds = set(session.scalars(select(Tag.id)))
    for row in rows:
        photoId = (row.get("photoId") or "").strip()
        decision = mark(row)
        if decision == "unclear":
            report["unclearMarks"].append({"photoId": photoId, "accepted": row.get("accepted")})
            continue
        if decision != "accepted":
            report[decision] += 1
            continue
        report["accepted"] += 1
        photo = session.get(Photo, photoId)
        scene, problems = reviewedScene(row)
        if photo is None:
            problems = ["photo_not_found"]
        if problems:
            report["errors"].append({"photoId": photoId, "problems": problems})
            continue
        aiTime, aiSeason = (
            (row.get("aiTimeOfDay") or "").strip(),
            (row.get("aiSeason") or "").strip(),
        )
        exifTime = (row.get("exifTimeOfDay") or "").strip()
        recordedSeason = (row.get("recordedSeason") or "").strip()
        # Where a value comes from is read off the value itself, so a cell the reviewer
        # changed is never credited to EXIF or to the model.
        if exifTime and scene["timeOfDay"] == exifTime:
            timeSource = "exif"
        else:
            timeSource = "ai" if scene["timeOfDay"] == aiTime else "reviewer"
        if recordedSeason and scene["season"] == recordedSeason:
            given = (row.get("seasonSource") or "").strip()
            seasonSource = given if given in {"exif", "recorded_date"} else "recorded_date"
        else:
            seasonSource = "ai" if scene["season"] == aiSeason else "reviewer"
        record = {
            "description": scene["description"],
            "timeOfDay": scene["timeOfDay"],
            "timeOfDaySource": timeSource,
            "season": scene["season"],
            "seasonSource": seasonSource,
            "weather": scene["weather"],
            "elements": scene["elements"],
            "mood": scene["mood"],
            # What the model said, kept apart from the value in use.
            "ai": {
                "timeOfDay": aiTime,
                "timeOfDayConfidence": number(row.get("aiTimeOfDayConfidence")),
                "season": aiSeason,
                "seasonConfidence": number(row.get("aiSeasonConfidence")),
                "weatherConfidence": number(row.get("weatherConfidence")),
            },
            "model": (row.get("model") or "").strip(),
            "analyzedAt": (row.get("analyzedAt") or "").strip(),
            "reviewStatus": "accepted",
            "reviewedAt": utcNow().isoformat(timespec="seconds"),
        }
        timeWeight = (
            RECORDED_FACT_CONFIDENCE
            if timeSource != "ai"
            else record["ai"]["timeOfDayConfidence"] or REVIEWED_TAG_CONFIDENCE
        )
        seasonWeight = (
            RECORDED_FACT_CONFIDENCE
            if seasonSource != "ai"
            else record["ai"]["seasonConfidence"] or REVIEWED_TAG_CONFIDENCE
        )
        tags = sceneTags(scene, timeWeight, seasonWeight, tagIds)
        report["applied"] += 1
        if dryRun:
            continue
        photo.aiMetadata = {**(photo.aiMetadata or {}), "scene": record}
        for relation in session.scalars(select(PhotoTag).where(PhotoTag.photoId == photo.id)):
            # "기차" corrected away must not leave the photo under the rail tag.
            if (
                relation.provenance in SUPERSEDED_PROVENANCES
                and relation.tagId in REVIEWABLE_TAGS
                and relation.tagId not in tags
            ):
                session.delete(relation)
                report["tagLinksRemoved"] += 1
        session.flush()
        for tagId, weight in tags.items():
            # An existing link, from the source or an editor, is never overwritten.
            if session.get(PhotoTag, (photo.id, tagId)) is None:
                insertOnce(
                    session,
                    PhotoTag,
                    {
                        "photoId": photo.id,
                        "tagId": tagId,
                        "confidence": weight,
                        "provenance": PROVENANCE,
                    },
                )
                report["tagLinksAdded"] += 1
    # Search by meaning reads stored vectors; they follow the new descriptions once re-embedded.
    report["embeddingsNeedRefresh"] = report["applied"] > 0 and not dryRun
    reviewed = report["accepted"] + report["rejected"]
    report["acceptanceRate"] = round(report["accepted"] / reviewed, 3) if reviewed else None
    if not dryRun:
        session.flush()
    return report
