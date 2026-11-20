from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


class InputDto(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class LoginRequest(InputDto):
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password: Annotated[
        str, StringConstraints(strip_whitespace=False, min_length=8, max_length=128)
    ]

    @field_validator("email")
    @classmethod
    def normalizeEmail(cls, email):
        return email.casefold()


class SignupRequest(LoginRequest):
    nickname: str = Field(min_length=1, max_length=40)


class ProfileUpdate(InputDto):
    nickname: str = Field(min_length=1, max_length=40)


class UserResponse(InputDto):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email: str
    nickname: str
