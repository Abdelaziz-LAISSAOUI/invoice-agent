"""Tracing to Langfuse Cloud (CLAUDE.md section 3, decisions M4-4).

One trace per processed invoice: a span per graph step, a generation per model call (model,
prompt version, tokens, latency, whether it came from the cache) and a tool observation
per tool call. Model calls outside an invoice (tax questions) get a trace of their own.

Off unless the three LANGFUSE_* settings are present and TRACING_ENABLED is not false;
tests and CI never send anything. When off, every helper here does nothing.

Privacy (CLAUDE.md section 12): only synthetic invoices are processed, and still every
value is masked before it leaves the process (IBANs and e-mail addresses, the same rule as
the logs). Files are never sent: a PDF or image appears as its type and size only. Only
this SDK's own spans are exported, not those of other libraries.
"""

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from app.core.logging import mask

logger = logging.getLogger("app.tracing")

# Long texts (a system prompt, an extracted document) are cut in traces.
MAX_TEXT = 4000


def mask_value(data: Any) -> Any:
    """Mask every string inside a JSON-like value, and shorten long texts."""
    if isinstance(data, str):
        masked = mask(data)
        return masked if len(masked) <= MAX_TEXT else masked[:MAX_TEXT] + " [...]"
    if isinstance(data, Mapping):
        return {k: mask_value(v) for k, v in data.items()}
    if isinstance(data, list | tuple):
        return [mask_value(v) for v in data]
    return data


def _mask_hook(*, data: Any, **_: Any) -> Any:
    return mask_value(data)


class _Off:
    """Stands in for an observation when tracing is off."""

    def update(self, **_: Any) -> "_Off":
        return self


def make_langfuse(
    public_key: str, secret_key: str, base_url: str, **extra: Any
) -> Any:  # Langfuse, imported lazily so the app starts without it configured
    from langfuse import Langfuse
    from langfuse.span_filter import is_langfuse_span

    return Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        base_url=base_url,
        mask=_mask_hook,
        should_export_span=is_langfuse_span,
        **extra,
    )


@lru_cache
def get_langfuse() -> Any | None:
    from app.core.config import get_settings

    s = get_settings()
    if not (
        s.tracing_enabled
        and s.langfuse_public_key
        and s.langfuse_secret_key
        and s.langfuse_base_url
    ):
        return None
    logger.info("tracing to Langfuse at %s", s.langfuse_base_url)
    return make_langfuse(
        s.langfuse_public_key.get_secret_value(),
        s.langfuse_secret_key.get_secret_value(),
        s.langfuse_base_url,
        environment=s.tracing_environment,
    )


@contextmanager
def observe(name: str, as_type: str = "span", **fields: Any) -> Iterator[Any]:
    """An observation nested under the current one; yields an object with `update()`.

    `fields` are passed to Langfuse: input, metadata, model, version, usage_details...
    A failure inside is marked as an error on the observation, then re-raised."""
    client = get_langfuse()
    if client is None:
        yield _Off()
        return
    with client.start_as_current_observation(name=name, as_type=as_type, **fields) as obs:
        try:
            yield obs
        except Exception as exc:
            obs.update(level="ERROR", status_message=f"{type(exc).__name__}: {exc}"[:500])
            raise


@contextmanager
def trace(name: str, tags: list[str] | None = None, **fields: Any) -> Iterator[Any]:
    """The root observation of a trace, with a trace name and tags."""
    client = get_langfuse()
    if client is None:
        yield _Off()
        return
    from langfuse import propagate_attributes

    with propagate_attributes(trace_name=name, tags=tags or []), observe(name, **fields) as obs:
        yield obs


def flush() -> None:
    """Send what is buffered; call at the end of a script."""
    client = get_langfuse()
    if client is not None:
        client.flush()
