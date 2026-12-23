"""Quem faz parte da organização, em que papel e grupos, e como aparece na tela."""
from typing import Optional

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from models.database import Activity, Contact, Deal, DealEvent, Lead, Member, Role, Team, TeamMember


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


# ── Papéis e grupos ──────────────────────────────────────────────────────────
def papeis_da_organizacao(db: Session, org_id: str) -> list[Role]:
    return db.query(Role).filter(Role.org_id == org_id).order_by(func.lower(Role.name)).all()


def papel_da_organizacao(db: Session, org_id: str, role_id: Optional[int]) -> Optional[Role]:
    return db.query(Role).filter(Role.id == role_id, Role.org_id == org_id).first()


def grupo_da_organizacao(db: Session, org_id: str, team_id: Optional[int]) -> Optional[Team]:
    return db.query(Team).filter(Team.id == team_id, Team.org_id == org_id).first()


def grupos_da_organizacao(db: Session, org_id: str) -> list[dict]:
    """Cada grupo com as pessoas dele, os líderes primeiro."""
    grupos = {t.id: {"id": t.id, "name": t.name, "members": []} for t in
              db.query(Team).filter(Team.org_id == org_id).order_by(func.lower(Team.name))}
    linhas = (db.query(TeamMember, Member)
              .join(Team, Team.id == TeamMember.team_id)
              .join(Member, (Member.user_id == TeamMember.user_id)
                    & (Member.org_id == Team.org_id))
              .filter(Team.org_id == org_id)
              .order_by(TeamMember.leader.desc(), Member.created_at, Member.user_id))
    for ligacao, pessoa in linhas:
        grupos[ligacao.team_id]["members"].append({
            "user_id": pessoa.user_id, "name": nome_do_membro(pessoa),
            "active": pessoa.active, "leader": ligacao.leader})
    return list(grupos.values())


def sair_dos_grupos(db: Session, user_id: str) -> None:
    db.query(TeamMember).filter(TeamMember.user_id == user_id).delete()


# ── Carteira ─────────────────────────────────────────────────────────────────
def carteira(db: Session, org_id: str, user_id: str) -> dict:
    """Quantos negócios, empresas e contatos estão com a pessoa."""
    por_situacao = dict(db.query(Deal.status, func.count(Deal.id))
                        .filter(Deal.org_id == org_id, Deal.owner_id == user_id)
                        .group_by(Deal.status).all())
    abertos = por_situacao.pop("open", 0)
    contatos = db.query(Contact.id).filter(
        Contact.org_id == org_id, Contact.owner_id == user_id).count()
    return {"open_deals": abertos, "closed_deals": sum(por_situacao.values()),
            "contacts": contatos, "companies": _empresas_de(db, org_id, user_id).count()}


def _empresas_de(db: Session, org_id: str, user_id: str):
    return db.query(Lead).filter(
        Lead.org_id == org_id, func.coalesce(Lead.owner_id, Lead.user_id) == user_id)


def transferir_carteira(db: Session, autor: Member, origem: Member, destino: Member,
                        incluir_encerrados: bool) -> dict:
    """
    Passa negócios, empresas e contatos de uma pessoa para outra. Quem chama já travou a
    organização. As tarefas abertas dela nesses negócios vão junto, porque a fila
    de tarefas é de cada pessoa; as que estão com outro colega ficam com ele.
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
            Activity.user_id == origem.user_id,
        ).update({Activity.user_id: destino.user_id}, synchronize_session=False)
    contatos = db.query(Contact).filter(
        Contact.org_id == autor.org_id, Contact.owner_id == origem.user_id,
    ).update({Contact.owner_id: destino.user_id}, synchronize_session=False)
    empresas = _empresas_de(db, autor.org_id, origem.user_id).update(
        {Lead.owner_id: destino.user_id}, synchronize_session=False)
    return {"deals": len(ids), "companies": empresas, "contacts": contatos, "tasks": tarefas}


def devolver_tarefas(db: Session, pessoa: Member) -> int:
    """Quem perde o acesso devolve ao dono do negócio as tarefas que tinha nos negócios dos outros."""
    dono = (select(Deal.owner_id).where(Deal.id == Activity.deal_id).correlate(Activity)
            .scalar_subquery())
    de_outros = (select(Deal.id).join(Member, Member.user_id == Deal.owner_id)
                 .where(Deal.org_id == pessoa.org_id, Deal.owner_id != pessoa.user_id,
                        Member.org_id == pessoa.org_id, Member.active.is_(True)))
    return db.query(Activity).filter(
        Activity.user_id == pessoa.user_id, Activity.type != "note",
        Activity.completed_at.is_(None), Activity.deal_id.in_(de_outros),
    ).update({Activity.user_id: dono}, synchronize_session=False)
