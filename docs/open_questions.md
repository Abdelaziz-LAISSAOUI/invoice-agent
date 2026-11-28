# Open questions

Items marked `# TO VERIFY:` in code, plus decisions waiting for the developer.

| # | Question | Where | Status |
|---|---|---|---|
| 1 | Confirm `gemini-3.5-flash-lite` and `gemini-embedding-001` are available on the developer's key, and the embedding dimension to fix before indexing. | `app/core/config.py` | open (M2/M3) |
| 2 | La Poste SIRET exception: establishments of SIREN 356000000 (except head office 35600000000048) use "digit sum multiple of 5" instead of Luhn. Source is python-stdnum, not INSEE. Find an official INSEE reference. | `app/validation/identifiers.py` | open |
| 3 | Full list of VAT rates for metropolitan France. 20, 10, 5.5 and 2.1 are seen in use on service-public.gouv.fr F23567 (checked 18 June 2025, citing CGI arts. 278-0 bis to 279 bis). Confirm on Légifrance; 0 is kept for exempt or zero-rated lines. | `app/validation/checks.py` | partly verified |
| 4 | Mandatory invoice mentions. Tax mentions now verified against BOI-TVA-DECLA-30-20-20-10 (open data, valid from 2013-10-18). Still to verify: due date (Code de commerce L441-9) and supplier SIREN (R123-237) on Légifrance. Not modelled: operation date when it differs (§160), discounts (§240, §480), exemption reference (§490), "Autoliquidation" (§520). | `app/validation/checks.py` (MANDATORY) | partly verified |
| 5 | New mentions from the e-invoicing reform (buyer SIREN, delivery address, nature of operation, VAT on debits option): exact start date per company size (1 Sept 2026 or 1 Sept 2027). Buyer SIREN is a warning until confirmed. | `app/validation/checks.py` | open |
| 6 | Simplified invoices of 150 EUR HT or less may omit some mentions (BOFiP). Not modelled. | MANDATORY | open |
| 7 | French VAT numbers with an alphanumeric key (non-SIREN entities): key algorithm. Currently a warning "cannot verify". | `_check_vat_number` | open |
| 8 | Labels of the synthetic dataset are machine-generated. A person (ideally an accountant) should review at least a sample. | `data/synthetic/labels.jsonl` | open |
| 9 | VAT category: decided, `InvoiceLine.vat_category` added (decisions M1-11). Still open: exemption reason text (BT-120), and 0 % / reverse-charge invoices in the dataset (M2). | `app/schemas/invoice.py` | decided |
| 10 | Per-rate VAT breakdown: BOFiP §300 makes total HT and VAT per rate a mandatory mention. Propose adding `vat_breakdown` to `Invoice` in M2 so VAT_CALC can check each rate. | `app/schemas/invoice.py` | proposal for M2 |
| 11 | EN 16931 rule numbers BR-S-05, BR-Z-05, BR-E-05, BR-AE-05, BR-IC-05, BR-G-05 (category/rate consistency) to check against the standard's text. | `check_vat_rate` | open |
