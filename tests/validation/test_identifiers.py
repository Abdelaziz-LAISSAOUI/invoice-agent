import random

import pytest
from stdnum.fr import siren as std_siren
from stdnum.fr import siret as std_siret
from stdnum.fr import tva as std_tva

from app.validation.identifiers import (
    french_vat_key,
    french_vat_number,
    luhn_is_valid,
    normalize_identifier,
    siren_is_valid,
    siret_is_valid,
)


@pytest.mark.parametrize(("digits", "valid"), [("79927398713", True), ("79927398710", False)])
def test_luhn_reference_example(digits: str, valid: bool) -> None:
    # Classic Luhn example from the algorithm's description.
    assert luhn_is_valid(digits) is valid


def test_siren_rejects_bad_length_and_characters() -> None:
    assert not siren_is_valid("12345678")
    assert not siren_is_valid("1234567820")
    assert not siren_is_valid("12345678A")


def test_siren_and_siret_agree_with_python_stdnum_on_random_numbers() -> None:
    # Independent implementation as an oracle: 2000 random SIRENs and SIRETs.
    rng = random.Random(0)
    for _ in range(2000):
        siren = f"{rng.randint(0, 999_999_999):09d}"
        assert siren_is_valid(siren) == std_siren.is_valid(siren), siren
        siret = siren + f"{rng.randint(0, 99_999):05d}"
        assert siret_is_valid(siret) == std_siret.is_valid(siret), siret


def test_la_poste_siret_uses_digit_sum_rule() -> None:
    # La Poste establishment from INSEE's public register; fails Luhn, digit sum is 35.
    assert siret_is_valid("35600000049639")
    assert not luhn_is_valid("35600000049639")
    # Same prefix, digit sum not a multiple of 5.
    assert not siret_is_valid("35600000049630")


def test_la_poste_head_office_uses_luhn() -> None:
    assert siret_is_valid("35600000000048")
    assert std_siret.is_valid("35600000000048")


def test_siret_must_have_14_digits() -> None:
    assert not siret_is_valid("1234567820001")


def test_vat_key_matches_python_stdnum() -> None:
    rng = random.Random(1)
    for _ in range(5000):
        siren = f"{rng.randint(0, 999_999_999):09d}"
        if not siren_is_valid(siren):
            continue  # stdnum also checks the SIREN itself
        vat = french_vat_number(siren)
        assert std_tva.is_valid(vat), vat


def test_vat_key_formula_small_case() -> None:
    # SIREN 000000001: (12 + 3 * 1) mod 97 = 15.
    assert french_vat_key("000000001") == "15"


def test_normalize_identifier() -> None:
    assert normalize_identifier(" fr 40-303.265 045 ") == "FR40303265045"
