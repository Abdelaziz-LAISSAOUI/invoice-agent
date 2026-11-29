"""Snapshot round trip and integrity; embedder cache, replay and normalisation."""

import json
import math
from datetime import date
from pathlib import Path

import pytest

from app.rag import snapshot
from app.rag.chunking import Chunk
from app.rag.embed import EmbeddingError, GeminiEmbedder, HashEmbedder, l2_normalise


def chunk(i: int) -> Chunk:
    return Chunk(
        chunk_id=f"BOI-TVA-TEST-10 §{i}",
        source="BOFiP-Impôts",
        document_id="BOI-TVA-TEST-10",
        title="TVA - Test",
        section_path=["I. Titre"],
        paragraph=str(i),
        publication_date=date(2025, 1, 1),
        url="https://bofip.impots.gouv.fr/x",
        text=f"Paragraphe {i}.",
    )


def test_snapshot_round_trip(tmp_path: Path) -> None:
    chunks = [chunk(1), chunk(2)]
    vectors = [[0.5, -0.25, 1.0], [0.0, 0.125, -1.5]]  # exact in float32
    manifest = snapshot.save(chunks, vectors, {"source": "BOFiP-Impôts"}, tmp_path)
    assert manifest["chunk_count"] == 2 and manifest["dim"] == 3
    loaded_chunks, loaded_vectors, loaded_manifest = snapshot.load(tmp_path)
    assert loaded_chunks == chunks
    assert loaded_vectors == vectors
    assert loaded_manifest["version"] == manifest["version"]


def test_tampered_snapshot_is_refused(tmp_path: Path) -> None:
    snapshot.save([chunk(1)], [[1.0, 0.0]], {}, tmp_path)
    path = tmp_path / snapshot.CHUNKS_FILE
    path.write_text(path.read_text().replace("Paragraphe 1", "Paragraphe 9"))
    with pytest.raises(snapshot.SnapshotError, match="do not match"):
        snapshot.load(tmp_path)


def test_missing_snapshot_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(snapshot.SnapshotError, match="no index snapshot"):
        snapshot.load(tmp_path)


def test_save_needs_one_vector_per_chunk(tmp_path: Path) -> None:
    with pytest.raises(snapshot.SnapshotError):
        snapshot.save([chunk(1), chunk(2)], [[1.0]], {}, tmp_path)


def test_replay_reads_recorded_vectors_and_fails_on_a_miss(tmp_path: Path) -> None:
    recorder = GeminiEmbedder(api_key=None, model="m", dim=2, replay_only=True)
    key = recorder._key("bonjour", "query")
    recording = tmp_path / "recorded.jsonl"
    recording.write_text(json.dumps({"key": key, "vector": [0.6, 0.8]}) + "\n")

    embedder = GeminiEmbedder(
        api_key=None, model="m", dim=2, readonly_cache_paths=[recording], replay_only=True
    )
    assert embedder.embed(["bonjour"], "query") == [[0.6, 0.8]]
    with pytest.raises(EmbeddingError, match="no recorded embedding"):
        embedder.embed(["bonsoir"], "query")
    # Same text, other task: a different request, so not recorded.
    with pytest.raises(EmbeddingError):
        embedder.embed(["bonjour"], "document")


def test_live_mode_needs_a_key() -> None:
    with pytest.raises(EmbeddingError, match="GEMINI_API_KEY"):
        GeminiEmbedder(api_key=None, model="m", dim=2)


def test_l2_normalise() -> None:
    assert l2_normalise([3.0, 4.0]) == [0.6, 0.8]
    assert l2_normalise([0.0, 0.0]) == [0.0, 0.0]


def test_hash_embedder_is_deterministic_and_unit_length() -> None:
    embedder = HashEmbedder(dim=64)
    [a, b] = embedder.embed(["taux réduit livres", "taux réduit livres"], "document")
    assert a == b
    assert math.isclose(sum(x * x for x in a), 1.0)
