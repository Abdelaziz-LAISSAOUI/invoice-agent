"""Record the model's answers for the demo samples, so clicking one costs no API quota.

    uv run python -m evals.record_demo           # live calls for the 7 samples only
    uv run python -m evals.record_demo --check   # replay only: fails on any missing answer

The samples (data/synthetic/demo_samples.json) are processed in order against a fresh
SQLite database seeded with the demo supplier history, which is the state of a newly
deployed app. Answers go to data/demo_cache, which the app reads but never writes.

Recording is all or nothing: answers are written to a temporary folder and replace the
old ones only if every model call succeeded, so a quota error never leaves a partial
cache behind.
"""

import argparse
import json
import shutil
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.core.llm import GeminiClient, LLMClient, LLMError, LLMResult, Part, SchemaError, ToolSpec
from app.review.models import Base
from app.review.seed import seed_supplier_history
from app.review.service import process_upload_with_state

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "synthetic"
DEMO_CACHE = ROOT / "data" / "demo_cache"


class FailureLog:
    """Wraps a client and remembers call failures the pipeline would otherwise absorb.

    The pipeline turns a failed call into "send to review", which is right for a visitor
    but would hide a missing recording here. A schema error is a real model answer and
    is replayed like any other, so it is not counted as a failure.
    """

    def __init__(self, inner: LLMClient) -> None:
        self.inner = inner
        self.model = inner.model
        self.failures: list[str] = []

    def generate[T: BaseModel](
        self,
        *,
        task: str,
        prompt_version: str,
        system: str,
        parts: Sequence[Part],
        schema: type[T],
        tools: Sequence[ToolSpec] = (),
        max_tool_calls: int = 6,
    ) -> LLMResult[T]:
        try:
            return self.inner.generate(
                task=task,
                prompt_version=prompt_version,
                system=system,
                parts=parts,
                schema=schema,
                tools=tools,
                max_tool_calls=max_tool_calls,
            )
        except SchemaError:
            raise
        except LLMError as exc:
            self.failures.append(f"{task}: {str(exc)[:200]}")
            raise


def demo_samples() -> list[str]:
    listed = json.loads((DATA / "demo_samples.json").read_text(encoding="utf-8"))
    return [s["file"] for s in listed]


def process_samples(llm: LLMClient, pause: float = 0) -> list[tuple[str, str]]:
    """Run every sample through the real pipeline; return (file, status) pairs."""
    manifest = json.loads((DATA / "manifest.json").read_text())
    today = date.fromisoformat(manifest["reference_date"])
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    seed_supplier_history(session)
    settings = Settings(_env_file=None)
    results = []
    for i, name in enumerate(demo_samples()):
        if pause and i:
            time.sleep(pause)
        data = (DATA / "invoices" / name).read_bytes()
        row, _ = process_upload_with_state(session, llm, settings, name, data, lambda: today)
        results.append((name, row.status))
    return results


def make_client(cache_dir: Path, replay: bool) -> GeminiClient:
    env = get_settings()
    key = env.gemini_api_key.get_secret_value() if env.gemini_api_key else None
    return GeminiClient(
        api_key=None if replay else key,
        model=env.gemini_model,
        thinking_level=env.gemini_thinking_level,
        timeout_seconds=env.llm_timeout_seconds,
        retry_attempts=5,
        retry_max_delay_seconds=60,
        cache_dir=cache_dir,
        replay_only=replay,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="replay only, no API calls")
    parser.add_argument("--pause", type=float, default=5.0, help="seconds between samples")
    args = parser.parse_args()

    if args.check:
        llm = FailureLog(make_client(DEMO_CACHE, replay=True))
        results = process_samples(llm)
    else:
        tmp = Path(tempfile.mkdtemp(prefix="demo_cache_"))
        llm = FailureLog(make_client(tmp, replay=False))
        results = process_samples(llm, pause=args.pause)
        if not llm.failures:
            for old in DEMO_CACHE.glob("*.json"):
                old.unlink()
            for new in tmp.glob("*.json"):
                shutil.move(new, DEMO_CACHE / new.name)
        shutil.rmtree(tmp, ignore_errors=True)

    for name, status in results:
        print(f"{name}: {status}")
    if llm.failures:
        print("\nModel calls failed; data/demo_cache was not changed:", file=sys.stderr)
        for failure in llm.failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    count = len(list(DEMO_CACHE.glob("*.json")))
    print(f"\nOK: {count} recorded answers in {DEMO_CACHE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
