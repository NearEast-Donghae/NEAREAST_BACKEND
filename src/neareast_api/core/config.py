import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    docsEnabled: bool = True
    dbHost: str = "127.0.0.1"
    dbPort: int = Field(default=55440, ge=1, le=65535)
    dbName: str = "neareast_photo"
    dbUser: str = "neareast"
    dbPassword: SecretStr = SecretStr("")
    corsOrigins: str = "http://localhost:5173,http://127.0.0.1:5173"
    mediaRoot: Path = Path("storage/uploads")
    sessionHours: int = Field(default=168, ge=1, le=720)
    maxUploadBytes: int = Field(default=10485760, ge=1024, le=52428800)
    dbSslMode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = "prefer"
    dbSslRootCert: str = ""
    mediaBackend: Literal["local", "s3"] = "local"
    s3Bucket: str = ""
    s3Prefix: str = "photos/"
    awsRegion: str = "ap-northeast-2"
    openaiApiKey: SecretStr = SecretStr("")
    aiModel: str = "gpt-4.1-mini"
    aiTimeoutSeconds: int = Field(default=60, ge=5, le=120)
    photoAnalysisEnabled: bool = False
    # Chat model; empty means the same model as aiModel.
    agentModel: str = ""
    agentTurnsPerMinute: int = Field(default=10, ge=1, le=120)
    agentTurnsPerDay: int = Field(default=300, ge=1, le=10000)
    # Photo descriptions and search phrases are embedded with this model for meaning-based search.
    # The large model was chosen on the real catalog: for "바다 위 다리" its first results are all
    # sea bridges, and an unrelated phrase scores clearly lower than a related one.
    embeddingModel: str = "text-embedding-3-large"
    embeddingDimensions: int = Field(default=1024, ge=64, le=3072)
    tmapApiKey: SecretStr = SecretStr("")
    tmapTransitApiKey: SecretStr = SecretStr("")
    maxRouteCalls: int = Field(default=30, ge=1, le=100)
    # When the route provider refuses (quota used up, key rejected), plan with a labelled estimate
    # from straight-line distance instead of failing. Off: distances and times come from TMAP only.
    routeEstimateFallback: bool = False

    @classmethod
    def fromEnv(cls):
        values = {}
        for fieldName in cls.model_fields:
            envName = "NEAREAST_" + re.sub(r"(?<!^)(?=[A-Z])", "_", fieldName).upper()
            if envName in os.environ:
                values[fieldName] = os.environ[envName]
        # TMAP's console calls the credential an "appKey"; both spellings are accepted.
        if not values.get("tmapApiKey") and os.environ.get("NEAREAST_TMAP_APP_KEY"):
            values["tmapApiKey"] = os.environ["NEAREAST_TMAP_APP_KEY"]
        return cls.model_validate(values)
