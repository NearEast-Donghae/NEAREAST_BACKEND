from typing import Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from neareast_api.api.dto import (
    ItemList,
    Page,
    PhotoResponse,
    PlaceResponse,
    SimilarPhoto,
    SourceResponse,
    TagResponse,
)
from neareast_api.core.dependencies import DatabaseSession, currentUser, optionalUser
from neareast_api.core.repository import record, requireEntity
from neareast_api.db.base import asUtc, utcNow
from neareast_api.db.entities import (
    Event,
    Photo,
    PhotoPlace,
    PhotoSave,
    PhotoTag,
    Place,
    PlaceSource,
    PlaceTag,
    Source,
    Tag,
    User,
)
from neareast_api.modules.catalog import service, similarity
from neareast_api.modules.catalog.dto import PhotoUpdate

router = APIRouter(tags=["Catalog"])


@router.get("/tags", response_model=ItemList[TagResponse])
def listTags(session: Session = DatabaseSession):
    return {
        "items": [
            record(tag) for tag in session.scalars(select(Tag).order_by(Tag.dimension, Tag.id))
        ]
    }


@router.get("/places", response_model=Page[PlaceResponse])
def listPlaces(
    kind: str | None = None,
    tagId: str | None = None,
    q: str | None = Query(default=None, max_length=100),
    west: float | None = Query(default=None, ge=-180, le=180),
    south: float | None = Query(default=None, ge=-90, le=90),
    east: float | None = Query(default=None, ge=-180, le=180),
    north: float | None = Query(default=None, ge=-90, le=90),
    limit: int = Query(default=40, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = DatabaseSession,
):
    query = select(Place)
    if kind:
        query = query.where(Place.kind == kind)
    if tagId:
        query = query.where(Place.id.in_(select(PlaceTag.placeId).where(PlaceTag.tagId == tagId)))
    if q:
        query = query.where(Place.name.icontains(q, autoescape=True))
    bounds = (west, south, east, north)
    if any(value is not None for value in bounds):
        if any(value is None for value in bounds) or west > east or south > north:
            raise HTTPException(422, "Supply a valid west,south,east,north bounding box")
        query = query.where(
            Place.longitude.between(west, east), Place.latitude.between(south, north)
        )
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    places = session.scalars(query.order_by(Place.id).offset(offset).limit(limit)).all()
    return {
        "items": [service.placeResponse(session, place) for place in places],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


@router.get("/places/{placeId}", response_model=PlaceResponse)
def getPlace(placeId: str, session: Session = DatabaseSession):
    return service.placeResponse(session, requireEntity(session, Place, placeId))


@router.get("/places/{placeId}/sources", response_model=ItemList[SourceResponse])
def getPlaceSources(placeId: str, session: Session = DatabaseSession):
    requireEntity(session, Place, placeId)
    sources = session.scalars(
        select(Source)
        .join(PlaceSource)
        .where(PlaceSource.placeId == placeId, Source.url.is_not(None))
    )
    return {"items": [record(source, {"rawMetadata"}) for source in sources]}


@router.get("/photos", response_model=Page[PhotoResponse])
def listPhotos(
    placeId: str | None = None,
    tagId: str | None = None,
    mine: bool = False,
    collection: Literal["all", "catalog", "community"] = "all",
    publicationStatus: Literal["published", "draft", "hidden"] | None = None,
    sort: str = Query(default="recent", pattern="^(recent|popular)$"),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User | None = Depends(optionalUser),
    session: Session = DatabaseSession,
):
    query = select(Photo)
    if not mine:
        query = query.where(Photo.publicationStatus == "published")
    if collection == "community":
        query = query.where(Photo.ownerId.is_not(None))
    elif collection == "catalog":
        query = query.where(Photo.ownerId.is_(None))
    if mine:
        if user is None:
            raise HTTPException(401, "Login required")
        query = query.where(Photo.ownerId == user.id)
    if publicationStatus:
        if publicationStatus != "published" and not mine:
            raise HTTPException(422, "Private status filters require mine=true")
        query = query.where(Photo.publicationStatus == publicationStatus)
    if placeId:
        query = query.where(
            Photo.id.in_(select(PhotoPlace.photoId).where(PhotoPlace.placeId == placeId))
        )
    if tagId:
        query = query.where(Photo.id.in_(select(PhotoTag.photoId).where(PhotoTag.tagId == tagId)))
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    if sort == "popular":
        # Popularity is how many people saved a photo; likes are no longer collected.
        saveCount = (
            select(func.count())
            .where(PhotoSave.photoId == Photo.id)
            .correlate(Photo)
            .scalar_subquery()
        )
        query = query.order_by(saveCount.desc())
    photos = session.scalars(
        query.order_by(Photo.createdAt.desc(), Photo.id).offset(offset).limit(limit)
    ).all()
    return {
        "items": service.photoResponses(session, photos, user),
        "total": total,
        "offset": offset,
        "limit": limit,
    }


@router.post("/photos", status_code=201, response_model=PhotoResponse)
async def uploadPhoto(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(min_length=1, max_length=200),
    rightsConfirmed: bool = Form(False),
    user: User = Depends(currentUser),
    session: Session = DatabaseSession,
):
    from starlette.concurrency import run_in_threadpool

    if not rightsConfirmed:
        raise HTTPException(422, "Confirm you have rights to upload this image")
    imageBytes = await file.read(request.app.state.settings.maxUploadBytes + 1)
    await file.close()
    if len(imageBytes) > request.app.state.settings.maxUploadBytes:
        raise HTTPException(413, "Image exceeds upload limit")
    photo = await run_in_threadpool(
        service.createPhoto, session, user, imageBytes, title, request.app.state.mediaStorage
    )
    return service.photoResponses(session, [photo], user)[0]


@router.get("/similar-photos", response_model=ItemList[SimilarPhoto])
def listSimilarPhotos(
    photoId: list[str] = Query(min_length=1, max_length=30),
    limit: int = Query(default=12, ge=1, le=50),
    user: User | None = Depends(optionalUser),
    session: Session = DatabaseSession,
):
    """Photos that look alike: same subjects, composition and mood, regardless of place."""
    for seedId in dict.fromkeys(photoId):
        service.requirePhoto(session, seedId, user)
    # Recommendations only ever show published photos, never another member's drafts.
    matches = similarity.similarPhotos(session, photoId, service.visiblePhotoFilter(None), limit)
    responses = service.photoResponses(session, [match["photo"] for match in matches], user)
    return {
        "items": [
            dict(match, photo=response) for match, response in zip(matches, responses, strict=True)
        ]
    }


@router.get("/photos/{photoId}", response_model=PhotoResponse)
def getPhoto(
    photoId: str, user: User | None = Depends(optionalUser), session: Session = DatabaseSession
):
    return service.photoResponses(session, [service.requirePhoto(session, photoId, user)], user)[0]


@router.patch("/photos/{photoId}", response_model=PhotoResponse)
def updatePhoto(
    photoId: str,
    payload: PhotoUpdate,
    user: User = Depends(currentUser),
    session: Session = DatabaseSession,
):
    photo = service.requirePhoto(session, photoId, user, ownerOnly=True)
    return service.photoResponses(session, [service.updatePhoto(session, photo, payload)], user)[0]


@router.delete("/photos/{photoId}", status_code=204)
def deletePhoto(
    photoId: str, user: User = Depends(currentUser), session: Session = DatabaseSession
):
    photo = service.requirePhoto(session, photoId, user, ownerOnly=True)
    # Retain the original for restore/audit; all public reads check publication status.
    photo.publicationStatus = "hidden"
    return Response(status_code=204)


@router.get("/photos/{photoId}/image")
def getPhotoImage(
    photoId: str,
    request: Request,
    user: User | None = Depends(optionalUser),
    session: Session = DatabaseSession,
):
    photo = service.requirePhoto(session, photoId, user)
    storage = request.app.state.mediaStorage
    if not photo.storageKey:
        return RedirectResponse(
            photo.imageUrl, status_code=307, headers={"Cache-Control": "no-store"}
        )
    if storage.client is not None:
        return RedirectResponse(
            storage.signedUrl(photo.storageKey),
            status_code=307,
            headers={"Cache-Control": "no-store"},
        )
    path = storage.localPath(photo.storageKey)
    if not path.is_file():
        raise HTTPException(404, "Image file unavailable")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/events")
def listEvents(
    placeId: str | None = None,
    includeStale: bool = False,
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = DatabaseSession,
):
    now = utcNow()
    query = select(Event).where(Event.status == "confirmed", Event.endsAt > now)
    if not includeStale:
        query = query.where(Event.verifiedAt.is_not(None), Event.validUntil > now)
    if placeId:
        query = query.where(Event.placeId == placeId)
    events = session.scalars(query.order_by(Event.startsAt, Event.id).offset(offset).limit(limit))
    return {
        "items": [
            dict(record(event), isStale=event.validUntil is None or asUtc(event.validUntil) <= now)
            for event in events
        ],
        "offset": offset,
        "limit": limit,
    }
