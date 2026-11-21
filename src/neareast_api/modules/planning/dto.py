from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, create_model

from neareast_api.modules.auth.dto import InputDto
from neareast_api.modules.plans.dto import TravelConditions


class ProposalRequest(InputDto):
    clientRequestId: str = Field(min_length=1, max_length=64)
    conditions: TravelConditions = Field(default_factory=TravelConditions)
    instruction: str = Field(default="", max_length=4000)
    includeSavedPlaces: bool = True
    maxStopsPerDay: int = Field(default=4, ge=1, le=5)
    # Places the traveller collected: wishes the plan fits in where it realistically can.
    # conditions.requiredPlaceIds is only for places they insisted on.
    wishedPlaceIds: list[str] = Field(default_factory=list, max_length=60)
    # Set when Neary requests the plan, so the confirmed plan stays attached to the chat.
    conversationId: str | None = Field(default=None, max_length=64)


class RevisionRequest(InputDto):
    clientRequestId: str = Field(min_length=1, max_length=64)
    expectedRevision: int = Field(ge=1)
    instruction: str = Field(min_length=1, max_length=4000)


class RoutePreviewRequest(InputDto):
    placeIds: list[str] = Field(min_length=2, max_length=12)
    mode: Literal["walk", "car", "public_transit"] = "walk"
    optimize: bool = False
    # Bus and train answers depend on the time of day; omitted means now.
    departureAt: AwareDatetime | None = None


class PhotoChoice(InputDto):
    placeId: str
    photoId: str


class Confirmation(InputDto):
    acceptAssumptions: bool = False
    photoChoices: list[PhotoChoice] = Field(default_factory=list, max_length=35)


class SpotIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    placeId: str
    dayIndex: int = Field(ge=0, le=6)
    stayMinutes: int = Field(ge=15, le=180)
    lightBand: Literal[
        "sunrise", "morning_golden", "daylight", "evening_golden", "blue_hour", "night", "any"
    ]
    reason: str


class ItineraryIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    conditions: TravelConditions
    spots: list[SpotIntent] = Field(max_length=35)
    explanation: str
    assumptions: list[str]


def candidateIntentModel(placeIds):
    candidateSpot = create_model(
        "CandidateSpotIntent",
        __base__=SpotIntent,
        placeId=(Literal[tuple(placeIds)], ...),
    )
    return create_model(
        "CandidateItineraryIntent",
        __base__=ItineraryIntent,
        spots=(list[candidateSpot], Field(max_length=35)),
    )
