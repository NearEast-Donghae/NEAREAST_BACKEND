import io
from datetime import datetime, timedelta

import pytest
from conftest import register
from PIL import Image

from neareast_api.core.llm import AiFailure, strictSchema
from neareast_api.db.ai_entities import AiJob
from neareast_api.db.base import utcNow
from neareast_api.db.entities import Photo, PhotoPlace, Place
from neareast_api.modules.enrichment.dto import VisualMetadata
from neareast_api.modules.enrichment.service import analyzePhoto, enqueuePhoto
from neareast_api.modules.planning.dto import ItineraryIntent, SpotIntent, candidateIntentModel
from neareast_api.modules.planning.lighting import KST, lightWindows
from neareast_api.modules.planning.routes import parseRoad, parseTransit
from neareast_api.modules.planning.scheduler import scheduleDay
from neareast_api.modules.planning.service import generateProposal, validateIntent
from neareast_api.modules.plans.dto import TravelConditions


class FixedClient:
    def __init__(self, result):
        self.result = result
        self.contexts = []

    def generate(self, responseModel, instructions, context, imageUrl=None):
        self.contexts.append(context)
        return self.result.model_copy(deep=True)


class FixedRoutes:
    def __init__(self, seconds=300, walking=0):
        self.calls = 0
        self.seconds = seconds
        self.walking = walking

    def findRoute(self, origin, destination, departureAt, mode):
        self.calls += 1
        return {
            "durationSeconds": self.seconds,
            "distanceMeters": 1500,
            "walkingSeconds": self.walking,
            "geometry": {"type": "LineString", "coordinates": [[129.1, 37.5], [129.11, 37.51]]},
            "provider": "test_provider",
            "sourceUrl": "https://example.org/routes",
            "fetchedAt": utcNow().isoformat(),
            "validUntil": (utcNow() + timedelta(minutes=5)).isoformat(),
        }


def futureConditions():
    start = datetime.combine(
        utcNow().astimezone(KST).date() + timedelta(days=1), datetime.min.time(), KST
    )
    return TravelConditions(
        startsAt=start + timedelta(hours=10),
        endsAt=start + timedelta(hours=17),
        transportMode="car",
        requiredPlaceIds=["beach"],
        preferredTagIds=["sea"],
    )


def addPlanningCatalog(app):
    with app.state.sessionFactory() as session, session.begin():
        session.add(
            Place(
                id="station_mukho", name="Mukho", kind="station", latitude=37.51, longitude=129.11
            )
        )
        session.add(
            PhotoPlace(
                photoId="sea-photo",
                placeId="beach",
                relation="subject",
                confidence=1,
                provenance="fixture",
            )
        )


def finishProposal(app, jobId, conditions, seconds=300, stay=30):
    llm = FixedClient(
        ItineraryIntent(
            title="Coastal photography",
            conditions=conditions,
            spots=[
                SpotIntent(
                    placeId="beach",
                    dayIndex=0,
                    stayMinutes=stay,
                    lightBand="daylight",
                    reason="Sea preference",
                )
            ],
            explanation="A compact coastal trip",
            assumptions=["Access and weather need checking"],
        )
    )
    with app.state.sessionFactory() as session, session.begin():
        job = session.get(AiJob, jobId)
        job.result = generateProposal(session, job, llm, app.state.settings, FixedRoutes(seconds))
        job.status, job.completedAt = "completed", utcNow()
    return llm


def testPlanConfirmationRevisionAndOwnership(client, app):
    credentials = register(client)
    addPlanningCatalog(app)
    conditions = futureConditions()
    request = {"clientRequestId": "initial", "conditions": conditions.model_dump(mode="json")}
    response = client.post("/api/v1/plan-proposals", headers=credentials, json=request)
    assert response.status_code == 202, response.text
    jobId = response.json()["id"]
    assert (
        client.post("/api/v1/plan-proposals", headers=credentials, json=request).json()["id"]
        == jobId
    )
    finishProposal(app, jobId, conditions)
    proposal = client.get(f"/api/v1/plan-proposals/{jobId}", headers=credentials).json()["result"]
    assert proposal["feasible"]
    assert len(proposal["endpointRecommendations"]) == 2
    stop = proposal["days"][0]["stops"][0]
    assert stop["representativePhotoId"] == "sea-photo"
    assert stop["photos"][0]["relationToStop"] == "same_subject"
    assert not stop["lighting"]["weatherChecked"]
    assert (
        client.post(
            f"/api/v1/plan-proposals/{jobId}/confirmations", headers=credentials, json={}
        ).status_code
        == 422
    )
    confirmed = client.post(
        f"/api/v1/plan-proposals/{jobId}/confirmations",
        headers=credentials,
        json={"acceptAssumptions": True},
    )
    assert confirmed.status_code == 201, confirmed.text
    plan = confirmed.json()
    assert plan["aiProposal"]["confirmedRevision"] == 1
    assert plan["legs"][0]["provider"] == "test_provider"
    other = register(client, "other@example.com")
    assert client.get(f"/api/v1/ai-jobs/{jobId}", headers=other).status_code == 404
    revision = client.post(
        f"/api/v1/plans/{plan['id']}/revision-proposals",
        headers=credentials,
        json={
            "clientRequestId": "revision",
            "expectedRevision": 1,
            "instruction": "Stay 45 minutes at the same beach",
        },
    )
    assert revision.status_code == 202, revision.text
    revisionId = revision.json()["id"]
    llm = finishProposal(
        app, revisionId, TravelConditions.model_validate(plan["conditions"]), stay=45
    )
    assert llm.contexts[0]["previousStops"][0]["placeId"] == "beach"
    unchanged = client.get(f"/api/v1/plans/{plan['id']}", headers=credentials).json()
    assert unchanged["revision"] == 1
    changed = client.post(
        f"/api/v1/plan-proposals/{revisionId}/confirmations",
        headers=credentials,
        json={"acceptAssumptions": True},
    )
    assert changed.status_code == 201, changed.text
    assert changed.json()["revision"] == 2
    assert changed.json()["aiProposal"]["confirmedRevision"] == 2


def testCollectedPlacesTooFarAreLeftOutAndSaidSoWithARestaurantForLunch(client, app):
    credentials = register(client)
    addPlanningCatalog(app)
    with app.state.sessionFactory() as session, session.begin():
        beach = session.get(Place, "beach")
        session.add(
            Place(id="far_valley", name="먼 계곡", kind="poi", latitude=37.46, longitude=129.02)
        )
        session.add(
            Place(
                id="planner_noodles",
                name="바닷가칼국수",
                kind="poi",
                latitude=beach.latitude + 0.002,
                longitude=beach.longitude,
            )
        )
    conditions = futureConditions().model_copy(
        update={"transportMode": "walk", "requiredPlaceIds": []}
    )
    request = {
        "clientRequestId": "wishes",
        "conditions": conditions.model_dump(mode="json"),
        # Both were collected; neither was insisted on.
        "wishedPlaceIds": ["beach", "far_valley"],
    }
    jobId = client.post("/api/v1/plan-proposals", headers=credentials, json=request).json()["id"]
    llm = FixedClient(
        ItineraryIntent(
            title="걸어서 하루",
            # The model starts the day at the far valley it was asked to visit: nobody said to.
            conditions=conditions.model_copy(
                update={"startPlaceId": "far_valley", "endPlaceId": "beach"}
            ),
            spots=[
                SpotIntent(
                    placeId=placeId, dayIndex=0, stayMinutes=120, lightBand="any", reason="담은 곳"
                )
                for placeId in ("beach", "far_valley")
            ],
            explanation="담아 둔 곳을 이었어요.",
            assumptions=[],
        )
    )
    with app.state.sessionFactory() as session, session.begin():
        job = session.get(AiJob, jobId)
        result = generateProposal(session, job, llm, app.state.settings, FixedRoutes(600, 600))
    # The plan is made with what can be walked to, instead of refusing all of it.
    assert result["feasible"]
    assert [stop["placeId"] for stop in result["days"][0]["stops"]] == ["beach"]
    assert result["leftOutPlaces"] == ["먼 계곡"]
    # More hours would not bring it back; another way to travel would, and that is what is said.
    assert "먼 계곡" in result["explanation"] and "걸어서 가기에는 멀어" in result["explanation"]
    assert "대중교통으로 다시 짜줘" in result["explanation"]
    assert result["days"][0]["leftOut"][0]["reason"] == "too_far_to_walk"
    assert llm.contexts[0]["wishedPlaceIds"] == ["beach", "far_valley"]
    # The trip starts and ends at the station, not at a sight the model picked for it.
    assert result["conditions"]["startPlaceId"] == "station_mukho"
    assert result["conditions"]["endPlaceId"] == "station_mukho"
    # Lunch is left free, with the restaurant a short walk away offered by name.
    lunch = result["days"][0]["breaks"][0]
    assert [item["name"] for item in lunch["suggestions"]] == ["바닷가칼국수"]
    assert "바닷가칼국수" in lunch["note"] and "직선" in lunch["note"]


def testModelSlipsInAPlanAreMendedInsteadOfRefused():
    def spot(placeId, dayIndex=0):
        return SpotIntent(
            placeId=placeId, dayIndex=dayIndex, stayMinutes=30, lightBand="any", reason="r"
        )

    candidates = [
        {"placeId": placeId, "tagIds": ["night"] if placeId == "bar" else ["sea"]}
        for placeId in ("beach", "pier", "cliff", "market", "bar")
    ]
    conditions = futureConditions().model_copy(update={"excludedTagIds": ["night"]})
    intent = ItineraryIntent(
        title="t",
        conditions=conditions,
        # Twice the same place, a place that does not exist, an excluded one, a day past the end,
        # and one stop too many for the day.
        spots=[
            spot("pier"),
            spot("beach"),
            spot("pier"),
            spot("ghost"),
            spot("bar"),
            spot("cliff", dayIndex=3),
            spot("market"),
        ],
        explanation="e",
        assumptions=[],
    )
    assert validateIntent(intent, candidates, {}, False, 3) is None
    # The asked-for beach stays; the last unasked stop of the overfull day is the one given up.
    assert [(item.placeId, item.dayIndex) for item in intent.spots] == [
        ("pier", 0),
        ("beach", 0),
        ("cliff", 0),
    ]
    # A place the traveller insisted on is put back when the model leaves it out.
    intent.spots = [spot("pier")]
    assert validateIntent(intent, candidates, {}, False, 3) is None
    assert [item.placeId for item in intent.spots] == ["pier", "beach"]
    # With nothing usable left there is no plan to mend.
    intent.conditions = intent.conditions.model_copy(update={"requiredPlaceIds": []})
    intent.spots = [spot("ghost")]
    with pytest.raises(AiFailure) as nothingLeft:
        validateIntent(intent, candidates, {}, False, 3)
    assert nothingLeft.value.code == "invalid_or_duplicate_spots"


def testInfeasiblePlanCannotBeConfirmed(client, app):
    credentials = register(client)
    addPlanningCatalog(app)
    conditions = futureConditions()
    response = client.post(
        "/api/v1/plan-proposals",
        headers=credentials,
        json={"clientRequestId": "impossible", "conditions": conditions.model_dump(mode="json")},
    )
    jobId = response.json()["id"]
    finishProposal(app, jobId, conditions, seconds=86400)
    result = client.get(f"/api/v1/plan-proposals/{jobId}", headers=credentials).json()["result"]
    assert not result["feasible"]
    assert (
        client.post(
            f"/api/v1/plan-proposals/{jobId}/confirmations",
            headers=credentials,
            json={"acceptAssumptions": True},
        ).status_code
        == 409
    )


def testMissingConditionsRequireInput(client, app):
    credentials = register(client)
    jobId = client.post(
        "/api/v1/plan-proposals", headers=credentials, json={"clientRequestId": "missing"}
    ).json()["id"]
    with app.state.sessionFactory() as session:
        result = generateProposal(session, session.get(AiJob, jobId), None, app.state.settings)
    assert set(result["needsInput"]) == {"startsAt", "endsAt", "transportMode"}


def testMetadataOnlyFillsMissingAfterReview(client, app):
    credentials = register(client)
    imageBytes = io.BytesIO()
    Image.new("RGB", (32, 32), "blue").save(imageBytes, "JPEG")
    uploaded = client.post(
        "/api/v1/photos",
        headers=credentials,
        data={"title": "Sea", "rightsConfirmed": "true"},
        files={"file": ("sea.jpg", imageBytes.getvalue(), "image/jpeg")},
    )
    assert uploaded.status_code == 201, uploaded.text
    photoId = uploaded.json()["id"]
    client.patch(
        f"/api/v1/photos/{photoId}",
        headers=credentials,
        json={"cameraLatitude": 37.5, "cameraLongitude": 129.1},
    )
    response = client.post(f"/api/v1/photos/{photoId}/analyses", headers=credentials)
    jobId = response.json()["jobId"]
    llm = FixedClient(
        VisualMetadata(
            locationCandidates=[{"placeId": "beach", "confidence": 0.9, "visualEvidence": "Sea"}],
            lightCondition="low_sun",
            lightConfidence=0.7,
            lightEvidence="Warm light",
            suggestedTagIds=["sea", "invented"],
            caption="Sea",
            limitations=["No exact time"],
        )
    )
    with app.state.sessionFactory() as session, session.begin():
        job = session.get(AiJob, jobId)
        from neareast_api.core.storage import MediaStorage

        result = analyzePhoto(
            session, job, llm, MediaStorage(app.state.settings), app.state.settings
        )
        job.result, job.status = result, "completed"
    assert llm.contexts[0]["missingFields"] == ["lightCondition", "timeOfDay"]
    assert result["suggestions"]["locationCandidates"] == []
    assert result["suggestions"]["suggestedTagIds"] == ["sea"]
    review = client.post(
        f"/api/v1/photos/{photoId}/analyses/{result['analysisId']}/reviews",
        headers=credentials,
        json={"decision": "accept", "acceptedTagIds": ["sea"], "acceptLightCondition": True},
    )
    assert review.status_code == 200, review.text
    photo = client.get(f"/api/v1/photos/{photoId}", headers=credentials).json()
    assert photo["cameraLatitude"] == 37.5
    assert photo["capturedAt"] is None
    assert photo["cameraMetadata"]["lightConditionOrigin"] == "user_confirmed_ai"
    with app.state.sessionFactory() as session:
        assert enqueuePhoto(session, session.get(Photo, photoId)) is None


def testLightWindowsAndStrictSchema():
    result = lightWindows(37.5, 129.1, datetime(2026, 11, 21).date())
    morning = result["windows"]["morning_golden"]
    evening = result["windows"]["evening_golden"]
    assert morning["startsAt"] < morning["endsAt"] < evening["startsAt"]
    for window in result["windows"].values():
        assert window["startsAt"].startswith("2026-11-21")
        assert window["endsAt"].startswith("2026-11-21")
    schema = strictSchema(ItineraryIntent)
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["additionalProperties"] is False
    bounded = strictSchema(candidateIntentModel(["beach", "station"]))
    assert bounded["$defs"]["CandidateSpotIntent"]["properties"]["placeId"]["enum"] == [
        "beach",
        "station",
    ]


def testMalformedAndOutOfServiceRoutesRejected():
    with pytest.raises(AiFailure):
        parseRoad({"features": []}, "car")
    with pytest.raises(AiFailure):
        parseTransit(
            {
                "metaData": {
                    "plan": {
                        "itineraries": [
                            {
                                "totalTime": 600,
                                "totalDistance": 1000,
                                "totalWalkTime": 0,
                                "legs": [
                                    {
                                        "mode": "BUS",
                                        "service": 0,
                                        "passShape": {"linestring": "129.1,37.5 129.2,37.6"},
                                    }
                                ],
                            }
                        ]
                    }
                }
            }
        )


@pytest.mark.parametrize("month", [1, 4, 7, 10])
def testSolarWindowsStayOnRequestedKoreanDate(month):
    travelDate = datetime(2027, month, 15).date()
    result = lightWindows(37.5, 129.1, travelDate)
    for window in result["windows"].values():
        assert datetime.fromisoformat(window["startsAt"]).date() == travelDate
        assert datetime.fromisoformat(window["endsAt"]).date() == travelDate
        assert window["startsAt"] < window["endsAt"]


def testReturnWalkingLimitIsEnforced():
    class ReturnWalkingRoutes(FixedRoutes):
        def findRoute(self, origin, destination, departureAt, mode):
            route = super().findRoute(origin, destination, departureAt, mode)
            route["walkingSeconds"] = 1800 if self.calls == 2 else 60
            return route

    conditions = futureConditions()
    origin = {"placeId": "station", "latitude": 37.51, "longitude": 129.11}
    beach = {
        "placeId": "beach",
        "latitude": 37.5,
        "longitude": 129.1,
        "name": "Sea",
        "required": True,
        "sources": [],
        "coordinateStatus": "approximate",
        "accessStatus": "unknown",
    }
    spot = SpotIntent(
        placeId="beach", dayIndex=0, stayMinutes=30, lightBand="daylight", reason="Sea"
    )
    result = scheduleDay(
        [(spot, beach)],
        origin,
        origin,
        conditions.startsAt,
        conditions.endsAt,
        "public_transit",
        "low",
        ReturnWalkingRoutes(),
    )
    assert not result["feasible"]
    assert result["reasons"] == ["walking_limit_exceeded"]
