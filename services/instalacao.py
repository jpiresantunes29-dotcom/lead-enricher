"""
Quem é o dono desta instalação.

Recursos configurados por variável de ambiente (número de WhatsApp, webhook de
CRM) pertencem a uma conta só. Sem `SERVER_OWNER_USER_ID` ninguém os usa: a
falta de configuração desliga a reserva em vez de abri-la para todos.
"""
import os
from typing import Optional


def dono() -> Optional[str]:
    """O `sub` do usuário dono, ou None quando não foi definido."""
    return (os.getenv("SERVER_OWNER_USER_ID") or "").strip() or None


def e_o_dono(user_id: Optional[str]) -> bool:
    return bool(user_id) and user_id == dono()
