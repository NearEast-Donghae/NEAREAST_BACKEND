from pydantic import Field

from neareast_api.modules.auth.dto import InputDto


class TurnRequest(InputDto):
    clientRequestId: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=2000)
    # Photos collected on the client since the last turn; omitted keeps the server's list.
    tripPhotoIds: list[str] | None = Field(default=None, max_length=30)
