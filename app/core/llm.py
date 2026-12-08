"""One interface for every LLM call (CLAUDE.md section 3).

`LLMClient.generate` sends a system prompt and some parts (text or files), optionally lets
the model call tools, and returns an instance of the requested Pydantic schema, validated
in code. Two implementations:

- `GeminiClient`: the real model through the official `google-genai` SDK.
- `FakeLLMClient`: scripted answers for unit tests (no network).

`GeminiClient` caches every response on disk, keyed by the exact request. With
`replay_only=True` it never calls the API, so recorded responses can run in CI.
`readonly_cache_dirs` are extra recordings it reads but never writes, such as the
committed answers for the demo samples (data/demo_cache).
"""

import functools
import hashlib
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

from app.core import tracing

logger = logging.getLogger("app.llm")


@dataclass(frozen=True)
class FilePart:
    data: bytes
    mime_type: str


Part = str | FilePart


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema of the arguments
    handler: Callable[[dict[str, Any]], Any]


@dataclass(frozen=True)
class Usage:
    task: str
    prompt_version: str
    model: str
    input_tokens: int
    output_tokens: int
    thought_tokens: int
    latency_ms: int
    cached: bool


@dataclass(frozen=True)
class ToolCallRecord:
    name: str
    args: dict[str, Any]
    result: Any


@dataclass
class LLMResult[T: BaseModel]:
    value: T
    usage: list[Usage] = field(default_factory=list)
    tool_calls: list[ToolCallRecord] = field(default_factory=list)


class LLMError(Exception):
    """The model call failed."""


class SchemaError(LLMError):
    """The model's answer did not match the requested schema."""


class ReplayMissError(LLMError):
    """Replay-only mode and no recorded response for this request."""


class LLMClient(Protocol):
    model: str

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
    ) -> LLMResult[T]: ...


def parse_answer[T: BaseModel](text: str | None, schema: type[T]) -> T:
    if not text:
        raise SchemaError("empty answer")
    try:
        return schema.model_validate_json(text)
    except ValidationError as exc:
        raise SchemaError(f"answer does not match {schema.__name__}: {exc}") from exc


def _run_tool(spec: ToolSpec | None, args: dict[str, Any]) -> Any:
    if spec is None:
        return {"error": "unknown tool"}
    with tracing.observe(spec.name, as_type="tool", input=args) as obs:
        try:
            result = spec.handler(args)
        except Exception as exc:  # a tool failure is reported to the model, not raised
            logger.warning("tool %s failed: %s", spec.name, exc)
            result = {"error": f"tool failed: {type(exc).__name__}"}
        obs.update(output=result)
        return result


def trace_input(system: str, contents: list[types.Content]) -> dict[str, Any]:
    """What a trace shows of a request: texts, tool calls and results; files by size."""

    def part(p: types.Part) -> Any:
        if p.text is not None:
            return p.text
        if p.inline_data is not None:
            size = len(p.inline_data.data or b"")
            return f"<file {p.inline_data.mime_type}, {size} bytes>"
        if p.function_call is not None:
            return {"tool_call": p.function_call.name, "args": p.function_call.args}
        if p.function_response is not None:
            return {"tool_result": p.function_response.name, **(p.function_response.response or {})}
        return "<other part>"

    return {
        "system": system,
        "messages": [{"role": c.role, "parts": [part(p) for p in c.parts or []]} for c in contents],
    }


TOOL_LIMIT_MESSAGE = {"error": "tool call limit reached; answer now with the information you have"}


class GeminiClient:
    def __init__(
        self,
        *,
        api_key: str | None,
        model: str,
        thinking_level: str = "minimal",
        timeout_seconds: float = 60,
        retry_attempts: int = 3,
        retry_max_delay_seconds: float = 10,
        cache_dir: str | Path | None = None,
        readonly_cache_dirs: Sequence[str | Path] = (),
        replay_only: bool = False,
        min_seconds_between_calls: float = 0,
    ) -> None:
        self.model = model
        # Pacing for batch runs (evaluation): wait between real API calls so a
        # per-minute quota is not exceeded. Cache hits are not delayed.
        self._min_interval = min_seconds_between_calls
        self._last_call = 0.0
        self._thinking_level = thinking_level
        self._cache_dir = Path(cache_dir) if cache_dir else None
        self._readonly_dirs = [Path(d) for d in readonly_cache_dirs if d]
        self._replay_only = replay_only
        # Recordings read so far, so a recorder can keep exactly what a run used.
        self.used_recordings: set[Path] = set()
        self._client: genai.Client | None = None
        if not replay_only:
            if not api_key:
                raise LLMError("GEMINI_API_KEY is not set")
            self._client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    timeout=int(timeout_seconds * 1000),
                    # The SDK retries 408, 429 and 5xx with exponential backoff and jitter.
                    retry_options=types.HttpRetryOptions(
                        attempts=retry_attempts,
                        initial_delay=2.0,
                        max_delay=retry_max_delay_seconds,
                        exp_base=2.0,
                    ),
                ),
            )

    # --- one request, with cache ------------------------------------------------------

    def _cache_key(self, contents: list[types.Content], config: types.GenerateContentConfig) -> str:
        """Hash of the request's stable content only.

        SDK objects carry extra fields that differ between a live response and the same
        response reloaded from disk, so the key is built from what the model actually
        sees: texts, file hashes, function calls and results, thought signatures.
        """

        def part_key(part: types.Part) -> dict[str, Any]:
            key: dict[str, Any] = {}
            if part.text is not None:
                key["text"] = part.text
            if part.inline_data is not None and part.inline_data.data is not None:
                key["file"] = hashlib.sha256(part.inline_data.data).hexdigest()
                key["mime"] = part.inline_data.mime_type
            if part.function_call is not None:
                key["call"] = [part.function_call.name, part.function_call.args]
            if part.function_response is not None:
                key["result"] = [part.function_response.name, part.function_response.response]
            if part.thought_signature:
                key["sig"] = hashlib.sha256(part.thought_signature).hexdigest()
            return key

        tool_config = config.tool_config
        payload = {
            "model": self.model,
            "contents": [[c.role, [part_key(p) for p in c.parts or []]] for c in contents],
            "system": config.system_instruction,
            "schema": config.response_json_schema,
            "thinking": self._thinking_level,
            "tools": [
                [f.name, f.description, f.parameters_json_schema]
                for t in config.tools or []
                for f in (t.function_declarations or [])  # type: ignore[union-attr]
            ],
            "tool_mode": str(tool_config.function_calling_config.mode)
            if tool_config and tool_config.function_calling_config
            else None,
        }
        blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()
        return hashlib.sha256(blob).hexdigest()

    def _call(
        self,
        task: str,
        prompt_version: str,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
    ) -> tuple[types.GenerateContentResponse, Usage]:
        key = self._cache_key(contents, config)
        with tracing.observe(
            task,
            as_type="generation",
            model=self.model,
            version=prompt_version,
            input=trace_input(str(config.system_instruction or ""), contents),
            model_parameters={"thinking_level": str(self._thinking_level)},
        ) as generation:
            response, usage = self._call_untraced(task, prompt_version, contents, config, key)
            calls = response.function_calls or []
            generation.update(
                output=[{"tool_call": c.name, "args": c.args} for c in calls] or response.text,
                usage_details={
                    "input": usage.input_tokens,
                    "output": usage.output_tokens,
                    "thought": usage.thought_tokens,
                },
                metadata={"cached": usage.cached, "latency_ms": usage.latency_ms},
            )
        return response, usage

    def _call_untraced(
        self,
        task: str,
        prompt_version: str,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
        key: str,
    ) -> tuple[types.GenerateContentResponse, Usage]:
        path = self._cache_dir / f"{key}.json" if self._cache_dir else None
        recorded = next(
            (
                p
                for p in [path, *(d / f"{key}.json" for d in self._readonly_dirs)]
                if p is not None and p.exists()
            ),
            None,
        )
        started = time.perf_counter()
        cached = False
        if recorded is not None:
            self.used_recordings.add(recorded)
            response = types.GenerateContentResponse.model_validate_json(recorded.read_text())
            cached = True
        elif self._replay_only or self._client is None:
            raise ReplayMissError(f"no recorded response for {task} (key {key[:12]})")
        else:
            wait = self._last_call + self._min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()
            started = time.perf_counter()  # latency excludes the pacing wait
            try:
                response = self._client.models.generate_content(
                    model=self.model, contents=contents, config=config
                )
            except Exception as exc:
                logger.warning("llm call failed task=%s error=%s", task, type(exc).__name__)
                raise LLMError(f"{task}: {type(exc).__name__}: {exc}") from exc
            if path is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(response.model_dump_json(exclude_none=True))

        meta = response.usage_metadata
        usage = Usage(
            task=task,
            prompt_version=prompt_version,
            model=self.model,
            input_tokens=(meta.prompt_token_count or 0) if meta else 0,
            output_tokens=(meta.candidates_token_count or 0) if meta else 0,
            thought_tokens=(meta.thoughts_token_count or 0) if meta else 0,
            latency_ms=int((time.perf_counter() - started) * 1000),
            cached=cached,
        )
        logger.info(
            "llm call task=%s prompt=%s model=%s in=%d out=%d thought=%d ms=%d cached=%s",
            usage.task,
            usage.prompt_version,
            usage.model,
            usage.input_tokens,
            usage.output_tokens,
            usage.thought_tokens,
            usage.latency_ms,
            usage.cached,
        )
        return response, usage

    # --- public API -------------------------------------------------------------------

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
        user_parts = [
            types.Part.from_text(text=p)
            if isinstance(p, str)
            else types.Part.from_bytes(data=p.data, mime_type=p.mime_type)
            for p in parts
        ]
        contents = [types.Content(role="user", parts=user_parts)]
        specs = {t.name: t for t in tools}

        def config(allow_tools: bool) -> types.GenerateContentConfig:
            cfg = types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_json_schema=schema.model_json_schema(),
                thinking_config=types.ThinkingConfig(thinking_level=self._thinking_level),
            )
            if tools:
                cfg.tools = [
                    types.Tool(
                        function_declarations=[
                            types.FunctionDeclaration(
                                name=t.name,
                                description=t.description,
                                parameters_json_schema=t.parameters,
                            )
                            for t in tools
                        ]
                    )
                ]
                # We run the tools ourselves, to enforce the call limit and log each call.
                cfg.automatic_function_calling = types.AutomaticFunctionCallingConfig(disable=True)
                mode = (
                    types.FunctionCallingConfigMode.AUTO
                    if allow_tools
                    else types.FunctionCallingConfigMode.NONE
                )
                cfg.tool_config = types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(mode=mode)
                )
            return cfg

        usages: list[Usage] = []
        records: list[ToolCallRecord] = []
        allow_tools = bool(tools)
        # Each round either answers or asks for tools. Bound the rounds as a safety net.
        for _ in range(max_tool_calls + 2):
            response, usage = self._call(task, prompt_version, contents, config(allow_tools))
            usages.append(usage)
            calls = response.function_calls or []
            if not calls:
                return LLMResult(parse_answer(response.text, schema), usages, records)
            # Gemini 3 returns thought signatures in this content: send it back unchanged.
            assert response.candidates and response.candidates[0].content
            contents.append(response.candidates[0].content)
            reply_parts = []
            for call in calls:
                args = dict(call.args or {})
                if len(records) >= max_tool_calls:
                    result: Any = TOOL_LIMIT_MESSAGE
                else:
                    result = _run_tool(specs.get(call.name or ""), args)
                records.append(ToolCallRecord(call.name or "", args, result))
                reply_parts.append(
                    types.Part.from_function_response(
                        name=call.name or "", response={"result": result}
                    )
                )
            contents.append(types.Content(role="user", parts=reply_parts))
            if len(records) >= max_tool_calls:
                allow_tools = False  # force a final answer on the next round
        raise LLMError(f"{task}: no final answer after {max_tool_calls} tool calls")


# --- Fake client for tests --------------------------------------------------------------


@dataclass
class ScriptedTurn:
    """One scripted model turn: either tool calls or a final JSON answer."""

    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    answer: str | None = None


class FakeLLMClient:
    """Plays a script per task. Runs the real tool handlers, so tool code is exercised."""

    model = "fake-llm"

    def __init__(self, scripts: dict[str, list[list[ScriptedTurn]]]) -> None:
        # scripts[task] is a queue of conversations; each conversation is a list of turns.
        self._scripts = {task: list(convs) for task, convs in scripts.items()}
        self.requests: list[dict[str, Any]] = []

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
        self.requests.append({"task": task, "system": system, "parts": list(parts)})
        if not self._scripts.get(task):
            raise LLMError(f"fake: no script left for task {task}")
        conversation = self._scripts[task].pop(0)
        specs = {t.name: t for t in tools}
        records: list[ToolCallRecord] = []
        usage = Usage(task, prompt_version, self.model, 0, 0, 0, 0, cached=False)
        for turn in conversation:
            for name, args in turn.tool_calls:
                if len(records) >= max_tool_calls:
                    result: Any = TOOL_LIMIT_MESSAGE
                else:
                    result = _run_tool(specs.get(name), args)
                records.append(ToolCallRecord(name, args, result))
            if turn.answer is not None:
                return LLMResult(parse_answer(turn.answer, schema), [usage], records)
        raise LLMError("fake: script has no final answer")


@functools.cache
def _warn_no_key() -> None:
    logger.warning("GEMINI_API_KEY is not set: recorded answers only")


def make_llm_client() -> LLMClient:
    from app.core.config import get_settings

    settings = get_settings()
    key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else None
    # Without a key the app still runs on recorded answers (the demo samples); any other
    # model call fails and the pipeline sends that invoice to review.
    if not key and not settings.llm_replay_only:
        _warn_no_key()
    return GeminiClient(
        api_key=key,
        model=settings.gemini_model,
        thinking_level=settings.gemini_thinking_level,
        timeout_seconds=settings.llm_timeout_seconds,
        retry_attempts=settings.llm_retry_attempts,
        retry_max_delay_seconds=settings.llm_retry_max_delay_seconds,
        cache_dir=settings.llm_cache_dir or None,
        readonly_cache_dirs=[settings.llm_demo_cache_dir] if settings.llm_demo_cache_dir else [],
        replay_only=settings.llm_replay_only or not key,
    )
