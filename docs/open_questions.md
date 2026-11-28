# Open questions

Items marked `# TO VERIFY:` in code, plus decisions waiting for the developer.

| # | Question | Where | Status |
|---|---|---|---|
| 1 | Confirm `gemini-3.5-flash-lite` and `gemini-embedding-001` are available on the developer's key, and the embedding dimension to fix before indexing. | `app/core/config.py` | open (M2/M3) |
| 2 | La Poste SIRET exception: establishments of SIREN 356000000 (except head office 35600000000048) use "digit sum multiple of 5" instead of Luhn. Source is python-stdnum, not INSEE. Find an official INSEE reference. | `app/validation/identifiers.py` | open |
| 3 | Full list of VAT rates for metropolitan France. 20, 10, 5.5 and 2.1 are seen in use on service-public.gouv.fr F23567 (checked 18 June 2025, citing CGI arts. 278-0 bis to 279 bis). Confirm on Légifrance; 0 is kept for exempt or zero-rated lines. | `app/validation/checks.py` | partly verified |
| 4 | Mandatory invoice mentions (CGI ann. II art. 242 nonies A, Code de commerce L441-9, R123-237). The BOFiP and economie.gouv.fr pages could not be fetched (HTTP 403). The current list is from general knowledge and must be checked against the official texts. | `app/validation/checks.py` (MANDATORY) | open |
| 5 | New mentions from the e-invoicing reform (buyer SIREN, delivery address, nature of operation, VAT on debits option): exact start date per company size (1 Sept 2026 or 1 Sept 2027). Buyer SIREN is a warning until confirmed. | `app/validation/checks.py` | open |
| 6 | Simplified invoices of 150 EUR HT or less may omit some mentions (BOFiP). Not modelled. | MANDATORY | open |
| 7 | French VAT numbers with an alphanumeric key (non-SIREN entities): key algorithm. Currently a warning "cannot verify". | `_check_vat_number` | open |
| 8 | Labels of the synthetic dataset are machine-generated. A person (ideally an accountant) should review at least a sample. | `data/synthetic/labels.jsonl` | open |
| 9 | 0 % lines are not in the generated dataset: they need a VAT category (E, Z, K, AE) and an exemption reason, which the `Invoice` model does not carry. Decide whether to add a category field before reverse charge (M2). | `app/schemas/invoice.py` | open |
