"""Result of one deterministic check."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    BLOCKING = "blocking"


class CheckCode(StrEnum):
    TOTALS = "TOTALS"
    VAT_CALC = "VAT_CALC"
    VAT_RATE = "VAT_RATE"
    SIREN = "SIREN"
    VAT_NUMBER = "VAT_NUMBER"
    MANDATORY = "MANDATORY"
    DUPLICATE = "DUPLICATE"
    DATES = "DATES"
    BUYER = "BUYER"


class CheckResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: CheckCode
    severity: Severity
    message: str
