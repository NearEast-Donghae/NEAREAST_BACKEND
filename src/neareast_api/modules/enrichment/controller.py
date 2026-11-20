from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from neareast_api.core.dependencies import currentUser, getSession, optionalUser
from neareast_api.core.repository import record
from neareast_api.db.ai_entities import AiJob, PhotoAnalysis
from neareast_api.db.entities import User
from neareast_api.modules.catalog.service import requirePhoto
from neareast_api.modules.enrichment.dto import MetadataReview
from neareast_api.modules.enrichment.service import ANALYSIS_NOTICE, enqueuePhoto, reviewAnalysis

router = APIRouter(tags=["Photo AI metadata"])


@router.post("/photos/{photoId}/analyses", status_code=202)
def requestAnalysis(
    photoId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    photo = requirePhoto(session, photoId, user, ownerOnly=True)
    job = enqueuePhoto(session, photo)
    return {
        "jobId": job.id if job else None,
        "status": job.status if job else "skipped",
        "notice": ANALYSIS_NOTICE,
    }


@router.get("/photos/{photoId}/analyses")
def listAnalyses(
    photoId: str, user: User | None = Depends(optionalUser), session: Session = Depends(getSession)
):
    photo = requirePhoto(session, photoId, user)
    query = select(PhotoAnalysis).where(PhotoAnalysis.photoId == photoId)
    if not user or photo.ownerId != user.id:
        query = query.where(PhotoAnalysis.reviewStatus == "accepted")
    return {
        "items": [
            dict(record(analysis), notice=ANALYSIS_NOTICE)
            for analysis in session.scalars(
                query.order_by(PhotoAnalysis.createdAt.desc()).limit(20)
            )
        ]
    }


@router.post("/photos/{photoId}/analyses/{analysisId}/reviews")
def createReview(
    photoId: str,
    analysisId: str,
    payload: MetadataReview,
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    photo = requirePhoto(session, photoId, user, ownerOnly=True)
    return reviewAnalysis(session, user, photo, analysisId, payload)


@router.get("/ai-jobs/{jobId}")
def getJob(jobId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)):
    job = session.scalar(select(AiJob).where(AiJob.id == jobId, AiJob.userId == user.id))
    if job is None:
        raise HTTPException(404, "Job not found")
    return record(job)
