import re
from dataclasses import dataclass

# Named parts of Donghae that are not a single place. The centre is the middle of the listed
# member places as stored, so an area follows its places when their coordinates are corrected.
AREAS = [
    {
        "id": "area_mukho",
        "name": "묵호",
        "aliases": ["묵호권", "묵호동", "묵호진동", "발한동", "묵호일대"],
        "members": ["묵호항", "논골담길", "묵호역", "묵호등대", "동쪽바다중앙시장"],
        "radiusMeters": 1500,
    },
    {
        "id": "area_eodal",
        "name": "어달",
        "aliases": ["어달동", "어달리"],
        "members": ["어달항", "어달해변"],
        "radiusMeters": 1000,
    },
    {
        "id": "area_daejin",
        "name": "대진",
        "aliases": ["대진동", "대진항"],
        "members": ["대진마을", "대진 해수욕장"],
        "radiusMeters": 1000,
    },
    {
        "id": "area_mangsang",
        "name": "망상",
        "aliases": ["망상동", "망상해변"],
        "members": ["망상해수욕장", "노봉해변"],
        "radiusMeters": 2000,
    },
    {
        "id": "area_cheongok",
        "name": "천곡",
        "aliases": ["천곡동", "동해시내", "시내"],
        "members": ["천곡황금박쥐동굴", "냉천공원", "동해문화원"],
        "radiusMeters": 1500,
    },
    {
        "id": "area_chuam",
        "name": "추암",
        "aliases": ["추암동", "추암일대"],
        "members": ["촛대바위", "추암해변", "추암조각공원", "동해 해암정"],
        "radiusMeters": 1200,
    },
    {
        "id": "area_bukpyeong",
        "name": "북평",
        "aliases": ["북평동", "북평장"],
        "members": ["북평민속시장", "북평성당"],
        "radiusMeters": 1500,
    },
    {
        "id": "area_mureung",
        "name": "무릉",
        "aliases": ["무릉계곡일대", "삼화동", "삼화"],
        "members": ["무릉계곡", "삼화사", "무릉별유천지"],
        "radiusMeters": 3000,
    },
]
CITY_NAMES = {"동해", "동해시", "동해전체", "동해시전체", "강원도동해시", "강원특별자치도동해시"}

# "주변" means the same distance every time, so answers are predictable and testable.
SCOPE_RADIUS_METERS = {"walkable": 800, "nearby": 3000}
PLACE_AREA_RADIUS_METERS = 1500
WIDENED_RADIUS_METERS = 5000
MIN_RADIUS_METERS, MAX_RADIUS_METERS = 200, 20000
WALKING_METERS_PER_MINUTE = 80

# An area's own name outranks a place's nickname: "묵호" is the town, not the station.
SCORE_NAME, SCORE_AREA, SCORE_ALIAS, SCORE_AREA_ALIAS = 1.0, 0.97, 0.95, 0.9
LOCATED_TWIN_SCORE = 0.8
# Below this a match is a coincidence ("여행" inside a long course title), not a name.
MIN_SCORE = 0.7
FUZZY_SCORE = 0.82
AMBIGUITY_MARGIN = 0.05
MIN_PARTIAL_LENGTH = 2

HANGUL_BASE, HANGUL_LAST = 0xAC00, 0xD7A3
INITIALS = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
MEDIALS = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
FINALS = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"


def normalize(text):
    """Lower-cased text without spaces, brackets or punctuation: the form names are compared in."""
    return re.sub(r"[^0-9a-z가-힣]", "", (text or "").lower())


def jamo(text):
    """Hangul syllables split into letters, so one mistyped letter counts as one edit."""
    letters = []
    for character in text:
        code = ord(character)
        if HANGUL_BASE <= code <= HANGUL_LAST:
            offset = code - HANGUL_BASE
            letters.append(INITIALS[offset // 588])
            letters.append(MEDIALS[offset % 588 // 28])
            final = FINALS[offset % 28]
            if final != " ":
                letters.append(final)
        else:
            letters.append(character)
    return "".join(letters)


def editDistance(first, second, limit):
    if abs(len(first) - len(second)) > limit:
        return limit + 1
    previous = list(range(len(second) + 1))
    for row, left in enumerate(first, start=1):
        current = [row]
        for column, right in enumerate(second, start=1):
            current.append(
                min(
                    previous[column] + 1,
                    current[column - 1] + 1,
                    previous[column - 1] + (left != right),
                )
            )
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def parseRadius(text):
    """An explicit distance in the user's words, in metres, or None."""
    text = (text or "").lower()
    kilometres = re.search(r"(\d+(?:\.\d+)?)\s*(?:km|㎞|킬로미터|킬로|키로)", text)
    if kilometres:
        metres = float(kilometres.group(1)) * 1000
    else:
        plain = re.search(r"(\d+)\s*(?:m(?![a-z])|미터)", text)
        walk = re.search(r"(?:걸어서|도보로?)\s*(\d+)\s*분|(\d+)\s*분\s*(?:거리|이내|안)", text)
        if plain:
            metres = float(plain.group(1))
        elif walk:
            metres = float(walk.group(1) or walk.group(2)) * WALKING_METERS_PER_MINUTE
        else:
            return None
    return int(min(max(metres, MIN_RADIUS_METERS), MAX_RADIUS_METERS))


def parseScope(text):
    """How wide the user's wording reaches around a named place, or None when it says nothing."""
    text = text or ""
    if re.search(r"바로\s*앞|코앞|걸어서|도보", text):
        return "walkable"
    if re.search(r"주변|근처|인근|근방|부근|가까운|가까이|옆", text):
        return "nearby"
    if re.search(r"일대|쪽|동네", text):
        return "area"
    return None


@dataclass(frozen=True)
class Location:
    kind: str  # place | area | city
    id: str
    name: str
    latitude: float | None = None
    longitude: float | None = None
    radiusMeters: int | None = None
    matchedBy: str = "name"
    photoCount: int = 0

    @property
    def located(self):
        return self.latitude is not None

    def summary(self):
        return {"kind": self.kind, "id": self.id, "name": self.name, "matchedBy": self.matchedBy}


@dataclass(frozen=True)
class Resolution:
    status: str  # resolved | ambiguous | unknown
    location: Location | None = None
    options: tuple = ()


class Gazetteer:
    """Every name a user may call a place or an area by, built from the stored places."""

    def __init__(self, places):
        self.targets = {}
        self.keys = {}
        byName = {normalize(place["name"]): place for place in places}
        for place in places:
            location = Location(
                "place",
                place["id"],
                place["name"],
                place["latitude"],
                place["longitude"],
                photoCount=place.get("photoCount", 0),
            )
            self.targets[location.id] = location
            self.addKey(place["name"], location.id, SCORE_NAME)
            # "무릉계곡 용추폭포(강원)" is also asked for without its bracketed note.
            self.addKey(re.sub(r"[(\[][^)\]]*[)\]]", "", place["name"]), location.id, SCORE_NAME)
            for alias in place.get("aliases") or []:
                self.addKey(alias, location.id, SCORE_ALIAS)
        for area in AREAS:
            members = [
                byName[normalize(member)]
                for member in area["members"]
                if normalize(member) in byName and byName[normalize(member)]["latitude"] is not None
            ]
            if not members:
                continue
            location = Location(
                "area",
                area["id"],
                area["name"],
                sum(member["latitude"] for member in members) / len(members),
                sum(member["longitude"] for member in members) / len(members),
                area["radiusMeters"],
            )
            self.targets[location.id] = location
            self.addKey(area["name"], location.id, SCORE_AREA)
            for alias in area["aliases"]:
                self.addKey(alias, location.id, SCORE_AREA_ALIAS)
        self.city = Location("city", "city_donghae", "동해시")
        self.targets[self.city.id] = self.city
        for name in CITY_NAMES:
            self.addKey(name, self.city.id, SCORE_NAME)

    def addKey(self, text, targetId, score):
        key = normalize(text)
        if len(key) >= MIN_PARTIAL_LENGTH:
            self.keys.setdefault(key, {})
            self.keys[key][targetId] = max(score, self.keys[key].get(targetId, 0))

    def candidates(self, text):
        query = normalize(text)
        if len(query) < MIN_PARTIAL_LENGTH:
            return []
        scores = {}

        def offer(targetId, score, matchedBy):
            if score > scores.get(targetId, (0, ""))[0]:
                scores[targetId] = (score, matchedBy)

        for targetId, score in self.keys.get(query, {}).items():
            offer(targetId, score, "name" if score in (SCORE_NAME, SCORE_AREA) else "alias")
        # A name that only matches a record without coordinates still looks for its located twin
        # ("추암촛대바위(추암해수욕장)" without a position, "촛대바위" with one).
        if not any(
            self.targets[targetId].kind != "place" or self.targets[targetId].located
            for targetId in scores
        ):
            queryJamo = jamo(query)
            for key, targets in self.keys.items():
                matchedBy = "partial"
                if key == query:
                    continue
                if query in key:
                    partial = 0.6 + 0.3 * len(query) / len(key)
                elif key in query:
                    partial = 0.75 + 0.15 * len(key) / len(query)
                else:
                    # One slip per eight letters: enough for a typo, not for another name.
                    allowed = max(1, len(queryJamo) // 8)
                    if len(query) < 3 or editDistance(queryJamo, jamo(key), allowed) > allowed:
                        continue
                    partial, matchedBy = FUZZY_SCORE, "fuzzy"
                for targetId, base in targets.items():
                    offer(targetId, round(partial * base, 4), matchedBy)
        ranked = sorted(scores.items(), key=lambda item: (-item[1][0], self.targets[item[0]].name))
        return [
            (self.targets[targetId], score, matchedBy)
            for targetId, (score, matchedBy) in ranked
            if score >= MIN_SCORE
        ]

    def resolve(self, text):
        query = normalize(text)
        if query not in self.keys:
            # "동해 전망대" is "전망대" said with the city in front; the city adds nothing to it.
            for city in sorted(CITY_NAMES, key=len, reverse=True):
                inner = query[len(city) :]
                if query.startswith(city) and len(inner) >= MIN_PARTIAL_LENGTH:
                    resolution = self.resolveName(inner)
                    if resolution.status != "unknown":
                        return resolution
        return self.resolveName(text)

    def resolveName(self, text):
        ranked = self.candidates(text)
        if not ranked:
            return Resolution("unknown")
        best, bestScore, matchedBy = ranked[0]
        if best.kind == "place" and not best.located:
            # The same sight is sometimes stored twice; the record with a position is the usable one.
            located = [
                item
                for item in ranked
                if item[0].kind == "place" and item[0].located and item[1] >= LOCATED_TWIN_SCORE
            ]
            if located:
                best, bestScore, matchedBy = located[0]
        exact = matchedBy in {"name", "alias"}
        rivals = [
            location
            for location, score, _matchedBy in ranked
            if location.id != best.id
            and bestScore - score <= AMBIGUITY_MARGIN + 1e-9
            and (location.kind != "place" or location.located)
            and not samePoint(location, best)
        ]
        # A full name is never a question. A fragment is, when several places share it and
        # none stands out as the one with far more photos.
        if (
            rivals
            and not exact
            and any(rival.photoCount * 3 >= best.photoCount for rival in rivals)
        ):
            return Resolution("ambiguous", options=(best, *rivals[:3]))
        return Resolution(
            "resolved",
            Location(
                best.kind,
                best.id,
                best.name,
                best.latitude,
                best.longitude,
                best.radiusMeters,
                matchedBy,
                best.photoCount,
            ),
        )

    def findInText(self, text):
        """The longest known name written inside a free sentence, with what is left of it."""
        query = normalize(text)
        found = max((key for key in self.keys if key in query), key=len, default=None)
        if found is None:
            return None, text
        resolution = self.resolve(found)
        if resolution.status != "resolved":
            return None, text
        pattern = r"\s*".join(re.escape(character) for character in found)
        return resolution.location, re.sub(pattern, " ", text, count=1, flags=re.IGNORECASE)


def samePoint(first, second):
    return (
        first.latitude is not None
        and second.latitude is not None
        and abs(first.latitude - second.latitude) < 0.0005
        and abs(first.longitude - second.longitude) < 0.0005
    )


def searchRadius(location, scope, explicitMeters):
    """Metres to search around a location, by fixed rules; None means the place itself or all."""
    if location.kind == "city":
        # The whole city has no centre to measure from.
        return None
    if explicitMeters:
        return int(min(max(explicitMeters, MIN_RADIUS_METERS), MAX_RADIUS_METERS))
    if location.kind == "area":
        return max(location.radiusMeters, SCOPE_RADIUS_METERS.get(scope, 0))
    if scope in SCOPE_RADIUS_METERS:
        return SCOPE_RADIUS_METERS[scope]
    if scope == "area":
        return PLACE_AREA_RADIUS_METERS
    return None
