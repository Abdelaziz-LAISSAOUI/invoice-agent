"""Smoke test of the Streamlit script: it renders the access gate without errors.

The full flow (login, process a sample, review, approve) was checked by hand with
AppTest against a running API; see docs/decisions.md M2-15.
"""

from pathlib import Path

import pytest

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
SCRIPT = Path(__file__).parents[2] / "ui" / "streamlit_app.py"


def test_access_gate_renders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_URL", "http://127.0.0.1:9")  # nothing listens there
    at = AppTest.from_file(str(SCRIPT), default_timeout=30)
    at.run()
    assert not at.exception
    assert at.title[0].value.endswith("French Supplier Invoice Agent")
    assert at.text_input[0].label == "Access code"


def test_unreachable_api_shows_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_URL", "http://127.0.0.1:9")
    at = AppTest.from_file(str(SCRIPT), default_timeout=30)
    at.run()
    at.text_input[0].input("code")
    at.button[0].click().run()
    assert not at.exception
    assert "API unreachable" in at.error[0].value
