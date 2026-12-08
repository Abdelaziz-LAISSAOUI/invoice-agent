"""Tax questions: answer a VAT question from the indexed sources, with checked citations.

The same retrieval and answer code as the RAG evaluation (app/rag/answer.py). The
sample questions are evaluated questions whose model answers are committed in
data/demo_cache, so asking one costs no API quota and works without a key.
"""

import json
import logging
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.security import limit_questions, require_token
from app.core import tracing
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.llm import LLMClient, LLMError, ReplayMissError, make_llm_client
from app.rag.answer import ANSWER_PROMPT_VERSION, IndexNotLoadedError, ask
from app.rag.embed import Embedder, EmbeddingError, make_embedder
from app.schemas import Citation

logger = logging.getLogger("app.api")

DEMO_QUESTIONS = Path(__file__).resolve().parents[2] / "data" / "rag" / "demo_questions.json"

router = APIRouter(prefix="/tax", tags=["tax"], dependencies=[Depends(require_token)])


class SampleQuestion(BaseModel):
    id: str
    question: str
    as_of: date
    note: str


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    as_of: date | None = Field(
        default=None, description="Answer with the texts in force on this date (default today)"
    )


class Passage(BaseModel):
    chunk_id: str
    source: str
    title: str
    publication_date: date
    url: str


class AskResponse(BaseModel):
    question: str
    as_of: date
    supported: bool
    answer: str
    citations: list[Citation]
    rejected_citations: int = Field(description="Quotes the code check refused")
    passages: list[Passage] = Field(description="The retrieved passages the model saw")
    model: str
    prompt_version: str
    recorded: bool = Field(description="Answer replayed from a recording (no API call)")


def load_samples() -> list[SampleQuestion]:
    return [SampleQuestion(**q) for q in json.loads(DEMO_QUESTIONS.read_text(encoding="utf-8"))]


def get_llm() -> LLMClient:
    return make_llm_client()


def get_embedder() -> Embedder:
    try:
        return make_embedder()
    except EmbeddingError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc


@router.get("/samples", response_model=list[SampleQuestion])
def samples() -> list[SampleQuestion]:
    return load_samples()


@router.post("/questions", response_model=AskResponse)
def ask_question(
    body: AskRequest,
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[Session, Depends(get_session)],
    llm: Annotated[LLMClient, Depends(get_llm)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
) -> AskResponse:
    as_of = body.as_of or date.today()
    question = body.question.strip()
    # Sample questions replay recorded answers: no quota, so no limit.
    if (question, as_of) not in {(q.question, q.as_of) for q in load_samples()}:
        limit_questions(request, settings)
    try:
        with tracing.trace("tax-question", tags=["tax-question"], input=question):
            hits, answer = ask(session.connection(), llm, embedder, question, as_of)
    except IndexNotLoadedError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "tax sources not loaded") from exc
    except (ReplayMissError, EmbeddingError) as exc:
        # Without a key, only recorded answers and query vectors exist (decisions M5-1).
        if isinstance(exc, ReplayMissError) or "no recorded" in str(exc):
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "no model access on this server: only the sample questions work",
            ) from exc
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "search unavailable") from exc
    except LLMError as exc:
        logger.warning("tax question failed: %s", type(exc).__name__)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "model unavailable, try again later"
        ) from exc
    return AskResponse(
        question=question,
        as_of=as_of,
        supported=answer.supported,
        answer=answer.answer,
        citations=answer.citations,
        rejected_citations=len(answer.rejected),
        passages=[
            Passage(
                chunk_id=h.chunk.chunk_id,
                source=h.chunk.source,
                title=h.chunk.title,
                publication_date=h.chunk.publication_date,
                url=h.chunk.url,
            )
            for h in hits
        ],
        model=llm.model,
        prompt_version=ANSWER_PROMPT_VERSION,
        recorded=all(u.cached for u in answer.usage),
    )
