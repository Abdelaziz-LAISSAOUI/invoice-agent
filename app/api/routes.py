"""HTTP routes."""

import os
from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from app.core import db

router = APIRouter()


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["ok", "unreachable"]
    # The deployed commit: Render sets RENDER_GIT_COMMIT; None elsewhere.
    commit: str | None = None


@router.get("/health", response_model=HealthResponse)
def health(response: Response) -> HealthResponse:
    commit = (os.environ.get("RENDER_GIT_COMMIT") or "")[:7] or None
    if db.database_is_reachable():
        return HealthResponse(status="ok", database="ok", commit=commit)
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(status="degraded", database="unreachable", commit=commit)
