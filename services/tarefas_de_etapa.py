"""Tarefas que nascem sozinhas quando um negócio entra em uma etapa."""
from sqlalchemy.orm import Session

from models.database import Deal


def ao_entrar_na_etapa(db: Session, negocio: Deal) -> None:
    """Cria as tarefas da etapa na transação de quem chama, que faz o commit."""
