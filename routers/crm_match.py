"""Consulta da empresa no CRM do usuário."""
from fastapi import APIRouter

router = APIRouter(prefix="/api/crm-match", tags=["crm_match"])
