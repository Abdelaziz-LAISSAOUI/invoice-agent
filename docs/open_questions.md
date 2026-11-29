# Open questions

Items marked `# TO VERIFY:` in code, plus decisions waiting for the developer.

| # | Question | Where | Status |
|---|---|---|---|
| 1 | `gemini-3.5-flash-lite` and `gemini-embedding-001` are available on the key (checked 2026-11-28). The key is on the **free tier: 500 requests/day** for the generation model. Enable billing before the public demo (EEA terms) and before the full evaluation. Embedding dimension fixed at 768 (decisions M3-3). | `app/core/config.py` | partly done |
| 2 | La Poste SIRET exception: establishments of SIREN 356000000 (except head office 35600000000048) use "digit sum multiple of 5" instead of Luhn. Source is python-stdnum, not INSEE. Find an official INSEE reference. | `app/validation/identifiers.py` | open |
| 3 | Full list of VAT rates for metropolitan France. 20, 10, 5.5 and 2.1 are seen in use on service-public.gouv.fr F23567 (checked 18 June 2025, citing CGI arts. 278-0 bis to 279 bis). Confirm on Légifrance; 0 is kept for exempt or zero-rated lines. | `app/validation/checks.py` | partly verified |
| 4 | Mandatory invoice mentions. Tax mentions now verified against BOI-TVA-DECLA-30-20-20-10 (open data, valid from 2013-10-18). Still to verify: due date (Code de commerce L441-9) and supplier SIREN (R123-237) on Légifrance. Not modelled: operation date when it differs (§160), discounts (§240, §480), exemption reference (§490), "Autoliquidation" (§520). | `app/validation/checks.py` (MANDATORY) | partly verified |
| 5 | New mentions from the e-invoicing reform (buyer SIREN, delivery address, nature of operation, VAT on debits option): exact start date per company size (1 Sept 2026 or 1 Sept 2027). Buyer SIREN is a warning until confirmed. | `app/validation/checks.py` | open |
| 6 | Simplified invoices of 150 EUR HT or less may omit some mentions (BOFiP). Not modelled. | MANDATORY | open |
| 7 | French VAT numbers with an alphanumeric key (non-SIREN entities): key algorithm. Currently a warning "cannot verify". | `_check_vat_number` | open |
| 8 | Labels of the synthetic dataset are machine-generated. A person (ideally an accountant) should review at least a sample. | `data/synthetic/labels.jsonl` | open |
| 9 | VAT category: decided, `InvoiceLine.vat_category` added (decisions M1-11). Still open: exemption reason text (BT-120), and 0 % / reverse-charge invoices in the dataset (M2). | `app/schemas/invoice.py` | decided |
| 10 | Per-rate VAT breakdown: added in M2 (decisions M2-1). | `app/schemas/invoice.py` | done |
| 11 | EN 16931 rule numbers BR-S-05, BR-Z-05, BR-E-05, BR-AE-05, BR-IC-05, BR-G-05 (category/rate consistency) to check against the standard's text. | `check_vat_rate` | open |
| 12 | Reverse charge self-assessment rate: fixed at 20 %. Goods or services at a reduced French rate bought intra-EU need another rate. Always reviewed for now. | `app/accounting/entry.py` | open (M3) |
| 13 | Account 4452 for VAT due on intra-EU **services** (category AE). The ANC text names 4452 for intra-EU VAT and a sub-account of 4457 for reverse charge in general. | `app/accounting/entry.py` | open |
| 14 | VAT on receptions and gifts (6257): partly deductible under conditions. Marked restricted (always reviewed) until the rule is sourced. | `chart_of_accounts.csv` | open |
| 15 | Expected accounts in the synthetic labels are our choice per supplier (e.g. maintenance -> 615, books and press -> 6181). An accountant should confirm them. | `data/synthetic/generate.py` | open |
| 16 | CGI articles (Légifrance, PISTE API) are not indexed: PISTE needs an account created by the developer. Until then citations come from BOFiP only, which comments the CGI but is not the law itself. | `app/rag/sources.py` | open (M3) |
| 17 | The open-data export holds only the versions of BOFiP in force today. For an invoice dated before a document's current version, the version that applied is not available; such passages are flagged (`Hit.in_force_at`), not hidden. | `app/rag/store.py` | open |
| 18 | Free-tier embedding limits measured on 2026-11-29: 100 texts/min and 1,000 texts/day. Not published by Google, so they may change. | `app/rag/build.py` | measured |
