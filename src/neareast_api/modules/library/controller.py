from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from neareast_api.api.dto import Page, PhotoResponse, PlaceResponse
from neareast_api.core.dependencies import currentUser, getSession
from neareast_api.core.repository import insertOnce, requireEntity
from neareast_api.db.entities import Photo, PhotoLike, PhotoSave, Place, PlaceSave, User
from neareast_api.modules.catalog.service import (
    photoResponses,
    placeResponse,
    requirePhoto,
    visiblePhotoFilter,
)

router = APIRouter(tags=["Library"])


@router.put("/photos/{photoId}/likes/me", status_code=204)
def likePhoto(
    photoId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    requirePhoto(session, photoId, user)
    insertOnce(session, PhotoLike, {"userId": user.id, "photoId": photoId})
    return Response(status_code=204)


@router.delete("/photos/{photoId}/likes/me", status_code=204)
def unlikePhoto(
    photoId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    session.execute(
        delete(PhotoLike).where(PhotoLike.userId == user.id, PhotoLike.photoId == photoId)
    )
    return Response(status_code=204)


@router.put("/users/me/saved-photos/{photoId}", status_code=204)
def savePhoto(
    photoId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    requirePhoto(session, photoId, user)
    insertOnce(session, PhotoSave, {"userId": user.id, "photoId": photoId})
    return Response(status_code=204)


@router.delete("/users/me/saved-photos/{photoId}", status_code=204)
def unsavePhoto(
    photoId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    session.execute(
        delete(PhotoSave).where(PhotoSave.userId == user.id, PhotoSave.photoId == photoId)
    )
    return Response(status_code=204)


@router.get("/users/me/saved-photos", response_model=Page[PhotoResponse])
def savedPhotos(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    photos = session.scalars(
        select(Photo)
        .join(PhotoSave)
        .where(PhotoSave.userId == user.id, visiblePhotoFilter(user))
        .order_by(PhotoSave.createdAt.desc(), Photo.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return {"items": photoResponses(session, photos, user), "offset": offset, "limit": limit}


@router.put("/users/me/saved-places/{placeId}", status_code=204)
def savePlace(
    placeId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    requireEntity(session, Place, placeId)
    insertOnce(session, PlaceSave, {"userId": user.id, "placeId": placeId})
    return Response(status_code=204)


@router.delete("/users/me/saved-places/{placeId}", status_code=204)
def unsavePlace(
    placeId: str, user: User = Depends(currentUser), session: Session = Depends(getSession)
):
    session.execute(
        delete(PlaceSave).where(PlaceSave.userId == user.id, PlaceSave.placeId == placeId)
    )
    return Response(status_code=204)


@router.get("/users/me/saved-places", response_model=Page[PlaceResponse])
def savedPlaces(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(currentUser),
    session: Session = Depends(getSession),
):
    places = session.scalars(
        select(Place)
        .join(PlaceSave)
        .where(PlaceSave.userId == user.id)
        .order_by(PlaceSave.createdAt.desc(), Place.id)
        .offset(offset)
        .limit(limit)
    )
    return {
        "items": [placeResponse(session, place) for place in places],
        "offset": offset,
        "limit": limit,
    }
