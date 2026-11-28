"""Streamlit UI. Milestone 0: shows API health only."""

import os

import httpx
import streamlit as st

API_URL = os.environ.get("API_URL", "http://localhost:8000")

st.set_page_config(page_title="Invoice Agent", page_icon="🧾")
st.title("French Supplier Invoice Agent")
st.caption("Demo only. Not tax or accounting advice.")

try:
    health = httpx.get(f"{API_URL}/health", timeout=5).json()
    st.success(f"API: {health['status']} | database: {health['database']}")
except httpx.HTTPError as exc:
    st.error(f"API unreachable at {API_URL}: {exc}")
