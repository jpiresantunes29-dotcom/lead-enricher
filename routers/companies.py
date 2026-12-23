"""Tela Empresas: a lista da equipe com busca, filtros, página e exportação."""
import re
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import Numeric, and_, case, cast, func, not_, or_, select
from sqlalchemy.orm import Query as Consulta, Session, defer, load_only, selectinload

from models.database import (
    HIDDEN_LEAD_STATUSES, Activity, Company, Deal, DecisionMaker, Lead, Member, get_db, utcnow,
)
from routers.deals import (
    dono_do_filtro, membro_atual, nomes_da_equipe, responsavel, utc_na_saida,
)
from services import cnpj as cartoes, quem_decide
from services._utils import normalize_domain
from services.activity_rules import PIPELINE_STAGES
from services.busca import contem
from services.cadence import TZ
from services.empresas import pode_excluir, visiveis
from services.entrada import sem_nulo
from services.exporter import build_excel
from services.providers.cnpj_receita import decision_makers_from_qsa, normalizar_cnpj
from services.whatsapp_decisor import marcar_em_lote

router = APIRouter(prefix="/api/companies", tags=["companies"])

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
#: Desfecho de venda é assunto de Negócios; empresas antigas ainda têm estes valores.
ESTAGIOS_ANTIGOS = ("oportunidade", "ganho", "perdido")
SEM_VALOR = "none"
DIA_MIN, DIA_MAX = date(2000, 1, 1), date(2200, 12, 31)
LOTE = 500

Texto = Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)]
Dia = Annotated[Optional[date], Query(ge=DIA_MIN, le=DIA_MAX)]


class Exportacao(BaseModel):
    #: Sem ids, exporta tudo o que passa nos filtros.
    ids: Optional[List[int]] = Field(None, min_length=1, max_length=1000)


# ── CNPJ ─────────────────────────────────────────────────────────────────────
def _cnpj_do_dominio():
    """CNPJ do titular do domínio, guardado no relatório técnico, sem pontuação."""
    valor = Lead.dns_report[("registration", "owner_cnpj")].as_string()
    for sinal in "./- ":
        valor = func.replace(valor, sinal, "")
    return func.upper(func.coalesce(valor, ""))


def _cnpjs(db: Session, empresas: list, linhas: dict) -> dict:
    """O mesmo CNPJ que a ficha mostra (cartoes.cnpj_da_ficha), para várias de uma vez."""
    achados, faltam = {}, []
    for e in empresas:
        ligado = linhas.get(cartoes._chave_vinculo(e))
        analisado = linhas.get((e.domain or "").lower())
        if ligado and ligado.cnpj:
            achados[e.id] = ligado.cnpj
        elif analisado and (cnpj := cartoes.validar(analisado.cnpj or "")):
            achados[e.id] = cnpj
        else:
            faltam.append(e.id)
    if faltam:
        for lead_id, bruto in db.query(Lead.id, _cnpj_do_dominio()).filter(Lead.id.in_(faltam)):
            if cnpj := cartoes.validar(bruto):
                achados[lead_id] = cnpj
    return achados


def _linhas_da_receita(db: Session, empresas: list) -> dict:
    chaves = {cartoes._chave_vinculo(e) for e in empresas}
    chaves |= {(e.domain or "").lower() for e in empresas}
    chaves |= {_dominio(e) for e in empresas}
    return {c.domain: c for c in db.query(Company.domain, Company.cnpj, Company.cnpj_data)
            .filter(Company.domain.in_(chaves - {""}))}


def _dominio(e: Lead) -> str:
    return normalize_domain(e.domain or e.raw_input_domain or "") or ""


def _ids_do_cnpj(db: Session, membro: Member, termo: str) -> List[int]:
    """Empresas cujo CNPJ começa com o que foi digitado; pede ao menos a raiz (8 posições)."""
    trecho = normalizar_cnpj(termo)
    if not re.fullmatch(r"(?=.*\d)[0-9A-Z]{8,14}", trecho):
        return []
    ids, dominios = [], []
    for (dominio,) in db.query(Company.domain).filter(Company.cnpj.startswith(trecho)):
        if m := re.match(r"v(\d+)-\d+\.cnpj\.invalid$", dominio):
            ids.append(int(m[1]))
        elif not dominio.endswith(cartoes.SUFIXO):
            dominios.append(dominio)
    candidatas = (_base(db, membro)
                  .filter(or_(Lead.id.in_(ids), func.lower(Lead.domain).in_(dominios),
                              _cnpj_do_dominio().startswith(trecho)))
                  .options(load_only(Lead.id, Lead.domain, Lead.raw_input_domain, Lead.created_at))
                  .all())
    if not candidatas:
        return []
    achados = _cnpjs(db, candidatas, _linhas_da_receita(db, candidatas))
    # Um vínculo trocado deixa a empresa apontando para outro CNPJ.
    return [i for i, cnpj in achados.items() if cnpj.startswith(trecho)]


def _tem_cnpj(db: Session, membro: Member):
    chaves = {cartoes._chave_vinculo(e): e.id for e in
              _base(db, membro).with_entities(Lead.id, Lead.created_at)}
    todas, ligadas = list(chaves), []
    for i in range(0, len(todas), LOTE):
        ligadas += [chaves[d] for (d,) in db.query(Company.domain).filter(
            Company.domain.in_(todas[i:i + LOTE]), Company.cnpj.isnot(None))]
    pelo_site = select(Company.id).where(
        Company.domain == func.lower(Lead.domain), Company.cnpj.isnot(None),
        Company.cnpj != "").correlate(Lead).exists()
    return or_(Lead.id.in_(ligadas), pelo_site, _cnpj_do_dominio() != "")


# ── Filtros ──────────────────────────────────────────────────────────────────
def _base(db: Session, membro: Member) -> Consulta:
    return db.query(Lead).filter(visiveis(membro.user_id),
                                 Lead.status.notin_(HIDDEN_LEAD_STATUSES))


def _a_revisar():
    """A régua supôs o porte, ou a empresa ainda não tem tier."""
    return and_(Lead.tier_manual.is_(None), or_(
        Lead.tier.is_(None), Lead.tier_details["needs_review"].as_boolean().is_(True)))


def _igual_ou_vazio(coluna, valor: str):
    return func.coalesce(coluna, "") == ("" if valor == SEM_VALOR else valor)


def _tem_negocio_aberto(membro: Member):
    return select(Deal.id).where(Deal.lead_id == Lead.id, Deal.org_id == membro.org_id,
                                 Deal.status == "open").correlate(Lead).exists()


def _meia_noite(dia: date) -> datetime:
    return datetime.combine(dia, time(), TZ).astimezone(UTC)


def filtros_de_empresas(
    q: Texto = "",
    owner_id: Annotated[str, Query(max_length=36), AfterValidator(sem_nulo)] = "",
    stage: Annotated[str, Query(max_length=20)] = "",
    tier: Literal["", "1", "2", "3", "4", "none", "review"] = "",
    email_provider: Texto = "",
    hosting: Texto = "",
    open_deal: Optional[bool] = Query(None),
    has_cnpj: Optional[bool] = Query(None),
    no_contact: bool = Query(False, description="Só as que ainda não entraram na cadência"),
    created_from: Dia = None,
    created_to: Dia = None,
) -> dict:
    if stage and stage != "antigas" and stage not in PIPELINE_STAGES:
        raise HTTPException(status_code=422, detail="Situação inválida.")
    if created_from and created_to and created_from > created_to:
        raise HTTPException(status_code=422, detail="A data inicial precisa vir antes da final.")
    return dict(q=q.strip(), owner_id=owner_id, stage=stage, tier=tier, hosting=hosting,
                email_provider=email_provider, open_deal=open_deal, has_cnpj=has_cnpj,
                no_contact=no_contact, created_from=created_from, created_to=created_to)


def consulta_de_empresas(db: Session, membro: Member, f: dict) -> Consulta:
    consulta = _base(db, membro)
    if f["q"]:
        consulta = consulta.filter(or_(
            contem(Lead.company_name, f["q"]), contem(Lead.domain, f["q"]),
            Lead.id.in_(_ids_do_cnpj(db, membro, f["q"]))))
    if f["owner_id"]:
        consulta = consulta.filter(Lead.user_id == dono_do_filtro(membro, f["owner_id"]))
    if f["stage"]:
        consulta = consulta.filter(Lead.stage.in_(
            ESTAGIOS_ANTIGOS if f["stage"] == "antigas" else (f["stage"],)))
    if f["tier"] == "review":
        consulta = consulta.filter(_a_revisar())
    elif f["tier"]:
        consulta = consulta.filter(Lead.tier.is_(None) if f["tier"] == SEM_VALOR
                                   else Lead.tier == int(f["tier"]))
    for campo, coluna in (("email_provider", Lead.mx_provider),
                          ("hosting", Lead.hosting_provider)):
        if f[campo]:
            consulta = consulta.filter(_igual_ou_vazio(coluna, f[campo]))
    if f["open_deal"] is not None:
        tem = _tem_negocio_aberto(membro)
        consulta = consulta.filter(tem if f["open_deal"] else not_(tem))
    if f["has_cnpj"] is not None:
        tem = _tem_cnpj(db, membro)
        consulta = consulta.filter(tem if f["has_cnpj"] else not_(tem))
    if f["no_contact"]:
        consulta = consulta.filter(Lead.cadence.is_(None))
    if f["created_from"]:
        consulta = consulta.filter(Lead.created_at >= _meia_noite(f["created_from"]))
    if f["created_to"]:
        consulta = consulta.filter(
            Lead.created_at < _meia_noite(f["created_to"] + timedelta(days=1)))
    return consulta


# ── Ordem ────────────────────────────────────────────────────────────────────
def _ultimas_atividades(membro: Member):
    """Último contato já feito: na empresa ou em um negócio dela. Tarefa a fazer não conta."""
    empresa = func.coalesce(Activity.lead_id, Deal.lead_id)
    return (select(empresa.label("lead_id"),
                   func.max(func.coalesce(Activity.completed_at, Activity.created_at)).label("quando"))
            .outerjoin(Deal, and_(Deal.id == Activity.deal_id, Deal.org_id == membro.org_id))
            .where(or_(Activity.type == "note", Activity.completed_at.isnot(None),
                       Activity.outcome.isnot(None)))
            .group_by(empresa))


def _ordenar(consulta: Consulta, membro: Member, campo: str, descendente: bool) -> Consulta:
    if campo == "activity":
        ultimas = _ultimas_atividades(membro).where(func.coalesce(
            Activity.lead_id, Deal.lead_id).in_(
                select(Lead.id).where(visiveis(membro.user_id)))).subquery()
        consulta = consulta.outerjoin(ultimas, ultimas.c.lead_id == Lead.id)
        chave = ultimas.c.quando
    else:
        porte = Lead.employee_count
        chave = {
            "created": Lead.created_at,
            "name": func.lower(func.coalesce(Lead.company_name, Lead.domain)),
            "domain": func.lower(Lead.domain),
            "tier": Lead.tier,
            "stage": case({s: i for i, s in enumerate(PIPELINE_STAGES)}, value=Lead.stage),
            "employees": func.coalesce(cast(porte["exact"].as_string(), Numeric),
                                       cast(porte["min"].as_string(), Numeric)),
        }[campo]
    chave = chave.desc() if descendente else chave.asc()
    return consulta.order_by(chave.nullslast(), Lead.created_at.desc(), Lead.id.desc())


# ── Linhas ───────────────────────────────────────────────────────────────────
_COLUNAS = (
    Lead.id, Lead.user_id, Lead.org_id, Lead.company_name, Lead.domain, Lead.raw_input_domain,
    Lead.stage, Lead.status, Lead.tier, Lead.tier_manual, Lead.tier_reason, Lead.tier_details,
    Lead.mx_provider, Lead.hosting_provider, Lead.employee_count, Lead.phone, Lead.cadence,
    Lead.created_at,
)
_COLUNAS_DO_DECISOR = (
    DecisionMaker.id, DecisionMaker.lead_id, DecisionMaker.name, DecisionMaker.title_found,
    DecisionMaker.title_searched, DecisionMaker.phone, DecisionMaker.is_primary,
)


def _quem_decide(e: Lead, receita: dict) -> Optional[dict]:
    """A mesma escolha da ficha (quem_decide.da_ficha), com os dados já carregados."""
    pessoa = quem_decide.escolher(d for d in e.decision_makers if d.name)
    cargo = quem_decide._cargo(pessoa) if pessoa else None
    if pessoa is None or (not pessoa.is_primary and quem_decide.nivel(cargo) > 1):
        cadastro = receita.get(_dominio(e))
        for s in decision_makers_from_qsa(cadastro.cnpj_data) if cadastro else []:
            if s.get("name"):
                return {"name": s["name"], "title": s.get("title")}
    return {"name": pessoa.name, "title": cargo} if pessoa else None


def _linhas(db: Session, membro: Member, empresas: List[Lead]) -> List[dict]:
    if not empresas:
        return []
    ids = [e.id for e in empresas]
    marcar_em_lote(db, [(e, e.decision_makers) for e in empresas])
    receita = _linhas_da_receita(db, empresas)
    cnpjs = _cnpjs(db, empresas, receita)
    negocios = {lead_id: (total, abertos or 0, aberto) for lead_id, total, abertos, aberto in
                db.query(Deal.lead_id, func.count(Deal.id),
                         func.sum(case((Deal.status == "open", 1), else_=0)),
                         func.max(case((Deal.status == "open", Deal.id))))
                .filter(Deal.lead_id.in_(ids), Deal.org_id == membro.org_id)
                .group_by(Deal.lead_id)}
    ultimas = dict(db.execute(_ultimas_atividades(membro).where(
        or_(Activity.lead_id.in_(ids), Deal.lead_id.in_(ids)))).tuples().all())
    nomes = nomes_da_equipe(db, membro.org_id)
    saida = []
    for e in empresas:
        total, abertos, aberto = negocios.get(e.id, (0, 0, None))
        saida.append({
            "id": e.id, "name": e.company_name or e.domain or e.raw_input_domain,
            "domain": e.domain, "cnpj": cartoes.formatar(cnpjs[e.id]) if e.id in cnpjs else None,
            "owner": responsavel(nomes, e.user_id), "stage": e.stage, "status": e.status,
            "tier": e.tier, "tier_manual": e.tier_manual, "tier_reason": e.tier_reason,
            "tier_needs_review": not e.tier_manual and (
                e.tier is None or bool((e.tier_details or {}).get("needs_review"))),
            "email_provider": e.mx_provider, "hosting": e.hosting_provider,
            "employee_count": e.employee_count, "decision_maker": _quem_decide(e, receita),
            "deals": total, "open_deals": int(abertos), "open_deal_id": aberto,
            "last_activity_at": utc_na_saida(ultimas.get(e.id)),
            "created_at": utc_na_saida(e.created_at), "can_delete": pode_excluir(membro, e),
        })
    return saida


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("")
def listar(
    page: int = Query(1, ge=1, le=100_000),
    per_page: int = Query(50, ge=1, le=200),
    sort: Literal["created", "name", "domain", "tier", "stage", "employees", "activity"] = "created",
    dir: Literal["asc", "desc"] = "desc",
    filtros: dict = Depends(filtros_de_empresas),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    consulta = consulta_de_empresas(db, membro, filtros)
    total = consulta.count()
    empresas = (_ordenar(consulta, membro, sort, dir == "desc")
                .options(load_only(*_COLUNAS),
                         selectinload(Lead.decision_makers).load_only(*_COLUNAS_DO_DECISOR))
                .offset((page - 1) * per_page).limit(per_page).all())
    return {"companies": _linhas(db, membro, empresas), "total": total,
            "page": page, "per_page": per_page}


@router.get("/options")
def opcoes(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """O que dá para escolher em cada filtro, com a quantidade de empresas."""
    base = _base(db, membro)

    def contar(coluna, limite=100):
        qtd = func.count(Lead.id)
        return base.with_entities(coluna, qtd).group_by(coluna).order_by(
            qtd.desc(), coluna).limit(limite).all()

    def lista(coluna):
        juntos = Counter()
        for valor, n in contar(coluna):
            juntos[valor or SEM_VALOR] += n
        return [{"value": valor, "count": n} for valor, n in juntos.most_common()]

    nomes = nomes_da_equipe(db, membro.org_id)
    return {
        "total": base.count(),
        "stages": {s: n for s, n in contar(Lead.stage)},
        "tiers": {str(t) if t else SEM_VALOR: n for t, n in contar(Lead.tier)},
        "review": base.filter(_a_revisar()).count(),
        "no_contact": base.filter(Lead.cadence.is_(None)).count(),
        "email_providers": lista(Lead.mx_provider),
        "hostings": lista(Lead.hosting_provider),
        "owners": [{**responsavel(nomes, dono), "me": dono == membro.user_id, "count": n}
                   for dono, n in contar(Lead.user_id, 500)],
    }


@router.post("/export")
def exportar(
    body: Exportacao,
    filtros: dict = Depends(filtros_de_empresas),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """Planilha das empresas marcadas ou, sem marcar nenhuma, das que passam nos filtros."""
    consulta = (_base(db, membro).filter(Lead.id.in_(body.ids)) if body.ids
                else consulta_de_empresas(db, membro, filtros))
    empresas = (consulta.options(defer(Lead.dns_report), defer(Lead.mx_records),
                                 selectinload(Lead.decision_makers))
                .order_by(Lead.created_at.desc(), Lead.id.desc()).all())
    if not empresas:
        raise HTTPException(status_code=404, detail="Nenhuma empresa para exportar.")
    nome = f"empresas_{utcnow().astimezone(TZ):%Y%m%d}.xlsx"
    return Response(content=build_excel(empresas), media_type=XLSX_MIME,
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})
