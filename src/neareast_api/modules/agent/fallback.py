import re

from neareast_api.modules.agent.gazetteer import parseRadius, parseScope
from neareast_api.modules.agent.tools import CATEGORY_LABELS, runTool

PLAN_WORDS = r"일정|계획|코스|동선|루트|짜\s*줘"
SPOT_WORDS = r"스팟|명소|갈\s*만|가볼|볼\s*만|어디|장소|추천|맛집|식당|카페|숙소|호텔|뭐\s*있"
PHOTO_WORDS = r"사진|이미지|풍경|장면|보여"
CATEGORY_WORDS = [
    ("food", r"맛집|식당|밥집|먹을"),
    ("cafe", r"카페|커피"),
    ("stay", r"숙소|호텔|펜션|잘\s*곳"),
]
UNAVAILABLE = "지금은 Neary가 잠시 생각을 멈췄어요. 잠시 후 다시 말해 주세요."
SEARCH_ONLY = " 지금은 간단한 검색만 할 수 있어요."
HELP_SUGGESTIONS = ["묵호역 사진 보여줘", "추암 주변 사진 스팟 알려줘"]


def kilometres(metres):
    return f"{metres / 1000:g}km"


def describe(result, noun, counter):
    """One plain sentence for a search result, without a model."""
    if result.get("error") == "ambiguous_place":
        return "어느 곳인지 알려 주세요: " + ", ".join(result["options"]) + "."
    if result.get("error"):
        return "그 장소는 아직 지도에서 위치를 찾지 못했어요."
    count = len(result.get("photos") or result.get("spots") or [])
    if count == 0:
        return f"조건에 맞는 {noun}을 찾지 못했어요."
    location = result.get("location")
    if location is None:
        where = "동해에서 "
    elif result.get("radiusMeters") and location["kind"] == "place":
        where = f"{location['name']} 주변 {kilometres(result['radiusMeters'])} 안에서 "
    else:
        where = f"{location['name']}에서 "
    sentence = f"{where}{noun} {count}{counter}을 찾았어요."
    if result.get("widenedFromMeters") is not None:
        sentence += " 가까운 곳에 결과가 적어 범위를 넓혔어요."
    return sentence


def answerByRules(context, message):
    """A reply built without the model: a named place plus "사진" or "스팟" is still answerable."""
    if re.search(PLAN_WORDS, message):
        return {
            "reply": "지금은 일정을 만들 수 없어요. 잠시 후 다시 요청해 주세요.",
            "suggestions": HELP_SUGGESTIONS,
        }
    index = context.index
    location, rest = index.gazetteer.findInText(message)
    tagIds = sorted(index.impliedTags(rest))
    wantsSpots, wantsPhotos = re.search(SPOT_WORDS, message), re.search(PHOTO_WORDS, message)
    if not (location or tagIds) or not (wantsSpots or wantsPhotos):
        return {"reply": UNAVAILABLE, "suggestions": HELP_SUGGESTIONS}
    shared = {
        "near": location.name if location else None,
        "scope": parseScope(message),
        "radiusMeters": parseRadius(message),
        "tagIds": tagIds,
        "query": None,
        "limit": None,
    }
    if wantsSpots:
        category = next(
            (name for name, pattern in CATEGORY_WORDS if re.search(pattern, message)), "photo_spot"
        )
        result = runTool(context, "search_spots", {**shared, "category": category})
        reply = describe(result, CATEGORY_LABELS[category], "곳")
    else:
        result = runTool(context, "search_photos", shared)
        reply = describe(result, "사진", "장")
    return {"reply": reply + SEARCH_ONLY, "suggestions": []}
