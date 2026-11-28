"""The agent's tools (CLAUDE.md section 10). Typed inputs and outputs with Pydantic.

Each tool is a plain function; `as_tool_specs` wraps them for the LLM client, which
validates the model's arguments against the input model before calling them.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.accounting.chart import Chart
from app.core.llm import ToolSpec

# --- Typed inputs and outputs ---------------------------------------------------------


class SupplierHistoryInput(BaseModel):
    siren: str = Field(description="Supplier SIREN, or VAT number if the supplier is not French")


class HistoryItem(BaseModel):
    account: str
    times_used: int


class SupplierHistoryOutput(BaseModel):
    known_supplier: bool
    accounts: list[HistoryItem]


class SearchAccountsInput(BaseModel):
    query: str = Field(description="French keywords describing the purchase")


class AccountInfo(BaseModel):
    account: str
    label: str
    hint: str


class SearchAccountsOutput(BaseModel):
    accounts: list[AccountInfo]


class SearchTaxRulesInput(BaseModel):
    query: str
    as_of_date: date


class SearchTaxRulesOutput(BaseModel):
    passages: list[dict[str, str]]
    note: str


class ClientProfileInput(BaseModel):
    client_id: str


class ClientProfileOutput(BaseModel):
    found: bool
    profile: dict[str, Any]


# --- Implementations ------------------------------------------------------------------


@dataclass(frozen=True)
class ToolContext:
    chart: Chart
    supplier_history: Callable[[str], list[HistoryItem]]
    client_profiles: dict[str, dict[str, Any]]


def get_supplier_history(ctx: ToolContext, args: SupplierHistoryInput) -> SupplierHistoryOutput:
    items = ctx.supplier_history(args.siren)
    return SupplierHistoryOutput(known_supplier=bool(items), accounts=items)


def search_accounts(ctx: ToolContext, args: SearchAccountsInput) -> SearchAccountsOutput:
    return SearchAccountsOutput(
        accounts=[
            AccountInfo(account=a.number, label=a.label, hint=a.usage_hint)
            for a in ctx.chart.search(args.query)
        ]
    )


def search_tax_rules(ctx: ToolContext, args: SearchTaxRulesInput) -> SearchTaxRulesOutput:
    # Milestone 3 replaces this with retrieval over BOFiP and the CGI.
    return SearchTaxRulesOutput(
        passages=[], note="No tax sources are indexed yet. Do not cite any rule."
    )


def get_client_profile(ctx: ToolContext, args: ClientProfileInput) -> ClientProfileOutput:
    profile = ctx.client_profiles.get(args.client_id)
    return ClientProfileOutput(found=profile is not None, profile=profile or {})


_TOOLS: Sequence[tuple[str, str, type[BaseModel], Callable[[ToolContext, Any], BaseModel]]] = (
    (
        "get_supplier_history",
        "Accounts used for this supplier's past approved invoices.",
        SupplierHistoryInput,
        get_supplier_history,
    ),
    (
        "search_accounts",
        "Search the firm's chart of accounts by French keywords.",
        SearchAccountsInput,
        search_accounts,
    ),
    (
        "search_tax_rules",
        "Search official French VAT sources (BOFiP, CGI) in force at a date.",
        SearchTaxRulesInput,
        search_tax_rules,
    ),
    (
        "get_client_profile",
        "Activity and VAT regime of the client company.",
        ClientProfileInput,
        get_client_profile,
    ),
)


def as_tool_specs(ctx: ToolContext) -> list[ToolSpec]:
    def wrap(
        input_model: type[BaseModel], fn: Callable[[ToolContext, Any], BaseModel]
    ) -> Callable[[dict[str, Any]], Any]:
        def handler(raw: dict[str, Any]) -> Any:
            try:
                args = input_model.model_validate(raw)
            except ValidationError as exc:
                return {"error": f"invalid arguments: {exc.errors(include_url=False)}"}
            return fn(ctx, args).model_dump(mode="json")

        return handler

    return [
        ToolSpec(
            name=name,
            description=description,
            parameters=input_model.model_json_schema(),
            handler=wrap(input_model, fn),
        )
        for name, description, input_model, fn in _TOOLS
    ]
