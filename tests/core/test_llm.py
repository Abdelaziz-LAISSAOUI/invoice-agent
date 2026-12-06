"""LLM client: the real Gemini tool loop with a stubbed HTTP layer, the cache, the fake."""

from pathlib import Path
from typing import Any

import pytest
from google.genai import types
from pydantic import BaseModel

from app.core.llm import (
    FakeLLMClient,
    GeminiClient,
    ReplayMissError,
    SchemaError,
    ScriptedTurn,
    ToolSpec,
    parse_answer,
)


class Answer(BaseModel):
    account: str


def response_with_call(name: str, args: dict[str, Any]) -> types.GenerateContentResponse:
    part = types.Part(
        function_call=types.FunctionCall(name=name, args=args), thought_signature=b"sig"
    )
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[part]))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=10, candidates_token_count=5
        ),
    )


def response_with_text(text: str) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]))
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=20, candidates_token_count=7
        ),
    )


class StubModels:
    def __init__(self, responses: list[types.GenerateContentResponse]) -> None:
        self.responses = responses
        self.requests: list[dict[str, Any]] = []

    def generate_content(self, **kwargs: Any) -> types.GenerateContentResponse:
        self.requests.append(kwargs)
        return self.responses.pop(0)


def stub_client(
    tmp_path: Path, responses: list[types.GenerateContentResponse]
) -> tuple[GeminiClient, StubModels]:
    client = GeminiClient(api_key="test-key", model="m", cache_dir=tmp_path)
    models = StubModels(responses)
    client._client = type("C", (), {"models": models})()
    return client, models


def tool(calls: list[dict[str, Any]]) -> ToolSpec:
    def handler(args: dict[str, Any]) -> dict[str, str]:
        calls.append(args)
        return {"found": "626"}

    return ToolSpec(
        name="lookup",
        description="test tool",
        parameters={"type": "object", "properties": {"q": {"type": "string"}}},
        handler=handler,
    )


def test_tool_loop_runs_tool_and_returns_signature(tmp_path: Path) -> None:
    client, models = stub_client(
        tmp_path,
        [response_with_call("lookup", {"q": "fibre"}), response_with_text('{"account": "626"}')],
    )
    calls: list[dict[str, Any]] = []
    result = client.generate(
        task="t", prompt_version="v1", system="s", parts=["hi"], schema=Answer, tools=[tool(calls)]
    )
    assert result.value.account == "626"
    assert calls == [{"q": "fibre"}]
    assert [r.name for r in result.tool_calls] == ["lookup"]
    # The second request must carry the model's content unchanged, thought signature included.
    second = models.requests[1]["contents"]
    assert second[1].parts[0].thought_signature == b"sig"
    assert second[2].parts[0].function_response.response == {"result": {"found": "626"}}
    assert [u.input_tokens for u in result.usage] == [10, 20]


def test_tool_limit_forces_a_final_answer(tmp_path: Path) -> None:
    responses = [response_with_call("lookup", {"q": str(i)}) for i in range(2)]
    client, models = stub_client(tmp_path, [*responses, response_with_text('{"account": "6064"}')])
    calls: list[dict[str, Any]] = []
    result = client.generate(
        task="t",
        prompt_version="v1",
        system="s",
        parts=["hi"],
        schema=Answer,
        tools=[tool(calls)],
        max_tool_calls=1,
    )
    assert result.value.account == "6064"
    assert len(calls) == 1  # the second call was refused
    assert result.tool_calls[1].result == {
        "error": "tool call limit reached; answer now with the information you have"
    }
    last_config = models.requests[-1]["config"]
    assert (
        last_config.tool_config.function_calling_config.mode == types.FunctionCallingConfigMode.NONE
    )


def test_responses_are_cached_and_replayed(tmp_path: Path) -> None:
    client, _ = stub_client(tmp_path, [response_with_text('{"account": "626"}')])
    first = client.generate(task="t", prompt_version="v1", system="s", parts=["x"], schema=Answer)
    replay = GeminiClient(api_key=None, model="m", cache_dir=tmp_path, replay_only=True)
    second = replay.generate(task="t", prompt_version="v1", system="s", parts=["x"], schema=Answer)
    assert first.value == second.value
    assert second.usage[0].cached is True
    with pytest.raises(ReplayMissError):
        replay.generate(task="t", prompt_version="v1", system="s", parts=["other"], schema=Answer)


def test_invalid_json_is_a_schema_error() -> None:
    with pytest.raises(SchemaError):
        parse_answer('{"acount": 1}', Answer)
    with pytest.raises(SchemaError):
        parse_answer(None, Answer)


def test_fake_client_runs_real_tool_handlers() -> None:
    calls: list[dict[str, Any]] = []
    fake = FakeLLMClient(
        {
            "t": [
                [
                    ScriptedTurn(tool_calls=[("lookup", {"q": "a"})]),
                    ScriptedTurn(answer='{"account": "6064"}'),
                ]
            ]
        }
    )
    result = fake.generate(
        task="t", prompt_version="v", system="s", parts=[], schema=Answer, tools=[tool(calls)]
    )
    assert result.value.account == "6064"
    assert calls == [{"q": "a"}]


def test_missing_api_key_is_refused() -> None:
    with pytest.raises(Exception, match="GEMINI_API_KEY"):
        GeminiClient(api_key=None, model="m")


def test_readonly_cache_is_read_but_never_written(tmp_path: Path) -> None:
    demo, scratch = tmp_path / "demo", tmp_path / "scratch"
    recorder, _ = stub_client(demo, [response_with_text('{"account": "626"}')])
    recorder.generate(task="t", prompt_version="v1", system="s", parts=["x"], schema=Answer)
    before = sorted(demo.iterdir())

    client, models = stub_client(scratch, [response_with_text('{"account": "6064"}')])
    client._readonly_dirs = [demo]
    hit = client.generate(task="t", prompt_version="v1", system="s", parts=["x"], schema=Answer)
    assert hit.value.account == "626" and hit.usage[0].cached
    assert models.requests == []  # answered from the recording, no API call

    miss = client.generate(task="t", prompt_version="v1", system="s", parts=["y"], schema=Answer)
    assert miss.value.account == "6064" and len(models.requests) == 1
    assert sorted(demo.iterdir()) == before  # the new answer went to the writable cache
    assert len(list(scratch.iterdir())) == 1


def test_without_a_key_the_app_runs_on_recordings_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A stranger's first `docker compose up` has no key: the demo samples must still work.
    from app.core import config
    from app.core.llm import make_llm_client
    from app.rag.embed import make_embedder

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    settings = config.Settings(
        _env_file=None, llm_cache_dir="", llm_demo_cache_dir=str(tmp_path), embedding_cache_path=""
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)

    llm = make_llm_client()
    assert isinstance(llm, GeminiClient) and llm._client is None
    with pytest.raises(ReplayMissError):
        llm.generate(task="t", prompt_version="v1", system="s", parts=["x"], schema=Answer)
    assert make_embedder()._client is None  # type: ignore[attr-defined]
