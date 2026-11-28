"""HTTP routes."""

from typing import Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from app.core import db

router = APIRouter()


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["ok", "unreachable"]


@router.get("/health", response_model=HealthResponse)
def health(response: Response) -> HealthResponse:
    if db.database_is_reachable():
        return HealthResponse(status="ok", database="ok")
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(status="degraded", database="unreachable")
