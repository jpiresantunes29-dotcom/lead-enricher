"""
Unir duas empresas repetidas: tudo que aponta para uma passa para a outra.

As ligações são lidas das chaves estrangeiras do banco, então uma tabela nova
que aponte para empresa já entra na união. Orçamentos seguem os negócios.
Nada aqui faz commit: quem chama grava tudo de uma vez ou nada.
"""
from collections import Counter
from typing import List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import String, and_, cast, func, select, update
from sqlalchemy.orm import Session

from models.database import (
    RELATIONSHIP_BLOCKED, RELATIONSHIP_CUSTOMER, RELATIONSHIP_DO_NOT_CONTACT, RELATIONSHIP_LEAD,
    Activity, Base, Company, Deal, DecisionMaker, Job, Lead, Member, Notification, Quote,
    lead_tags, utcnow,
)
from services import cnpj as cartoes
from services._utils import normalize_domain
from services.activity_rules import PROSPECTING_STAGES
from services.cadastro_empresas import DO_SITE, DO_TIER
from services.empresas import visiveis

#: tabela -> como a prévia a chama. O que não está aqui soma em "outros registros".
NOMES = {
    "deals": ("negócio", "negócios"), "contacts": ("pessoa", "pessoas"),
    "decision_makers": ("contato do decisor", "contatos do decisor"),
    "activities": ("atividade", "atividades"), "conversations": ("conversa", "conversas"),
    "quotes": ("orçamento", "orçamentos"), "email_messages": ("e-mail", "e-mails"),
    "others": ("outro registro", "outros registros"),
}
#: Da que mais restringe o contato para a que menos restringe.
_RESTRICAO = (RELATIONSHIP_BLOCKED, RELATIONSHIP_DO_NOT_CONTACT, RELATIONSHIP_CUSTOMER,
              RELATIONSHIP_LEAD)
#: Completados um a um quando a empresa que fica está sem o dado.
_SIMPLES = ("company_name", "sector", "location", "description", "corporate_email", "phone",
            "refreshed_at")
#: Só fazem sentido juntos.
_GRUPOS = (("linkedin_url", "linkedin_confidence"),
           ("employee_count", "employee_count_linkedin"),
           ("crm_match", "crm_checked_at"),
           ("cells", "sheet_row", "import_batch_id"))


# ── Quem aponta para empresa ─────────────────────────────────────────────────
def _colunas_ligadas() -> list:
    return [coluna for tabela in Base.metadata.sorted_tables if tabela is not lead_tags
            for coluna in tabela.c
            if any(fk.column.table is Lead.__table__ for fk in coluna.foreign_keys)]


def duas(db: Session, membro: Member, fica_id: int, sai_id: int,
         travar: bool = False) -> Tuple[Lead, Lead]:
    if fica_id == sai_id:
        raise HTTPException(status_code=422, detail="Escolha duas empresas diferentes.")
    consulta = db.query(Lead).filter(
        Lead.id.in_((fica_id, sai_id)), visiveis(membro.user_id)).order_by(Lead.id)
    if travar:
        consulta = consulta.populate_existing().with_for_update()
    achadas = {e.id: e for e in consulta}
    if len(achadas) != 2:
        raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    return achadas[fica_id], achadas[sai_id]


# ── Prévia ───────────────────────────────────────────────────────────────────
def contar(db: Session, empresa: Lead) -> List[dict]:
    """O que está ligado à empresa, com o nome que a tela mostra."""
    colunas = _colunas_ligadas()
    quantos = db.execute(select(*(
        select(func.count()).select_from(c.table).where(c == empresa.id).scalar_subquery()
        for c in colunas))).one()
    total = Counter()
    for coluna, n in zip(colunas, quantos):
        total[coluna.table.name if coluna.table.name in NOMES else "others"] += n
    total["quotes"] = db.query(func.count(Quote.id)).join(Deal, Deal.id == Quote.deal_id).filter(
        Deal.lead_id == empresa.id).scalar()
    return [{"key": chave, "count": total[chave],
             "label": f"{total[chave]} {um if total[chave] == 1 else varios}"}
            for chave, (um, varios) in NOMES.items() if total[chave]]


def avisos(db: Session, fica: Lead, sai: Lead) -> List[str]:
    lista = []
    um, outro = cartoes.cnpj_da_ficha(db, fica)[0], cartoes.cnpj_da_ficha(db, sai)[0]
    if um and outro and um != outro:
        lista.append(f"Os CNPJs são diferentes: {cartoes.formatar(um)} e "
                     f"{cartoes.formatar(outro)}. Confira se é mesmo a mesma empresa.")
    if fica.domain and sai.domain and _dominio(fica) != _dominio(sai):
        lista.append(f"Os sites são diferentes. Fica {fica.domain}; {sai.domain} não será guardado.")
    return lista


# ── União ────────────────────────────────────────────────────────────────────
def _dominio(e: Lead) -> str:
    return normalize_domain(e.domain or "") or ""


def _vazio(valor) -> bool:
    return valor is None or valor == "" or valor == {} or valor == []


def _copiar(fica: Lead, sai: Lead, campos) -> None:
    for campo in campos:
        setattr(fica, campo, getattr(sai, campo))


def _completar(fica: Lead, sai: Lead) -> None:
    """O dado de quem fica vence; o de quem sai só preenche o que falta."""
    for campo in _SIMPLES:
        if _vazio(getattr(fica, campo)):
            _copiar(fica, sai, (campo,))
    for grupo in _GRUPOS:
        if all(_vazio(getattr(fica, campo)) for campo in grupo):
            _copiar(fica, sai, grupo)
    if not fica.domain and sai.domain:
        _copiar(fica, sai, ("domain", "website", "raw_input_domain"))
    # A análise é do site: só passa quando as duas são do mesmo.
    if not fica.dns_report and not fica.mx_provider and _dominio(fica) == _dominio(sai):
        if sai.dns_report or sai.mx_provider:
            _copiar(fica, sai, (*DO_SITE, "status"))
    if fica.tier is None:
        _copiar(fica, sai, (*DO_TIER, "tier_manual"))
    fica.custom = {**(sai.custom or {}), **(fica.custom or {})}
    if _mais_restrita(sai.relationship, fica.relationship):
        fica.relationship = sai.relationship
    if fica.stage in PROSPECTING_STAGES and sai.stage in PROSPECTING_STAGES:
        fica.stage = max(fica.stage, sai.stage, key=PROSPECTING_STAGES.index)


def _mais_restrita(a: str, b: str) -> bool:
    ordem = {r: i for i, r in enumerate(_RESTRICAO)}
    return ordem.get(a, 0) < ordem.get(b, 0)


def _juntar_cadencia(db: Session, fica: Lead, sai: Lead) -> None:
    """Uma empresa segue um roteiro só. O de quem sai vale se a outra não tinha nenhum."""
    if fica.cadence is None:
        _copiar(fica, sai, ("cadence", "cadence_attempt"))
    elif sai.cadence is not None:
        db.execute(update(Activity).where(
            Activity.lead_id == sai.id, Activity.step.isnot(None),
            Activity.completed_at.is_(None)).values(completed_at=utcnow()))
    datas = [e.first_contact_at for e in (fica, sai) if e.first_contact_at]
    # O SQLite devolve a data sem fuso, e a recém-gravada ainda tem.
    fica.first_contact_at = min(datas, key=lambda d: d.replace(tzinfo=None), default=None)


def _juntar_etiquetas(db: Session, fica: Lead, sai: Lead) -> None:
    tem = select(lead_tags.c.tag_id).where(lead_tags.c.lead_id == fica.id)
    faltam = db.execute(select(lead_tags.c.tag_id).where(
        lead_tags.c.lead_id == sai.id, lead_tags.c.tag_id.notin_(tem))).scalars().all()
    if faltam:
        db.execute(lead_tags.insert(), [{"lead_id": fica.id, "tag_id": t} for t in faltam])
    db.execute(lead_tags.delete().where(lead_tags.c.lead_id == sai.id))


def _juntar_cnpj(db: Session, fica: Lead, sai: Lead) -> None:
    chaves = {e.id: cartoes._chave_vinculo(e) for e in (fica, sai)}
    linhas = {c.domain: c for c in
              db.query(Company).filter(Company.domain.in_(chaves.values()))}
    da_que_sai = linhas.get(chaves[sai.id])
    if da_que_sai is None:
        return
    if chaves[fica.id] not in linhas and cartoes.cnpj_da_ficha(db, fica)[0] is None:
        da_que_sai.domain = chaves[fica.id]
    else:
        db.delete(da_que_sai)


def _mudar_ponteiros(db: Session, fica: Lead, sai: Lead) -> None:
    for coluna in _colunas_ligadas():
        db.execute(update(coluna.table).where(coluna == sai.id).values({coluna: fica.id}))
    # Estes guardam o número da empresa sem chave estrangeira.
    db.execute(update(Notification).where(
        Notification.org_id == fica.org_id, Notification.link == f"lead-{sai.id}"
    ).values(link=f"lead-{fica.id}"))
    pendentes = db.query(Job).filter(
        Job.kind == "refresh", Job.status.in_(("queued", "running")),
        cast(Job.payload["lead_id"].as_string(), String) == str(sai.id))
    for tarefa in pendentes:
        tarefa.payload = {**tarefa.payload, "lead_id": fica.id}


def _um_principal(db: Session, fica: Lead, principal: Optional[int]) -> None:
    if principal is not None:
        db.execute(update(DecisionMaker).where(and_(
            DecisionMaker.lead_id == fica.id, DecisionMaker.id != principal,
            DecisionMaker.is_primary.is_(True))).values(is_primary=False))


def unir(db: Session, fica: Lead, sai: Lead) -> List[dict]:
    """Quem chama já travou as duas linhas. Devolve o que foi movido."""
    movido = contar(db, sai)
    principal = db.query(DecisionMaker.id).filter(
        DecisionMaker.lead_id == fica.id, DecisionMaker.is_primary.is_(True)
    ).order_by(DecisionMaker.id).limit(1).scalar()

    _juntar_cnpj(db, fica, sai)
    _juntar_cadencia(db, fica, sai)
    _completar(fica, sai)
    _juntar_etiquetas(db, fica, sai)
    db.flush()
    _mudar_ponteiros(db, fica, sai)
    _um_principal(db, fica, principal)
    db.flush()
    # Direto na tabela: pelo objeto, a exclusão levaria junto o que acabou de mudar de dono.
    sai_id = sai.id
    db.expunge(sai)
    db.execute(Lead.__table__.delete().where(Lead.__table__.c.id == sai_id))
    db.expire_all()
    return movido
