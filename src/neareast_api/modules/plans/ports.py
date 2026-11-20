from typing import Protocol

from pydantic import AwareDatetime, BaseModel, Field

from neareast_api.modules.plans.dto import PlanInput, TravelConditions


class RouteLegResult(BaseModel):
    mode: str
    durationSeconds: int = Field(ge=0)
    distanceMeters: int = Field(ge=0)
    geometry: dict
    provider: str
    fetchedAt: AwareDatetime
    validUntil: AwareDatetime
    evidence: dict


class RouteProvider(Protocol):
    def findRoute(
        self, *, origin: dict, destination: dict, departureAt: AwareDatetime, transportMode: str
    ) -> list[RouteLegResult]: ...


class PlanGenerator(Protocol):
    def generate(
        self,
        *,
        conditions: TravelConditions,
        candidatePlaces: list[dict],
        preferences: list[dict],
        routeProvider: RouteProvider,
    ) -> PlanInput: ...
