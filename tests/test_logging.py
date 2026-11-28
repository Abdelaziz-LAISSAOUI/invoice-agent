import logging

import pytest

from app.core.logging import MaskingFilter, mask


def test_iban_and_email_are_masked() -> None:
    text = "Virement sur FR76 3000 6000 0112 3456 7890 189, contact jean.dupont@example.fr"
    masked = mask(text)
    assert "3000 6000" not in masked
    assert "FR76 ****" in masked
    assert "jean.dupont" not in masked


def test_compact_iban_is_masked() -> None:
    assert "30006000011234567890189" not in mask("IBAN FR7630006000011234567890189")


def test_filter_masks_log_arguments(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("test.masking")
    logger.addFilter(MaskingFilter())
    with caplog.at_level(logging.INFO):
        logger.info("iban=%s", "DE89370400440532013000")
    assert "370400440532013000" not in caplog.text
