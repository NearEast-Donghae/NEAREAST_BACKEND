import hashlib
import io
import warnings

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import delete, func, or_, select

from neareast_api.core.photo_metadata import parseCapture, readImageMetadata
from neareast_api.core.repository import record
from neareast_api.db.base import newId
from neareast_api.db.entities import (
    Photo,
    PhotoLike,
    PhotoPlace,
    PhotoSave,
    PhotoTag,
    Place,
    PlaceTag,
    Source,
    Tag,
)


def visiblePhotoFilter(user):
    public = Photo.publicationStatus == "published"
    return or_(public, Photo.ownerId == user.id) if user else public


def requirePhoto(session, photoId, user=None, ownerOnly=False):
    photo = session.scalar(select(Photo).where(Photo.id == photoId, visiblePhotoFilter(user)))
    if photo is None or (ownerOnly and (user is None or photo.ownerId != user.id)):
        raise HTTPException(404, "Photo not found")
    return photo


def photoResponses(session, photos, user=None):
    photoIds = [photo.id for photo in photos]
    if not photoIds:
        return []
    tags = {}
    for photoId, tagId in session.execute(
        select(PhotoTag.photoId, PhotoTag.tagId).where(PhotoTag.photoId.in_(photoIds))
    ):
        tags.setdefault(photoId, []).append(tagId)
    places = {}
    for relation in session.scalars(select(PhotoPlace).where(PhotoPlace.photoId.in_(photoIds))):
        places.setdefault(relation.photoId, []).append(record(relation))
    likes = dict(
        session.execute(
            select(PhotoLike.photoId, func.count())
            .where(
                PhotoLike.photoId.in_(photoIds),
            )
            .group_by(PhotoLike.photoId)
        ).all()
    )
    saves = dict(
        session.execute(
            select(PhotoSave.photoId, func.count())
            .where(PhotoSave.photoId.in_(photoIds))
            .group_by(PhotoSave.photoId)
        ).all()
    )
    liked = (
        set(
            session.scalars(
                select(PhotoLike.photoId).where(
                    PhotoLike.userId == user.id, PhotoLike.photoId.in_(photoIds)
                )
            )
        )
        if user
        else set()
    )
    saved = (
        set(
            session.scalars(
                select(PhotoSave.photoId).where(
                    PhotoSave.userId == user.id, PhotoSave.photoId.in_(photoIds)
                )
            )
        )
        if user
        else set()
    )
    sourceIds = {photo.sourceId for photo in photos if photo.sourceId}
    sources = {
        source.id: record(source, {"rawMetadata"})
        for source in session.scalars(select(Source).where(Source.id.in_(sourceIds)))
    }
    return [
        dict(
            record(photo, {"rawMetadata", "storageKey"}),
            tagIds=tags.get(photo.id, []),
            places=places.get(photo.id, []),
            likeCount=likes.get(photo.id, 0),
            liked=photo.id in liked,
            saveCount=saves.get(photo.id, 0),
            saved=photo.id in saved,
            source=sources.get(photo.sourceId),
        )
        for photo in photos
    ]


def placeResponse(session, place):
    return dict(
        record(place),
        tagIds=list(
            session.scalars(
                select(PlaceTag.tagId).where(PlaceTag.placeId == place.id),
            )
        ),
    )


def validateReferences(session, entityClass, identifiers):
    uniqueIds = set(identifiers)
    foundIds = set(session.scalars(select(entityClass.id).where(entityClass.id.in_(uniqueIds))))
    if foundIds != uniqueIds:
        raise HTTPException(422, "Unknown resource IDs: " + ", ".join(sorted(uniqueIds - foundIds)))


def normalizeImage(imageBytes):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(imageBytes)) as sourceImage:
                if sourceImage.format not in {"JPEG", "PNG", "WEBP"}:
                    raise HTTPException(415, "Only JPEG, PNG and WebP are accepted")
                if sourceImage.width * sourceImage.height > 25_000_000:
                    raise HTTPException(413, "Image exceeds 25 megapixels")
                sourceImage.load()
                # Re-encoding strips hidden EXIF/GPS; public camera coordinates require explicit input.
                normalizedImage = ImageOps.exif_transpose(sourceImage).convert("RGB")
                output = io.BytesIO()
                normalizedImage.save(output, format="JPEG", quality=92)
                return output.getvalue(), normalizedImage.size
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise HTTPException(415, "Invalid or unsafe image") from None


def createPhoto(session, user, imageBytes, title, storage):
    normalizedBytes, (width, height) = normalizeImage(imageBytes)
    try:
        metadata = readImageMetadata(imageBytes)
    except (OSError, ValueError, TypeError, SyntaxError):
        metadata = {"captureEvidence": {"method": "exif", "status": "unreadable"}}
    photoId = newId()
    storageKey = photoId + ".jpg"
    photo = Photo(
        id=photoId,
        ownerId=user.id,
        title=title,
        imageUrl=f"/api/v1/photos/{photoId}/image",
        storageKey=storageKey,
        contentHash=hashlib.sha256(normalizedBytes).hexdigest(),
        mimeType="image/jpeg",
        width=width,
        height=height,
        fileSize=len(normalizedBytes),
        photographer=user.nickname,
        rightsStatus="owner_attested",
        publicationStatus="draft",
        licenseName="All rights reserved",
        attribution=user.nickname,
        **metadata,
    )
    storage.putImage(storageKey, normalizedBytes)
    try:
        session.add(photo)
        session.flush()
        if storage.settings.photoAnalysisEnabled:
            from neareast_api.modules.enrichment.service import enqueuePhoto

            enqueuePhoto(session, photo)
        session.commit()
    except Exception:
        session.rollback()
        storage.deleteImage(storageKey)
        raise
    return photo


def updatePhoto(session, photo, payload):
    changes = payload.model_dump(exclude_unset=True)
    for fieldName, entityClass in (("tagIds", Tag), ("subjectPlaceIds", Place)):
        if fieldName in changes:
            validateReferences(session, entityClass, changes[fieldName])
    if "tagIds" in changes:
        session.execute(delete(PhotoTag).where(PhotoTag.photoId == photo.id))
        for tagId in set(changes.pop("tagIds")):
            session.add(PhotoTag(photoId=photo.id, tagId=tagId, provenance="uploader"))
    if "subjectPlaceIds" in changes:
        session.execute(
            delete(PhotoPlace).where(
                PhotoPlace.photoId == photo.id, PhotoPlace.relation == "subject"
            )
        )
        for placeId in set(changes.pop("subjectPlaceIds")):
            session.add(PhotoPlace(photoId=photo.id, placeId=placeId, provenance="uploader"))
    if "cameraLatitude" in changes:
        photo.locationStatus = "approximate" if changes["cameraLatitude"] is not None else "unknown"
        photo.locationMethod = "user_provided" if changes["cameraLatitude"] is not None else None
    if "capturedAt" in changes:
        photo.capturedAtPrecision = "second" if changes["capturedAt"] else "unknown"
        for name, value in parseCapture(
            changes["capturedAt"].isoformat() if changes["capturedAt"] else None
        ).items():
            setattr(photo, name, value)
        photo.captureEvidence = {"method": "uploader"}
    for fieldName, value in changes.items():
        setattr(photo, fieldName, value)
    session.flush()
    return photo
