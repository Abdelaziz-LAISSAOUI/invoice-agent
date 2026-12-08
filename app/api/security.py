"""Demo protection: a shared access token and simple upload limits."""

import secrets
import time
from collections import defaultdict, deque
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.review.models import InvoiceRow

token_header = APIKeyHeader(name="X-Access-Token", auto_error=False)


def require_token(
    settings: Annotated[Settings, Depends(get_settings)],
    token: Annotated[str | None, Depends(token_header)],
) -> None:
    if settings.access_token is None:
        return  # protection off (local development)
    expected = settings.access_token.get_secret_value()
    # Constant-time comparison: no timing hint about the token.
    if token is None or not secrets.compare_digest(token, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or wrong access token")


class SlidingWindowLimiter:
    """Allow `limit` events per `window` seconds per key. In memory: one instance only."""

    def __init__(self, window: float = 60.0) -> None:
        self.window = window
        self.events: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, limit: int, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        events = self.events[key]
        while events and events[0] <= now - self.window:
            events.popleft()
        if len(events) >= limit:
            return False
        events.append(now)
        return True


upload_limiter = SlidingWindowLimiter()


def client_key(request: Request) -> str:
    # Behind a hosting proxy the client address is the first X-Forwarded-For entry.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def limit_uploads(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[Session, Depends(get_session)],
) -> None:
    if not upload_limiter.allow(client_key(request), settings.uploads_per_minute_per_client):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many uploads, wait a minute")
    start_of_day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    today = session.scalar(
        select(func.count()).select_from(InvoiceRow).where(InvoiceRow.created_at >= start_of_day)
    )
    if (today or 0) >= settings.uploads_per_day:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "daily demo limit reached, try again tomorrow"
        )


class DailyCounter:
    """Events per UTC day, in memory (one instance, like the limiter above)."""

    def __init__(self) -> None:
        self.day: str = ""
        self.count = 0

    def allow(self, limit: int, today: str | None = None) -> bool:
        today = today or datetime.now(UTC).date().isoformat()
        if today != self.day:
            self.day, self.count = today, 0
        if self.count >= limit:
            return False
        self.count += 1
        return True


question_limiter = SlidingWindowLimiter()
question_day = DailyCounter()


def limit_questions(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not question_limiter.allow(client_key(request), settings.questions_per_minute_per_client):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many questions, wait a minute")
    if not question_day.allow(settings.questions_per_day):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "daily demo limit reached, try again tomorrow"
        )
