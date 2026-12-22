"""Quem faz parte da organização e como cada pessoa aparece na tela."""
from sqlalchemy.orm import Session

from models.database import Member


def nome_do_membro(membro: Member) -> str:
    return membro.name or (membro.email or "").split("@")[0] or "Sem nome"


def membros_da_organizacao(db: Session, org_id: str, so_ativos: bool = True) -> list[Member]:
    consulta = db.query(Member).filter(Member.org_id == org_id)
    if so_ativos:
        consulta = consulta.filter(Member.active.is_(True))
    return consulta.order_by(Member.created_at, Member.user_id).all()


def atualizar_identidade(membro: Member, claims: dict) -> bool:
    """Copia do login o nome e o e-mail, que o servidor não tem de outra fonte."""
    dados = claims.get("user_metadata") or {}
    nome = str(dados.get("full_name") or dados.get("name") or "").strip()[:200] or None
    email = str(claims.get("email") or "").strip().lower()[:254] or None
    mudou = False
    for campo, valor in (("name", nome), ("email", email)):
        if valor and getattr(membro, campo) != valor:
            setattr(membro, campo, valor)
            mudou = True
    return mudou
