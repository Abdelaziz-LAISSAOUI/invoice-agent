"""FastAPI entry point: `uvicorn app.main:app`."""

from fastapi import FastAPI

from app.api.invoices import reference_router
from app.api.invoices import router as invoices_router
from app.api.routes import router
from app.api.tax import router as tax_router
from app.core.config import get_settings
from app.core.logging import configure_logging

settings = get_settings()
configure_logging(settings.log_level)

app = FastAPI(
    title="French Supplier Invoice Agent",
    description="Demo only. Not tax or accounting advice.",
    version="0.1.0",
)
app.include_router(router)
app.include_router(invoices_router)
app.include_router(reference_router)
app.include_router(tax_router)
