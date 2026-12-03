"""The invoice pipeline as a LangGraph state graph (CLAUDE.md section 5).

upload -> extract -> validate -> load_context -> propose -> verify -> route
                                                    ^          |
                                                    +-- once --+  (one revision loop)

The LLM is used in `extract` (text PDFs and scans only) and `propose` (account choice
and justification). Checks, the entry amounts, balancing and routing are plain Python.
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app.accounting.chart import Chart
from app.accounting.entry import (
    BuiltEntry,
    OutOfScopeError,
    UnbalancedEntryError,
    build_entry,
    vat_treatment,
)
from app.agent.prompts import (
    PROPOSE_PROMPT_VERSION,
    PROPOSE_SYSTEM,
    REVISION_NOTE,
    allowed_accounts_text,
    invoice_for_prompt,
)
from app.agent.routing import RoutingInput, review_reasons
from app.agent.tools import HistoryItem, ToolContext, as_tool_specs, retrieved_passages
from app.core import tracing
from app.core.llm import LLMClient, LLMError, ToolCallRecord, Usage
from app.ingestion.extract import ExtractionOutcome, extract_invoice
from app.rag.citations import CitationClaim, check_claims
from app.rag.service import TaxSearch, no_tax_search
from app.rag.store import in_force
from app.schemas import (
    CheckResult,
    Citation,
    Invoice,
    InvoiceStatus,
    Proposal,
    ReviewReason,
    VatTreatment,
)
from app.validation import CheckContext, ClientCompany, KnownInvoice, run_checks

MAX_TOOL_CALLS = 6
MAX_REVISIONS = 1


class LineChoice(BaseModel):
    line: int = Field(description="Line number, starting at 1")
    account: str


class AccountChoice(BaseModel):
    lines: list[LineChoice]
    justification: str
    citations: list[CitationClaim] = Field(
        default_factory=list,
        description="Passages returned by search_tax_rules that support the VAT treatment",
    )


@dataclass(frozen=True)
class AgentDeps:
    llm: LLMClient
    chart: Chart
    client: ClientCompany
    client_id: str
    client_profiles: dict[str, dict[str, Any]]
    supplier_history: Callable[[str], list[HistoryItem]]
    known_invoices: Callable[[], Sequence[KnownInvoice]]
    today: Callable[[], date]
    gross_threshold: Decimal
    tax_search: TaxSearch = no_tax_search


class AgentState(TypedDict, total=False):
    data: bytes
    extraction: ExtractionOutcome
    invoice: Invoice | None
    checks: list[CheckResult]
    history: list[HistoryItem]
    choice: AccountChoice | None
    choice_error: str | None  # the model answered, but the answer is invalid
    model_error: str | None  # the call itself failed (quota, timeout, server error)
    revisions: int
    tool_calls: list[ToolCallRecord]
    usage: list[Usage]
    entry: BuiltEntry | None
    out_of_scope: list[str]
    proposal: Proposal
    status: InvoiceStatus


ACCOUNT_RE = re.compile(r"^\s*(\d{3,8})\b")


def account_number(raw: str) -> str:
    """Keep the leading account number ("6064 Fournitures..." -> "6064").

    The model sometimes appends the label. The number must still be in the chart.
    """
    match = ACCOUNT_RE.match(raw)
    return match.group(1) if match else raw.strip()


def supplier_key(invoice: Invoice) -> str | None:
    """SIREN for French suppliers, VAT number otherwise."""
    return invoice.supplier.siren or invoice.supplier.vat_number


def checked_citations(
    choice: AccountChoice | None, records: Sequence[ToolCallRecord], invoice_date: date | None
) -> tuple[list[tuple[Citation, bool]], list[str]]:
    """Check the model's citation claims against what search_tax_rules returned.

    Returns each accepted citation with whether it supports the treatment (its version
    was in force at the invoice date), and notes for the reviewer about the rest.
    """
    if choice is None or not choice.citations:
        return [], []
    passages = retrieved_passages(records)
    accepted, rejected = check_claims(
        choice.citations, {cid: p.to_chunk() for cid, p in passages.items()}
    )
    notes = [f"citation of {r.claim.chunk_id} dropped: {r.reason}" for r in rejected]
    out = []
    for citation in accepted:
        start = date.fromisoformat(citation.publication_date)
        end = date.fromisoformat(citation.valid_until) if citation.valid_until else None
        applies = invoice_date is None or in_force(start, end, invoice_date)
        if not applies and invoice_date is not None and invoice_date < start:
            notes.append(
                f"{citation.document_id}: this version applies from {start}, after the "
                "invoice date; the earlier version is not indexed"
            )
        elif not applies:
            notes.append(f"{citation.document_id}: this version ended on {end}, before the invoice")
        out.append((citation, applies))
    return out, notes


def build_graph(deps: AgentDeps) -> Any:
    tool_ctx = ToolContext(
        chart=deps.chart,
        supplier_history=deps.supplier_history,
        client_profiles=deps.client_profiles,
        tax_search=deps.tax_search,
    )
    tools = as_tool_specs(tool_ctx)

    def extract(state: AgentState) -> AgentState:
        outcome = extract_invoice(state["data"], deps.llm)
        out_of_scope = []
        if outcome.invoice is not None and outcome.document_type != "invoice":
            out_of_scope.append(f"document type {outcome.document_type}: only invoices")
        return {
            "extraction": outcome,
            "invoice": outcome.invoice,
            "usage": list(outcome.usage),
            "out_of_scope": out_of_scope,
            "tool_calls": [],
            "revisions": 0,
            "checks": [],
            "history": [],
            "choice": None,
            "entry": None,
        }

    def after_extract(state: AgentState) -> Literal["validate", "route"]:
        return "validate" if state["invoice"] is not None and not state["out_of_scope"] else "route"

    def validate(state: AgentState) -> AgentState:
        invoice = state["invoice"]
        assert invoice is not None
        context = CheckContext(
            today=deps.today(), client=deps.client, known_invoices=tuple(deps.known_invoices())
        )
        return {"checks": run_checks(invoice, context)}

    def load_context(state: AgentState) -> AgentState:
        invoice = state["invoice"]
        assert invoice is not None
        key = supplier_key(invoice)
        return {"history": deps.supplier_history(key) if key else []}

    def propose(state: AgentState) -> AgentState:
        invoice = state["invoice"]
        assert invoice is not None
        system = PROPOSE_SYSTEM.format(accounts=allowed_accounts_text(deps.chart))
        if state.get("choice_error"):
            system += REVISION_NOTE.format(error=state["choice_error"])
        try:
            result = deps.llm.generate(
                task="propose-accounts",
                prompt_version=PROPOSE_PROMPT_VERSION,
                system=system,
                parts=[
                    f"Client id: {deps.client_id}. Invoice date: {invoice.issue_date}.",
                    invoice_for_prompt(invoice),
                ],
                schema=AccountChoice,
                tools=tools,
                max_tool_calls=MAX_TOOL_CALLS,
            )
        except LLMError as exc:
            # Retried once without any note: the error text must not enter the prompt.
            return {"choice": None, "choice_error": None, "model_error": str(exc)[:300]}
        return {
            "choice": result.value,
            "choice_error": None,
            "model_error": None,
            "usage": state["usage"] + result.usage,
            "tool_calls": state["tool_calls"] + result.tool_calls,
        }

    def verify(state: AgentState) -> AgentState:
        """Check the model's choice in code, then let Python build the entry."""
        invoice, choice = state["invoice"], state["choice"]
        assert invoice is not None
        revisions = state["revisions"]
        if choice is None:
            return {"revisions": revisions + 1}
        by_line = {c.line: c.account for c in choice.lines}
        expected = list(range(1, len(invoice.lines) + 1))
        if sorted(by_line) != expected:
            return {
                "choice_error": f"give exactly one account for lines {expected}",
                "revisions": revisions + 1,
            }
        accounts = [account_number(by_line[i]) for i in expected]
        unknown = [
            a for a in accounts if (acc := deps.chart.get(a)) is None or not acc.is_choosable
        ]
        if unknown:
            return {
                "choice_error": f"accounts {unknown} are not in the allowed list",
                "revisions": revisions + 1,
            }
        try:
            entry = build_entry(invoice, accounts, deps.chart)
        except OutOfScopeError as exc:
            return {"entry": None, "choice_error": None, "out_of_scope": [str(exc)]}
        except UnbalancedEntryError as exc:  # inconsistent invoice totals
            return {"entry": None, "choice_error": None, "out_of_scope": [f"entry: {exc}"]}
        return {"entry": entry, "choice_error": None}

    def after_verify(state: AgentState) -> Literal["propose", "route"]:
        failed = state.get("choice_error") or state.get("model_error")
        if failed and state["revisions"] <= MAX_REVISIONS:
            return "propose"
        return "route"

    def route(state: AgentState) -> AgentState:
        invoice = state.get("invoice")
        choice = state.get("choice")
        entry = state.get("entry")
        accounts = (
            [account_number(c.account) for c in sorted(choice.lines, key=lambda c: c.line)]
            if choice
            else []
        )
        treatment = entry.treatment if entry else (vat_treatment(invoice) if invoice else None)
        out_of_scope = list(state.get("out_of_scope", []))
        citations, citation_notes = checked_citations(
            choice, state.get("tool_calls", []), invoice.issue_date if invoice else None
        )
        if state.get("choice_error"):
            out_of_scope.append(f"no valid account choice: {state['choice_error']}")
        if state.get("model_error") and choice is None:
            # The raw error is in the logs; the reviewer gets a plain message.
            out_of_scope.append(
                "model unavailable (API quota or service error): choose the accounts by hand"
            )
        reasons = review_reasons(
            RoutingInput(
                extraction=state["extraction"],
                invoice=invoice,
                checks=state.get("checks", []),
                history=state.get("history", []),
                proposed_accounts=accounts,
                treatment=treatment,
                has_citations=any(supporting for _, supporting in citations),
                entry_built=entry is not None,
                out_of_scope=out_of_scope,
                gross_threshold=deps.gross_threshold,
            )
        )
        proposal = Proposal(
            entry_lines=entry.lines if entry else [],
            line_accounts=accounts,
            vat_treatment=treatment or VatTreatment.UNSUPPORTED,
            justification=choice.justification if choice else "",
            citations=[c for c, _ in citations],
            review_reasons=sorted({reason for reason, _ in reasons}),
            review_details=[detail for _, detail in reasons]
            + (entry.notes if entry else [])
            + citation_notes,
        )
        status = InvoiceStatus.NEEDS_REVIEW if reasons else InvoiceStatus.AUTO_APPROVED
        return {"proposal": proposal, "status": status}

    graph = StateGraph(AgentState)
    for name, node in (
        ("extract", extract),
        ("validate", validate),
        ("load_context", load_context),
        ("propose", propose),
        ("verify", verify),
        ("route", route),
    ):
        graph.add_node(name, traced(name, node))
    graph.add_edge(START, "extract")
    graph.add_conditional_edges("extract", after_extract, ["validate", "route"])
    graph.add_edge("validate", "load_context")
    graph.add_edge("load_context", "propose")
    graph.add_edge("propose", "verify")
    graph.add_conditional_edges("verify", after_verify, ["propose", "route"])
    graph.add_edge("route", END)
    return graph.compile()


def traced(name: str, node: Callable[[AgentState], AgentState]) -> Any:
    # Any: LangGraph's node protocol wants a parameter named `state`, which a Callable
    # type cannot express.
    """A graph step as a span of the invoice's trace (no-op when tracing is off)."""

    def run(state: AgentState) -> AgentState:
        with tracing.observe(name) as span:
            update = node(state)
            span.update(output=trace_summary(update))
            return update

    return run


def trace_summary(update: AgentState) -> dict[str, Any]:
    """What a step's span shows: its outputs, without the document bytes."""
    out: dict[str, Any] = {}
    for key, value in update.items():
        if key == "data":
            continue
        if isinstance(value, BaseModel):
            out[key] = value.model_dump(mode="json")
        elif isinstance(value, list):
            out[key] = [
                v.model_dump(mode="json") if isinstance(v, BaseModel) else str(v) for v in value
            ]
        else:
            out[key] = str(value)
    return out


def run_pipeline(deps: AgentDeps, data: bytes, tags: list[str] | None = None) -> AgentState:
    with tracing.trace("invoice", tags=tags, input={"bytes": len(data)}) as root:
        state: AgentState = build_graph(deps).invoke({"data": data})
        proposal = state.get("proposal")
        root.update(
            output={
                "status": str(state.get("status")),
                "review_reasons": proposal.review_reasons if proposal else [],
            },
            metadata={"document_hash": state["extraction"].document_hash},
        )
    return state


__all__ = [
    "AccountChoice",
    "AgentDeps",
    "AgentState",
    "ReviewReason",
    "run_pipeline",
    "supplier_key",
]
