from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from neareast_api.modules.auth.dto import InputDto


class TravelConditions(InputDto):
    transportMode: Literal["public_transit", "car", "walk"] | None = None
    startsAt: AwareDatetime | None = None
    endsAt: AwareDatetime | None = None
    startPlaceId: str | None = None
    endPlaceId: str | None = None
    requiredPlaceIds: list[str] = Field(default_factory=list, max_length=30)
    selectedPhotoIds: list[str] = Field(default_factory=list, max_length=30)
    preferredTagIds: list[str] = Field(default_factory=list, max_length=30)
    excludedTagIds: list[str] = Field(default_factory=list, max_length=30)
    walkingLevel: Literal["low", "medium", "high"] | None = None
    note: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def validateConditions(self):
        if self.startsAt and self.endsAt and self.endsAt <= self.startsAt:
            raise ValueError("endsAt must be after startsAt")
        if set(self.preferredTagIds) & set(self.excludedTagIds):
            raise ValueError("Preferred and excluded tags cannot overlap")
        return self


class PlanStopInput(InputDto):
    placeId: str
    photoId: str | None = None
    arrivalAt: AwareDatetime | None = None
    departureAt: AwareDatetime | None = None
    isRequired: bool = False
    note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validateTimes(self):
        if self.arrivalAt and self.departureAt and self.departureAt < self.arrivalAt:
            raise ValueError("departureAt must not precede arrivalAt")
        return self


class PlanInput(InputDto):
    title: str = Field(min_length=1, max_length=200)
    conversationId: str | None = None
    conditions: TravelConditions = Field(default_factory=TravelConditions)
    stops: list[PlanStopInput] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def validateSchedule(self):
        previousEnd = self.conditions.startsAt
        for stop in self.stops:
            if stop.arrivalAt and previousEnd and stop.arrivalAt < previousEnd:
                raise ValueError("Stop times overlap or precede trip start")
            if (
                stop.arrivalAt
                and self.conditions.endsAt
                and stop.arrivalAt > self.conditions.endsAt
            ):
                raise ValueError("Stop falls after trip end")
            if (
                stop.departureAt
                and self.conditions.endsAt
                and stop.departureAt > self.conditions.endsAt
            ):
                raise ValueError("Stop ends after trip end")
            if stop.departureAt and previousEnd and stop.departureAt < previousEnd:
                raise ValueError("Stop departure precedes prior stop")
            previousEnd = stop.departureAt or stop.arrivalAt or previousEnd
        return self


class PlanReplacement(PlanInput):
    expectedRevision: int = Field(ge=1)
