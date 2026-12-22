"""Avisos para as pessoas da equipe."""
from typing import Optional

from sqlalchemy.orm import Session

from models.database import Notification


def avisar(db: Session, org_id: str, user_id: str, kind: str, title: str,
           link: Optional[str] = None) -> None:
    """Registra o aviso na transação de quem chama, que faz o commit."""
    db.add(Notification(org_id=org_id, user_id=user_id, kind=kind, title=title[:200], link=link))
