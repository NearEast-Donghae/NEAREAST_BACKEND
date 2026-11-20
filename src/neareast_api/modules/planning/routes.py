import hashlib
import json
import math
from datetime import timedelta
from urllib.parse import quote

import httpx

from neareast_api.core.llm import AiFailure
from neareast_api.core.repository import insertOnce
from neareast_api.db.ai_entities import RouteCache
from neareast_api.db.base import asUtc, utcNow
from neareast_api.modules.planning.lighting import KST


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


class TmapRoutes:
    def __init__(self, session, settings):
        self.session = session
        self.settings = settings
        self.calls = 0

    def findRoute(self, origin, destination, departureAt, mode):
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
        keyPayload = [
            origin["placeId"],
            origin["latitude"],
            origin["longitude"],
            destination["placeId"],
            destination["latitude"],
            destination["longitude"],
            mode,
            departureAt.astimezone(KST).strftime("%Y%m%d%H%M"),
        ]
        cacheId = hashlib.sha256(json.dumps(keyPayload).encode()).hexdigest()
        cached = self.session.get(RouteCache, cacheId)
        if cached and asUtc(cached.validUntil) > utcNow():
            return {**cached.payload, "cached": True}
        if self.calls >= self.settings.maxRouteCalls:
            raise AiFailure("route_call_budget_exhausted")
        isTransit = mode == "public_transit"
        key = self.settings.tmapTransitApiKey if isTransit else self.settings.tmapApiKey
        if not key.get_secret_value():
            raise AiFailure("transit_key_missing" if isTransit else "tmap_key_missing")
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
                timeout=15,
            )
            if response.status_code >= 400:
                raise AiFailure(f"tmap_http_{response.status_code}")
            result = (
                parseTransit(response.json()) if isTransit else parseRoad(response.json(), mode)
            )
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
            raise AiFailure("tmap_connection_or_response_error") from None
        now = utcNow()
        result.update(
            {
                "fetchedAt": now.isoformat(),
                "validUntil": (now + timedelta(minutes=5)).isoformat(),
                "requestedDepartureAt": departureAt.isoformat(),
                "cached": False,
                "notice": "예상 소요시간입니다. 정확한 승차 시각·미래 교통상황·주차는 별도 확인이 필요합니다.",
            }
        )
        if cached:
            cached.payload, cached.fetchedAt, cached.validUntil = (
                result,
                now,
                now + timedelta(minutes=5),
            )
        else:
            insertOnce(
                self.session,
                RouteCache,
                {
                    "id": cacheId,
                    "payload": result,
                    "fetchedAt": now,
                    "validUntil": now + timedelta(minutes=5),
                },
            )
        self.session.flush()
        return result
