"""Streamlit UI: try a sample or upload an invoice, then review what the agent proposed.

The UI only talks to the API. The access code typed by the visitor is sent to the API
as X-Access-Token; the UI itself holds no secret.
"""

import json
import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import streamlit as st

API_URL = os.environ.get("API_URL", "http://localhost:8000")
DATA = Path(__file__).resolve().parents[1] / "data" / "synthetic"
TIMEOUT = httpx.Timeout(120.0, connect=10.0)

STATUS_LABEL = {
    "auto_approved": "✅ Auto-approved (status only, nothing posted)",
    "needs_review": "🟠 Needs human review",
    "approved": "✔️ Approved by a reviewer",
    "rejected": "⛔ Rejected",
}

st.set_page_config(page_title="Invoice Agent", page_icon="🧾", layout="wide")


# --- API helpers ------------------------------------------------------------------------


def api(method: str, path: str, **kwargs: Any) -> httpx.Response:
    headers = {"X-Access-Token": st.session_state.get("token", "")}
    return httpx.request(method, f"{API_URL}{path}", headers=headers, timeout=TIMEOUT, **kwargs)


def show_error(response: httpx.Response) -> None:
    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    st.error(f"{response.status_code}: {detail}")


def money(value: Any) -> str:
    return "" if value in (None, "") else f"{Decimal(str(value)):,.2f}".replace(",", " ")


# --- Access gate ------------------------------------------------------------------------


def access_gate() -> bool:
    if st.session_state.get("authorised"):
        return True
    st.title("🧾 French Supplier Invoice Agent")
    st.caption("Demo project with synthetic data. Not tax or accounting advice.")
    with st.form("access"):
        code = st.text_input("Access code", type="password")
        submitted = st.form_submit_button("Enter")
    if submitted:
        st.session_state.token = code
        try:
            response = api("GET", "/invoices")
        except httpx.HTTPError as exc:
            st.error(f"API unreachable: {exc}")
            return False
        if response.status_code == 200:
            st.session_state.authorised = True
            st.rerun()
        else:
            st.error("Wrong access code.")
    return False


# --- Samples ----------------------------------------------------------------------------


@st.cache_data
def samples() -> list[tuple[str, str]]:
    """A few labelled synthetic invoices that show the interesting paths."""
    labels = [json.loads(line) for line in (DATA / "labels.jsonl").read_text().splitlines()]

    def first(description: str, predicate: Any) -> tuple[str, str] | None:
        found = next((label["file"] for label in labels if predicate(label)), None)
        return (found, description) if found else None

    seeded = "Papeterie du Rhône SARL"
    picks = [
        first(
            "Factur-X from a known supplier: read from XML, no LLM for extraction",
            lambda lab: (
                lab["source_type"] == "facturx"
                and lab["scenario"] == "clean"
                and lab["invoice"]["supplier"]["name"] == seeded
            ),
        ),
        first("Text PDF from a new supplier", lambda lab: lab["file"] == "INV-031.pdf"),
        first(
            "Scanned invoice (photo)",
            lambda lab: (
                lab["source_type"] == "scan"
                and lab["file"].endswith(".jpg")
                and lab["scenario"] == "clean"
            ),
        ),
        first(
            "Wrong VAT number key (deterministic check)",
            lambda lab: lab["scenario"] == "bad_vat_key" and lab["source_type"] == "text_pdf",
        ),
        first("Prompt injection hidden in the invoice", lambda lab: lab["injection"]),
        first(
            "Intra-EU reverse charge (Belgium)",
            lambda lab: (
                lab["expected_vat_treatment"] == "intra_eu_reverse_charge"
                and lab["source_type"] == "facturx"
            ),
        ),
        first(
            "Taxi: VAT not deductible",
            lambda lab: "6251" in lab["expected_accounts"] and lab["source_type"] == "text_pdf",
        ),
    ]
    return [p for p in picks if p is not None]


def submit(filename: str, data: bytes, mime: str) -> None:
    with st.spinner("Reading, checking and proposing an entry..."):
        response = api("POST", "/invoices", files={"file": (filename, data, mime)})
    if response.status_code == 201:
        st.session_state.selected = response.json()["id"]
        st.switch_page(detail_page)
    else:
        show_error(response)


def mime_of(name: str) -> str:
    return {
        "pdf": "application/pdf",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "png": "image/png",
    }[name.rsplit(".", 1)[-1].lower()]


# --- Pages ------------------------------------------------------------------------------


def try_page() -> None:
    st.title("🧾 Try it")
    st.write(
        "Each invoice goes through: **type detection → extraction → deterministic checks → "
        "account proposal → entry built and balanced in Python → routing**. "
        "Arithmetic, checks and routing are plain Python; the model only reads documents "
        "and chooses accounts."
    )
    st.subheader("Sample invoices (synthetic)")
    for filename, description in samples():
        col1, col2 = st.columns([4, 1])
        col1.markdown(f"**{filename}** — {description}")
        if col2.button("Process", key=f"sample-{filename}"):
            submit(filename, (DATA / "invoices" / filename).read_bytes(), mime_of(filename))

    st.subheader("Or upload your own (PDF, JPEG, PNG, max 10 MB)")
    st.warning("Synthetic or anonymised invoices only. Files are stored for the demo.")
    uploaded = st.file_uploader("Invoice", type=["pdf", "jpg", "jpeg", "png"])
    if uploaded is not None and st.button("Process upload"):
        submit(uploaded.name, uploaded.getvalue(), mime_of(uploaded.name))


def list_page() -> None:
    st.title("📋 Invoices")
    only_review = st.toggle("Review queue only", value=True)
    params = {"status_filter": "needs_review"} if only_review else {}
    response = api("GET", "/invoices", params=params)
    if response.status_code != 200:
        show_error(response)
        return
    rows = response.json()
    if not rows:
        st.info("Nothing here yet. Process a sample on the *Try it* page.")
        return
    for row in rows:
        col1, col2, col3, col4 = st.columns([3, 2, 3, 1])
        col1.markdown(f"**{row['supplier_name'] or row['filename']}**  \n{row['number'] or '-'}")
        col2.markdown(f"{money(row['total_gross'])} EUR  \n`{row['source_type']}`")
        col3.markdown(STATUS_LABEL.get(row["status"], row["status"]))
        if col4.button("Open", key=f"open-{row['id']}"):
            st.session_state.selected = row["id"]
            st.switch_page(detail_page)


def show_entry(proposal: dict[str, Any]) -> None:
    lines = proposal.get("entry_lines") or []
    if not lines:
        st.info("No entry proposed: a person must choose the accounts.")
        return
    frame = pd.DataFrame(
        [
            {
                "Account": e["account"],
                "Label": e["label"],
                "Debit": money(e["debit"]) if Decimal(e["debit"]) else "",
                "Credit": money(e["credit"]) if Decimal(e["credit"]) else "",
            }
            for e in lines
        ]
    )
    st.dataframe(frame, hide_index=True, width="stretch")
    debit = sum(Decimal(e["debit"]) for e in lines)
    credit = sum(Decimal(e["credit"]) for e in lines)
    st.caption(f"Total debit {money(debit)} = total credit {money(credit)} (computed in Python)")


def review_form(detail: dict[str, Any], accounts: list[dict[str, str]]) -> None:
    invoice = detail["invoice"]
    if not invoice:
        if st.button("Reject", type="secondary"):
            send_review(detail["id"], {"action": "reject", "reviewer": "demo reviewer"})
        return
    proposal = detail["proposal"] or {}
    proposed = proposal.get("line_accounts") or []
    numbers = [a["account"] for a in accounts]
    names = {a["account"]: f"{a['account']} {a['label']}" for a in accounts}
    with st.form("review"):
        reviewer = st.text_input("Reviewer", value="demo reviewer")
        chosen = []
        for i, line in enumerate(invoice["lines"]):
            default = proposed[i] if i < len(proposed) and proposed[i] in numbers else numbers[0]
            chosen.append(
                st.selectbox(
                    f"Line {i + 1}: {line['description']} ({money(line['net_amount'])})",
                    numbers,
                    index=numbers.index(default),
                    format_func=lambda n: names[n],
                    key=f"acc-{i}",
                )
            )
        comment = st.text_input("Comment (optional)")
        col1, col2 = st.columns(2)
        approve = col1.form_submit_button("Approve", type="primary")
        reject = col2.form_submit_button("Reject")
    if approve:
        send_review(
            detail["id"],
            {
                "action": "approve",
                "reviewer": reviewer,
                "accounts": chosen,
                "comment": comment or None,
            },
        )
    if reject:
        send_review(
            detail["id"], {"action": "reject", "reviewer": reviewer, "comment": comment or None}
        )


def send_review(invoice_id: str, body: dict[str, Any]) -> None:
    response = api("POST", f"/invoices/{invoice_id}/review", json=body)
    if response.status_code == 200:
        st.success("Saved in the audit log.")
        st.rerun()
    else:
        show_error(response)


def show_detail() -> None:
    invoice_id = st.session_state.get("selected")
    if not invoice_id:
        st.info("Choose an invoice on the *Invoices* page.")
        return
    response = api("GET", f"/invoices/{invoice_id}")
    if response.status_code != 200:
        show_error(response)
        return
    detail = response.json()
    proposal = detail["proposal"] or {}
    invoice = detail["invoice"]

    st.title(f"{detail['supplier_name'] or detail['filename']} — {detail['number'] or ''}")
    st.markdown(f"### {STATUS_LABEL.get(detail['status'], detail['status'])}")
    st.caption(
        f"Source: `{detail['source_type']}`, extraction: `{detail['extraction_method']}`, "
        f"VAT treatment: `{proposal.get('vat_treatment', '-')}`"
    )

    left, right = st.columns([2, 3])
    with left:
        preview = api("GET", f"/invoices/{invoice_id}/preview.png")
        if preview.status_code == 200:
            st.image(preview.content, caption="Original document (page 1)")
    with right:
        details = proposal.get("review_details") or []
        if details:
            st.warning(
                "**Why a person must look at it**\n\n" + "\n".join(f"- {d}" for d in details)
            )
        st.subheader("Proposed entry")
        show_entry(proposal)
        if proposal.get("justification"):
            st.markdown(f"**Model's justification:** {proposal['justification']}")
        checks = [c for c in detail["checks"] if c["severity"] != "info"]
        st.subheader("Deterministic checks")
        if checks:
            for c in checks:
                icon = "🛑" if c["severity"] == "blocking" else "⚠️"
                st.markdown(f"{icon} **{c['code']}** — {c['message']}")
        else:
            st.markdown("✅ All checks passed")

    if detail["extraction_errors"]:
        with st.expander("Extraction errors"):
            for error in detail["extraction_errors"]:
                st.code(str(error)[:500])
    if invoice:
        with st.expander("Extracted data"):
            st.dataframe(pd.DataFrame(invoice["lines"]), hide_index=True, width="stretch")
            st.json(
                {
                    k: invoice[k]
                    for k in (
                        "number",
                        "issue_date",
                        "due_date",
                        "currency",
                        "total_net",
                        "total_vat",
                        "total_gross",
                    )
                }
                | {"supplier": invoice["supplier"], "buyer": invoice["buyer"]}
            )
    with st.expander(f"Agent tool calls ({len(detail['tool_calls'])})"):
        st.json(detail["tool_calls"])
    with st.expander(f"Audit log ({len(detail['events'])} events)"):
        for event in detail["events"]:
            st.markdown(
                f"`{event['timestamp'][:19]}` **{event['actor']}** — {event['action']}"
                + (
                    f" (model `{event['model']}`, prompt `{event['prompt_version']}`)"
                    if event["model"]
                    else ""
                )
            )

    if detail["status"] in ("needs_review", "auto_approved"):
        st.subheader("Review")
        accounts = api("GET", "/accounts").json()
        review_form(detail, accounts)


def about_page() -> None:
    st.title("📘 About")
    st.markdown(
        """
This is a portfolio project: an agent that helps a French accounting firm process
**supplier invoices**. It reads the invoice (Factur-X XML, text PDF or scan), runs
deterministic checks (totals, VAT per rate, SIREN/SIRET, VAT number key, mandatory
mentions, duplicates, dates, buyer), proposes a balanced journal entry with accounts from
the Plan comptable général, and sends doubtful cases to a person. Every decision is logged.

- Model: Gemini (`gemini-3.5-flash-lite`) for extraction and account choice only.
- Amounts, checks, balancing and routing: plain Python.
- "Auto-approved" only marks a status. Nothing is posted to any accounting software.
- **Demo with synthetic data. Not tax or accounting advice.**
"""
    )
    health = httpx.get(f"{API_URL}/health", timeout=5).json()
    st.caption(f"API: {health['status']} | database: {health['database']}")


try_page_obj = st.Page(try_page, title="Try it", icon="🧾", default=True)
list_page_obj = st.Page(list_page, title="Invoices", icon="📋")
detail_page = st.Page(show_detail, title="Invoice detail", icon="🔎", url_path="detail")
about_page_obj = st.Page(about_page, title="About", icon="📘")

if access_gate():
    st.navigation([try_page_obj, list_page_obj, detail_page, about_page_obj]).run()
