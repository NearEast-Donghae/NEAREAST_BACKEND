import math
import re
import statistics
import time
import weakref
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from sqlalchemy import func, select

from neareast_api.db.ai_entities import PhotoEmbedding
from neareast_api.db.entities import (
    Photo,
    PhotoLike,
    PhotoPlace,
    PhotoSave,
    PhotoTag,
    Place,
    PlaceTag,
    Tag,
)
from neareast_api.modules.agent.gazetteer import (
    SCOPE_RADIUS_METERS,
    WIDENED_RADIUS_METERS,
    Gazetteer,
    normalize,
    searchRadius,
)
from neareast_api.modules.catalog.similarity import cosine, normalized
from neareast_api.modules.planning.repository import distanceMeters

# Fewer results than this is treated as "nothing useful here" and the search reaches further.
MIN_RESULTS = 3
# Saves and likes change all day; the rest of the index is rebuilt as soon as the catalog changes.
INDEX_MAX_AGE_SECONDS = 300
CAPTION_PREVIEW_LENGTH = 90
SAME_SPOT_METERS = 40
APPROXIMATE_POSITION_PENALTY = 1.0
# Words a caption may use for what the user calls something else.
QUERY_SYNONYMS = [
    ("간판", "역명판", "안내판", "표지판"),
    ("노을", "일몰", "석양", "해질녘", "해질", "저녁노을"),
    ("일출", "해돋이", "해뜨는", "떠오르는"),
    ("야경", "밤", "불빛", "조명"),
    ("바다", "해변", "해안", "바닷가"),
    ("눈", "설경", "눈덮인"),
    ("기차", "열차", "철도"),
    ("골목", "골목길"),
]
# A place's kind, read from its name and description: the catalog has no category column.
CATEGORY_RULES = [
    ("stay", r"호텔|펜션|리조트|캠핑|캠프|숙박|게스트하우스|모텔|실버타운|한옥마을|동안재"),
    ("shop", r"올리브영|이마트|베스트샵|노스페이스|라이프워크|웰메이드|CU\s|직영점|대형점"),
    ("cafe", r"카페|베이커리|제빵|커피|책방"),
    (
        "food",
        r"횟집|식당|요리|맛집|해물탕|칼국수|순두부|한우|물회|탕수육|푸줏간|식육|대게|회센터|음식점",
    ),
]
POPULARITY_FULL_SCORE = 50
# Meaning-based match, measured against the phrase's own typical score: an embedding gives every
# photo some similarity to every phrase, so only the lift over the median says anything.
SEMANTIC_LIFT_FLOOR = 0.10
SEMANTIC_LIFT_FULL = 0.30
# A photo found by meaning alone, with no word or tag in common, must clear this.
SEMANTIC_ALONE_MIN = 0.45
SIMILAR_MEANING_SHARE = 0.6
SIMILAR_MAX_PER_PLACE = 2
SIMILAR_REASON_TAGS = 3
PHOTO_COUNT_FULL_SCORE = 100


@dataclass
class PhotoEntry:
    id: str
    title: str
    caption: str
    placeIds: list
    tags: dict
    latitude: float | None
    longitude: float | None
    precision: str | None
    vector: dict = field(default_factory=dict)
    saves: int = 0
    likes: int = 0

    @property
    def popularity(self):
        return min(1.0, math.log1p(self.saves * 2 + self.likes) / math.log1p(POPULARITY_FULL_SCORE))


@dataclass
class PlaceEntry:
    id: str
    name: str
    kind: str
    category: str
    latitude: float | None
    longitude: float | None
    description: str
    address: str
    tagIds: set
    vector: dict = field(default_factory=dict)
    photoIds: list = field(default_factory=list)
    photoTags: Counter = field(default_factory=Counter)

    @property
    def located(self):
        return self.latitude is not None


def reviewedSceneText(metadata):
    """Words of an accepted scene analysis: its description, elements, mood, light and weather."""
    scene = (metadata or {}).get("scene") or {}
    if scene.get("reviewStatus") != "accepted":
        return ""
    words = [
        *(scene.get("elements") or []),
        *(scene.get("mood") or []),
        *(
            value
            for value in (scene.get("timeOfDay"), scene.get("season"), scene.get("weather"))
            if value and value != "불명"
        ),
    ]
    return " ".join([scene.get("description") or "", *words]).strip()


def bigrams(text):
    tokens = re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}", text or "")
    return Counter(
        token[index : index + 2].lower() for token in tokens for index in range(len(token) - 1)
    )


def categorize(name, description, kind):
    if kind == "station":
        return "station"
    text = f"{name} {(description or '')[:200]}"
    for category, pattern in CATEGORY_RULES:
        if re.search(pattern, name) or (category != "shop" and re.search(pattern, text)):
            return category
    return "sight"


def point(entry):
    return {"latitude": entry.latitude, "longitude": entry.longitude}


class CatalogIndex:
    """Published photos and places prepared for search, held in memory.

    Six hundred photos fit comfortably; nothing here asks the database per query.
    """

    def __init__(self, session):
        self.builtAt = time.monotonic()
        self.tags = {tag.id: tag for tag in session.scalars(select(Tag))}
        placeRows = list(session.scalars(select(Place)))
        placeTags = defaultdict(set)
        for relation in session.scalars(select(PlaceTag)):
            placeTags[relation.placeId].add(relation.tagId)
        self.places = {
            place.id: PlaceEntry(
                place.id,
                place.name,
                place.kind,
                categorize(place.name, place.description, place.kind),
                place.latitude,
                place.longitude,
                place.description or "",
                place.address or "",
                placeTags[place.id],
            )
            for place in placeRows
        }
        photoRows = list(
            session.scalars(select(Photo).where(Photo.publicationStatus == "published"))
        )
        photoIds = {photo.id for photo in photoRows}
        photoPlaces = defaultdict(list)
        for relation in session.scalars(
            select(PhotoPlace).order_by(PhotoPlace.confidence.desc(), PhotoPlace.placeId)
        ):
            if relation.photoId in photoIds and relation.placeId in self.places:
                photoPlaces[relation.photoId].append(relation.placeId)
        photoTags = defaultdict(dict)
        for relation in session.scalars(select(PhotoTag)):
            if relation.photoId in photoIds and relation.tagId in self.tags:
                photoTags[relation.photoId][relation.tagId] = relation.confidence or 0.5
        saves = dict(
            session.execute(
                select(PhotoSave.photoId, func.count()).group_by(PhotoSave.photoId)
            ).all()
        )
        likes = dict(
            session.execute(
                select(PhotoLike.photoId, func.count()).group_by(PhotoLike.photoId)
            ).all()
        )
        photoCounts = Counter(placeId for places in photoPlaces.values() for placeId in places)
        self.gazetteer = Gazetteer(
            [
                {
                    "id": place.id,
                    "name": place.name,
                    "latitude": place.latitude,
                    "longitude": place.longitude,
                    "aliases": (place.extraMetadata or {}).get("aliases") or [],
                    "photoCount": photoCounts[place.id],
                }
                for place in placeRows
            ]
        )
        self.photos = {}
        grams = {}
        for photo in photoRows:
            metadata = photo.aiMetadata or {}
            caption = metadata.get("caption") or photo.description or ""
            # A description a reviewer accepted is searched along with the original one.
            sceneText = reviewedSceneText(metadata)
            latitude, longitude, precision = self.position(photo, photoPlaces[photo.id])
            self.photos[photo.id] = PhotoEntry(
                photo.id,
                photo.title,
                caption,
                photoPlaces[photo.id],
                photoTags[photo.id],
                latitude,
                longitude,
                precision,
                saves=saves.get(photo.id, 0),
                likes=likes.get(photo.id, 0),
            )
            grams[photo.id] = bigrams(f"{photo.title} {caption} {sceneText}")
        documentFrequency = Counter(gram for counts in grams.values() for gram in counts)
        total = max(len(grams), 1)
        self.idf = {
            gram: math.log((1 + total) / (1 + frequency)) + 1
            for gram, frequency in documentFrequency.items()
        }
        self.defaultIdf = math.log(1 + total) + 1
        for photoId, counts in grams.items():
            self.photos[photoId].vector = self.weigh(counts)
        for photo in sorted(self.photos.values(), key=lambda entry: (-entry.popularity, entry.id)):
            for placeId in photo.placeIds:
                self.places[placeId].photoIds.append(photo.id)
                self.places[placeId].photoTags.update(photo.tags.keys())
        for place in placeRows:
            aliases = " ".join((place.extraMetadata or {}).get("aliases") or [])
            self.places[place.id].vector = self.weigh(
                bigrams(f"{place.name} {aliases} {place.description or ''}")
            )
        # Vectors of different models cannot be compared, so each model keeps its own set.
        self.embeddings = defaultdict(dict)
        for row in session.scalars(select(PhotoEmbedding)):
            if row.photoId in self.photos:
                self.embeddings[(row.model, row.dimensions)][row.photoId] = array("d", row.vector)

    def position(self, photo, placeIds):
        if photo.cameraLatitude is not None:
            return photo.cameraLatitude, photo.cameraLongitude, "gps"
        for placeId in placeIds:
            place = self.places[placeId]
            if place.located:
                return place.latitude, place.longitude, "place"
        # "강원도 동해시 묵호진동" places a photo in a neighbourhood, never at a point.
        for dong in re.findall(r"[가-힣]+동(?![가-힣])", photo.locationText or ""):
            for targetId in self.gazetteer.keys.get(normalize(dong), {}):
                area = self.gazetteer.targets[targetId]
                if area.kind == "area":
                    return area.latitude, area.longitude, "approximate"
        return None, None, None

    def weigh(self, counts):
        return normalized(
            {gram: count * self.idf.get(gram, self.defaultIdf) for gram, count in counts.items()}
        )

    def queryVector(self, query):
        words = set(re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}", query or ""))
        for group in QUERY_SYNONYMS:
            if any(member in word or word in member for word in words for member in group):
                words.update(group)
        return self.weigh(bigrams(" ".join(sorted(words))))

    def impliedTags(self, query):
        """Tags whose name or alias the user wrote out ("일출 사진" means the sunrise tag)."""
        text = normalize(query)
        implied = set()
        for tag in self.tags.values():
            words = [tag.name, *(tag.aliases or [])]
            if any(len(normalize(word)) >= 2 and normalize(word) in text for word in words):
                implied.add(tag.id)
        return implied

    def placeName(self, photo):
        return self.places[photo.placeIds[0]].name if photo.placeIds else None


indexes = weakref.WeakKeyDictionary()


def fingerprint(session):
    return tuple(
        session.execute(
            select(
                select(func.count())
                .where(Photo.publicationStatus == "published")
                .scalar_subquery(),
                select(func.max(Photo.updatedAt)).scalar_subquery(),
                select(func.count()).select_from(PhotoTag).scalar_subquery(),
                select(func.count()).select_from(PhotoPlace).scalar_subquery(),
                select(func.count()).select_from(Place).scalar_subquery(),
                select(func.max(Place.updatedAt)).scalar_subquery(),
                select(func.count()).select_from(PhotoEmbedding).scalar_subquery(),
                select(func.max(PhotoEmbedding.createdAt)).scalar_subquery(),
            )
        ).one()
    )


def getIndex(session):
    """The search index for this database, rebuilt when the catalog changed or it grew old."""
    bind = session.get_bind()
    current = fingerprint(session)
    cached = indexes.get(bind)
    if (
        cached
        and cached[0] == current
        and time.monotonic() - cached[1].builtAt < INDEX_MAX_AGE_SECONDS
    ):
        return cached[1]
    index = CatalogIndex(session)
    indexes[bind] = (current, index)
    return index


def relevance(index, vector, tags, queryVector, wantedTags, impliedTags, meaning=0.0):
    """How well a photo or place matches what was asked for, 0 when nothing matches.

    `meaning` is the photo's meaning-based score for the phrase. It counts on its own only when
    it is strong; a weak one merely orders photos that already match by word or tag.
    """
    tagScore = (
        sum(tags.get(tagId, 0) for tagId in wantedTags) / len(wantedTags) if wantedTags else 0
    )
    impliedScore = (
        sum(tags.get(tagId, 0) for tagId in impliedTags) / len(impliedTags) if impliedTags else 0
    )
    textScore = min(1.0, cosine(queryVector, vector) * 2.5) if queryVector else 0
    worded = tagScore * 0.5 + impliedScore * 0.25 + textScore * 0.5
    if worded <= 0 and meaning < SEMANTIC_ALONE_MIN:
        return 0.0
    return tagScore * 0.5 + impliedScore * 0.25 + max(textScore, meaning) * 0.5 + meaning * 0.25


def dot(first, second):
    return sum(left * right for left, right in zip(first, second, strict=False))


def meaningScores(index, semantic):
    """Each photo's meaning-based score for an embedded phrase, between 0 and 1."""
    if not semantic:
        return {}
    vectors = index.embeddings.get(semantic["key"]) or {}
    if not vectors:
        return {}
    raw = {photoId: dot(semantic["vector"], vector) for photoId, vector in vectors.items()}
    typical = statistics.median(raw.values())
    span = SEMANTIC_LIFT_FULL - SEMANTIC_LIFT_FLOOR
    return {
        photoId: min(1.0, max(0.0, (value - typical - SEMANTIC_LIFT_FLOOR) / span))
        for photoId, value in raw.items()
    }


def searchPhotos(
    index,
    location=None,
    scope=None,
    radiusMeters=None,
    tagIds=(),
    query="",
    limit=12,
    semantic=None,
):
    wantedTags = [tagId for tagId in dict.fromkeys(tagIds) if tagId in index.tags]
    queryVector = index.queryVector(query)
    impliedTags = index.impliedTags(query) - set(wantedTags)
    meaning = meaningScores(index, semantic) if (query or "").strip() else {}
    filtered = bool(wantedTags or queryVector or impliedTags or meaning)
    radius = searchRadius(location, scope, radiusMeters) if location else None
    atPlace = location is not None and location.kind == "place" and radius is None
    geographic = location is not None and location.kind != "city" and not atPlace
    if geographic and not location.located:
        return {"error": "location_has_no_coordinates", "location": location.summary()}

    def collect(radius):
        hits = []
        for photo in index.photos.values():
            distance = None
            if atPlace and radius is None:
                if location.id not in photo.placeIds:
                    continue
            elif radius is not None:
                if photo.latitude is None:
                    continue
                distance = distanceMeters(point(location), point(photo))
                if distance > radius:
                    continue
            score = relevance(
                index,
                photo.vector,
                photo.tags,
                queryVector,
                wantedTags,
                impliedTags,
                meaning.get(photo.id, 0.0),
            )
            if filtered and score <= 0:
                continue
            proximity = 1 - distance / radius if distance is not None else 0
            if distance is not None and photo.precision == "approximate":
                # Known only to the neighbourhood: it may not be near the asked place at all.
                proximity = -APPROXIMATE_POSITION_PENALTY
            ofAnchor = location is not None and location.id in photo.placeIds
            hits.append(
                (
                    score + photo.popularity * 0.15 + proximity * 0.2 + ofAnchor * 0.1,
                    photo,
                    distance,
                )
            )
        return hits

    hits = collect(radius)
    widenedFrom = None
    # A place's own photos are an answer even when there are only one or two of them.
    enough = 1 if atPlace else MIN_RESULTS
    if location is not None and location.located and len(hits) < enough:
        # Nothing at the place itself, or too little inside the first circle: look further.
        wider = (
            SCOPE_RADIUS_METERS["nearby"]
            if radius is None
            else WIDENED_RADIUS_METERS
            if radius < WIDENED_RADIUS_METERS
            else None
        )
        if wider:
            widened = collect(wider)
            if len(widened) > len(hits):
                hits, widenedFrom, radius = widened, radius or 0, wider
    hits.sort(key=lambda hit: (-hit[0], hit[1].id))
    spread = widenedFrom is not None or not atPlace
    perPlaceLimit = max(2, math.ceil(limit / 4)) if spread else limit
    perPlace, items = Counter(), []
    for score, photo, distance in hits:
        placeId = photo.placeIds[0] if photo.placeIds else None
        if placeId and perPlace[placeId] >= perPlaceLimit:
            continue
        perPlace[placeId] += 1
        items.append(
            {
                "photoId": photo.id,
                "title": photo.title,
                "caption": photo.caption[:CAPTION_PREVIEW_LENGTH],
                "placeId": placeId,
                "placeName": index.placeName(photo),
                "distanceMeters": round(distance) if distance is not None else None,
                "locationPrecision": photo.precision,
                "tagIds": sorted(photo.tags, key=lambda tagId: -photo.tags[tagId])[:4],
                "score": round(score, 3),
            }
        )
        if len(items) >= limit:
            break
    return {
        "location": location.summary() if location else None,
        "radiusMeters": radius,
        "widenedFromMeters": widenedFrom,
        "matched": len(hits),
        "usedMeaning": bool(meaning),
        "items": items,
    }


def similarByMeaning(index, seedIds, key, limit):
    """Photos whose scene reads like the seeds', or None when the seeds have no embedding.

    Meaning carries most of the score and shared tags the rest. One place fills at most two
    slots, so "more like this" leads somewhere new.
    """
    vectors = index.embeddings.get(key) or {}
    seeds = [photoId for photoId in dict.fromkeys(seedIds) if photoId in vectors]
    if not seeds:
        return None
    centre = [sum(values) for values in zip(*(vectors[photoId] for photoId in seeds), strict=True)]
    length = math.sqrt(sum(value * value for value in centre)) or 1.0
    centre = [value / length for value in centre]
    seedTags = Counter()
    for photoId in seeds:
        seedTags.update(index.photos[photoId].tags)
    seedTagVector = normalized(dict(seedTags))
    seedPlaces = {placeId for photoId in seeds for placeId in index.photos[photoId].placeIds}
    scored = []
    for photoId, vector in vectors.items():
        if photoId in seeds:
            continue
        photo = index.photos[photoId]
        shared = cosine(seedTagVector, normalized(dict(photo.tags)))
        score = SIMILAR_MEANING_SHARE * dot(centre, vector) + (1 - SIMILAR_MEANING_SHARE) * shared
        scored.append((score, photoId))
    scored.sort(key=lambda item: (-item[0], item[1]))
    perPlace, results = Counter(), []
    for score, photoId in scored:
        photo = index.photos[photoId]
        placeId = photo.placeIds[0] if photo.placeIds else None
        if placeId and perPlace[placeId] >= SIMILAR_MAX_PER_PLACE:
            continue
        perPlace[placeId] += 1
        results.append(
            {
                "photoId": photoId,
                "score": round(score, 4),
                "sharedTagIds": sorted(
                    (tagId for tagId in photo.tags if tagId in seedTags),
                    key=lambda tagId: (-seedTags[tagId], tagId),
                )[:SIMILAR_REASON_TAGS],
                "samePlace": bool(seedPlaces & set(photo.placeIds)),
            }
        )
        if len(results) >= limit:
            break
    return results


def searchSpots(
    index,
    location=None,
    scope=None,
    radiusMeters=None,
    category="photo_spot",
    tagIds=(),
    query="",
    limit=8,
):
    wantedTags = [tagId for tagId in dict.fromkeys(tagIds) if tagId in index.tags]
    queryVector = index.queryVector(query)
    impliedTags = index.impliedTags(query) - set(wantedTags)
    filtered = bool(wantedTags or queryVector or impliedTags)
    geographic = location is not None and location.kind != "city"
    if geographic and not location.located:
        return {"error": "location_has_no_coordinates", "location": location.summary()}
    # "묵호역 스팟" asks for what is around the station: a single place has no spots inside it.
    radius = searchRadius(location, scope or "nearby", radiusMeters) if geographic else None

    def collect(radius):
        hits = []
        for place in index.places.values():
            if location is not None and place.id == location.id:
                continue
            if category == "photo_spot" and not place.photoIds:
                continue
            if category == "sight" and place.category not in {"sight", "station"}:
                continue
            if category in {"food", "cafe", "stay"} and place.category != category:
                continue
            if category == "any" and place.category == "shop" and not queryVector:
                continue
            distance = None
            if geographic:
                if not place.located:
                    continue
                distance = distanceMeters(point(location), point(place))
                if distance > radius:
                    continue
            tags = {tagId: 1.0 for tagId in place.tagIds}
            photoTotal = max(len(place.photoIds), 1)
            for tagId, count in place.photoTags.items():
                tags[tagId] = max(tags.get(tagId, 0), count / photoTotal)
            score = relevance(index, place.vector, tags, queryVector, wantedTags, impliedTags)
            if filtered and score <= 0:
                continue
            photoWeight = min(
                1.0, math.log1p(len(place.photoIds)) / math.log1p(PHOTO_COUNT_FULL_SCORE)
            )
            proximity = 1 - distance / radius if distance is not None else 0
            hits.append((score + photoWeight * 0.35 + proximity * 0.25, place, distance))
        return hits

    hits = collect(radius)
    widenedFrom = None
    if geographic and len(hits) < MIN_RESULTS and radius < WIDENED_RADIUS_METERS:
        widened = collect(WIDENED_RADIUS_METERS)
        if len(widened) > len(hits):
            hits, widenedFrom, radius = widened, radius, WIDENED_RADIUS_METERS
    hits.sort(key=lambda hit: (-hit[0], hit[1].name))
    items = []
    for score, place, distance in hits:
        # The same sight stored twice (an event at a venue, a trail through a park) is shown once.
        if any(
            place.located
            and chosen["latitude"] is not None
            and distanceMeters(point(place), chosen) < SAME_SPOT_METERS
            and (
                normalize(place.name) in normalize(chosen["name"])
                or normalize(chosen["name"]) in normalize(place.name)
            )
            for chosen in items
        ):
            continue
        items.append(
            {
                "placeId": place.id,
                "name": place.name,
                "category": place.category,
                "distanceMeters": round(distance) if distance is not None else None,
                "photoCount": len(place.photoIds),
                "photoIds": place.photoIds[:3],
                "tagIds": [tagId for tagId, _count in place.photoTags.most_common(3)]
                or sorted(place.tagIds)[:3],
                "latitude": place.latitude,
                "longitude": place.longitude,
                "score": round(score, 3),
            }
        )
        if len(items) >= limit:
            break
    return {
        "location": location.summary() if location else None,
        "radiusMeters": radius,
        "widenedFromMeters": widenedFrom,
        "category": category,
        "matched": len(hits),
        "items": items,
    }


# A stop is "on the way" when visiting it adds little to the straight line between two stops.
ON_THE_WAY_MIN_LEG_METERS = 300
ON_THE_WAY_MIN_ALLOWANCE_METERS = 250
ON_THE_WAY_ALLOWANCE_SHARE = 0.2


def spotsOnTheWay(index, placeIds, limit=3):
    """Photo spots lying between consecutive stops that the route passes anyway.

    Measured in straight lines, with no provider call: it says where a stop fits naturally,
    not how many minutes it adds.
    """
    stops = [index.places[placeId] for placeId in placeIds if placeId in index.places]
    stops = [stop for stop in stops if stop.located]
    visited = {stop.id for stop in stops}
    found = {}
    for origin, destination in zip(stops, stops[1:], strict=False):
        direct = distanceMeters(point(origin), point(destination))
        if direct < ON_THE_WAY_MIN_LEG_METERS:
            continue
        allowance = max(ON_THE_WAY_MIN_ALLOWANCE_METERS, direct * ON_THE_WAY_ALLOWANCE_SHARE)
        for place in index.places.values():
            if place.id in visited or not place.photoIds or not place.located:
                continue
            toOrigin = distanceMeters(point(origin), point(place))
            toDestination = distanceMeters(point(place), point(destination))
            if min(toOrigin, toDestination) < SAME_SPOT_METERS:
                continue
            extra = toOrigin + toDestination - direct
            if extra <= allowance and extra < found.get(place.id, {}).get("extraMeters", extra + 1):
                found[place.id] = {
                    "placeId": place.id,
                    "name": place.name,
                    "between": [origin.name, destination.name],
                    "betweenPlaceIds": [origin.id, destination.id],
                    "extraMeters": round(extra),
                    "basis": "straight_line",
                    "photoCount": len(place.photoIds),
                    "photoIds": place.photoIds[:2],
                }
    return sorted(found.values(), key=lambda item: (item["extraMeters"], -item["photoCount"]))[
        :limit
    ]
