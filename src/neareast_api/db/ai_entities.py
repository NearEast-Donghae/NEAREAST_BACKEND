from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)

from neareast_api.db.base import Base, newId, utcNow
from neareast_api.db.entities import DOCUMENT


class AiJob(Base):
    __tablename__ = "ai_jobs"
    id = Column(String(64), primary_key=True, default=newId)
    userId = Column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    photoId = Column(ForeignKey("photos.id", ondelete="CASCADE"), index=True)
    kind = Column(String(30), nullable=False)
    requestKey = Column(String(160), nullable=False)
    status = Column(String(30), nullable=False, default="queued", index=True)
    attempts = Column(Integer, nullable=False, default=0)
    input = Column(DOCUMENT, nullable=False, default=dict)
    result = Column(DOCUMENT, nullable=False, default=dict)
    errorCode = Column(String(100))
    leaseUntil = Column(DateTime(timezone=True))
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)
    completedAt = Column(DateTime(timezone=True))
    confirmedPlanId = Column(ForeignKey("travel_plans.id", ondelete="SET NULL"))
    __table_args__ = (
        UniqueConstraint("kind", "requestKey"),
        CheckConstraint("kind IN ('photo_metadata','travel_plan','agent_turn')", name="kind"),
        CheckConstraint("status IN ('queued','running','completed','failed')", name="status"),
    )


class PhotoAnalysis(Base):
    __tablename__ = "photo_analyses"
    id = Column(String(64), primary_key=True, default=newId)
    photoId = Column(ForeignKey("photos.id", ondelete="CASCADE"), nullable=False, index=True)
    jobId = Column(ForeignKey("ai_jobs.id", ondelete="CASCADE"), nullable=False, unique=True)
    imageHash = Column(String(64), nullable=False)
    model = Column(String(100), nullable=False)
    missingFields = Column(DOCUMENT, nullable=False)
    suggestions = Column(DOCUMENT, nullable=False)
    evidence = Column(DOCUMENT, nullable=False, default=list)
    reviewStatus = Column(String(30), nullable=False, default="pending")
    reviewedBy = Column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewedAt = Column(DateTime(timezone=True))
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)
    __table_args__ = (
        CheckConstraint(
            "\"reviewStatus\" IN ('pending','accepted','rejected','superseded')",
            name="review_status",
        ),
    )


class RouteCache(Base):
    __tablename__ = "route_cache"
    id = Column(String(64), primary_key=True)
    payload = Column(DOCUMENT, nullable=False)
    fetchedAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)
    validUntil = Column(DateTime(timezone=True), nullable=False, index=True)


class PhotoEmbedding(Base):
    """The meaning of a photo's description as a vector, for search by what a scene is like."""

    __tablename__ = "photo_embeddings"
    photoId = Column(ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True)
    model = Column(String(80), nullable=False)
    dimensions = Column(Integer, nullable=False)
    # Hash of the embedded text and model: a changed description is embedded again.
    textHash = Column(String(64), nullable=False)
    vector = Column(DOCUMENT, nullable=False)
    createdAt = Column(DateTime(timezone=True), nullable=False, default=utcNow)
