from typing import Protocol

from pydantic import BaseModel, Field


class AgentResult(BaseModel):
    content: str = Field(min_length=1, max_length=16000)
    sourceIds: list[str] = Field(default_factory=list)


class AgentUnavailable(Exception):
    pass


class TravelAgent(Protocol):
    def respond(
        self, *, messages: list[dict], conditions: dict, preferences: list[dict]
    ) -> AgentResult: ...


class UnconfiguredAgent:
    def respond(self, **kwargs):
        raise AgentUnavailable("Travel agent provider is not configured")
