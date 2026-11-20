from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PlaceGuess(BaseModel):
    model_config = ConfigDict(extra="forbid")
    placeId: str
    confidence: float = Field(ge=0, le=1)
    visualEvidence: str


class VisualMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    locationCandidates: list[PlaceGuess] = Field(max_length=3)
    lightCondition: Literal["daylight", "low_sun", "twilight", "night", "indoor", "unknown"]
    lightConfidence: float = Field(ge=0, le=1)
    lightEvidence: str
    suggestedTagIds: list[str] = Field(max_length=12)
    caption: str
    limitations: list[str]
    timeOfDay: Literal[
        "morning", "daytime", "evening", "night", "low_sun", "twilight", "indoor", "unknown"
    ] = "unknown"
    timeConfidence: float = Field(default=0, ge=0, le=1)
    timeEvidence: str = ""


class MetadataReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["accept", "reject"]
    selectedPlaceId: str | None = None
    acceptedTagIds: list[str] = Field(default_factory=list, max_length=12)
    acceptLightCondition: bool = False
