"""Tela Empresas: lista, cadastro à mão, responsável, etiquetas, união e exportação."""
import io
import re
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import Response
from openpyxl import load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import Numeric, and_, case, cast, func, not_, or_, select, update
from sqlalchemy.orm import Query as Consulta, Session, defer, load_only, selectinload

from models.database import (
    HIDDEN_LEAD_STATUSES, Activity, Company, Deal, DecisionMaker, Lead, Member, Tag, get_db,
    lead_tags, utcnow,
)
from routers.deals import (
    OwnerChange, Usuario, dono_do_filtro, etiquetas_do_lote, membro_atual, nomes_da_equipe,
    novo_responsavel, responsavel, travar_organizacao, utc_na_saida,
)
from services import cnpj as cartoes, quem_decide, unir_empresas
from services._utils import normalize_domain
from services.activity_rules import PIPELINE_STAGES
from services.busca import contem
from services.cadastro_empresas import (
    EmpresaEditada, EmpresaNova, aplicar_dados, parecidas,
)
from services.cadence import TZ
from services.campos import campos_da_organizacao, texto_do_valor, validar_campos
from services.empresas import da_organizacao, dono, dono_de, nova_empresa, pode_excluir
from services.entrada import sem_nulo
from services.etiquetas import desligar, exigir_etiquetas, ligar, resumo
from services.exporter import _sanitize, build_excel
from services.filtros import aplicar_filtro, filtro_pedido
from services.notificacoes import avisar
from services.permissoes import (
    alcance, condicao, condicao_de_empresas, exigir, pode, pode_mexer, recusar,
)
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
Pessoa = Annotated[str, Query(max_length=36), AfterValidator(sem_nulo)]
Numero = Annotated[Optional[int], Query(ge=1, le=2 ** 31 - 1)]
LeadId = Annotated[int, Path(ge=1, le=2 ** 31 - 1)]
TagId = Annotated[int, Path(ge=1, le=2 ** 31 - 1)]


class Exportacao(BaseModel):
    #: Sem ids, exporta tudo o que passa nos filtros.
    ids: Optional[List[int]] = Field(None, min_length=1, max_length=1000)


class Lote(BaseModel):
    ids: List[int] = Field(min_length=1, max_length=1000)
    action: Literal["set_owner", "add_tags", "remove_tags"]
    tag_ids: List[int] = Field(default=[], max_length=20)
    owner_id: Optional[Usuario] = None


class Uniao(BaseModel):
    #: A que deixa de existir. A do endereço é a que fica.
    source_id: int = Field(ge=1, le=2 ** 31 - 1)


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


def _ids_do_cnpj(db: Session, membro: Member, termo: str, todas: bool = False) -> List[int]:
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
    candidatas = ((_da_equipe(db, membro) if todas else _base(db, membro))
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
def _da_equipe(db: Session, membro: Member) -> Consulta:
    """Todas as da organização, sem olhar o papel. Só para achar repetida."""
    return db.query(Lead).filter(da_organizacao(membro.user_id),
                                 Lead.status.notin_(HIDDEN_LEAD_STATUSES))


def _base(db: Session, membro: Member) -> Consulta:
    return db.query(Lead).filter(condicao_de_empresas(membro),
                                 Lead.status.notin_(HIDDEN_LEAD_STATUSES))


def _a_revisar():
    """A régua supôs o porte, ou a empresa ainda não tem tier."""
    return and_(Lead.tier_manual.is_(None), or_(
        Lead.tier.is_(None), Lead.tier_details["needs_review"].as_boolean().is_(True)))


def _igual_ou_vazio(coluna, valor: str):
    return func.coalesce(coluna, "") == ("" if valor == SEM_VALOR else valor)


def _negocios_visiveis(membro: Member):
    return and_(Deal.org_id == membro.org_id, condicao(membro, "deals.view", Deal.owner_id))


def _tem_negocio_aberto(membro: Member):
    return select(Deal.id).where(Deal.lead_id == Lead.id, _negocios_visiveis(membro),
                                 Deal.status == "open").correlate(Lead).exists()


def _meia_noite(dia: date) -> datetime:
    return datetime.combine(dia, time(), TZ).astimezone(UTC)


def filtros_de_empresas(
    q: Texto = "",
    owner_id: Pessoa = "",
    created_by: Pessoa = "",
    tag_id: Numero = None,
    stage: Annotated[str, Query(max_length=20)] = "",
    tier: Literal["", "1", "2", "3", "4", "none", "review"] = "",
    email_provider: Texto = "",
    hosting: Texto = "",
    open_deal: Optional[bool] = Query(None),
    has_cnpj: Optional[bool] = Query(None),
    no_contact: bool = Query(False, description="Só as que ainda não entraram na cadência"),
    created_from: Dia = None,
    created_to: Dia = None,
    filtro_json: Annotated[Optional[str], Query(alias="filter", max_length=12000)] = None,
    filter_id: Numero = None,
) -> dict:
    if stage and stage != "antigas" and stage not in PIPELINE_STAGES:
        raise HTTPException(status_code=422, detail="Situação inválida.")
    if created_from and created_to and created_from > created_to:
        raise HTTPException(status_code=422, detail="A data inicial precisa vir antes da final.")
    return dict(q=q.strip(), owner_id=owner_id, created_by=created_by, tag_id=tag_id,
                filter=filtro_json, filter_id=filter_id, warnings=[], stage=stage, tier=tier, hosting=hosting,
                email_provider=email_provider, open_deal=open_deal, has_cnpj=has_cnpj,
                no_contact=no_contact, created_from=created_from, created_to=created_to)


def consulta_de_empresas(db: Session, membro: Member, f: dict) -> Consulta:
    consulta = _base(db, membro)
    if f["q"]:
        consulta = consulta.filter(or_(
            contem(Lead.company_name, f["q"]), contem(Lead.domain, f["q"]),
            Lead.id.in_(_ids_do_cnpj(db, membro, f["q"]))))
    if f["owner_id"]:
        consulta = consulta.filter(dono() == dono_do_filtro(membro, f["owner_id"]))
    if f["created_by"]:
        consulta = consulta.filter(Lead.user_id == dono_do_filtro(membro, f["created_by"]))
    if f["tag_id"]:
        consulta = consulta.filter(Lead.tags.any(Tag.id == f["tag_id"]))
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
    avancado, f["warnings"] = filtro_pedido("company", f["filter"], f["filter_id"], membro, db)
    return aplicar_filtro(consulta, "company", avancado, membro, db)


# ── Ordem ────────────────────────────────────────────────────────────────────
def _ultimas_atividades(membro: Member):
    """Último contato já feito: na empresa ou em um negócio dela. Tarefa a fazer não conta."""
    empresa = func.coalesce(Activity.lead_id, Deal.lead_id)
    return (select(empresa.label("lead_id"),
                   func.max(func.coalesce(Activity.completed_at, Activity.created_at)).label("quando"))
            .outerjoin(Deal, and_(Deal.id == Activity.deal_id, _negocios_visiveis(membro)))
            .where(or_(Activity.type == "note", Activity.completed_at.isnot(None),
                       Activity.outcome.isnot(None)))
            .group_by(empresa))


def _ordenar(consulta: Consulta, membro: Member, campo: str, descendente: bool) -> Consulta:
    if campo == "activity":
        ultimas = _ultimas_atividades(membro).where(func.coalesce(
            Activity.lead_id, Deal.lead_id).in_(
                select(Lead.id).where(condicao_de_empresas(membro)))).subquery()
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
    Lead.id, Lead.user_id, Lead.owner_id, Lead.org_id, Lead.company_name, Lead.domain, Lead.raw_input_domain,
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
                .filter(Deal.lead_id.in_(ids), _negocios_visiveis(membro))
                .group_by(Deal.lead_id)}
    ultimas = dict(db.execute(_ultimas_atividades(membro).where(
        or_(Activity.lead_id.in_(ids), Deal.lead_id.in_(ids)))).tuples().all())
    nomes = nomes_da_equipe(db, membro.org_id)
    donos = alcance(db, membro, "companies", "edit")
    saida = []
    for e in empresas:
        total, abertos, aberto = negocios.get(e.id, (0, 0, None))
        saida.append({
            "id": e.id, "name": e.company_name or e.domain or e.raw_input_domain,
            "domain": e.domain, "cnpj": cartoes.formatar(cnpjs[e.id]) if e.id in cnpjs else None,
            "owner": responsavel(nomes, dono_de(e)),
            "created_by": responsavel(nomes, e.user_id)["name"],
            "tags": [resumo(t) for t in e.tags], "stage": e.stage, "status": e.status,
            "tier": e.tier, "tier_manual": e.tier_manual, "tier_reason": e.tier_reason,
            "tier_needs_review": not e.tier_manual and (
                e.tier is None or bool((e.tier_details or {}).get("needs_review"))),
            "email_provider": e.mx_provider, "hosting": e.hosting_provider,
            "employee_count": e.employee_count, "decision_maker": _quem_decide(e, receita),
            "deals": total, "open_deals": int(abertos), "open_deal_id": aberto,
            "last_activity_at": utc_na_saida(ultimas.get(e.id)),
            "created_at": utc_na_saida(e.created_at), "can_delete": pode_excluir(membro, e),
            "can_edit": donos is None or dono_de(e) in donos,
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
                .options(load_only(*_COLUNAS), selectinload(Lead.tags),
                         selectinload(Lead.decision_makers).load_only(*_COLUNAS_DO_DECISOR))
                .offset((page - 1) * per_page).limit(per_page).all())
    return {"companies": _linhas(db, membro, empresas), "total": total,
            "page": page, "per_page": per_page, "filter_warnings": filtros["warnings"]}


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

    def pessoas(coluna):
        return [{**responsavel(nomes, quem), "me": quem == membro.user_id, "count": n}
                for quem, n in contar(coluna, 500)]

    qtd = func.count(Lead.id)
    etiquetas = (base.join(lead_tags, lead_tags.c.lead_id == Lead.id)
                 .join(Tag, Tag.id == lead_tags.c.tag_id)
                 .with_entities(Tag.id, Tag.name, Tag.color, Tag.key, qtd)
                 .group_by(Tag.id, Tag.name, Tag.color, Tag.key).order_by(Tag.key).all())
    return {
        "total": base.count(),
        "stages": {s: n for s, n in contar(Lead.stage)},
        "tiers": {str(t) if t else SEM_VALOR: n for t, n in contar(Lead.tier)},
        "review": base.filter(_a_revisar()).count(),
        "no_contact": base.filter(Lead.cadence.is_(None)).count(),
        "email_providers": lista(Lead.mx_provider),
        "hostings": lista(Lead.hosting_provider),
        "owners": pessoas(dono()),
        "creators": pessoas(Lead.user_id),
        "tags": [{"id": i, "name": nome, "color": cor, "count": n}
                 for i, nome, cor, _, n in etiquetas],
        "can": {"create": pode(membro, "companies.create"),
                "edit": pode(membro, "companies.edit"),
                "export": pode(membro, "companies.export"),
                "merge": membro.role == "admin"},
    }


# ── Acesso a uma empresa ─────────────────────────────────────────────────────
def _para_editar(db: Session, membro: Member, lead_id: int) -> Lead:
    empresa = (db.query(Lead).filter(Lead.id == lead_id, condicao_de_empresas(membro))
               .populate_existing().with_for_update().first())
    if empresa is None:
        raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    if not pode_mexer(db, membro, "companies.edit", dono_de(empresa)):
        if not pode(membro, "companies.edit"):
            raise recusar("companies.edit")
        raise HTTPException(status_code=403,
                            detail="Só o responsável pode alterar esta empresa.")
    return empresa


# ── Cadastro e edição ────────────────────────────────────────────────────────
def _parecidas(db: Session, membro: Member, nome: Optional[str], site: Optional[str],
               cnpj: Optional[str], menos: Optional[int] = None) -> tuple[List[dict], bool]:
    """As que a pessoa pode ver, e se há alguma que ela não pode."""
    # O CNPJ é procurado na equipe toda, inclusive no que o papel da pessoa esconde.
    achadas = parecidas(db, membro, nome, site,
                        _ids_do_cnpj(db, membro, cnpj, todas=True) if cnpj else (), menos)
    vistas = {i for (i,) in db.query(Lead.id).filter(
        Lead.id.in_([e["id"] for e in achadas]), condicao_de_empresas(membro))} if achadas else ()
    return ([{k: v for k, v in e.items() if k != "owner_id"} for e in achadas
             if e["id"] in vistas], len(vistas) < len(achadas))


def _exigir_inedita(vistas: List[dict], escondida: bool) -> None:
    if vistas:
        raise HTTPException(status_code=409, detail={
            "message": "Já existe empresa parecida.",
            "duplicates": [{**e, "name": f"{e['name']} ({e['reason']})"} for e in vistas]})
    if escondida:
        raise HTTPException(status_code=409, detail=(
            "Já existe uma empresa parecida com outro responsável. Fale com um administrador."))


@router.get("/duplicates")
def repetidas(
    name: Texto = "",
    site: Texto = "",
    cnpj: Annotated[str, Query(max_length=30), AfterValidator(sem_nulo)] = "",
    except_id: Numero = None,
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """Aviso enquanto a pessoa digita. O que ainda está incompleto não conta."""
    dominio = normalize_domain(site) or None
    vistas, escondida = _parecidas(db, membro, name, dominio, cartoes.validar(cnpj), except_id)
    return {"duplicates": vistas, "hidden": escondida}


@router.post("", status_code=201)
def criar(body: EmpresaNova, db: Session = Depends(get_db),
          membro: Member = Depends(exigir("companies.create"))):
    # A trava faz dois cliques seguidos não criarem duas empresas iguais.
    travar_organizacao(db, membro)
    if not body.allow_duplicate:
        _exigir_inedita(*_parecidas(db, membro, body.name, body.site, body.cnpj))
    empresa = nova_empresa(membro.user_id, body.name, body.site)
    empresa.custom = validar_campos(db, membro.org_id, "company", body.custom)
    db.add(empresa)
    db.flush()
    aplicar_dados(db, empresa, body.model_dump(include={"phone", "city", "sector", "cnpj"}))
    db.commit()
    return {"id": empresa.id, "name": empresa.company_name}


@router.patch("/{lead_id}")
def editar(lead_id: LeadId, body: EmpresaEditada, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    """Só o que veio no corpo muda."""
    travar_organizacao(db, membro)
    empresa = _para_editar(db, membro, lead_id)
    dados = body.model_dump(exclude_unset=True, exclude={"allow_duplicate", "custom"})
    site = dados.get("site") if dados.get("site") != empresa.domain else None
    cnpj = dados.get("cnpj")
    if cnpj == cartoes.cnpj_da_ficha(db, empresa)[0]:
        cnpj = None
    if (site or cnpj) and not body.allow_duplicate:
        # Nome parecido só importa ao criar: aqui a empresa já existe.
        _exigir_inedita(*_parecidas(db, membro, None, site, cnpj, empresa.id))
    if body.custom is not None:
        empresa.custom = validar_campos(db, membro.org_id, "company", body.custom,
                                        empresa.custom or {})
    aplicar_dados(db, empresa, dados)
    db.commit()
    return {"id": empresa.id, "name": empresa.company_name}


# ── Responsável e etiquetas ──────────────────────────────────────────────────
def _trocar_responsavel(db: Session, membro: Member, empresas: List[Lead], novo: Member) -> int:
    mudam = [e for e in empresas if dono_de(e) != novo.user_id]
    ids = [e.id for e in mudam]
    if ids:
        # As tarefas em aberto do responsável anterior vão junto. As de outros colegas ficam.
        anterior = (select(dono()).where(Lead.id == Activity.lead_id)
                    .correlate(Activity.__table__).scalar_subquery())
        db.execute(update(Activity).where(
            Activity.lead_id.in_(ids), Activity.deal_id.is_(None), Activity.type != "note",
            Activity.completed_at.is_(None), Activity.user_id == anterior,
        ).values(user_id=novo.user_id).execution_options(synchronize_session=False))
    for empresa in empresas:
        empresa.owner_id = novo.user_id
    if mudam and novo.user_id != membro.user_id:
        unica = len(mudam) == 1
        nome = mudam[0].company_name or mudam[0].domain or "sem nome"
        avisar(db, membro.org_id, novo.user_id, "company_assigned",
               f"Você recebeu a empresa {nome}" if unica
               else f"Você recebeu {len(mudam)} empresas",
               f"lead-{mudam[0].id}" if unica else "empresas")
    return len(mudam)


@router.patch("/{lead_id}/owner")
def trocar_responsavel(lead_id: LeadId, body: OwnerChange, db: Session = Depends(get_db),
                       membro: Member = Depends(membro_atual)):
    empresa = _para_editar(db, membro, lead_id)
    novo = novo_responsavel(db, membro, body.owner_id)
    _trocar_responsavel(db, membro, [empresa], novo)
    db.commit()
    return {"id": empresa.id,
            "owner": responsavel(nomes_da_equipe(db, membro.org_id), empresa.owner_id)}


@router.put("/{lead_id}/tags/{tag_id}")
def por_etiqueta(lead_id: LeadId, tag_id: TagId, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    empresa = _para_editar(db, membro, lead_id)
    ligar(db, lead_tags, [empresa.id], exigir_etiquetas(db, membro.org_id, [tag_id]))
    db.commit()
    return {"id": lead_id, "tags": [resumo(t) for t in empresa.tags]}


@router.delete("/{lead_id}/tags/{tag_id}")
def tirar_etiqueta(lead_id: LeadId, tag_id: TagId, db: Session = Depends(get_db),
                   membro: Member = Depends(membro_atual)):
    empresa = _para_editar(db, membro, lead_id)
    desligar(db, lead_tags, [empresa.id], exigir_etiquetas(db, membro.org_id, [tag_id]))
    db.commit()
    return {"id": lead_id, "tags": [resumo(t) for t in empresa.tags]}


@router.post("/bulk")
def em_massa(body: Lote, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    """Uma ação para várias. As que não existem ou a pessoa não pode alterar são puladas."""
    if not pode(membro, "companies.edit"):
        raise recusar("companies.edit")
    pedidas = set(body.ids)
    empresas = (db.query(Lead).filter(Lead.id.in_(pedidas), condicao_de_empresas(membro),
                                      condicao_de_empresas(membro, "edit"))
                .options(load_only(Lead.id, Lead.user_id, Lead.owner_id, Lead.company_name,
                                   Lead.domain))
                .order_by(Lead.id).populate_existing().with_for_update().all())
    ids = [e.id for e in empresas]
    if body.action == "set_owner":
        _trocar_responsavel(db, membro, empresas, novo_responsavel(db, membro, body.owner_id))
    else:
        etiquetas = etiquetas_do_lote(db, membro, body.tag_ids)
        if ids:
            (ligar if body.action == "add_tags" else desligar)(db, lead_tags, ids, etiquetas)
    db.commit()
    return {"done": len(ids), "skipped": len(pedidas) - len(ids)}


# ── Unir repetidas ───────────────────────────────────────────────────────────
def _so_admin(membro: Member) -> None:
    if membro.role != "admin":
        raise HTTPException(status_code=403, detail="Só um administrador pode unir empresas.")


def _identidade(e: Lead) -> dict:
    return {"id": e.id, "name": e.company_name or e.domain or e.raw_input_domain,
            "domain": e.domain}


@router.get("/{lead_id}/merge/{source_id}")
def previa_da_uniao(lead_id: LeadId, source_id: LeadId, db: Session = Depends(get_db),
                    membro: Member = Depends(membro_atual)):
    """O que passa de `source_id` para `lead_id`. Não muda nada."""
    _so_admin(membro)
    fica, sai = unir_empresas.duas(db, membro, lead_id, source_id)
    return {"keep": _identidade(fica), "remove": _identidade(sai),
            "moves": unir_empresas.contar(db, sai),
            "warnings": unir_empresas.avisos(db, fica, sai)}


@router.post("/{lead_id}/merge")
def unir(lead_id: LeadId, body: Uniao, db: Session = Depends(get_db),
         membro: Member = Depends(membro_atual)):
    """Uma transação só: ou tudo muda de lugar, ou nada muda."""
    _so_admin(membro)
    travar_organizacao(db, membro)
    _so_admin(membro)
    fica, sai = unir_empresas.duas(db, membro, lead_id, body.source_id, travar=True)
    outra = _identidade(sai)
    movido = unir_empresas.unir(db, fica, sai)
    agora = utcnow()
    db.add(Activity(
        lead_id=lead_id, user_id=membro.user_id, type="note", completed_at=agora, created_at=agora,
        notes=f"A empresa {outra['name']} foi unida a esta."
              + (f" Vieram: {', '.join(m['label'] for m in movido)}." if movido else "")))
    db.commit()
    return {"id": lead_id, "removed_id": outra["id"], "moves": movido}


# ── Exportação ───────────────────────────────────────────────────────────────
def _com_colunas_da_equipe(db: Session, membro: Member, empresas: List[Lead]) -> bytes:
    """A planilha de sempre com responsável, etiquetas e campos personalizados no fim."""
    nomes = nomes_da_equipe(db, membro.org_id)
    campos = campos_da_organizacao(db, membro.org_id, "company", so_ativos=True)
    livro = load_workbook(io.BytesIO(build_excel(empresas)))
    folha = livro.active
    primeira, modelo = folha.max_column + 1, folha.cell(row=1, column=1)
    titulos = ["Responsável", "Etiquetas", *(c.label for c in campos)]
    for linha, e in enumerate([None, *empresas], start=1):
        valores = titulos if e is None else [
            responsavel(nomes, dono_de(e))["name"], ", ".join(t.name for t in e.tags),
            *(texto_do_valor(c, (e.custom or {}).get(str(c.id))) for c in campos)]
        for coluna, valor in enumerate(valores, start=primeira):
            valor = _sanitize(ILLEGAL_CHARACTERS_RE.sub("", valor))
            celula = folha.cell(row=linha, column=coluna, value=valor)
            celula._style = (modelo if e is None else folha.cell(row=linha, column=1))._style
    for coluna in range(primeira, primeira + len(titulos)):
        folha.column_dimensions[get_column_letter(coluna)].width = 25
    saida = io.BytesIO()
    livro.save(saida)
    return saida.getvalue()


@router.post("/export")
def exportar(
    body: Exportacao,
    filtros: dict = Depends(filtros_de_empresas),
    db: Session = Depends(get_db),
    membro: Member = Depends(exigir("companies.export")),
):
    """Planilha das empresas marcadas ou, sem marcar nenhuma, das que passam nos filtros."""
    consulta = (_base(db, membro).filter(Lead.id.in_(body.ids)) if body.ids
                else consulta_de_empresas(db, membro, filtros))
    empresas = (consulta.options(defer(Lead.dns_report), defer(Lead.mx_records),
                                 selectinload(Lead.decision_makers), selectinload(Lead.tags))
                .order_by(Lead.created_at.desc(), Lead.id.desc()).all())
    if not empresas:
        raise HTTPException(status_code=404, detail="Nenhuma empresa para exportar.")
    nome = f"empresas_{utcnow().astimezone(TZ):%Y%m%d}.xlsx"
    return Response(content=_com_colunas_da_equipe(db, membro, empresas), media_type=XLSX_MIME,
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})
