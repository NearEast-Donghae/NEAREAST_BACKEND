from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

from neareast_api.db.base import Base, newId, utcNow

DOCUMENT = JSON().with_variant(JSONB(), "postgresql")


class User(Base):
    __tablename__ = "users"
    id = Column(String(64), primary_key=True, default=newId)
    email = Column(String(254), nullable=False, unique=True)
    nickname = Column(String(40), nullable=False)
    passwordHash = Column(Text, nullable=False)
    onboardingCompletedAt = Column(DateTime(timezone=True))
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    tokenHash = Column(String(64), primary_key=True)
    userId = Column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expiresAt = Column(DateTime(timezone=True), nullable=False, index=True)
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)


class Tag(Base):
    __tablename__ = "tags"
    id = Column(String(64), primary_key=True)
    name = Column(String(80), nullable=False)
    dimension = Column(String(24), nullable=False)
    aliases = Column(DOCUMENT, nullable=False, default=list)
    __table_args__ = (
        CheckConstraint(
            "dimension IN ('subject','mood','composition','time','season')", name="dimension"
        ),
        UniqueConstraint("name", "dimension"),
    )


class Source(Base):
    __tablename__ = "sources"
    id = Column(String(64), primary_key=True)
    provider = Column(String(120), nullable=False)
    title = Column(Text, nullable=False)
    url = Column(Text)
    fetchedAt = Column(DateTime(timezone=True))
    sourceModifiedAt = Column(String(80))
    licenseName = Column(Text)
    licenseUrl = Column(Text)
    attribution = Column(Text)
    rawMetadata = Column(DOCUMENT, nullable=False, default=dict)


class Place(Base):
    __tablename__ = "places"
    id = Column(String(100), primary_key=True, default=newId)
    name = Column(String(200), nullable=False, index=True)
    kind = Column(String(40), nullable=False, index=True)
    description = Column(Text)
    address = Column(Text)
    latitude = Column(Float)
    longitude = Column(Float)
    coordinateStatus = Column(String(24), nullable=False, default="unknown")
    coordinateSourceId = Column(ForeignKey("sources.id", ondelete="SET NULL"))
    coordinateAccuracyMeters = Column(Float)
    coordinateCheckedAt = Column(DateTime(timezone=True))
    accessStatus = Column(String(24), nullable=False, default="unknown")
    operatingInfo = Column(DOCUMENT, nullable=False, default=dict)
    extraMetadata = Column(DOCUMENT, nullable=False, default=dict)
    updatedAt = Column(DateTime(timezone=True), nullable=False, default=utcNow, onupdate=utcNow)
    __table_args__ = (
        CheckConstraint("(latitude IS NULL) = (longitude IS NULL)", name="coordinate_pair"),
        CheckConstraint(
            "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180",
            name="coordinate_range",
        ),
        CheckConstraint(
            "\"coordinateStatus\" IN ('unknown','approximate','verified')", name="coordinate_status"
        ),
        CheckConstraint(
            "\"coordinateStatus\" = 'unknown' OR latitude IS NOT NULL", name="coordinate_presence"
        ),
        CheckConstraint(
            '"coordinateAccuracyMeters" IS NULL OR "coordinateAccuracyMeters" >= 0', name="accuracy"
        ),
        CheckConstraint(
            "\"accessStatus\" IN ('unknown','public','restricted','closed')", name="access_status"
        ),
        Index("ix_places_coordinates", "latitude", "longitude"),
    )


class PlaceTag(Base):
    __tablename__ = "place_tags"
    placeId = Column(ForeignKey("places.id", ondelete="CASCADE"), primary_key=True)
    tagId = Column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    provenance = Column(String(24), nullable=False, default="curated")


class PlaceSource(Base):
    __tablename__ = "place_sources"
    placeId = Column(ForeignKey("places.id", ondelete="CASCADE"), primary_key=True)
    sourceId = Column(ForeignKey("sources.id", ondelete="CASCADE"), primary_key=True)
    evidence = Column(DOCUMENT, nullable=False, default=dict)


class Photo(Base):
    __tablename__ = "photos"
    id = Column(String(100), primary_key=True, default=newId)
    ownerId = Column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    sourceId = Column(ForeignKey("sources.id", ondelete="SET NULL"), index=True)
    externalId = Column(String(200))
    title = Column(String(200), nullable=False)
    description = Column(Text)
    imageUrl = Column(Text, nullable=False)
    thumbnailUrl = Column(Text)
    storageKey = Column(String(120), unique=True)
    contentHash = Column(String(64), index=True)
    mimeType = Column(String(80))
    width = Column(Integer)
    height = Column(Integer)
    fileSize = Column(Integer)
    photographer = Column(Text)
    licenseName = Column(Text)
    licenseUrl = Column(Text)
    attribution = Column(Text)
    rightsStatus = Column(String(24), nullable=False, default="unreviewed")
    publicationStatus = Column(String(24), nullable=False, default="draft", index=True)
    capturedAt = Column(DateTime(timezone=True))
    capturedAtText = Column(String(80))
    capturedAtPrecision = Column(String(24), nullable=False, default="unknown")
    capturedDate = Column(String(10))
    capturedTime = Column(String(20))
    capturedTimezone = Column(String(40))
    captureEvidence = Column(DOCUMENT, nullable=False, default=dict)
    aiMetadata = Column(DOCUMENT, nullable=False, default=dict)
    cameraLatitude = Column(Float)
    cameraLongitude = Column(Float)
    locationStatus = Column(String(24), nullable=False, default="unknown")
    locationMethod = Column(String(40))
    locationAccuracyMeters = Column(Float)
    locationSourceUrl = Column(Text)
    locationCheckedAt = Column(DateTime(timezone=True))
    locationText = Column(Text)
    cameraMetadata = Column(DOCUMENT, nullable=False, default=dict)
    rawMetadata = Column(DOCUMENT, nullable=False, default=dict)
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)
    updatedAt = Column(DateTime(timezone=True), nullable=False, default=utcNow, onupdate=utcNow)
    __table_args__ = (
        UniqueConstraint("sourceId", "externalId"),
        CheckConstraint(
            '("cameraLatitude" IS NULL) = ("cameraLongitude" IS NULL)', name="camera_pair"
        ),
        CheckConstraint(
            '"cameraLatitude" BETWEEN -90 AND 90 AND "cameraLongitude" BETWEEN -180 AND 180',
            name="camera_range",
        ),
        CheckConstraint(
            "\"locationStatus\" IN ('unknown','approximate','verified')", name="location_status"
        ),
        CheckConstraint(
            '"locationStatus" = \'unknown\' OR "cameraLatitude" IS NOT NULL',
            name="location_presence",
        ),
        CheckConstraint(
            '"locationAccuracyMeters" IS NULL OR "locationAccuracyMeters" >= 0', name="accuracy"
        ),
        CheckConstraint(
            "\"publicationStatus\" IN ('draft','published','hidden')", name="publication_status"
        ),
        CheckConstraint(
            "\"rightsStatus\" IN ('unreviewed','licensed','owner_attested','restricted')",
            name="rights_status",
        ),
        CheckConstraint(
            "\"publicationStatus\" != 'published' OR \"rightsStatus\" IN ('licensed','owner_attested')",
            name="publication_rights",
        ),
        Index("ix_photos_camera", "cameraLatitude", "cameraLongitude"),
    )


class PhotoTag(Base):
    __tablename__ = "photo_tags"
    photoId = Column(ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True)
    tagId = Column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    confidence = Column(Float, nullable=False, default=1)
    provenance = Column(String(24), nullable=False, default="curated")
    __table_args__ = (CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence"),)


class PhotoPlace(Base):
    __tablename__ = "photo_places"
    photoId = Column(ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True)
    placeId = Column(ForeignKey("places.id", ondelete="CASCADE"), primary_key=True)
    relation = Column(String(24), primary_key=True, default="subject")
    confidence = Column(Float, nullable=False, default=1)
    provenance = Column(String(40), nullable=False, default="curated")
    __table_args__ = (
        CheckConstraint("relation IN ('subject','camera','nearby')", name="relation"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence"),
    )


class PhotoLike(Base):
    __tablename__ = "photo_likes"
    userId = Column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    photoId = Column(ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True)
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)


class PhotoSave(Base):
    __tablename__ = "photo_saves"
    userId = Column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    photoId = Column(ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True)
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)


class PlaceSave(Base):
    __tablename__ = "place_saves"
    userId = Column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    placeId = Column(ForeignKey("places.id", ondelete="CASCADE"), primary_key=True)
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)


class UserPreference(Base):
    __tablename__ = "user_preferences"
    userId = Column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    tagId = Column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    origin = Column(String(24), primary_key=True, default="onboarding")
    weight = Column(Float, nullable=False)
    updatedAt = Column(DateTime(timezone=True), nullable=False, default=utcNow, onupdate=utcNow)
    __table_args__ = (
        CheckConstraint("weight BETWEEN 0 AND 1", name="weight"),
        CheckConstraint("origin IN ('onboarding','explicit','behavior')", name="origin"),
    )


class OnboardingSelection(Base):
    __tablename__ = "onboarding_selections"
    userId = Column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    photoId = Column(ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True)


class Conversation(Base):
    __tablename__ = "conversations"
    id = Column(String(64), primary_key=True, default=newId)
    userId = Column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(160), nullable=False)
    travelConditions = Column(DOCUMENT, nullable=False, default=dict)
    # What Neary keeps between turns: collected photos, the running turn, the latest proposal.
    agentState = Column(DOCUMENT, nullable=False, default=dict)
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)
    updatedAt = Column(DateTime(timezone=True), nullable=False, default=utcNow, onupdate=utcNow)


class Message(Base):
    __tablename__ = "messages"
    id = Column(String(64), primary_key=True, default=newId)
    conversationId = Column(ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False)
    role = Column(String(24), nullable=False)
    content = Column(Text, nullable=False)
    attachments = Column(DOCUMENT, nullable=False, default=list)
    citations = Column(DOCUMENT, nullable=False, default=list)
    clientRequestId = Column(String(64), nullable=False)
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)
    __table_args__ = (
        UniqueConstraint("conversationId", "clientRequestId"),
        CheckConstraint("role IN ('user','assistant','tool')", name="role"),
        Index("ix_messages_conversation_created", "conversationId", "createdAt"),
    )


class TravelPlan(Base):
    __tablename__ = "travel_plans"
    id = Column(String(64), primary_key=True, default=newId)
    userId = Column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    conversationId = Column(ForeignKey("conversations.id", ondelete="SET NULL"))
    title = Column(String(200), nullable=False)
    transportMode = Column(String(24))
    startsAt = Column(DateTime(timezone=True))
    endsAt = Column(DateTime(timezone=True))
    conditions = Column(DOCUMENT, nullable=False, default=dict)
    explanation = Column(Text)
    verificationStatus = Column(String(24), nullable=False, default="unverified")
    revision = Column(Integer, nullable=False, default=1)
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)
    updatedAt = Column(DateTime(timezone=True), nullable=False, default=utcNow, onupdate=utcNow)
    __table_args__ = (
        CheckConstraint(
            "\"transportMode\" IN ('public_transit','car','walk')", name="transport_mode"
        ),
        CheckConstraint(
            '"endsAt" IS NULL OR "startsAt" IS NULL OR "endsAt" > "startsAt"', name="time_order"
        ),
        CheckConstraint(
            "\"verificationStatus\" IN ('unverified','partial','verified','stale')",
            name="verification",
        ),
    )


class PlanStop(Base):
    __tablename__ = "plan_stops"
    id = Column(String(64), primary_key=True, default=newId)
    planId = Column(ForeignKey("travel_plans.id", ondelete="CASCADE"), nullable=False)
    placeId = Column(ForeignKey("places.id", ondelete="RESTRICT"), nullable=False)
    photoId = Column(ForeignKey("photos.id", ondelete="SET NULL"))
    position = Column(Integer, nullable=False)
    arrivalAt = Column(DateTime(timezone=True))
    departureAt = Column(DateTime(timezone=True))
    isRequired = Column(Boolean, nullable=False, default=False)
    note = Column(Text)
    placeSnapshot = Column(DOCUMENT, nullable=False, default=dict)
    __table_args__ = (
        UniqueConstraint("planId", "position"),
        CheckConstraint("position >= 0", name="position"),
        CheckConstraint(
            '"departureAt" IS NULL OR "arrivalAt" IS NULL OR "departureAt" >= "arrivalAt"',
            name="time_order",
        ),
    )


class PlanLeg(Base):
    __tablename__ = "plan_legs"
    id = Column(String(64), primary_key=True, default=newId)
    planId = Column(ForeignKey("travel_plans.id", ondelete="CASCADE"), nullable=False)
    position = Column(Integer, nullable=False)
    mode = Column(String(24), nullable=False)
    durationSeconds = Column(Integer)
    distanceMeters = Column(Integer)
    geometry = Column(DOCUMENT)
    provider = Column(String(100))
    fetchedAt = Column(DateTime(timezone=True))
    validUntil = Column(DateTime(timezone=True))
    evidence = Column(DOCUMENT, nullable=False, default=dict)
    __table_args__ = (
        UniqueConstraint("planId", "position"),
        CheckConstraint("mode IN ('walk','rail','bus','car','transfer')", name="mode"),
        CheckConstraint('"durationSeconds" IS NULL OR "durationSeconds" >= 0', name="duration"),
        CheckConstraint('"distanceMeters" IS NULL OR "distanceMeters" >= 0', name="distance"),
    )


class Event(Base):
    __tablename__ = "events"
    id = Column(String(100), primary_key=True, default=newId)
    placeId = Column(ForeignKey("places.id", ondelete="SET NULL"))
    sourceId = Column(ForeignKey("sources.id", ondelete="SET NULL"))
    title = Column(String(200), nullable=False)
    startsAt = Column(DateTime(timezone=True), nullable=False, index=True)
    endsAt = Column(DateTime(timezone=True), nullable=False)
    status = Column(String(24), nullable=False, default="unconfirmed")
    verifiedAt = Column(DateTime(timezone=True))
    validUntil = Column(DateTime(timezone=True))
    details = Column(DOCUMENT, nullable=False, default=dict)
    __table_args__ = (
        CheckConstraint('"endsAt" > "startsAt"', name="time_order"),
        CheckConstraint("status IN ('unconfirmed','confirmed','cancelled')", name="status"),
    )


class SeedRelease(Base):
    __tablename__ = "seed_releases"
    id = Column(String(80), primary_key=True)
    checksum = Column(String(64), nullable=False)
    importedAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)
    counts = Column(DOCUMENT, nullable=False)
