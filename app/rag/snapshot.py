"""The committed index snapshot: chunks, their vectors and a manifest (data/rag).

Committing the vectors means a fresh deployment, CI and a stranger cloning the repository
can load the index into PostgreSQL without any embedding call. The manifest records where
the text came from and when (attribution required by the Licence Ouverte), and a hash
of the chunks and vectors so a mismatch is caught at load time.
"""

import hashlib
import json
import sys
from array import array
from pathlib import Path
from typing import Any

from app.rag.chunking import Chunk

RAG_DIR = Path(__file__).resolve().parents[2] / "data" / "rag"
CHUNKS_FILE = "chunks.jsonl"
VECTORS_FILE = "chunk_vectors.f32"  # float32, little-endian, one row per chunk, in order
MANIFEST_FILE = "manifest.json"


class SnapshotError(Exception):
    pass


def _to_bytes(vectors: list[list[float]]) -> bytes:
    flat = array("f", (x for v in vectors for x in v))
    if sys.byteorder == "big":
        flat.byteswap()
    return flat.tobytes()


def _from_bytes(blob: bytes, dim: int) -> list[list[float]]:
    flat = array("f")
    flat.frombytes(blob)
    if sys.byteorder == "big":
        flat.byteswap()
    return [flat[i : i + dim].tolist() for i in range(0, len(flat), dim)]


def save(
    chunks: list[Chunk],
    vectors: list[list[float]],
    meta: dict[str, Any],
    directory: Path = RAG_DIR,
) -> dict[str, Any]:
    if len(chunks) != len(vectors):
        raise SnapshotError("one vector per chunk is required")
    directory.mkdir(parents=True, exist_ok=True)
    chunk_bytes = "".join(c.model_dump_json() + "\n" for c in chunks).encode("utf-8")
    vector_bytes = _to_bytes(vectors)
    (directory / CHUNKS_FILE).write_bytes(chunk_bytes)
    (directory / VECTORS_FILE).write_bytes(vector_bytes)
    manifest = {
        **meta,
        "chunk_count": len(chunks),
        "dim": len(vectors[0]) if vectors else 0,
        "version": hashlib.sha256(chunk_bytes + vector_bytes).hexdigest(),
    }
    (directory / MANIFEST_FILE).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return manifest


def load(directory: Path = RAG_DIR) -> tuple[list[Chunk], list[list[float]], dict[str, Any]]:
    try:
        manifest = json.loads((directory / MANIFEST_FILE).read_text(encoding="utf-8"))
        chunk_bytes = (directory / CHUNKS_FILE).read_bytes()
        vector_bytes = (directory / VECTORS_FILE).read_bytes()
    except FileNotFoundError as exc:
        raise SnapshotError(f"no index snapshot in {directory}") from exc
    if hashlib.sha256(chunk_bytes + vector_bytes).hexdigest() != manifest["version"]:
        raise SnapshotError("snapshot files do not match the manifest")
    chunks = [Chunk.model_validate_json(line) for line in chunk_bytes.decode().splitlines()]
    vectors = _from_bytes(vector_bytes, manifest["dim"])
    if len(chunks) != len(vectors) or len(chunks) != manifest["chunk_count"]:
        raise SnapshotError("chunk and vector counts differ")
    return chunks, vectors, manifest
