"""Modelos de mensagem de e-mail e WhatsApp."""
from fastapi import APIRouter

router = APIRouter(prefix="/api/message-templates", tags=["message_templates"])
