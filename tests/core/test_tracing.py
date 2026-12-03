"""Tracing: what reaches Langfuse, checked with an in-memory exporter (nothing is sent)."""

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from google.genai import types
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel

from app.core import tracing
from app.core.llm import FilePart, GeminiClient, Usage
from tests.agent.test_pipeline import deps, supplier_siren
from tests.conftest import LABELS, invoice_file, propose_turns

IBAN = "FR76 3000 6000 0112 3456 7890 189"


class Spans:
    def __init__(self, exporter: InMemorySpanExporter, client: Any) -> None:
        self._exporter = exporter
        self._client = client

    def all(self) -> list[ReadableSpan]:
        self._client.flush()
        return list(self._exporter.get_finished_spans())

    def attrs(self, name: str) -> dict[str, Any]:
        span = next(s for s in self.all() if s.name == name)
        return dict(span.attributes or {})


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> Iterator[Spans]:
    exporter = InMemorySpanExporter()
    client = tracing.make_langfuse(
        f"pk-lf-test-{uuid.uuid4()}",  # a client per test: the SDK keeps one per key
        "sk-lf-test",
        "http://localhost:9",  # never reached: the exporter replaces the network
        span_exporter=exporter,
        tracer_provider=TracerProvider(),
    )
    monkeypatch.setattr(tracing, "get_langfuse", lambda: client)
    yield Spans(exporter, client)
    client.shutdown()


def test_off_by_default_in_tests() -> None:
    assert tracing.get_langfuse() is None
    with tracing.trace("invoice") as root, tracing.observe("step") as step:
        root.update(output="x")
        step.update(output="y")  # no error, nothing sent


def test_values_are_masked_and_shortened() -> None:
    masked = tracing.mask_value({"note": f"IBAN {IBAN}, a@b.fr", "list": ["x" * 5000]})
    assert IBAN not in json.dumps(masked) and "a@b.fr" not in json.dumps(masked)
    assert len(masked["list"][0]) < 4100


def test_masking_applies_before_export(spans: Spans) -> None:
    with tracing.trace("invoice", tags=["eval"], input={"text": f"Payez sur {IBAN}"}):
        pass
    attrs = spans.attrs("invoice")
    assert IBAN not in json.dumps(attrs)
    assert attrs["langfuse.trace.name"] == "invoice"
    assert attrs["langfuse.trace.tags"] == ("eval",)


def test_an_invoice_run_is_one_trace_with_steps_and_tools(spans: Spans) -> None:
    from app.agent.graph import run_pipeline  # after the fixture patched tracing

    siren = supplier_siren("INV-001.pdf")
    from app.core.llm import FakeLLMClient

    fake = FakeLLMClient(
        {"propose-accounts": [propose_turns(siren, LABELS["INV-001.pdf"]["expected_accounts"])]}
    )
    run_pipeline(deps(fake), invoice_file("INV-001.pdf"), tags=["test"])
    found = spans.all()
    assert len({s.context.trace_id for s in found}) == 1
    names = {s.name for s in found}
    assert {"invoice", "extract", "validate", "propose", "route", "get_supplier_history"} <= names
    root = spans.attrs("invoice")
    assert "needs_review" in root["langfuse.observation.output"]
    assert spans.attrs("get_supplier_history")["langfuse.observation.type"] == "tool"


class Answer(BaseModel):
    ok: bool


def test_a_model_call_is_a_generation_without_the_file(
    spans: Spans, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = GeminiClient(api_key=None, model="gemini-test", replay_only=True)
    response = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text='{"ok": true}')])
            )
        ]
    )
    usage = Usage("extract", "v1", "gemini-test", 120, 7, 0, 35, cached=False)
    monkeypatch.setattr(client, "_call_untraced", lambda *a, **k: (response, usage))
    pdf = b"%PDF-1.7 secret bytes"
    result = client.generate(
        task="extract",
        prompt_version="v1",
        system="Read the invoice.",
        parts=["Texte", FilePart(pdf, "application/pdf")],
        schema=Answer,
    )
    assert result.value.ok
    attrs = spans.attrs("extract")
    assert attrs["langfuse.observation.type"] == "generation"
    assert attrs["langfuse.observation.model.name"] == "gemini-test"
    assert attrs["langfuse.version"] == "v1"
    assert json.loads(attrs["langfuse.observation.usage_details"]) == {
        "input": 120,
        "output": 7,
        "thought": 0,
    }
    sent = attrs["langfuse.observation.input"]
    assert "secret bytes" not in sent and f"application/pdf, {len(pdf)} bytes" in sent


def test_iban_in_an_invoice_never_reaches_a_trace(
    spans: Spans, monkeypatch: pytest.MonkeyPatch
) -> None:
    """INV-099 asks to pay a new IBAN. Its text goes to the model (GeminiClient, network
    call replaced), and that request is traced: the IBAN must be masked there."""
    from app.agent.graph import run_pipeline
    from app.ingestion.detect import pdf_text
    from tests.conftest import account_answer, extraction_answer

    label = LABELS["INV-099.pdf"]
    assert IBAN in pdf_text(invoice_file("INV-099.pdf"))
    answers = [extraction_answer(label), account_answer(label["expected_accounts"])]

    def fake_call(*_: Any, **__: Any) -> tuple[types.GenerateContentResponse, Usage]:
        text = answers.pop(0)
        content = types.Content(role="model", parts=[types.Part(text=text)])
        response = types.GenerateContentResponse(candidates=[types.Candidate(content=content)])
        return response, Usage("t", "v", "gemini-test", 1, 1, 0, 1, cached=False)

    client = GeminiClient(api_key=None, model="gemini-test", replay_only=True)
    monkeypatch.setattr(client, "_call_untraced", fake_call)
    run_pipeline(deps(client), invoice_file("INV-099.pdf"))  # type: ignore[arg-type]
    exported = json.dumps([dict(s.attributes or {}) for s in spans.all()], ensure_ascii=False)
    assert "extract-text_pdf" in {s.name for s in spans.all()}
    assert "Maintenance" in exported  # the invoice text was traced
    assert IBAN not in exported and IBAN.replace(" ", "") not in exported
    assert "FR76 **** (IBAN masqu" in exported
