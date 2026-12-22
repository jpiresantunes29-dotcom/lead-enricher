"""Avisos dentro do sistema e no navegador."""
from fastapi import APIRouter

router = APIRouter(prefix="/api/notifications", tags=["notifications"])
