"""Etiquetas da organização: nome comparável, contagem de uso e aplicação nos registros."""
from typing import Iterable, List

from fastapi import HTTPException
from sqlalchemy import Table, func
from sqlalchemy.orm import Session

from models.database import Tag, contact_tags, conversation_tags, deal_tags, lead_tags
from services.contatos import nome_comparavel

TAMANHO_MAXIMO = 40
#: Por organização. É também o teto de etiquetas em um registro.
LIMITE_DE_ETIQUETAS = 100


def chave_da_etiqueta(nome: str) -> str:
    """A letra composta pode virar mais de uma: a chave também precisa caber na coluna."""
    chave = nome_comparavel(nome).strip()
    if not chave or len(chave) > TAMANHO_MAXIMO:
        raise ValueError("nome inválido para etiqueta")
    return chave


def resumo(etiqueta: Tag) -> dict:
    return {"id": etiqueta.id, "name": etiqueta.name, "color": etiqueta.color}


def exigir_etiquetas(db: Session, org_id: str, ids: Iterable[int]) -> List[int]:
    """Segura as etiquetas: nenhuma é excluída antes de a ligação ser gravada."""
    pedidas = set(ids)
    achadas = [i for i, in db.query(Tag.id).filter(Tag.org_id == org_id, Tag.id.in_(pedidas))
               .order_by(Tag.id).with_for_update(read=True, key_share=True)]
    if len(achadas) != len(pedidas):
        raise HTTPException(status_code=404, detail="Etiqueta não encontrada.")
    return achadas


# ── Ligação com negócios, pessoas, conversas e empresas ──────────────────────
def _dono(ligacao: Table):
    return {deal_tags: ligacao.c.get("deal_id"), contact_tags: ligacao.c.get("contact_id"),
            conversation_tags: ligacao.c.get("conversation_id"),
            lead_tags: ligacao.c.get("lead_id")}[ligacao]


def ligar(db: Session, ligacao: Table, ids: List[int], etiquetas: List[int]) -> None:
    """Quem chama já travou os registros, então ninguém repete a mesma ligação."""
    dono = _dono(ligacao)
    tem = {tuple(par) for par in db.query(dono, ligacao.c.tag_id).filter(
        dono.in_(ids), ligacao.c.tag_id.in_(etiquetas))}
    novas = [{dono.name: i, "tag_id": t} for i in ids for t in etiquetas if (i, t) not in tem]
    if novas:
        db.execute(ligacao.insert(), novas)


def desligar(db: Session, ligacao: Table, ids: List[int], etiquetas: List[int]) -> None:
    db.execute(ligacao.delete().where(_dono(ligacao).in_(ids), ligacao.c.tag_id.in_(etiquetas)))


def soltar_todas(db: Session, ligacao: Table, ids: List[int]) -> None:
    """O SQLite não aplica a cascata e reaproveita o número: o próximo herdaria as etiquetas."""
    db.execute(ligacao.delete().where(_dono(ligacao).in_(ids)))


# ── Uso ──────────────────────────────────────────────────────────────────────
def contar_uso(db: Session, ligacao: Table, etiquetas: List[int]) -> dict:
    return dict(db.query(ligacao.c.tag_id, func.count())
                .filter(ligacao.c.tag_id.in_(etiquetas)).group_by(ligacao.c.tag_id).all())


def excluir_etiqueta(db: Session, etiqueta: Tag) -> None:
    for ligacao in (deal_tags, contact_tags, conversation_tags, lead_tags):
        db.execute(ligacao.delete().where(ligacao.c.tag_id == etiqueta.id))
    db.delete(etiqueta)
