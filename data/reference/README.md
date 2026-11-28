# Reference data

## chart_of_accounts.csv

Account numbers and labels were checked against the official **Recueil des normes comptables françaises, version du 1er janvier 2025** (ANC), plan de comptes. `source_page` is the PDF page in that file:
https://www.anc.gouv.fr/files/anc/files/1_Normes_fran%C3%A7aises/Reglements/Recueils/PCG_Janvier2025/Recueil-NF-Janvier-2025.pdf

- `account`, `label`: copied from the official list.
- `kind`: how the entry builder uses the account (our classification).
- `usage_hint`: short French keywords shown to the model and used by `search_accounts` (our wording, not official).

6181 was added to the starting subset of CLAUDE.md section 9 because the synthetic suppliers include books and press subscriptions.

`vat_deduction` = `restricted` marks expenses whose VAT is (partly) excluded from deduction; the entry builder sends them to review (CLAUDE.md section 9). Sources are in `vat_note`.

## client_profile.json

The fictional client company (the accounting firm's client) used by the BUYER check and the `get_client_profile` tool.
