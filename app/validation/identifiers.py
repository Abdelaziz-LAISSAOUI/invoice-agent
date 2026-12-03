"""French business identifiers: SIREN, SIRET and intra-EU VAT number."""

LA_POSTE_SIREN = "356000000"
# Head office of La Poste: follows the normal Luhn rule.
LA_POSTE_HEAD_OFFICE_SIRET = "35600000000048"


def luhn_is_valid(digits: str) -> bool:
    """Luhn checksum: from the right, double every second digit, sum, must be divisible by 10."""
    total = 0
    for i, char in enumerate(reversed(digits)):
        n = int(char)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def siren_is_valid(siren: str) -> bool:
    return len(siren) == 9 and siren.isdigit() and luhn_is_valid(siren)


def siret_is_valid(siret: str) -> bool:
    if len(siret) != 14 or not siret.isdigit():
        return False
    if not siren_is_valid(siret[:9]):
        return False
    # La Poste exception. Establishments of La Poste (SIREN 356000000), except the head
    # office, do not satisfy Luhn; their digit sum must be a multiple of 5.
    # Source: python-stdnum (stdnum/fr/siret.py). No official INSEE text found; checked
    # 2026-12-03 on six SIRETs published by INSEE (api-avis-situation-sirene.insee.fr):
    # all fail Luhn and pass the digit-sum rule; the head office passes Luhn.
    if siret.startswith(LA_POSTE_SIREN) and siret != LA_POSTE_HEAD_OFFICE_SIRET:
        return sum(int(c) for c in siret) % 5 == 0
    return luhn_is_valid(siret)


def french_vat_key(siren: str) -> str:
    """Numeric key of a French VAT number: (12 + 3 x (SIREN mod 97)) mod 97, two digits."""
    return f"{(12 + 3 * (int(siren) % 97)) % 97:02d}"


def french_vat_number(siren: str) -> str:
    return f"FR{french_vat_key(siren)}{siren}"


def normalize_identifier(value: str) -> str:
    """Remove spaces, dots and dashes, and upper-case. '732 829 320' -> '732829320'."""
    return "".join(c for c in value if c.isalnum()).upper()
