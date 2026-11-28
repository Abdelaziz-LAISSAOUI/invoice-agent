"""Logging setup with masking of IBANs and e-mail addresses (CLAUDE.md section 12)."""

import logging
import re

# IBAN: 2 letters, 2 check digits, then 11 to 30 alphanumerics, optionally in groups.
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){2,7}(?:\s?[A-Z0-9]{1,4})?\b")
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")


def mask(text: str) -> str:
    text = IBAN_RE.sub(lambda m: m.group(0)[:4] + " **** (IBAN masqué)", text)
    return EMAIL_RE.sub("***@***", text)


class MaskingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask(record.getMessage())
        record.args = None
        return True


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.addFilter(MaskingFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
