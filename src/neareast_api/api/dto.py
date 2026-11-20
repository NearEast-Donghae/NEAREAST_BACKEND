from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict

ItemType = TypeVar("ItemType")


class OutputDto(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ItemList(OutputDto, Generic[ItemType]):
    items: list[ItemType]


class Page(ItemList[ItemType], Generic[ItemType]):
    offset: int
    limit: int
    total: int | None = None


class SourceResponse(OutputDto):
    id: str
    provider: str
    title: str
    url: str | None
    fetchedAt: datetime | None = None
    sourceModifiedAt: str | None = None
    licenseName: str | None = None
    licenseUrl: str | None = None
    attribution: str | None = None


class TagResponse(OutputDto):
    id: str
    name: str
    dimension: str
    aliases: list[str]


class PlaceResponse(OutputDto):
    id: str
    name: str
    kind: str
    description: str | None
    address: str | None
    latitude: float | None
    longitude: float | None
    coordinateStatus: str
    coordinateSourceId: str | None
    coordinateAccuracyMeters: float | None
    coordinateCheckedAt: datetime | None
    accessStatus: str
    operatingInfo: dict[str, Any]
    extraMetadata: dict[str, Any]
    updatedAt: datetime
    tagIds: list[str]


class PhotoPlaceResponse(OutputDto):
    photoId: str
    placeId: str
    relation: str
    confidence: float
    provenance: str


class PhotoResponse(OutputDto):
    id: str
    ownerId: str | None
    sourceId: str | None
    externalId: str | None
    title: str
    description: str | None
    imageUrl: str
    thumbnailUrl: str | None
    contentHash: str | None
    mimeType: str | None
    width: int | None
    height: int | None
    fileSize: int | None
    photographer: str | None
    licenseName: str | None
    licenseUrl: str | None
    attribution: str | None
    rightsStatus: str
    publicationStatus: str
    capturedAt: datetime | None
    capturedAtText: str | None
    capturedAtPrecision: str
    capturedDate: str | None
    capturedTime: str | None
    capturedTimezone: str | None
    captureEvidence: dict[str, Any]
    aiMetadata: dict[str, Any]
    cameraLatitude: float | None
    cameraLongitude: float | None
    locationStatus: str
    locationMethod: str | None
    locationAccuracyMeters: float | None
    locationSourceUrl: str | None
    locationCheckedAt: datetime | None
    locationText: str | None
    cameraMetadata: dict[str, Any]
    createdAt: datetime
    updatedAt: datetime
    tagIds: list[str]
    places: list[PhotoPlaceResponse]
    likeCount: int
    liked: bool
    # How many people keep this photo: the popularity the feed shows and sorts by.
    saveCount: int
    saved: bool
    source: SourceResponse | None
    recommendationScore: float | None = None


class SessionResponse(OutputDto):
    accessToken: str
    tokenType: str
    expiresAt: datetime


class ProfileResponse(OutputDto):
    id: str
    email: str
    nickname: str
    onboardingCompletedAt: datetime | None
    createdAt: datetime


class ConversationResponse(OutputDto):
    id: str
    userId: str
    title: str
    travelConditions: dict[str, Any]
    createdAt: datetime
    updatedAt: datetime


class ConversationDetailResponse(ConversationResponse):
    # What a screen needs to reopen the conversation where it was left.
    tripPhotoIds: list[str]
    activeTurnId: str | None


class CitationResponse(OutputDto):
    sourceId: str
    title: str
    url: str


class MessageResponse(OutputDto):
    id: str
    conversationId: str
    role: str
    content: str
    attachments: list[dict[str, Any]]
    citations: list[CitationResponse]
    clientRequestId: str
    createdAt: datetime


class PlanSummary(OutputDto):
    id: str
    userId: str
    conversationId: str | None
    title: str
    transportMode: str | None
    startsAt: datetime | None
    endsAt: datetime | None
    conditions: dict[str, Any]
    explanation: str | None
    verificationStatus: str
    revision: int
    createdAt: datetime
    updatedAt: datetime


class PlanResponse(PlanSummary):
    stops: list[dict[str, Any]]
    legs: list[dict[str, Any]]
    aiProposal: dict[str, Any] | None = None


class RecommendationResponse(Page[PhotoResponse]):
    basis: str


class SimilarPhoto(OutputDto):
    photo: PhotoResponse
    score: float
    sharedTagIds: list[str]
    samePlace: bool
