"""Regras comuns às filas de tarefas de empresas e de negócios."""
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator
from sqlalchemy import or_
from sqlalchemy.orm import Query

from models.database import Activity, Deal


def sem_negocio_encerrado(consulta: Query) -> Query:
    """Tarefa de negócio ganho ou perdido sai das filas; se ele reabrir, volta."""
    return consulta.outerjoin(Deal, Activity.deal_id == Deal.id).filter(
        or_(Activity.deal_id.is_(None), Deal.status == "open"))


def ano_razoavel(data: datetime) -> datetime:
    if not 2000 <= data.year <= 2100:
        raise ValueError("data fora do intervalo aceito")
    return data


Prazo = Annotated[datetime, AfterValidator(ano_razoavel)]
