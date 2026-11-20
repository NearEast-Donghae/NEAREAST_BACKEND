from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from neareast_api.modules.auth.dto import InputDto


class PhotoUpdate(InputDto):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    subjectPlaceIds: list[str] | None = Field(default=None, max_length=20)
    tagIds: list[str] | None = Field(default=None, max_length=30)
    cameraLatitude: float | None = Field(default=None, ge=-90, le=90)
    cameraLongitude: float | None = Field(default=None, ge=-180, le=180)
    locationText: str | None = Field(default=None, max_length=500)
    capturedAt: AwareDatetime | None = None
    publicationStatus: Literal["draft", "published", "hidden"] | None = None

    @model_validator(mode="after")
    def validateCoordinates(self):
        latitudeSet = "cameraLatitude" in self.model_fields_set
        longitudeSet = "cameraLongitude" in self.model_fields_set
        if latitudeSet != longitudeSet or (self.cameraLatitude is None) != (
            self.cameraLongitude is None
        ):
            raise ValueError("Both camera coordinates must be supplied together")
        for fieldName in ("title", "publicationStatus", "tagIds", "subjectPlaceIds"):
            if fieldName in self.model_fields_set and getattr(self, fieldName) is None:
                raise ValueError(f"{fieldName} cannot be null")
        return self


class OnboardingRequest(InputDto):
    photoIds: list[str] = Field(min_length=1, max_length=30)


class PreferenceItem(InputDto):
    tagId: str
    weight: float = Field(ge=0, le=1)


class PreferenceRequest(InputDto):
    preferences: list[PreferenceItem] = Field(max_length=50)
