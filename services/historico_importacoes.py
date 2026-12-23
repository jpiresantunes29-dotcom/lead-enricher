"""
Histórico das importações e o desfazer.

Cada lote guarda só o que a importação criou, com uma marca do conteúdo de cada
registro naquele momento. Desfazer apaga o que continua igual e solto; o que
alguém alterou, ou ligou a outra coisa, fica.
"""
import hashlib
import json
import uuid
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.database import (
    Base, Contact, Deal, DealEvent, ImportBatch, Lead, Member, contact_tags, deal_tags, utcnow,
)
from services.etiquetas import soltar_todas

#: "committed" é das planilhas de empresas, que têm tela própria; pessoas e
#: negócios usam outro nome para não aparecerem nela.
CONCLUIDA_EMPRESAS = "committed"
CONCLUIDA = "done"
DESFEITA = "reverted"
NO_HISTORICO = (CONCLUIDA_EMPRESAS, CONCLUIDA, DESFEITA)

#: Na ordem em que são apagados: o negócio solta a pessoa e a empresa.
MODELOS = {"deal": Deal, "contact": Contact, "company": Lead}
CAMPOS = {
    "company": ("company_name", "domain", "website", "linkedin_url", "corporate_email", "phone",
                "sector", "location", "description", "employee_count", "mx_provider", "status",
                "stage", "relationship", "owner_id", "custom", "cells", "tier_manual", "cadence",
                "cadence_attempt", "first_contact_at", "ai_summary"),
    "contact": ("name", "email", "phone_e164", "whatsapp", "cpf", "job_title", "source",
                "legal_basis", "opted_out_at", "custom", "lead_id", "owner_id"),
    "deal": ("title", "value_cents", "stage_id", "lead_id", "contact_id", "owner_id", "status",
             "expected_close", "source", "custom"),
}
MOTIVOS = {
    "activities": "tem atividade", "bookings": "tem agendamento",
    "contact_consents": "tem permissão de contato registrada", "contact_tags": "ganhou etiqueta",
    "contacts": "tem pessoa ligada", "conversations": "tem conversa",
    "deal_events": "foi alterado depois", "deal_files": "tem arquivo",
    "deal_tags": "ganhou etiqueta", "deals": "tem negócio ligado",
    "decision_makers": "tem pessoas que decidem", "email_messages": "tem e-mail",
    "lead_tags": "ganhou etiqueta", "quotes": "tem orçamento",
}
ALTERADO = "foi alterado depois"


# ── Registro ─────────────────────────────────────────────────────────────────
def _marca(tipo: str, registro) -> str:
    valores = [getattr(registro, campo) for campo in CAMPOS[tipo]]
    conteudo = json.dumps(valores, sort_keys=True, default=str)
    return hashlib.sha256(conteudo.encode("utf-8")).hexdigest()[:16]


def guardar_criados(lote: ImportBatch, membro: Member, entidade: str, criados: Dict[str, list],
                    etiquetas: Optional[Dict[int, List[int]]] = None) -> None:
    """`criados` é {"deal": [...], "contact": [...], "company": [...]}, já com id."""
    lote.org_id = membro.org_id
    lote.entity = entidade
    lote.created_refs = {
        "counts": {tipo: len(registros) for tipo, registros in criados.items()},
        "ids": {tipo: {str(r.id): _marca(tipo, r) for r in registros}
                for tipo, registros in criados.items()},
        "tags": {str(i): ids for i, ids in (etiquetas or {}).items() if ids},
    }


def registrar(db: Session, membro: Member, entidade: str, arquivo: str, criados: Dict[str, list],
              etiquetas: Optional[Dict[int, List[int]]] = None) -> ImportBatch:
    """Lote de pessoas ou negócios, na transação de quem chama. Não commita."""
    lote = ImportBatch(id=str(uuid.uuid4()), user_id=membro.user_id, status=CONCLUIDA,
                       filename=(arquivo or "planilha")[:500].replace("\0", ""),
                       row_count=len(criados[entidade]), committed_at=utcnow())
    guardar_criados(lote, membro, entidade, criados, etiquetas)
    db.add(lote)
    return lote


# ── O que sai e o que fica ───────────────────────────────────────────────────
def _nome(tipo: str, registro) -> str:
    if tipo == "deal":
        return registro.title
    if tipo == "contact":
        return registro.name
    return registro.company_name or registro.domain or f"Empresa {registro.id}"


def _vinculos(db: Session, tipo: str, ids: List[int], saem: dict, etiquetas: dict) -> dict:
    """
    {id: motivo} de tudo que aponta para estes registros. Percorre as chaves
    estrangeiras do banco: tabela nova já entra na conferência.
    """
    alvo, achados = MODELOS[tipo].__table__, {}
    if not ids:
        return achados
    saindo = {MODELOS[t].__table__: fora for t, fora in saem.items()}
    for tabela in Base.metadata.sorted_tables:
        for coluna in tabela.c:
            if not any(fk.column.table is alvo for fk in coluna.foreign_keys):
                continue
            motivo = MOTIVOS.get(tabela.name, "é usado em outro registro")
            if tabela is deal_tags:
                for dono, etiqueta in db.execute(
                        select(coluna, tabela.c.tag_id).where(coluna.in_(ids))):
                    if etiqueta not in etiquetas.get(str(dono), ()):
                        achados.setdefault(dono, motivo)
                continue
            consulta = select(coluna).where(coluna.in_(ids)).distinct()
            if saindo.get(tabela):
                consulta = consulta.where(tabela.c.id.notin_(saindo[tabela]))
            if tabela is DealEvent.__table__:
                consulta = consulta.where(tabela.c.kind != "created")
            for dono in db.execute(consulta).scalars():
                achados.setdefault(dono, motivo)
    return achados


def analisar(db: Session, lote: ImportBatch, travar: bool = False) -> dict:
    """{"remove": {tipo: [ids]}, "keeps": [...], "missing": quantos já tinham sido excluídos}."""
    refs = lote.created_refs or {}
    saem, ficam, sumiram = {}, [], 0
    for tipo, modelo in MODELOS.items():
        marcas = refs.get("ids", {}).get(tipo) or {}
        if not marcas:
            continue
        consulta = db.query(modelo).filter(
            modelo.id.in_([int(i) for i in marcas]), modelo.org_id == lote.org_id
        ).order_by(modelo.id)
        if travar:
            # Com a linha travada ninguém liga nada a ela até o fim da transação.
            consulta = consulta.populate_existing().with_for_update(of=modelo)
        registros = consulta.all()
        sumiram += len(marcas) - len(registros)
        iguais = [r.id for r in registros if _marca(tipo, r) == marcas[str(r.id)]]
        vinculos = _vinculos(db, tipo, iguais, saem, refs.get("tags") or {})
        saem[tipo] = [i for i in iguais if i not in vinculos]
        fora = set(saem[tipo])
        ficam += [{"kind": tipo, "id": r.id, "name": _nome(tipo, r),
                   "reason": vinculos.get(r.id, ALTERADO)}
                  for r in registros if r.id not in fora]
    return {"remove": saem, "keeps": ficam, "missing": sumiram}


# ── Desfazer ─────────────────────────────────────────────────────────────────
def desfazer(db: Session, lote: ImportBatch) -> dict:
    """Quem chama já travou a organização e o lote. Não commita."""
    analise = analisar(db, lote, travar=True)
    saem = analise["remove"]
    if saem.get("deal"):
        soltar_todas(db, deal_tags, saem["deal"])
        db.query(DealEvent).filter(DealEvent.deal_id.in_(saem["deal"])).delete(
            synchronize_session=False)
    if saem.get("contact"):
        soltar_todas(db, contact_tags, saem["contact"])
    for tipo, modelo in MODELOS.items():
        if saem.get(tipo):
            db.query(modelo).filter(modelo.id.in_(saem[tipo])).delete(synchronize_session=False)

    lote.reverted_at = utcnow()
    lote.created_refs = {
        "counts": (lote.created_refs or {}).get("counts"),
        "result": {"removed": {t: len(ids) for t, ids in saem.items()},
                   "kept": len(analise["keeps"]), "missing": analise["missing"]}}
    if lote.entity == "company" and not db.query(Lead.id).filter(
            Lead.import_batch_id == lote.id).first():
        # Sem nenhuma linha, a planilha sai da tela de empresas importadas.
        lote.status = DESFEITA
    return analise
