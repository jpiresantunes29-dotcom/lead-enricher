"""
Colegas que participam de uma atividade junto com o responsável.

Participar mostra a atividade na agenda da pessoa, mesmo que o papel dela não
alcance o negócio: quem chamou quis mostrar. Concluir, reagendar e mudar quem
participa continua com o responsável e com quem pode editar.
"""
from typing import Dict, Iterable, List

from fastapi import HTTPException
from sqlalchemy import and_, delete, insert, or_, select
from sqlalchemy.orm import Session

from models.database import Activity, Deal, Member, activity_participants as ligacao
from services.equipe import membros_da_organizacao
from services.notificacoes import avisar

LIMITE = 20


def _participa(user_id: str):
    return Activity.id.in_(
        select(ligacao.c.activity_id).where(ligacao.c.user_id == user_id).correlate(None))


def de_quem(user_id: str):
    """A pessoa é responsável ou participa. Quem usa limita à organização."""
    return or_(Activity.user_id == user_id, _participa(user_id))


def minhas(membro: Member):
    """
    As da agenda da pessoa. Participar só vale dentro da organização atual: quem
    mudou de equipe não leva a agenda da anterior.
    """
    colegas = select(Member.user_id).where(Member.org_id == membro.org_id).correlate(None)
    daqui = or_(Activity.deal.has(Deal.org_id == membro.org_id),
                and_(Activity.deal_id.is_(None), Activity.user_id.in_(colegas)))
    return or_(Activity.user_id == membro.user_id, and_(_participa(membro.user_id), daqui))


def por_atividade(db: Session, atividades: Iterable[Activity], nomes: dict) -> Dict[int, List[dict]]:
    """Uma consulta para a lista toda. O responsável não aparece duas vezes."""
    donos = {a.id: a.user_id for a in atividades}
    saida: Dict[int, List[dict]] = {i: [] for i in donos}
    if donos:
        for i, pessoa in db.execute(select(ligacao).where(ligacao.c.activity_id.in_(donos))):
            if pessoa != donos[i]:
                saida[i].append({"id": pessoa, "name": nomes.get(pessoa, "Fora da equipe")})
    for lista in saida.values():
        lista.sort(key=lambda p: (p["name"].casefold(), p["id"]))
    return saida


def definir(db: Session, membro: Member, atividade: Activity, ids: List[str],
            assunto: str, link: str) -> None:
    """
    Deixa exatamente estes participantes e avisa quem entrou. A atividade já está
    gravada e quem chama já conferiu se a pessoa pode mudá-la. Não commita.
    """
    pedidos = set(ids) - {atividade.user_id}
    if pedidos and (atividade.type == "note" or atividade.step):
        raise HTTPException(status_code=422, detail="Esta atividade é de uma pessoa só.")
    # A trava evita dois pedidos juntos gravarem a mesma pessoa.
    db.query(Activity.id).filter(Activity.id == atividade.id).with_for_update().one()
    atuais = set(db.execute(select(ligacao.c.user_id).where(
        ligacao.c.activity_id == atividade.id)).scalars())
    novos = pedidos - atuais
    if novos - {m.user_id for m in membros_da_organizacao(db, membro.org_id)}:
        raise HTTPException(status_code=422, detail="Escolha pessoas ativas da sua equipe.")
    if saem := atuais - pedidos:
        db.execute(delete(ligacao).where(ligacao.c.activity_id == atividade.id,
                                         ligacao.c.user_id.in_(saem)))
    if novos:
        db.execute(insert(ligacao), [
            {"activity_id": atividade.id, "user_id": u} for u in sorted(novos)])
    for pessoa in sorted(novos - {membro.user_id}):
        avisar(db, membro.org_id, pessoa, "task_assigned",
               f"Você participa de uma atividade: {assunto}", link)


def levar_adiante(db: Session, origem: Activity, novas: List[Activity]) -> None:
    """O próximo passo nasce com os mesmos participantes, sem avisar de novo."""
    pessoas = list(db.execute(select(ligacao.c.user_id).where(
        ligacao.c.activity_id == origem.id)).scalars())
    if pessoas and novas:
        db.flush()
        db.execute(insert(ligacao), [
            {"activity_id": n.id, "user_id": u} for n in novas for u in pessoas])


def soltar(db: Session, *condicoes) -> None:
    """Antes de apagar atividades: o SQLite não aplica a cascata."""
    db.execute(delete(ligacao).where(
        ligacao.c.activity_id.in_(select(Activity.id).where(*condicoes)))
        .execution_options(synchronize_session=False))
