import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from conftest import register
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from neareast_api.core.config import Settings
from neareast_api.core.llm import AiFailure
from neareast_api.db.ai_entities import RouteCache
from neareast_api.db.base import utcNow
from neareast_api.db.entities import Photo, PhotoPlace, Place
from neareast_api.modules.planning import routes as routesModule
from neareast_api.modules.planning.dto import SpotIntent
from neareast_api.modules.planning.lighting import KST
from neareast_api.modules.planning.preview import bestOrder, previewRoute, warmWalkingRoutes
from neareast_api.modules.planning.repository import restaurantsNear
from neareast_api.modules.planning.routes import TmapRoutes, parseRoad
from neareast_api.modules.planning.scheduler import (
    candidateOrders,
    routeForLeg,
    scheduleDay,
    trimToFit,
    walkingLimitSeconds,
)

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "tmap_pedestrian.json").read_text())
SECRET = "test-app-key-never-logged"
LIGHTHOUSE = {"placeId": "lighthouse", "name": "등대", "latitude": 37.5548, "longitude": 129.1185}
ALLEY = {"placeId": "alley", "name": "골목", "latitude": 37.5522, "longitude": 129.1183}
HARBOR = {"placeId": "harbor", "name": "항구", "latitude": 37.5503, "longitude": 129.1125}
VALLEY = {"placeId": "valley", "name": "계곡", "latitude": 37.4631, "longitude": 129.0193}


class Provider:
    """Stands in for the TMAP endpoint and records every request it receives."""

    def __init__(self, monkeypatch, responder=None):
        self.requests = []
        self.responder = responder or (lambda request: httpx.Response(200, json=SAMPLE))
        monkeypatch.setattr(routesModule.httpx, "post", self.post)
        routesModule.blockedUntil.clear()

    def post(self, url, **options):
        self.requests.append({"url": url, **options})
        result = self.responder(self.requests[-1])
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def session(app):
    with app.state.sessionFactory() as session:
        session.add_all(
            Place(
                id=stop["placeId"],
                name=stop["name"],
                kind="poi",
                latitude=stop["latitude"],
                longitude=stop["longitude"],
                coordinateStatus="approximate",
            )
            for stop in (LIGHTHOUSE, ALLEY, HARBOR, VALLEY)
        )
        session.add(Place(id="nowhere", name="좌표 없음", kind="poi"))
        session.commit()
        yield session


def settings(**overrides):
    return Settings(tmapApiKey=SECRET, **overrides)


def testPedestrianSampleGivesTotalsAndJoinedPath():
    route = parseRoad(SAMPLE, "walk")
    assert (route["distanceMeters"], route["durationSeconds"]) == (593, 456)
    assert route["walkingSeconds"] == 456 and route["provider"] == "tmap_walk"
    points = [point for line in route["geometry"]["coordinates"] for point in line]
    assert points[0] == [129.1155, 37.5488] and points[-1] == [129.1165, 37.5517]
    assert len(points) == 6


def testWalkingRouteIsRequestedOnceAndThenServedFromCache(session, monkeypatch):
    provider = Provider(monkeypatch)
    first = TmapRoutes(session, settings()).findRoute(LIGHTHOUSE, ALLEY, utcNow(), "walk")
    session.commit()
    request = provider.requests[0]
    assert request["url"].endswith("/tmap/routes/pedestrian")
    assert request["headers"]["appKey"] == SECRET
    assert request["json"]["startX"] == "129.1185" and request["json"]["endY"] == "37.5522"
    assert request["json"]["reqCoordType"] == "WGS84GEO"
    assert first["cached"] is False

    # A later request at another time of day, from a fresh session, must not call again.
    with Session(session.get_bind()) as later:
        again = TmapRoutes(later, settings())
        second = again.findRoute(LIGHTHOUSE, ALLEY, utcNow().replace(hour=3), "walk")
        assert again.calls == 0
    assert second["cached"] is True and second["durationSeconds"] == 456
    assert len(provider.requests) == 1
    # The opposite direction is its own route.
    TmapRoutes(session, settings()).findRoute(ALLEY, LIGHTHOUSE, utcNow(), "walk")
    assert len(provider.requests) == 2


def testMovedPlaceIsRoutedAgain(session, monkeypatch):
    provider = Provider(monkeypatch)
    routes = TmapRoutes(session, settings())
    routes.findRoute(LIGHTHOUSE, ALLEY, utcNow(), "walk")
    routes.findRoute(LIGHTHOUSE, {**ALLEY, "latitude": 37.5530}, utcNow(), "walk")
    assert len(provider.requests) == 2


@pytest.mark.parametrize(
    ("response", "code", "blocks"),
    [
        (httpx.Response(401, json={"error": {"code": "INVALID_API_KEY"}}), "tmap_http_401", True),
        (httpx.Response(403, text="Forbidden"), "tmap_http_403", True),
        (httpx.Response(429, json={"error": {"code": "QUOTA_EXCEEDED"}}), "tmap_http_429", True),
        (
            httpx.Response(400, json={"error": {"code": "3102", "message": "no route"}}),
            "tmap_error_3102",
            False,
        ),
        (httpx.Response(204), "tmap_http_204", False),
        (httpx.Response(500, text="oops"), "tmap_http_500", False),
        (httpx.Response(200, json={"features": []}), "road_route_unavailable", False),
        (httpx.Response(200, text="<html>"), "tmap_connection_or_response_error", False),
        (
            httpx.ConnectTimeout(f"timeout with {SECRET}"),
            "tmap_connection_or_response_error",
            False,
        ),
    ],
)
def testFailuresAreCodedLoggedWithoutKeyAndStopRepeatedCalls(
    session, monkeypatch, caplog, response, code, blocks
):
    provider = Provider(monkeypatch, lambda request: response)
    routes = TmapRoutes(session, settings())
    with caplog.at_level(logging.WARNING), pytest.raises(AiFailure) as failure:
        routes.findRoute(LIGHTHOUSE, ALLEY, utcNow(), "walk")
    assert failure.value.code == code
    assert failure.value.__cause__ is None
    assert SECRET not in caplog.text and SECRET not in str(failure.value)
    if code.startswith("tmap_"):
        assert "route failed" in caplog.text
    with pytest.raises(AiFailure) as repeated:
        routes.findRoute(LIGHTHOUSE, HARBOR, utcNow(), "walk")
    # A rejected key or an exhausted quota is not retried leg after leg.
    assert (len(provider.requests) == 1) is blocks
    if blocks:
        assert repeated.value.code == code


def testNoRouteAnswerIsRememberedForTheDay(session, monkeypatch):
    provider = Provider(
        monkeypatch, lambda request: httpx.Response(400, json={"error": {"code": "3102"}})
    )
    routes = TmapRoutes(session, settings())
    for _attempt in range(2):
        with pytest.raises(AiFailure) as failure:
            routes.findRoute(LIGHTHOUSE, ALLEY, utcNow(), "walk")
        assert failure.value.code == "tmap_error_3102"
    assert len(provider.requests) == 1
    assert routes.cachedRoute(LIGHTHOUSE, ALLEY, utcNow(), "walk") is None


def testMissingKeyAndCallBudgetNeverReachTheProvider(session, monkeypatch):
    provider = Provider(monkeypatch)
    with pytest.raises(AiFailure) as missing:
        TmapRoutes(session, Settings()).findRoute(LIGHTHOUSE, ALLEY, utcNow(), "walk")
    assert missing.value.code == "tmap_key_missing"
    limited = TmapRoutes(session, settings(maxRouteCalls=1))
    limited.findRoute(LIGHTHOUSE, ALLEY, utcNow(), "walk")
    with pytest.raises(AiFailure) as exhausted:
        limited.findRoute(LIGHTHOUSE, HARBOR, utcNow(), "walk")
    assert exhausted.value.code == "route_call_budget_exhausted"
    assert len(provider.requests) == 1


def testPreviewJoinsLegsInGivenOrderAndMarksFarLegsAsDrive(session, monkeypatch):
    provider = Provider(monkeypatch)
    result = previewRoute(session, settings(), ["lighthouse", "alley", "valley"])
    assert result["order"] == ["lighthouse", "alley", "valley"] and result["optimized"] is False
    walk, drive = result["legs"]
    assert (walk["source"], walk["travelHint"]) == ("tmap", "walk")
    assert (walk["distanceMeters"], walk["durationSeconds"]) == (593, 456)
    assert walk["path"][0] == [129.1155, 37.5488] and len(walk["path"]) == 6
    # 12 km inland: shown as a drive, with a straight-line distance and no invented time.
    assert (drive["source"], drive["travelHint"]) == ("straight_line", "drive")
    assert drive["durationSeconds"] is None and 10000 < drive["distanceMeters"] < 14000
    assert drive["path"] == [[129.1183, 37.5522], [129.0193, 37.4631]]
    assert result["source"] == "mixed" and result["totalDurationSeconds"] is None
    assert result["totalDistanceMeters"] == 593 + drive["distanceMeters"]
    assert len(provider.requests) == 1


def testPreviewFallsBackToStraightLinePerLeg(session, monkeypatch):
    def responder(request):
        if request["json"]["endX"] == str(HARBOR["longitude"]):
            return httpx.Response(400, json={"error": {"code": "3102"}})
        return httpx.Response(200, json=SAMPLE)

    Provider(monkeypatch, responder)
    result = previewRoute(session, settings(), ["lighthouse", "alley", "harbor"])
    routed, fallback = result["legs"]
    assert routed["source"] == "tmap"
    assert (fallback["source"], fallback["travelHint"]) == ("straight_line", "walk")
    assert fallback["fallbackReason"] == "tmap_error_3102" and fallback["durationSeconds"] is None
    assert result["source"] == "mixed"

    Provider(monkeypatch, lambda request: httpx.Response(429, text="quota"))
    session.execute(RouteCache.__table__.delete())
    quota = previewRoute(session, settings(), ["lighthouse", "alley", "harbor"])
    assert quota["source"] == "straight_line"
    assert {leg["fallbackReason"] for leg in quota["legs"]} == {"tmap_http_429"}
    assert quota["routeApiCalls"] == 1

    routed = previewRoute(session, Settings(), ["lighthouse", "alley"])
    assert routed["legs"][0]["fallbackReason"] == "tmap_key_missing"


def testOrderRecommendationKeepsTheFirstPlaceAndSpendsNoCallsOnRanking(session, monkeypatch):
    class Walks:
        def __init__(self, stored=None):
            self.calls, self.stored = 0, stored or {}

        def cachedRoute(self, origin, destination, departureAt, mode):
            seconds = self.stored.get((origin["placeId"], destination["placeId"]))
            return {"durationSeconds": seconds} if seconds else None

        def findRoute(self, origin, destination, departureAt, mode):
            self.calls += 1
            return {
                "durationSeconds": 100,
                "distanceMeters": 120,
                "walkingSeconds": 100,
                "geometry": {
                    "type": "MultiLineString",
                    "coordinates": [[[129.1, 37.5], [129.2, 37.6]]],
                },
            }

    walks = Walks()
    result = previewRoute(
        session, settings(), ["lighthouse", "harbor", "alley"], optimize=True, routeProvider=walks
    )
    # The alley lies between the lighthouse and the harbor.
    assert result["order"] == ["lighthouse", "alley", "harbor"] and result["optimized"] is True
    # Three places, two legs: nothing was fetched just to compare orders.
    assert walks.calls == 2 and result["source"] == "tmap"

    untouched = Walks()
    kept = previewRoute(
        session, settings(), ["lighthouse", "harbor", "alley"], routeProvider=untouched
    )
    assert kept["order"] == ["lighthouse", "harbor", "alley"] and untouched.calls == 2

    # A stored walking time outranks the straight-line guess: here the stairs make the alley slow.
    stairs = Walks(stored={("lighthouse", "alley"): 3000, ("alley", "harbor"): 3000})
    detour = previewRoute(
        session, settings(), ["lighthouse", "alley", "harbor"], optimize=True, routeProvider=stairs
    )
    assert detour["order"] == ["lighthouse", "harbor", "alley"] and stairs.calls == 2


def testBestOrderMatchesExhaustiveSearchBeyondExactLimit():
    count = 10
    points = [(index * 37 % 11, index * 53 % 7) for index in range(count)]
    costs = [[abs(a[0] - b[0]) + abs(a[1] - b[1]) for b in points] for a in points]
    order = bestOrder(count, costs)
    assert order[0] == 0 and sorted(order) == list(range(count))
    greedy, remaining = [0], set(range(1, count))
    while remaining:
        nearest = min(remaining, key=lambda index: (costs[greedy[-1]][index], index))
        greedy.append(nearest)
        remaining.remove(nearest)
    cost = lambda path: sum(costs[a][b] for a, b in zip(path, path[1:], strict=False))  # noqa: E731
    assert cost(order) <= cost(greedy)


def testDriveStaysDriveAndTransitWalksOnlyShortHops():
    class Recorder:
        def __init__(self, walkSeconds=400, walkFails=False):
            self.modes, self.walkSeconds, self.walkFails = [], walkSeconds, walkFails

        def findRoute(self, origin, destination, departureAt, mode):
            self.modes.append(mode)
            if mode == "walk" and self.walkFails:
                raise AiFailure("tmap_error_3102")
            seconds = self.walkSeconds if mode == "walk" else 200
            return {"durationSeconds": seconds, "walkingSeconds": seconds if mode == "walk" else 0}

    # Two spots 290 m apart: a driver still drives, with a single provider call.
    driver = Recorder()
    assert routeForLeg(driver, LIGHTHOUSE, ALLEY, utcNow(), "car", 1200)[1] == "car"
    assert driver.modes == ["car"]
    rider = Recorder()
    assert routeForLeg(rider, LIGHTHOUSE, ALLEY, utcNow(), "public_transit", 1200)[1] == "walk"
    assert rider.modes == ["walk"]
    far = Recorder()
    assert routeForLeg(far, LIGHTHOUSE, VALLEY, utcNow(), "public_transit", 1200)[1] == (
        "public_transit"
    )
    assert far.modes == ["public_transit"]
    # Too long a walk for this traveller, or no footpath: transit is asked after all.
    tiring = Recorder(walkSeconds=1500)
    assert routeForLeg(tiring, LIGHTHOUSE, ALLEY, utcNow(), "public_transit", 1200)[1] == (
        "public_transit"
    )
    blocked = Recorder(walkFails=True)
    assert routeForLeg(blocked, LIGHTHOUSE, ALLEY, utcNow(), "public_transit", 1200)[1] == (
        "public_transit"
    )


def testRoutesEndpointRequiresLoginAndValidPlaces(client, app, session, monkeypatch):
    Provider(monkeypatch)
    app.state.settings = settings()
    body = {"placeIds": ["lighthouse", "alley"]}
    assert client.post("/api/v1/routes", json=body).status_code == 401
    credentials = register(client)
    response = client.post("/api/v1/routes", json=body, headers=credentials)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["source"] == "tmap" and payload["totalDurationSeconds"] == 456
    assert SECRET not in response.text
    with app.state.sessionFactory() as check:
        assert check.scalar(select(func.count()).select_from(RouteCache)) == 1
    post = lambda placeIds: client.post(  # noqa: E731
        "/api/v1/routes", json={"placeIds": placeIds}, headers=credentials
    )
    assert post(["lighthouse"]).status_code == 422
    assert post(["lighthouse", "missing"]).status_code == 404
    noCoordinates = post(["lighthouse", "nowhere"])
    assert noCoordinates.status_code == 422
    assert noCoordinates.json()["detail"]["placeIds"] == ["nowhere"]


def testWarmingStoresNearbyPairsOnceAndFlagsSuspiciousDetours(session, monkeypatch):
    for index, stop in enumerate((LIGHTHOUSE, ALLEY, VALLEY)):
        session.add(
            Photo(
                id=f"warm-{index}",
                title="사진",
                imageUrl="https://example.org/a.jpg",
                rightsStatus="licensed",
                publicationStatus="published",
            )
        )
        session.flush()
        session.add(
            PhotoPlace(photoId=f"warm-{index}", placeId=stop["placeId"], relation="subject")
        )
    session.flush()
    provider = Provider(monkeypatch)
    preview = warmWalkingRoutes(session, settings(), dryRun=True)
    # 등대↔골목 both ways; the valley is out of walking range and the harbor has no photo.
    assert (preview["places"], preview["pairs"], preview["remaining"]) == (3, 2, 2)
    assert provider.requests == []
    first = warmWalkingRoutes(session, settings())
    assert (first["fetched"], first["remaining"], first["failed"]) == (2, 0, {})
    # 593 m of walking for a 290 m straight line is fine; nothing is flagged.
    assert first["suspicious"] == []
    again = warmWalkingRoutes(session, settings())
    assert (again["alreadyStored"], again["fetched"]) == (2, 0) and len(provider.requests) == 2

    session.execute(RouteCache.__table__.delete())
    Provider(monkeypatch, lambda request: httpx.Response(429, text="quota"))
    stopped = warmWalkingRoutes(session, settings())
    assert stopped["failed"] == {"tmap_http_429": 1} and stopped["remaining"] == 2


@pytest.mark.skipif(
    not (os.environ.get("NEAREAST_TMAP_API_KEY") or os.environ.get("NEAREAST_TMAP_APP_KEY")),
    reason="needs a real TMAP app key in the environment",
)
def testLivePedestrianRoute(session):
    routesModule.blockedUntil.clear()
    route = TmapRoutes(session, Settings.fromEnv()).findRoute(LIGHTHOUSE, ALLEY, utcNow(), "walk")
    assert 100 < route["distanceMeters"] < 3000 and route["durationSeconds"] > 0
    assert route["geometry"]["coordinates"]


def testAppKeySpellingIsAcceptedAsTheTmapKey(monkeypatch):
    monkeypatch.delenv("NEAREAST_TMAP_API_KEY", raising=False)
    monkeypatch.setenv("NEAREAST_TMAP_APP_KEY", SECRET)
    assert Settings.fromEnv().tmapApiKey.get_secret_value() == SECRET
    monkeypatch.setenv("NEAREAST_TMAP_API_KEY", "preferred-key")
    assert Settings.fromEnv().tmapApiKey.get_secret_value() == "preferred-key"


class ModeRoutes:
    """Answers per mode so a test can tell which mode each leg really used."""

    def __init__(self, stored=None):
        self.calls, self.modes, self.stored = 0, [], stored or {}

    def cachedRoute(self, origin, destination, departureAt, mode):
        seconds = self.stored.get((origin["placeId"], destination["placeId"], mode))
        return {"durationSeconds": seconds} if seconds else None

    def findRoute(self, origin, destination, departureAt, mode):
        self.calls += 1
        self.modes.append(mode)
        seconds = {"walk": 420, "car": 900, "public_transit": 1500}[mode]
        return {
            "durationSeconds": seconds,
            "distanceMeters": seconds * 2,
            "walkingSeconds": {"walk": 420, "car": 0, "public_transit": 300}[mode],
            "geometry": {
                "type": "MultiLineString",
                "coordinates": [[[129.1, 37.5], [129.2, 37.6]]],
            },
            "segments": [{"mode": "BUS", "route": "111"}] if mode == "public_transit" else [],
        }


@pytest.mark.parametrize(
    ("mode", "hint", "nearMode", "nearSeconds"),
    [("car", "drive", "car", 900), ("public_transit", "transit", "walk", 420)],
)
def testPreviewUsesTheChosenModeAndTransitWalksShortHops(
    session, mode, hint, nearMode, nearSeconds
):
    provider = ModeRoutes()
    result = previewRoute(
        session, settings(), ["lighthouse", "alley", "valley"], routeProvider=provider, mode=mode
    )
    near, far = result["legs"]
    assert (near["mode"], near["durationSeconds"]) == (nearMode, nearSeconds)
    assert (far["mode"], far["travelHint"], far["source"]) == (mode, hint, "tmap")
    assert provider.modes == [nearMode, mode] and result["mode"] == mode
    assert result["totalDurationSeconds"] == nearSeconds + far["durationSeconds"]
    assert far["segments"] == (
        [{"mode": "BUS", "route": "111"}] if mode == "public_transit" else []
    )


def testPreviewInCarModeFallsBackPerLegAndRanksWithoutSpendingCarCalls(session):
    class NoCar(ModeRoutes):
        def findRoute(self, origin, destination, departureAt, mode):
            self.calls += 1
            self.modes.append(mode)
            raise AiFailure("tmap_http_429")

    provider = NoCar()
    result = previewRoute(
        session,
        settings(),
        ["lighthouse", "valley", "harbor"],
        optimize=True,
        routeProvider=provider,
        mode="car",
    )
    # The harbor is next to the lighthouse, so it is visited before the drive inland.
    assert result["order"] == ["lighthouse", "harbor", "valley"] and result["optimized"] is True
    assert {leg["mode"] for leg in result["legs"]} == {"car"}
    assert {leg["travelHint"] for leg in result["legs"]} == {"drive"}
    assert {leg["fallbackReason"] for leg in result["legs"]} == {"tmap_http_429"}
    # Ranking the three places asked for nothing; only the two legs were attempted, by car.
    assert provider.modes == ["car", "car"]
    assert result["source"] == "straight_line" and result["totalDurationSeconds"] is None


def testWalkingTripRejectsLegsTooFarToWalkWithoutCallingTheProvider():
    provider = ModeRoutes()
    limit = walkingLimitSeconds("walk", "medium")
    assert limit == 3600 and walkingLimitSeconds("car", "medium") == 2400
    assert routeForLeg(provider, LIGHTHOUSE, HARBOR, utcNow(), "walk", limit)[1] == "walk"
    with pytest.raises(AiFailure) as tooFar:
        routeForLeg(provider, LIGHTHOUSE, VALLEY, utcNow(), "walk", limit)
    assert tooFar.value.code == "walking_limit_exceeded" and provider.modes == ["walk"]


def testRoutesEndpointAcceptsModeAndRejectsUnknownOnes(client, app, session, monkeypatch):
    provider = Provider(monkeypatch)
    app.state.settings = settings()
    credentials = register(client)
    post = lambda body: client.post("/api/v1/routes", json=body, headers=credentials)  # noqa: E731
    driven = post({"placeIds": ["lighthouse", "alley"], "mode": "car"})
    assert driven.status_code == 200 and driven.json()["legs"][0]["mode"] == "car"
    assert provider.requests[-1]["url"].endswith("/tmap/routes")
    assert post({"placeIds": ["lighthouse", "alley"], "mode": "bicycle"}).status_code == 422
    timed = post({"placeIds": ["lighthouse", "alley"], "departureAt": "2027-05-01T10:00:00+09:00"})
    assert timed.status_code == 200


def testPlannerTriesOneOrderAtATimeAndStopsAtTheFirstThatFits():
    def stop(place):
        return {
            **place,
            "required": False,
            "sources": [],
            "coordinateStatus": "approximate",
            "accessStatus": "unknown",
        }

    def spot(place):
        return (
            SpotIntent(
                placeId=place["placeId"],
                dayIndex=0,
                stayMinutes=30,
                lightBand="any",
                reason=place["name"],
            ),
            stop(place),
        )

    spots = [spot(ALLEY), spot(LIGHTHOUSE)]
    # The model's order is as short as any other, so it is the one tried first.
    assert candidateOrders(spots, stop(HARBOR), stop(HARBOR))[0] == tuple(spots)
    # An order that returns to the coast between two inland neighbours is overruled.
    temple = {"placeId": "temple", "name": "절", "latitude": 37.4635, "longitude": 129.0142}
    zigzag = [spot(VALLEY), spot(LIGHTHOUSE), spot(temple)]
    first = candidateOrders(zigzag, stop(HARBOR), stop(HARBOR))[0]
    assert [candidate["placeId"] for _intent, candidate in first].index("lighthouse") != 1

    provider = ModeRoutes()
    start = utcNow().astimezone(KST).replace(hour=9, minute=0) + timedelta(days=1)
    result = scheduleDay(
        spots, stop(HARBOR), stop(HARBOR), start, start + timedelta(hours=9), "car", None, provider
    )
    assert result["feasible"] and result["alternativesChecked"] == 1
    # Two stops and the return: three routes, all by car, none for the order that was not used.
    assert provider.modes == ["car"] * 3
    assert {leg["mode"] for leg in result["legs"]} == {"car"}


def plannedStop(place):
    return {
        **place,
        "required": False,
        "sources": [],
        "coordinateStatus": "approximate",
        "accessStatus": "unknown",
    }


def plannedSpot(place, lightBand="any", stayMinutes=60):
    intent = SpotIntent(
        placeId=place["placeId"],
        dayIndex=0,
        stayMinutes=stayMinutes,
        lightBand=lightBand,
        reason=place["name"],
    )
    return intent, plannedStop(place)


class TenMinuteDrives:
    def __init__(self):
        self.calls = 0

    def findRoute(self, origin, destination, departureAt, mode):
        self.calls += 1
        return {
            "durationSeconds": 600,
            "distanceMeters": 3000,
            "walkingSeconds": 0,
            "geometry": None,
        }


def tomorrowAt(hour, minute=0):
    day = utcNow().astimezone(KST) + timedelta(days=1)
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


def clockTimes(items, *fields):
    return [
        tuple(datetime.fromisoformat(item[field]).strftime("%H:%M") for field in fields)
        for item in items
    ]


def testVisitOrderIsTheShortestWayThroughUnlessAStopFollowsTheLight():
    harbor = plannedStop(HARBOR)

    def placeIds(order):
        return [candidate["placeId"] for _intent, candidate in order]

    # Alley, then inland to the valley, then back up to the lighthouse beside the alley.
    wandering = [plannedSpot(ALLEY), plannedSpot(VALLEY), plannedSpot(LIGHTHOUSE)]
    natural = placeIds(candidateOrders(wandering, harbor, harbor)[0])
    assert abs(natural.index("alley") - natural.index("lighthouse")) == 1
    # The same order is kept when the lighthouse is wanted at dusk: the light decides.
    atDusk = [plannedSpot(ALLEY), plannedSpot(VALLEY), plannedSpot(LIGHTHOUSE, "evening_golden")]
    assert placeIds(candidateOrders(atDusk, harbor, harbor)[0]) == ["alley", "valley", "lighthouse"]


def testMealHoursAreLeftFreeBetweenStops():
    routes = TenMinuteDrives()
    spots = [plannedSpot(ALLEY), plannedSpot(LIGHTHOUSE), plannedSpot(VALLEY)]
    harbor = plannedStop(HARBOR)
    order = [
        candidate["placeId"] for _intent, candidate in candidateOrders(spots, harbor, harbor)[0]
    ]
    day = scheduleDay(spots, harbor, harbor, tomorrowAt(10), tomorrowAt(21), "car", None, routes)
    assert day["feasible"] and day["mealBreaksOmitted"] is False
    # 10:00 start; the second stop ends at 12:50, inside the lunch hours, so lunch follows it.
    assert clockTimes(day["stops"], "arrivalAt", "departureAt") == [
        ("10:25", "11:25"),
        ("11:50", "12:50"),
        ("14:15", "15:15"),
    ]
    lunch = day["breaks"][0]
    assert clockTimes(day["breaks"], "startsAt", "endsAt") == [("12:50", "13:50")]
    assert (lunch["kind"], lunch["meal"], lunch["label"]) == ("meal", "lunch", "점심 식사")
    assert lunch["afterPlaceId"] == order[1] and "식당은 정하지 않았" in lunch["note"]
    # Travel resumes after the meal.
    assert clockTimes(day["legs"], "departureAt")[2] == ("13:50",)
    assert routes.calls == 4

    late = [plannedSpot(ALLEY, stayMinutes=150), plannedSpot(LIGHTHOUSE, stayMinutes=120)]
    evening = scheduleDay(
        late, harbor, harbor, tomorrowAt(13), tomorrowAt(21), "car", None, TenMinuteDrives()
    )
    # Setting out at 13:00 means lunch is behind; the only break is dinner, before heading back.
    assert [item["meal"] for item in evening["breaks"]] == ["dinner"]
    assert clockTimes(evening["breaks"], "startsAt") == [("18:20",)]
    assert evening["breaks"][0]["afterPlaceId"] == evening["stops"][-1]["placeId"]


def testMealBreakIsDroppedAndReportedWhenTheDayIsTooFull():
    spots = [plannedSpot(ALLEY), plannedSpot(LIGHTHOUSE), plannedSpot(VALLEY)]
    harbor = plannedStop(HARBOR)
    tight = scheduleDay(
        spots, harbor, harbor, tomorrowAt(10), tomorrowAt(14, 40), "car", None, TenMinuteDrives()
    )
    assert tight["feasible"] and tight["breaks"] == [] and tight["mealBreaksOmitted"] is True
    assert clockTimes(tight["stops"], "arrivalAt")[2] == ("13:15",)
    impossible = scheduleDay(
        spots, harbor, harbor, tomorrowAt(10), tomorrowAt(14), "car", None, TenMinuteDrives()
    )
    # A day too short for the stays as asked is still planned, with the stays cut short...
    assert impossible["feasible"] and impossible["relaxed"] == "light_and_stay"
    assert impossible["mealBreaksOmitted"] is True
    stays = [
        (datetime.fromisoformat(stop["departureAt"]) - datetime.fromisoformat(stop["arrivalAt"]))
        for stop in impossible["stops"]
    ]
    assert all(timedelta(minutes=15) <= stay < timedelta(minutes=60) for stay in stays)
    # ...and only refused when even the shortest visits cannot fit.
    hopeless = scheduleDay(
        spots, harbor, harbor, tomorrowAt(10), tomorrowAt(11), "car", None, TenMinuteDrives()
    )
    assert hopeless["feasible"] is False
    assert "trip_end_exceeded" in hopeless["reasons"]
    # A stop whose light has already passed is visited anyway: the light is a wish, not a rule.
    afterSunrise = scheduleDay(
        [plannedSpot(ALLEY, lightBand="sunrise")],
        harbor,
        harbor,
        tomorrowAt(10),
        tomorrowAt(14),
        "car",
        None,
        TenMinuteDrives(),
    )
    assert afterSunrise["feasible"] and afterSunrise["relaxed"] == "light"
    assert clockTimes(afterSunrise["stops"], "arrivalAt") == [("10:25",)]
    # A day that ends before any meal hour has nothing to omit.
    morning = scheduleDay(
        spots[:1], harbor, harbor, tomorrowAt(9), tomorrowAt(11), "car", None, TenMinuteDrives()
    )
    assert morning["breaks"] == [] and morning["mealBreaksOmitted"] is False


def testPreviewLooksUpEachLegAtTheTimeTheTravellerGetsThere(session):
    class Clocked:
        calls = 0

        def __init__(self):
            self.departures = []

        def cachedRoute(self, origin, destination, departureAt, mode):
            return None

        def findRoute(self, origin, destination, departureAt, mode):
            self.departures.append((destination["placeId"], mode, departureAt))
            return {
                "durationSeconds": 1500,
                "distanceMeters": 9000,
                "walkingSeconds": 300,
                "geometry": {
                    "type": "MultiLineString",
                    "coordinates": [[[129.1, 37.5], [129.2, 37.6]]],
                },
                "segments": [],
            }

    start = tomorrowAt(10)
    provider = Clocked()
    result = previewRoute(
        session,
        settings(),
        ["lighthouse", "valley", "harbor"],
        routeProvider=provider,
        mode="public_transit",
        departureAt=start,
    )
    # The second bus is looked up for 10:25, when the first one has arrived, not for 10:00 again.
    assert [moment for _place, _mode, moment in provider.departures] == [
        start,
        start + timedelta(minutes=25),
    ]
    assert [leg["departureAt"] for leg in result["legs"]] == [
        start.isoformat(),
        (start + timedelta(minutes=25)).isoformat(),
    ]

    class FirstLegFails(Clocked):
        def findRoute(self, origin, destination, departureAt, mode):
            if destination["placeId"] == "valley":
                self.departures.append((destination["placeId"], mode, departureAt))
                raise AiFailure("transit_route_unavailable")
            return super().findRoute(origin, destination, departureAt, mode)

    broken = FirstLegFails()
    fallback = previewRoute(
        session,
        settings(),
        ["lighthouse", "valley", "harbor"],
        routeProvider=broken,
        mode="public_transit",
        departureAt=start,
    )
    # A straight-line leg has no travel time to add, so the next leg keeps the last known moment.
    assert fallback["legs"][0]["durationSeconds"] is None
    assert broken.departures[-1][2] == start


def testQuotaRefusalBecomesALabelledEstimateOnlyWhenAskedFor(app):
    harbor, lighthouse = plannedStop(HARBOR), plannedStop(LIGHTHOUSE)
    departure = tomorrowAt(10)
    with app.state.sessionFactory() as session:
        strict = TmapRoutes(
            session, app.state.settings.model_copy(update={"tmapApiKey": SecretStr("")})
        )
        with pytest.raises(AiFailure) as refused:
            strict.findRoute(harbor, lighthouse, departure, "car")
        assert refused.value.code == "tmap_key_missing"
        lenient = TmapRoutes(
            session,
            app.state.settings.model_copy(
                update={"tmapApiKey": SecretStr(""), "routeEstimateFallback": True}
            ),
        )
        drive = lenient.findRoute(harbor, lighthouse, departure, "car")
        walk = lenient.findRoute(harbor, lighthouse, departure, "walk")
        assert drive["estimated"] and drive["provider"] == "estimate" and drive["geometry"] is None
        assert "어림" in drive["notice"]
        # The same guessed distance, walked far more slowly than driven.
        assert drive["distanceMeters"] == walk["distanceMeters"] > 0
        assert walk["durationSeconds"] > 5 * drive["durationSeconds"] > 0
        assert walk["walkingSeconds"] == walk["durationSeconds"] and drive["walkingSeconds"] == 0
        # A guess is never kept as if it were a route.
        assert lenient.cachedRoute(harbor, lighthouse, departure, "car") is None


def testCollectedPlacesAreFittedToTheDayAndTheRestSetAside():
    harbor = plannedStop(HARBOR)
    alley, lighthouse, valley = plannedSpot(ALLEY), plannedSpot(LIGHTHOUSE), plannedSpot(VALLEY)
    # On foot the valley is hours inland: it is set aside before any route is asked for.
    kept, setAside = trimToFit(
        [alley, valley, lighthouse], harbor, harbor, tomorrowAt(10), tomorrowAt(17), "walk", 3600
    )
    assert [candidate["placeId"] for _spot, candidate in kept] == ["alley", "lighthouse"]
    assert [candidate["placeId"] for _spot, candidate in setAside] == ["valley"]
    # By car everything fits a full day...
    kept, setAside = trimToFit(
        [alley, valley, lighthouse], harbor, harbor, tomorrowAt(10), tomorrowAt(17), "car", 2400
    )
    assert len(kept) == 3 and setAside == []
    # ...but not two hours: the stop that costs the day the most goes, the others stay.
    kept, setAside = trimToFit(
        [alley, valley, lighthouse], harbor, harbor, tomorrowAt(10), tomorrowAt(12), "car", 2400
    )
    assert [candidate["placeId"] for _spot, candidate in setAside][0] == "valley"
    assert len(kept) >= 1
    # A place the traveller insisted on is never the one given up.
    valley[1]["required"] = True
    kept, setAside = trimToFit(
        [alley, valley, lighthouse], harbor, harbor, tomorrowAt(10), tomorrowAt(12), "car", 2400
    )
    assert "valley" in [candidate["placeId"] for _spot, candidate in kept]
    assert "valley" not in [candidate["placeId"] for _spot, candidate in setAside]
    # With nothing collected there is nothing to trim.
    assert trimToFit([], harbor, harbor, tomorrowAt(10), tomorrowAt(12), "car", 2400) == ([], [])


def testRestaurantsAreOfferedOnlyWhenAShortWalkAway():
    restaurants = [
        {"placeId": "noodles", "name": "오뚜기칼국수", "latitude": 37.5497, "longitude": 129.1102},
        {"placeId": "tofu", "name": "초당쫄면순두부", "latitude": 37.5463, "longitude": 129.1071},
        {"placeId": "far", "name": "보리밭", "latitude": 37.4632, "longitude": 129.0206},
    ]
    harbor = {"latitude": 37.5503, "longitude": 129.1125}
    near = restaurantsNear(restaurants, harbor)
    assert [item["name"] for item in near] == ["오뚜기칼국수", "초당쫄면순두부"]
    assert 150 < near[0]["straightMeters"] < 300 and near[0]["straightMeters"] % 10 == 0
    # A restaurant that is already a stop of the plan is not offered again.
    assert [item["placeId"] for item in restaurantsNear(restaurants, harbor, {"noodles"})] == [
        "tofu"
    ]
    assert restaurantsNear(restaurants, {"latitude": 37.40, "longitude": 129.20}) == []
