import hashlib
import json
import logging
import math
from datetime import timedelta
from urllib.parse import quote

import httpx

from neareast_api.core.llm import AiFailure
from neareast_api.core.repository import insertOnce
from neareast_api.db.ai_entities import RouteCache
from neareast_api.db.base import asUtc, utcNow
from neareast_api.modules.planning.lighting import KST

logger = logging.getLogger(__name__)

# A walking path between two fixed points does not change with the clock, so it is kept.
CACHE_LIFETIMES = {
    "walk": timedelta(days=365),
    "car": timedelta(hours=24),
    "public_transit": timedelta(hours=6),
}
NO_ROUTE_LIFETIME = timedelta(hours=24)
TRANSIT_BUCKET_MINUTES = 10
REQUEST_TIMEOUT_SECONDS = 8
# After a key or quota rejection every further call would fail the same way.
BLOCK_SECONDS = 300
BLOCKING_STATUSES = {401, 403, 429}
blockedUntil = {}


def checkedNumber(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def checkedLine(points):
    return (
        isinstance(points, list)
        and len(points) >= 2
        and all(
            isinstance(point, (list, tuple))
            and len(point) >= 2
            and isinstance(point[0], (int, float))
            and isinstance(point[1], (int, float))
            and math.isfinite(point[0])
            and math.isfinite(point[1])
            and -180 <= point[0] <= 180
            and -90 <= point[1] <= 90
            for point in points
        )
    )


def parseTransit(payload):
    routes = []
    for itinerary in payload.get("metaData", {}).get("plan", {}).get("itineraries", []):
        seconds, distance = itinerary.get("totalTime"), itinerary.get("totalDistance")
        if not checkedNumber(seconds) or not checkedNumber(distance):
            continue
        segments, details, inService = [], [], True
        for leg in itinerary.get("legs", []):
            mode = leg.get("mode")
            if mode != "WALK" and leg.get("service") == 0:
                inService = False
            rawShapes = (
                [leg.get("passShape", {}).get("linestring", "")]
                if leg.get("passShape")
                else [step.get("linestring", "") for step in leg.get("steps", [])]
            )
            for rawShape in rawShapes:
                try:
                    points = [list(map(float, pair.split(","))) for pair in rawShape.split()]
                except (ValueError, AttributeError):
                    continue
                if checkedLine(points):
                    segments.append(points)
            details.append(
                {
                    "mode": mode,
                    "route": leg.get("route"),
                    "service": leg.get("service"),
                    "seconds": leg.get("sectionTime"),
                    "start": leg.get("start", {}).get("name"),
                    "end": leg.get("end", {}).get("name"),
                }
            )
        walkSeconds = itinerary.get("totalWalkTime", 0)
        if inService and segments and checkedNumber(walkSeconds):
            routes.append(
                {
                    "durationSeconds": int(seconds),
                    "distanceMeters": int(distance),
                    "walkingSeconds": int(walkSeconds),
                    "geometry": {"type": "MultiLineString", "coordinates": segments},
                    "segments": details,
                    "provider": "tmap_transit",
                    "sourceUrl": "https://transit.tmapmobility.com/docs/routes",
                }
            )
    if not routes:
        raise AiFailure("transit_route_unavailable")
    return min(routes, key=lambda route: route["durationSeconds"])


def parseRoad(payload, mode):
    features = payload.get("features", [])
    if not features:
        raise AiFailure("road_route_unavailable")
    properties = features[0].get("properties", {})
    seconds, distance = properties.get("totalTime"), properties.get("totalDistance")
    lines = [
        feature["geometry"]["coordinates"]
        for feature in features
        if feature.get("geometry", {}).get("type") == "LineString"
        and checkedLine(feature["geometry"].get("coordinates"))
    ]
    if not lines or not checkedNumber(seconds) or not checkedNumber(distance):
        raise AiFailure("road_route_invalid")
    return {
        "durationSeconds": int(seconds),
        "distanceMeters": int(distance),
        "walkingSeconds": int(seconds) if mode == "walk" else 0,
        "geometry": {"type": "MultiLineString", "coordinates": lines},
        "segments": [],
        "provider": "tmap_" + mode,
        "sourceUrl": "https://openapi.sk.com/products/detail?svcSeq=4",
    }


def providerErrorCode(response):
    # TMAP explains a rejected request as {"error": {"code": "3102", ...}}.
    try:
        code = str(response.json().get("error", {}).get("code", ""))
    except (ValueError, AttributeError):
        code = ""
    return code if code.isalnum() and len(code) <= 12 else ""


def cacheId(origin, destination, mode, departureAt):
    keyPayload = [
        origin["placeId"],
        origin["latitude"],
        origin["longitude"],
        destination["placeId"],
        destination["latitude"],
        destination["longitude"],
        mode,
    ]
    if mode == "public_transit":
        # Timetables depend on the departure time; walking and driving geometry do not.
        local = departureAt.astimezone(KST)
        bucket = local.minute - local.minute % TRANSIT_BUCKET_MINUTES
        keyPayload.append(local.strftime("%Y%m%d%H") + f"{bucket:02d}")
    return hashlib.sha256(json.dumps(keyPayload).encode()).hexdigest()


# The provider refused for a reason that has nothing to do with these two places.
ESTIMATED_WHEN = {
    "tmap_http_401",
    "tmap_http_403",
    "tmap_http_429",
    "tmap_key_missing",
    "transit_key_missing",
    "route_call_budget_exhausted",
    "tmap_connection_or_response_error",
}
# Roads are longer than the straight line between two points.
DETOUR_FACTOR = 1.4
# Door to door, in metres per second: a walk, a drive through town with lights, a bus with its wait.
ESTIMATE_SPEEDS = {"walk": 1.2, "car": 7.0, "public_transit": 4.0}
ESTIMATE_NOTICE = (
    "경로 조회를 쓸 수 없어 직선거리로 어림한 값입니다. 실제 거리와 시간은 다를 수 있습니다."
)


def estimatedRoute(origin, destination, mode, reason):
    """A stand-in for a route the provider would not give. Never stored: the next request asks again."""
    earthRadius = 6371000
    latitudes = math.radians(origin["latitude"]), math.radians(destination["latitude"])
    halfLatitude = (latitudes[1] - latitudes[0]) / 2
    halfLongitude = math.radians(destination["longitude"] - origin["longitude"]) / 2
    arc = (
        math.sin(halfLatitude) ** 2
        + math.cos(latitudes[0]) * math.cos(latitudes[1]) * math.sin(halfLongitude) ** 2
    )
    meters = 2 * earthRadius * math.asin(math.sqrt(arc)) * DETOUR_FACTOR
    seconds = int(meters / ESTIMATE_SPEEDS[mode])
    return {
        "durationSeconds": seconds,
        "distanceMeters": int(meters),
        # Unknown for a bus ride; a long guess here would wrongly trip the walking limit.
        "walkingSeconds": seconds if mode == "walk" else 0,
        "geometry": None,
        "segments": [],
        "provider": "estimate",
        "estimated": True,
        "estimateReason": reason,
        "sourceUrl": None,
        "fetchedAt": utcNow().isoformat(),
        "validUntil": None,
        "cached": False,
        "notice": ESTIMATE_NOTICE,
    }


class TmapRoutes:
    def __init__(self, session, settings):
        self.session = session
        self.settings = settings
        self.calls = 0

    def cachedRoute(self, origin, destination, departureAt, mode):
        """A stored route without calling the provider, or None."""
        cached = self.session.get(RouteCache, cacheId(origin, destination, mode, departureAt))
        if cached and asUtc(cached.validUntil) > utcNow() and "failure" not in cached.payload:
            return {**cached.payload, "cached": True}
        return None

    def store(self, identifier, payload, lifetime):
        now = utcNow()
        cached = self.session.get(RouteCache, identifier)
        if cached:
            cached.payload, cached.fetchedAt, cached.validUntil = payload, now, now + lifetime
        else:
            insertOnce(
                self.session,
                RouteCache,
                {
                    "id": identifier,
                    "payload": payload,
                    "fetchedAt": now,
                    "validUntil": now + lifetime,
                },
            )
        self.session.flush()

    def findRoute(self, origin, destination, departureAt, mode):
        try:
            return self.providerRoute(origin, destination, departureAt, mode)
        except AiFailure as error:
            if not self.settings.routeEstimateFallback or error.code not in ESTIMATED_WHEN:
                raise
            logger.warning("TMAP %s route estimated after %s", mode, error.code)
            return estimatedRoute(origin, destination, mode, error.code)

    def providerRoute(self, origin, destination, departureAt, mode):
        if origin["placeId"] == destination["placeId"]:
            return {
                "durationSeconds": 0,
                "distanceMeters": 0,
                "walkingSeconds": 0,
                "geometry": None,
                "provider": "same_place",
                "sourceUrl": None,
                "segments": [],
                "fetchedAt": utcNow().isoformat(),
            }
        identifier = cacheId(origin, destination, mode, departureAt)
        cached = self.session.get(RouteCache, identifier)
        if cached and asUtc(cached.validUntil) > utcNow():
            if "failure" in cached.payload:
                raise AiFailure(cached.payload["failure"])
            return {**cached.payload, "cached": True}
        isTransit = mode == "public_transit"
        key = self.settings.tmapTransitApiKey if isTransit else self.settings.tmapApiKey
        if not key.get_secret_value():
            raise AiFailure("transit_key_missing" if isTransit else "tmap_key_missing")
        blocked = blockedUntil.get(isTransit)
        if blocked and blocked[0] > utcNow():
            raise AiFailure(blocked[1])
        if self.calls >= self.settings.maxRouteCalls:
            raise AiFailure("route_call_budget_exhausted")
        body = {
            "startX": str(origin["longitude"]),
            "startY": str(origin["latitude"]),
            "endX": str(destination["longitude"]),
            "endY": str(destination["latitude"]),
        }
        if isTransit:
            endpoint = "https://apis.openapi.sk.com/transit/routes"
            body.update(
                {
                    "count": 3,
                    "lang": 0,
                    "format": "json",
                    "searchDttm": departureAt.astimezone(KST).strftime("%Y%m%d%H%M"),
                }
            )
        else:
            endpoint = "https://apis.openapi.sk.com/tmap/routes" + (
                "/pedestrian" if mode == "walk" else ""
            )
            body.update(
                {
                    "reqCoordType": "WGS84GEO",
                    "resCoordType": "WGS84GEO",
                    "startName": quote(origin["name"], safe=""),
                    "endName": quote(destination["name"], safe=""),
                }
            )
        self.calls += 1
        try:
            response = httpx.post(
                endpoint,
                params=None if isTransit else {"version": 1},
                headers={"appKey": key.get_secret_value(), "Accept": "application/json"},
                json=body,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError:
            # httpx messages can carry request details; only the code is kept.
            logger.warning("TMAP %s route failed: tmap_connection_error", mode)
            raise AiFailure("tmap_connection_or_response_error") from None
        failure = None
        if response.status_code in BLOCKING_STATUSES:
            failure = f"tmap_http_{response.status_code}"
            blockedUntil[isTransit] = (utcNow() + timedelta(seconds=BLOCK_SECONDS), failure)
        elif response.status_code >= 400 or response.status_code == 204:
            providerCode = providerErrorCode(response)
            failure = (
                f"tmap_error_{providerCode}"
                if providerCode
                else f"tmap_http_{response.status_code}"
            )
            if response.status_code in {204, 400}:
                # The provider answered that these two points have no route: do not ask again today.
                self.store(identifier, {"failure": failure}, NO_ROUTE_LIFETIME)
        if failure:
            logger.warning(
                "TMAP %s route failed: %s (%s -> %s)",
                mode,
                failure,
                origin["placeId"],
                destination["placeId"],
            )
            raise AiFailure(failure)
        try:
            result = (
                parseTransit(response.json()) if isTransit else parseRoad(response.json(), mode)
            )
        except (ValueError, TypeError, AttributeError, KeyError):
            logger.warning("TMAP %s route failed: tmap_invalid_response", mode)
            raise AiFailure("tmap_connection_or_response_error") from None
        now = utcNow()
        lifetime = CACHE_LIFETIMES[mode]
        result.update(
            {
                "fetchedAt": now.isoformat(),
                "validUntil": (now + lifetime).isoformat(),
                "requestedDepartureAt": departureAt.isoformat(),
                "cached": False,
                "notice": "예상 소요시간입니다. 정확한 승차 시각·미래 교통상황·주차는 별도 확인이 필요합니다.",
            }
        )
        self.store(identifier, result, lifetime)
        return result
