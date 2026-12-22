"""Tarefas criadas sozinhas quando o negócio muda de etapa."""
from fastapi import APIRouter

router = APIRouter(prefix="/api/stage-tasks", tags=["stage_tasks"])
