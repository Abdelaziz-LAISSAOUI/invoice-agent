"""Text embeddings behind one small interface.

- `GeminiEmbedder`: `gemini-embedding-001` through `google-genai`. Every vector is cached
  in a JSON-lines file keyed by the exact request, so indexing can stop on a quota error
  and resume the next day without paying twice. `readonly_cache_paths` are committed
  recordings (for example query vectors of the evaluation), read but never written.
- `HashEmbedder`: a deterministic bag-of-words hash for tests (no network). It is only
  lexical, so tests check plumbing, not retrieval quality.

Vectors are L2-normalised here: below 3072 dimensions, gemini-embedding-001 returns
vectors that are not unit length (its documentation says to normalise them).
"""

import hashlib
import json
import logging
import math
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, Protocol

from google import genai
from google.genai import types

logger = logging.getLogger("app.rag.embed")

Task = Literal["document", "query"]
_TASK_TYPES: dict[Task, str] = {"document": "RETRIEVAL_DOCUMENT", "query": "RETRIEVAL_QUERY"}


class EmbeddingError(Exception):
    pass


class Embedder(Protocol):
    model: str
    dim: int

    def embed(self, texts: Sequence[str], task: Task) -> list[list[float]]: ...


def l2_normalise(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector] if norm else list(vector)


class GeminiEmbedder:
    def __init__(
        self,
        *,
        api_key: str | None,
        model: str,
        dim: int,
        cache_path: str | Path | None = None,
        readonly_cache_paths: Sequence[str | Path] = (),
        batch_size: int = 50,
        pause_seconds: float = 0,
        timeout_seconds: float = 60,
        retry_attempts: int = 5,
        replay_only: bool = False,
    ) -> None:
        self.model = model
        self.dim = dim
        self._batch_size = batch_size
        self._pause = pause_seconds
        self._cache_path = Path(cache_path) if cache_path else None
        self._cache: dict[str, list[float]] = {}
        for path in [*readonly_cache_paths, *([self._cache_path] if self._cache_path else [])]:
            self._cache.update(_read_cache(Path(path)))
        self._client: genai.Client | None = None
        if not replay_only:
            if not api_key:
                raise EmbeddingError("GEMINI_API_KEY is not set")
            self._client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    timeout=int(timeout_seconds * 1000),
                    retry_options=types.HttpRetryOptions(
                        attempts=retry_attempts, initial_delay=5.0, max_delay=60.0, exp_base=2.0
                    ),
                ),
            )

    def _key(self, text: str, task: Task) -> str:
        blob = json.dumps([self.model, self.dim, _TASK_TYPES[task], text], ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()

    def embed(self, texts: Sequence[str], task: Task) -> list[list[float]]:
        keys = [self._key(t, task) for t in texts]
        missing = [i for i, k in enumerate(keys) if k not in self._cache]
        for start in range(0, len(missing), self._batch_size):
            batch = missing[start : start + self._batch_size]
            if self._client is None:
                raise EmbeddingError(f"no recorded embedding for {len(missing)} texts")
            if start and self._pause:
                time.sleep(self._pause)
            began = time.perf_counter()
            # One Content per text: gemini-embedding-001 returns one vector per Content.
            batch_texts = [types.Content(parts=[types.Part(text=texts[i])]) for i in batch]
            try:
                result = self._client.models.embed_content(
                    model=self.model,
                    contents=batch_texts,
                    config=types.EmbedContentConfig(
                        task_type=_TASK_TYPES[task], output_dimensionality=self.dim
                    ),
                )
            except Exception as exc:
                logger.warning("embedding call failed error=%s", type(exc).__name__)
                raise EmbeddingError(f"{type(exc).__name__}: {exc}") from exc
            vectors = [l2_normalise(e.values or []) for e in result.embeddings or []]
            if len(vectors) != len(batch) or any(len(v) != self.dim for v in vectors):
                raise EmbeddingError("unexpected embedding count or dimension")
            new = {keys[i]: v for i, v in zip(batch, vectors, strict=True)}
            self._cache.update(new)
            if self._cache_path is not None:
                _append_cache(self._cache_path, new)
            logger.info(
                "embedding call model=%s task=%s texts=%d chars=%d ms=%d",
                self.model,
                task,
                len(batch),
                sum(len(texts[i]) for i in batch),
                int((time.perf_counter() - began) * 1000),
            )
        return [self._cache[k] for k in keys]


def _read_cache(path: Path) -> dict[str, list[float]]:
    if not path.exists():
        return {}
    out: dict[str, list[float]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            out[row["key"]] = row["vector"]
    return out


def _append_cache(path: Path, vectors: dict[str, list[float]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for key, vector in vectors.items():
            f.write(json.dumps({"key": key, "vector": vector}) + "\n")


class HashEmbedder:
    """Deterministic, lexical vectors for tests: each word adds +-1 to one bucket."""

    model = "hash-test"

    def __init__(self, dim: int = 768) -> None:
        self.dim = dim

    def embed(self, texts: Sequence[str], task: Task) -> list[list[float]]:
        out = []
        for text in texts:
            vector = [0.0] * self.dim
            for word in re.findall(r"\w{3,}", text.casefold()):
                digest = hashlib.sha1(word.encode()).digest()
                bucket = int.from_bytes(digest[:4], "big") % self.dim
                vector[bucket] += 1.0 if digest[4] % 2 else -1.0
            out.append(l2_normalise(vector))
        return out


def make_embedder(*, replay_only: bool | None = None) -> Embedder:
    from app.core.config import get_settings

    s = get_settings()
    key = s.gemini_api_key.get_secret_value() if s.gemini_api_key else None
    replay = s.llm_replay_only if replay_only is None else replay_only
    # Without a key, only recorded query vectors are available (see make_llm_client).
    return GeminiEmbedder(
        api_key=key,
        model=s.gemini_embedding_model,
        dim=s.gemini_embedding_dim,
        cache_path=s.embedding_cache_path or None,
        readonly_cache_paths=[p for p in (s.embedding_readonly_cache_path,) if p],
        replay_only=replay or not key,
    )
