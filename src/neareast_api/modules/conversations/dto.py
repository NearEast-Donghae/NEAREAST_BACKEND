from pydantic import Field

from neareast_api.modules.auth.dto import InputDto
from neareast_api.modules.plans.dto import TravelConditions


class ConversationInput(InputDto):
    title: str = Field(default="새 출사 여행", min_length=1, max_length=160)
    travelConditions: TravelConditions = Field(default_factory=TravelConditions)


class MessageInput(InputDto):
    content: str = Field(min_length=1, max_length=8000)
    photoIds: list[str] = Field(default_factory=list, max_length=10)
    clientRequestId: str = Field(min_length=1, max_length=64)


class ResponseInput(InputDto):
    messageId: str
