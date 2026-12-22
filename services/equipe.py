"""Quem faz parte da organização e como cada pessoa aparece na tela."""
from sqlalchemy import func, insert
from sqlalchemy.orm import Session

from models.database import Activity, Contact, Deal, DealEvent, Member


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


# ── Carteira ─────────────────────────────────────────────────────────────────
def carteira(db: Session, org_id: str, user_id: str) -> dict:
    """Quantos negócios e contatos estão com a pessoa."""
    por_situacao = dict(db.query(Deal.status, func.count(Deal.id))
                        .filter(Deal.org_id == org_id, Deal.owner_id == user_id)
                        .group_by(Deal.status).all())
    abertos = por_situacao.pop("open", 0)
    contatos = db.query(Contact.id).filter(
        Contact.org_id == org_id, Contact.owner_id == user_id).count()
    return {"open_deals": abertos, "closed_deals": sum(por_situacao.values()),
            "contacts": contatos}


def transferir_carteira(db: Session, autor: Member, origem: Member, destino: Member,
                        incluir_encerrados: bool) -> dict:
    """
    Passa negócios e contatos de uma pessoa para outra. Quem chama já travou a
    organização. As tarefas abertas dos negócios vão junto, porque a fila de
    tarefas é de cada pessoa.
    """
    consulta = db.query(Deal.id).filter(
        Deal.org_id == autor.org_id, Deal.owner_id == origem.user_id)
    if not incluir_encerrados:
        consulta = consulta.filter(Deal.status == "open")
    ids = [linha.id for linha in consulta.order_by(Deal.id).with_for_update()]
    tarefas = 0
    if ids:
        db.query(Deal).filter(Deal.id.in_(ids)).update(
            {Deal.owner_id: destino.user_id}, synchronize_session=False)
        db.execute(insert(DealEvent), [
            {"deal_id": i, "user_id": autor.user_id, "kind": "edited",
             "detail": {"owner_id": [origem.user_id, destino.user_id]}} for i in ids])
        tarefas = db.query(Activity).filter(
            Activity.deal_id.in_(ids), Activity.type != "note", Activity.completed_at.is_(None),
        ).update({Activity.user_id: destino.user_id}, synchronize_session=False)
    contatos = db.query(Contact).filter(
        Contact.org_id == autor.org_id, Contact.owner_id == origem.user_id,
    ).update({Contact.owner_id: destino.user_id}, synchronize_session=False)
    return {"deals": len(ids), "contacts": contatos, "tasks": tarefas}
