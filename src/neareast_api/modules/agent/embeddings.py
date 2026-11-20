import hashlib
import math
import re
import threading
from collections import OrderedDict

from sqlalchemy import delete, select

from neareast_api.core.llm import AiFailure, OpenAiClient
from neareast_api.db.ai_entities import PhotoEmbedding
from neareast_api.db.base import utcNow
from neareast_api.db.entities import Photo, PhotoTag, Place, Tag

EMBEDDING_BATCH = 100
MIN_PLACE_NAME_LENGTH = 3
# Region words say where a photo is, not what it shows.
REGION_WORDS = ["강원특별자치도", "강원도", "동해시", "동해안", "동해"]
QUERY_CACHE_SIZE = 512
QUERY_TIMEOUT_SECONDS = 6
STORED_DECIMALS = 5


# What kind of thing a place is, read from the end of its name. The proper noun is dropped and
# this word is kept, so "묵호등대" still says "등대" and "천곡황금박쥐동굴" still says "동굴".
PLACE_KINDS = [
    ("해수욕장", "해수욕장"),
    ("전망대", "전망대"),
    ("스카이밸리", "전망대"),
    ("스카이워크", "스카이워크"),
    ("출렁다리", "출렁다리"),
    ("터미널", "터미널"),
    ("뮤지엄", "박물관"),
    ("캠핑장", "캠핑장"),
    ("조각공원", "조각공원"),
    ("공원", "공원"),
    ("시장", "시장"),
    ("등대", "등대"),
    ("동굴", "동굴"),
    ("계곡", "계곡"),
    ("폭포", "폭포"),
    ("해변", "해변"),
    ("바위", "바위"),
    ("마을", "마을"),
    ("향교", "향교"),
    ("담길", "골목길"),
    ("역", "기차역"),
    ("항", "항구"),
    ("산", "산"),
]


def compactName(name):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", re.sub(r"[(\[][^)\]]*[)\]]", "", name or ""))


def placeNameRules(names):
    """How to rewrite each place name, longest first, however a caption spaces it."""
    rules = {}
    for name in names:
        key = compactName(name)
        if len(key) < MIN_PLACE_NAME_LENGTH:
            continue
        kind = next((word for ending, word in PLACE_KINDS if key.endswith(ending)), "")
        rules[key] = kind
    for word in REGION_WORDS:
        rules[word] = ""
    return [
        (re.compile(r"\s*".join(re.escape(letter) for letter in key)), f" {kind} ")
        for key, kind in sorted(rules.items(), key=lambda item: -len(item[0]))
    ]


def embeddingText(photo, tagNames, rules):
    """What a photo shows, in words, with proper place names taken out.

    Search by place is done with coordinates. Leaving names in would make every photo of one
    place look alike and a sign at another station look unrelated.
    """
    metadata = photo.aiMetadata or {}
    scene = metadata.get("scene") or {}
    if scene.get("reviewStatus") != "accepted":
        scene = {}
    parts = [metadata.get("caption") or photo.description or "", scene.get("description") or ""]
    text = " ".join(part for part in parts if part)
    for pattern, kind in rules:
        text = pattern.sub(kind, text)
    words = [
        *tagNames,
        *(scene.get("elements") or []),
        *(scene.get("mood") or []),
        *(
            value
            for value in (scene.get("timeOfDay"), scene.get("weather"))
            if value and value != "불명"
        ),
    ]
    text = " ".join(text.split())
    if words:
        text += " 키워드: " + ", ".join(dict.fromkeys(words))
    return text.strip()


def textHash(text, model, dimensions):
    return hashlib.sha256(f"{model}:{dimensions}:{text}".encode()).hexdigest()


def unit(vector):
    length = math.sqrt(sum(value * value for value in vector))
    return tuple(value / length for value in vector) if length else tuple(vector)


def dot(first, second):
    return sum(left * right for left, right in zip(first, second, strict=False))


def refreshEmbeddings(session, client, settings, dryRun=False, force=False):
    """Embeds published photos whose description is new or changed; removes stale vectors."""
    model, dimensions = settings.embeddingModel, settings.embeddingDimensions
    tags = {tag.id: tag.name for tag in session.scalars(select(Tag))}
    photoTags = {}
    for photoId, tagId in session.execute(
        select(PhotoTag.photoId, PhotoTag.tagId).order_by(
            PhotoTag.confidence.desc(), PhotoTag.tagId
        )
    ):
        if tagId in tags:
            photoTags.setdefault(photoId, []).append(tags[tagId])
    rules = placeNameRules(list(session.scalars(select(Place.name))))
    photos = list(session.scalars(select(Photo).where(Photo.publicationStatus == "published")))
    stored = {row.photoId: row for row in session.scalars(select(PhotoEmbedding))}
    pending, empty = [], 0
    for photo in photos:
        text = embeddingText(photo, photoTags.get(photo.id, []), rules)
        if not text:
            empty += 1
            continue
        digest = textHash(text, model, dimensions)
        if force or photo.id not in stored or stored[photo.id].textHash != digest:
            pending.append((photo.id, text, digest))
    published = {photo.id for photo in photos}
    stale = [photoId for photoId in stored if photoId not in published]
    report = {
        "dryRun": dryRun,
        "model": model,
        "dimensions": dimensions,
        "photos": len(photos),
        "withoutText": empty,
        "upToDate": len(photos) - empty - len(pending),
        "embedded": 0,
        "removed": len(stale),
        "tokens": 0,
    }
    if dryRun:
        report["toEmbed"] = len(pending)
        return report
    for start in range(0, len(pending), EMBEDDING_BATCH):
        batch = pending[start : start + EMBEDDING_BATCH]
        result = client.embed([text for _photoId, text, _digest in batch], model, dimensions)
        report["tokens"] += result["tokens"]
        for (photoId, _text, digest), vector in zip(batch, result["vectors"], strict=True):
            values = [round(value, STORED_DECIMALS) for value in unit(vector)]
            row = stored.get(photoId)
            if row is None:
                session.add(
                    PhotoEmbedding(
                        photoId=photoId,
                        model=model,
                        dimensions=dimensions,
                        textHash=digest,
                        vector=values,
                    )
                )
            else:
                row.model, row.dimensions, row.textHash = model, dimensions, digest
                row.vector, row.createdAt = values, utcNow()
            report["embedded"] += 1
        # Each batch is kept, so a failure later does not throw away what was already paid for.
        session.flush()
    if stale:
        session.execute(delete(PhotoEmbedding).where(PhotoEmbedding.photoId.in_(stale)))
    session.flush()
    return report


class QueryEmbedder:
    """Turns a search phrase into a vector, remembering recent phrases.

    A failed or unavailable embedding returns None: the search then runs on words and tags alone.
    """

    def __init__(self, settings, client=None):
        self.settings = settings
        self.client = client or OpenAiClient(settings)
        self.cache = OrderedDict()
        self.lock = threading.Lock()

    def __call__(self, text):
        phrase = " ".join((text or "").split())
        if not phrase or not self.settings.openaiApiKey.get_secret_value():
            return None
        key = (self.settings.embeddingModel, self.settings.embeddingDimensions, phrase)
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
        try:
            result = self.client.embed(
                [phrase],
                self.settings.embeddingModel,
                self.settings.embeddingDimensions,
                timeoutSeconds=QUERY_TIMEOUT_SECONDS,
            )
        except AiFailure:
            return None
        vector = unit(result["vectors"][0])
        with self.lock:
            self.cache[key] = vector
            while len(self.cache) > QUERY_CACHE_SIZE:
                self.cache.popitem(last=False)
        return vector
