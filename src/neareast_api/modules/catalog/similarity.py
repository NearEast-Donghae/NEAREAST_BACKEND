import math
import re
from collections import Counter, defaultdict

from sqlalchemy import select

from neareast_api.db.entities import Photo, PhotoPlace, PhotoTag, Place, Tag

# What is in the picture matters more than when it was taken.
DIMENSION_WEIGHTS = {"subject": 1.0, "composition": 0.7, "mood": 0.7, "time": 0.5, "season": 0.3}
TAG_SHARE = 0.5
CAPTION_SHARE = 0.5
# Similar photos may share a place, but one place must not fill the whole list.
MAX_PER_PLACE = 2
MAX_REASON_TAGS = 3
# Region words say where, not what; they would pull every photo of a town together.
REGION_WORDS = ("강원특별자치도", "강원도", "동해시", "동해안", "동해")


def compact(text):
    return re.sub(r"\s+", "", text or "")


def descriptionText(photo):
    """The photo's description plus, when a reviewer accepted one, its scene description."""
    metadata = photo.aiMetadata or {}
    scene = metadata.get("scene") or {}
    reviewed = scene.get("description") if scene.get("reviewStatus") == "accepted" else ""
    return " ".join(
        part for part in (metadata.get("caption") or photo.description, reviewed) if part
    )


def captionBigrams(caption, placeNames):
    text = compact(caption)
    # Place names are removed so that "묵호역 역명판" and "추암역 역명판" look alike,
    # while "묵호역 역명판" and "묵호역 열차" do not.
    for name in placeNames:
        text = text.replace(name, " ")
    tokens = re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}", text)
    return Counter(
        token[index : index + 2].lower() for token in tokens for index in range(len(token) - 1)
    )


def normalized(vector):
    length = math.sqrt(sum(value * value for value in vector.values()))
    return {key: value / length for key, value in vector.items()} if length else {}


def cosine(left, right):
    if len(left) > len(right):
        left, right = right, left
    return sum(value * right.get(key, 0.0) for key, value in left.items())


def buildIndex(session, visibleFilter):
    photos = list(session.scalars(select(Photo).where(visibleFilter)))
    photoIds = {photo.id for photo in photos}
    tags = {tag.id: tag for tag in session.scalars(select(Tag))}
    tagVectors = defaultdict(dict)
    for relation in session.scalars(select(PhotoTag)):
        tag = tags.get(relation.tagId)
        if relation.photoId in photoIds and tag:
            weight = DIMENSION_WEIGHTS.get(tag.dimension, 0.5) * (relation.confidence or 0.5)
            tagVectors[relation.photoId][relation.tagId] = weight
    places = defaultdict(list)
    for relation in session.scalars(select(PhotoPlace).order_by(PhotoPlace.confidence.desc())):
        if relation.photoId in photoIds:
            places[relation.photoId].append(relation.placeId)
    placeNames = sorted(
        {compact(re.sub(r"\([^)]*\)", "", name)) for name in session.scalars(select(Place.name))}
        | set(REGION_WORDS),
        key=len,
        reverse=True,
    )
    placeNames = [name for name in placeNames if len(name) >= 2]
    captions = {photo.id: captionBigrams(descriptionText(photo), placeNames) for photo in photos}
    documentFrequency = Counter(gram for grams in captions.values() for gram in grams)
    total = max(len(captions), 1)
    captionVectors = {
        photoId: normalized(
            {
                gram: count * math.log((1 + total) / (1 + documentFrequency[gram]))
                for gram, count in grams.items()
            }
        )
        for photoId, grams in captions.items()
    }
    return {
        "photos": {photo.id: photo for photo in photos},
        "tags": tags,
        "tagVectors": {key: normalized(value) for key, value in tagVectors.items()},
        "rawTags": tagVectors,
        "captionVectors": captionVectors,
        "places": places,
    }


def mergedSeed(index, seedIds, vectorName):
    merged = defaultdict(float)
    for seedId in seedIds:
        for key, value in index[vectorName].get(seedId, {}).items():
            merged[key] += value
    return normalized(merged)


def similarPhotos(session, seedIds, visibleFilter, limit):
    index = buildIndex(session, visibleFilter)
    seeds = [seedId for seedId in dict.fromkeys(seedIds) if seedId in index["photos"]]
    if not seeds:
        return []
    seedTags = mergedSeed(index, seeds, "tagVectors")
    seedCaption = mergedSeed(index, seeds, "captionVectors")
    seedPlaces = {placeId for seedId in seeds for placeId in index["places"].get(seedId, [])}
    scored = []
    for photoId in index["photos"]:
        if photoId in seeds:
            continue
        tagScore = cosine(seedTags, index["tagVectors"].get(photoId, {}))
        captionScore = cosine(seedCaption, index["captionVectors"].get(photoId, {}))
        score = TAG_SHARE * tagScore + CAPTION_SHARE * captionScore
        if score > 0:
            scored.append((score, photoId))
    scored.sort(key=lambda item: (-item[0], item[1]))
    results, perPlace = [], Counter()
    for score, photoId in scored:
        placeId = (index["places"].get(photoId) or [None])[0]
        if placeId and perPlace[placeId] >= MAX_PER_PLACE:
            continue
        perPlace[placeId] += 1
        shared = sorted(
            (tagId for tagId in index["rawTags"].get(photoId, {}) if tagId in seedTags),
            key=lambda tagId: (
                -DIMENSION_WEIGHTS.get(index["tags"][tagId].dimension, 0),
                -seedTags[tagId],
                tagId,
            ),
        )
        results.append(
            {
                "photo": index["photos"][photoId],
                "score": round(score, 4),
                "sharedTagIds": shared[:MAX_REASON_TAGS],
                "samePlace": bool(seedPlaces & set(index["places"].get(photoId, []))),
            }
        )
        if len(results) >= limit:
            break
    return results
