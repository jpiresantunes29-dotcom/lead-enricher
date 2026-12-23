"""Encontrar clientes: busca na base de empresas do Brasil, ficha, salvar no CRM e listas."""
import io
import re
from collections import defaultdict
from datetime import date
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, load_only

from middleware.limites import limiter
from models.database import (
    Company, CompanyList, CompanyListItem, Deal, DecisionMaker, Lead, Member, get_db,
)
from routers.companies import (
    XLSX_MIME, _base, _cnpj_do_dominio, _cnpjs, _da_equipe, _dominio, _linhas_da_receita,
)
from routers.deals import membro_atual, travar_organizacao, utc_na_saida
from services import base_empresas as base, cnpj as cartoes
from services.consulta_crm import dominio_de, nome_de
from services.empresas import nova_empresa
from services.entrada import sem_nulo, texto
from services.exporter import _sanitize
from services.people import optout
from services.permissoes import condicao, exigir
from services.providers.cnpj_receita import decision_makers_from_qsa, normalizar_cnpj

MAX_POR_VEZ = 100
MAX_NA_PLANILHA = 5_000
MAX_NA_LISTA = 2_000
MAX_LISTAS = 200
POR_PAGINA = (25, 50, 100)


class _Rota(APIRoute):
    """Base desligada, fora do ar ou lenta vira resposta clara em qualquer rota daqui."""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def tratar(request: Request):
            try:
                return await original(request)
            except base.BaseIndisponivel as erro:
                return JSONResponse({"available": False, "detail": str(erro)}, status_code=503)
            except base.BaseDemorou as erro:
                return JSONResponse({"available": True, "detail": str(erro)}, status_code=504)
        return tratar


router = APIRouter(prefix="/api/prospect", tags=["prospect"], route_class=_Rota)


# ── Entrada ──────────────────────────────────────────────────────────────────
def _uf(valor: str) -> str:
    valor = valor.strip().upper()
    if valor and valor not in base.ESTADOS:
        raise ValueError("estado inválido")
    return valor


def _uf_obrigatoria(valor: str) -> str:
    if not (valor := _uf(valor)):
        raise ValueError("escolha um estado")
    return valor


def _cnpj(valor: str) -> str:
    if (cnpj := cartoes.validar(valor)) is None:
        raise ValueError("CNPJ inválido")
    return cnpj


def _codigos(valor: str) -> str:
    codigos = [re.sub(r"[.\-/\s]", "", c) for c in valor.split(",") if c.strip()]
    if len(codigos) > 50 or not all(re.fullmatch(r"[0-9]{2,7}", c) for c in codigos):
        raise ValueError("atividade inválida")
    return ",".join(codigos)


def _tamanhos(valor: str) -> str:
    if any(t not in ("01", "03", "05") for t in valor.split(",") if t):
        raise ValueError("tamanho inválido")
    return valor


def _por_pagina(valor: int) -> int:
    if valor not in POR_PAGINA:
        raise ValueError("use 25, 50 ou 100 por página")
    return valor


Uf = Annotated[str, Query(max_length=2), AfterValidator(_uf)]
UfDoCaminho = Annotated[str, Path(max_length=2), AfterValidator(_uf_obrigatoria)]
CnpjDoCaminho = Annotated[str, Path(max_length=30), AfterValidator(_cnpj)]
Texto = Annotated[str, Query(max_length=120), AfterValidator(sem_nulo)]
Dia = Annotated[Optional[date], Query(ge=date(1800, 1, 1), le=date(2200, 12, 31))]
Reais = Annotated[Optional[float], Query(ge=0, le=1e15, allow_inf_nan=False)]
SimNao = Literal["", "yes", "no"]
ListId = Annotated[int, Path(ge=1, le=2 ** 31 - 1)]


class Chave(BaseModel):
    uf: Annotated[str, Field(max_length=2), AfterValidator(_uf_obrigatoria)]
    cnpj: Annotated[str, Field(max_length=30), AfterValidator(_cnpj)]


class Escolhidas(BaseModel):
    companies: List[Chave] = Field(min_length=1, max_length=MAX_POR_VEZ)


class Exportacao(BaseModel):
    #: Sem elas, exporta o que passa nos filtros.
    companies: List[Chave] = Field(min_length=1, max_length=MAX_NA_PLANILHA)


class ListaNova(BaseModel):
    name: Annotated[str, Field(max_length=80), AfterValidator(texto)]


class Busca(BaseModel):
    uf: str
    sort: str
    filtros: dict


def busca_pedida(
    uf: Uf = "",
    city: Texto = "",
    district: Texto = "",
    activity: Annotated[str, Query(max_length=600), AfterValidator(_codigos)] = "",
    secondary: bool = False,
    size: Annotated[str, Query(max_length=20), AfterValidator(_tamanhos)] = "",
    opened_from: Dia = None,
    opened_to: Dia = None,
    capital_min: Reais = None,
    capital_max: Reais = None,
    mei: SimNao = "",
    simples: SimNao = "",
    only_headquarters: bool = False,
    with_phone: bool = False,
    with_email: bool = False,
    q: Texto = "",
    sort: Literal["", "name", "opened", "capital"] = "",
) -> Busca:
    if opened_from and opened_to and opened_from > opened_to:
        raise HTTPException(status_code=422, detail="A data inicial precisa vir antes da final.")
    if capital_min is not None and capital_max is not None and capital_min > capital_max:
        raise HTTPException(status_code=422, detail="O capital inicial é maior que o final.")
    return Busca(uf=uf, sort=sort, filtros=dict(
        city=city, district=district, activity=[c for c in activity.split(",") if c],
        secondary=secondary, size=[t for t in size.split(",") if t], opened_from=opened_from,
        opened_to=opened_to, capital_min=capital_min, capital_max=capital_max, mei=mei,
        simples=simples, only_headquarters=only_headquarters, with_phone=with_phone,
        with_email=with_email, q=q))


def _exigir_uf(uf: str) -> None:
    if not uf:
        raise HTTPException(status_code=422, detail="Escolha um estado.")


# ── Pedido de remoção (LGPD) ─────────────────────────────────────────────────
def _pares(e: dict) -> dict:
    """{campo: formas em que o valor pode ter sido bloqueado}."""
    pares = {"email": [("email", e["email"])] if e["email"] else []}
    for campo in ("phone", "phone2"):
        d = re.sub(r"\D", "", e[campo] or "")
        numeros = [d] if d else []
        # O cadastro da Receita tem celular antigo, de antes do nono dígito.
        if len(d) == 10 and d[2] in "6789":
            numeros.append(f"{d[:2]}9{d[2:]}")
        elif len(d) == 11:
            numeros.append(d[:2] + d[3:])
        pares[campo] = [("phone", f"+55{n}") for n in numeros]
    return pares


def _sem_bloqueados(db: Session, itens: List[dict]) -> List[dict]:
    """Apaga da resposta o telefone e o e-mail de quem pediu para sair."""
    for i in range(0, len(itens), 500):
        parte = [(e, _pares(e)) for e in itens[i:i + 500]]
        bloqueados = optout.blocked_hashes(
            db, [par for _, pares in parte for lista in pares.values() for par in lista])
        if bloqueados:
            for e, pares in parte:
                for campo, lista in pares.items():
                    if any(optout.hash_value(*par) in bloqueados for par in lista):
                        e[campo] = None
    return itens


# ── Já está no CRM? ──────────────────────────────────────────────────────────
def _site(e: dict) -> Optional[str]:
    """
    O site pelo e-mail do cadastro, só quando parece com o nome da empresa: na
    Receita, muito e-mail é do contador e juntaria clientes diferentes dele.
    """
    dominio = dominio_de((e["email"] or "").rpartition("@")[2])
    rotulo = re.sub(r"[^a-z0-9]", "", dominio.split(".")[0])
    if len(rotulo) < 4:
        return None
    nomes = [nome_de(n).replace(" ", "") for n in (e["trade_name"], e["name"]) if n]
    return dominio if any(n.startswith(rotulo) or (len(n) >= 4 and rotulo.startswith(n))
                          for n in nomes) else None


def _no_crm(db: Session, membro: Member, itens: List[dict], todas: bool = False) -> dict:
    """
    {cnpj: id da empresa no CRM}, por CNPJ e, na falta dele, pelo site.
    `todas`: sem olhar o papel da pessoa, para não gravar repetida.
    """
    if not itens:
        return {}
    cnpjs = [e["cnpj"] for e in itens]
    sites = {e["cnpj"]: _site(e) for e in itens}
    ids, dominios = [], set(filter(None, sites.values()))
    for (dominio,) in db.query(Company.domain).filter(Company.cnpj.in_(cnpjs)):
        if m := re.match(r"v(\d+)-\d+\.cnpj\.invalid$", dominio):
            ids.append(int(m[1]))
        elif not dominio.endswith(cartoes.SUFIXO):
            dominios.add(dominio)
    condicoes = [Lead.id.in_(ids), func.lower(Lead.domain).in_(dominios)]
    if todas:
        condicoes.append(_cnpj_do_dominio().in_(cnpjs))
    candidatas = ((_da_equipe if todas else _base)(db, membro).filter(or_(*condicoes))
                  .options(load_only(Lead.id, Lead.domain, Lead.raw_input_domain, Lead.created_at))
                  .order_by(Lead.id).all())
    if not candidatas:
        return {}
    ligados = _cnpjs(db, candidatas, _linhas_da_receita(db, candidatas))
    por_cnpj, por_site = {}, {}
    for e in candidatas:
        por_cnpj.setdefault(ligados.get(e.id), e.id)
        por_site.setdefault(_dominio(e), e.id)
    achadas = {c: por_cnpj.get(c) or por_site.get(sites[c] or None) for c in cnpjs}
    return {c: i for c, i in achadas.items() if i}


def _para_tela(db: Session, membro: Member, itens: List[dict]) -> List[dict]:
    achadas = _no_crm(db, membro, itens)
    negocios = {n.lead_id: {"id": n.id, "title": n.title} for n in
                db.query(Deal.id, Deal.title, Deal.lead_id)
                .filter(Deal.org_id == membro.org_id, Deal.status == "open",
                        Deal.lead_id.in_(set(achadas.values())),
                        condicao(membro, "deals.view", Deal.owner_id))
                .order_by(Deal.id)} if achadas else {}
    for e in _sem_bloqueados(db, itens):
        lead_id = achadas.get(e["cnpj"])
        e["in_crm"] = {"lead_id": lead_id, "deal": negocios.get(lead_id)} if lead_id else None
    return itens


def _da_base(chaves: List[Chave]) -> List[dict]:
    """As linhas pedidas, na ordem do pedido. CNPJ que não está na base fica de fora."""
    por_uf = defaultdict(set)
    for c in chaves:
        por_uf[c.uf].add(c.cnpj)
    linhas = {}
    for uf, cnpjs in por_uf.items():
        linhas.update(base.por_cnpj(uf, cnpjs))
    return [linhas[c] for c in dict.fromkeys(c.cnpj for c in chaves) if c in linhas]


# ── Busca ────────────────────────────────────────────────────────────────────
@router.get("/status")
@limiter.limit("60/minute")
def status(request: Request, membro: Member = Depends(membro_atual)):
    return base.situacao(para_admin=membro.role == "admin")


@router.get("/options")
@limiter.limit("60/minute")
def opcoes(request: Request, uf: Uf = "", city: Texto = "", _: Member = Depends(membro_atual)):
    onde, cidade = base.endereco() if uf else "", base.sem_acento(city)
    return {"states": [{"uf": u, "name": n} for u, n in base.ESTADOS.items()],
            "cities": base.cidades(onde, uf) if uf else [],
            "districts": base.bairros(onde, uf, cidade) if uf and cidade else []}


@router.get("/activities")
@limiter.limit("120/minute")
def atividades(request: Request, q: Texto = "", _: Member = Depends(membro_atual)):
    return base.atividades(q)


@router.get("/companies")
@limiter.limit("40/minute")
def buscar(
    request: Request,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    per_page: Annotated[int, Query(), AfterValidator(_por_pagina)] = 50,
    busca: Busca = Depends(busca_pedida),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    _exigir_uf(busca.uf)
    if page * per_page > base.ALCANCE:
        raise HTTPException(status_code=422, detail=(
            "Dá para ver as primeiras 10.000 empresas. Use mais filtros para chegar às outras."))
    db.commit()   # devolve a conexão do banco enquanto a base responde
    total = base.contar(busca.uf, busca.filtros)
    linhas = (base.buscar(busca.uf, busca.filtros, busca.sort, per_page, (page - 1) * per_page)
              if total else [])
    return {"items": _para_tela(db, membro, [base.item(l) for l in linhas]), "total": total,
            "page": page, "pages": min(-(-total // per_page), base.ALCANCE // per_page)}


@router.get("/companies/{uf}/{cnpj}")
@limiter.limit("60/minute")
def ver(request: Request, uf: UfDoCaminho, cnpj: CnpjDoCaminho, city: Texto = "",
        db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """`city` só acelera: pula os pedaços do arquivo que são de outras cidades."""
    db.commit()
    linha = base.por_cnpj(uf, [cnpj], city).get(cnpj)
    if linha is None:
        raise HTTPException(status_code=404, detail="Empresa não encontrada na base.")
    quadro = base.socios(uf, [linha["raiz"]]).get(linha["raiz"], [])
    return _para_tela(db, membro, [base.ficha(linha, quadro)])[0]


# ── Salvar no CRM ────────────────────────────────────────────────────────────
def _nova(membro: Member, e: dict, quadro: List[dict]) -> Lead:
    lead = nova_empresa(membro.user_id, (e["trade_name"] or e["name"] or e["cnpj"])[:255], _site(e))
    lead.location = f"{(e['city'] or '').title()}, {e['uf']}".strip(", ")[:255]
    lead.sector = ((e["activity"] or {}).get("name") or "")[:255] or None
    lead.phone = cartoes._telefone(e["phone"] or e["phone2"])
    lead.corporate_email = (e["email"] or "")[:255] or None
    # Quem decide: os sócios do cadastro público, com a mesma regra da ficha.
    lead.decision_makers = [
        DecisionMaker(name=s["name"][:255], title_found=s["title"], title_searched=s["title"],
                      snippet="Sócio no cadastro público da Receita Federal.",
                      match_confidence="high", source="free")
        for s in decision_makers_from_qsa({"qsa": [
            {"nome": s["nome"], "qualificacao": s["qualificacao"],
             "pessoa_fisica": {"1": False, "2": True}.get(s["tipo"])} for s in quadro]})]
    return lead


@router.post("/save")
@limiter.limit("20/minute")
def salvar(request: Request, body: Escolhidas, db: Session = Depends(get_db),
           membro: Member = Depends(exigir("companies.create"))):
    db.commit()
    linhas = _da_base(body.companies)
    raizes = defaultdict(set)
    for l in linhas:
        raizes[l["uf"]].add(l["raiz"])
    quadros = {uf: base.socios(uf, r) for uf, r in raizes.items()}
    itens = [base.item(l) for l in linhas]

    # A trava faz dois cliques seguidos não criarem duas empresas iguais.
    travar_organizacao(db, membro)
    _sem_bloqueados(db, itens)
    ja_tem = _no_crm(db, membro, itens, todas=True)
    novas, por_site, repetidas = {}, {}, {}
    for l, e in zip(linhas, itens):
        if e["cnpj"] in ja_tem:
            continue
        site = _site(e)
        if site in por_site:       # matriz e filial escolhidas juntas
            repetidas[e["cnpj"]] = por_site[site]
            continue
        lead = _nova(membro, e, quadros[l["uf"]].get(l["raiz"], []))
        novas[e["cnpj"]] = lead
        if site:
            por_site[site] = lead
    db.add_all(novas.values())
    db.flush()
    criadas = {c: lead.id for c, lead in novas.items()}
    numero = {i: c for c, i in criadas.items()}
    db.add_all(Company(domain=cartoes._chave_vinculo(gravada), cnpj=numero[gravada.id])
               for gravada in db.query(Lead.id, Lead.created_at).filter(Lead.id.in_(numero)))
    ja_tem.update({c: lead.id for c, lead in repetidas.items()})
    visiveis = {i for (i,) in _base(db, membro).with_entities(Lead.id)
                .filter(Lead.id.in_(set(ja_tem.values())))}
    db.commit()
    achadas = {l["cnpj"] for l in linhas}
    return {
        "created": [{"cnpj": c, "lead_id": i} for c, i in criadas.items()],
        # Sem o número quando a empresa é de um colega que a pessoa não enxerga.
        "existing": [{"cnpj": c, "lead_id": i if i in visiveis else None}
                     for c, i in ja_tem.items()],
        "missing": sorted({c.cnpj for c in body.companies} - achadas),
    }


# ── Planilha ─────────────────────────────────────────────────────────────────
_TAMANHOS = {"01": "Microempresa", "03": "Pequena empresa", "05": "Média ou grande"}
_COLUNAS = (
    ("CNPJ", 20, lambda e: cartoes.formatar(e["cnpj"])),
    ("Razão social", 42, lambda e: e["name"]),
    ("Nome fantasia", 32, lambda e: e["trade_name"]),
    ("Atividade", 48, lambda e: (e["activity"] or {}).get("name")),
    ("Cidade", 24, lambda e: (e["city"] or "").title()),
    ("Bairro", 24, lambda e: (e["district"] or "").title()),
    ("UF", 6, lambda e: e["uf"]),
    ("Tamanho", 18, lambda e: _TAMANHOS.get(e["size"])),
    ("Abertura", 12, lambda e: date.fromisoformat(e["opened"]) if e["opened"] else None),
    ("Capital social", 16, lambda e: e["capital"]),
    ("MEI", 6, lambda e: "Sim" if e["mei"] else "Não"),
    ("Simples", 9, lambda e: "Sim" if e["simples"] else "Não"),
    ("Telefone", 18, lambda e: cartoes._telefone(e["phone"])),
    ("Telefone 2", 18, lambda e: cartoes._telefone(e["phone2"])),
    ("E-mail", 34, lambda e: e["email"]),
)


def _planilha(itens: List[dict], total: int) -> bytes:
    livro = Workbook(write_only=True)
    aba = livro.create_sheet(
        "Empresas" if total <= len(itens) else
        f"{len(itens):,} de {total:,} empresas".replace(",", "."))
    aba.freeze_panes = "A2"
    cabecalho = []
    for i, (titulo, largura, _) in enumerate(_COLUNAS, start=1):
        aba.column_dimensions[get_column_letter(i)].width = largura
        celula = WriteOnlyCell(aba, value=titulo)
        celula.font = Font(bold=True)
        cabecalho.append(celula)
    aba.append(cabecalho)
    for e in itens:
        valores = [valor(e) for *_, valor in _COLUNAS]
        aba.append([_sanitize(ILLEGAL_CHARACTERS_RE.sub("", v)) if isinstance(v, str) else v
                    for v in valores])
    arquivo = io.BytesIO()
    livro.save(arquivo)
    return arquivo.getvalue()


@router.post("/export")
@limiter.limit("5/minute")
def exportar(request: Request, body: Optional[Exportacao] = None,
             busca: Busca = Depends(busca_pedida), db: Session = Depends(get_db),
             membro: Member = Depends(exigir("companies.export"))):
    """As empresas marcadas ou, sem marcar nenhuma, as primeiras que passam nos filtros."""
    if body is None:
        _exigir_uf(busca.uf)
    db.commit()
    if body:
        linhas = _da_base(body.companies)
        total = len(linhas)
    else:
        linhas = base.buscar(busca.uf, busca.filtros, busca.sort, MAX_NA_PLANILHA)
        total = (len(linhas) if len(linhas) < MAX_NA_PLANILHA
                 else base.contar(busca.uf, busca.filtros))
    if not linhas:
        raise HTTPException(status_code=404, detail="Nenhuma empresa para exportar.")
    itens = _sem_bloqueados(db, [base.item(l) for l in linhas])
    return Response(content=_planilha(itens, total), media_type=XLSX_MIME, headers={
        "Content-Disposition": 'attachment; filename="empresas-encontradas.xlsx"',
        "X-Total-Count": str(total)})


# ── Listas ───────────────────────────────────────────────────────────────────
def _lista(db: Session, membro: Member, list_id: int) -> CompanyList:
    lista = db.query(CompanyList).filter(CompanyList.id == list_id,
                                         CompanyList.org_id == membro.org_id).first()
    if lista is None:
        raise HTTPException(status_code=404, detail="Lista não encontrada.")
    return lista


def _resumo(membro: Member, lista: CompanyList, quantas: int) -> dict:
    return {"id": lista.id, "name": lista.name, "count": quantas,
            "created_at": utc_na_saida(lista.created_at),
            "can_delete": membro.role == "admin" or lista.user_id == membro.user_id}


@router.get("/lists")
@limiter.limit("60/minute")
def listas(request: Request, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    achadas = (db.query(CompanyList, func.count(CompanyListItem.id))
               .outerjoin(CompanyListItem, CompanyListItem.list_id == CompanyList.id)
               .filter(CompanyList.org_id == membro.org_id)
               .group_by(CompanyList.id).order_by(CompanyList.id.desc()).all())
    return [_resumo(membro, lista, quantas) for lista, quantas in achadas]


@router.post("/lists", status_code=201)
@limiter.limit("20/minute")
def criar_lista(request: Request, body: ListaNova, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    if db.query(CompanyList).filter(CompanyList.org_id == membro.org_id).count() >= MAX_LISTAS:
        raise HTTPException(status_code=409, detail=(
            f"A equipe já tem {MAX_LISTAS} listas. Exclua uma para criar outra."))
    lista = CompanyList(org_id=membro.org_id, user_id=membro.user_id, name=body.name)
    db.add(lista)
    db.commit()
    return _resumo(membro, lista, 0)


@router.get("/lists/{list_id}")
@limiter.limit("60/minute")
def ver_lista(request: Request, list_id: ListId, db: Session = Depends(get_db),
              membro: Member = Depends(membro_atual)):
    """Usa a cópia guardada na lista: abre mesmo com a base fora do ar."""
    lista = _lista(db, membro, list_id)
    itens = [dict(dados) for (dados,) in db.query(CompanyListItem.data)
             .filter(CompanyListItem.list_id == lista.id).order_by(CompanyListItem.id)]
    return {**_resumo(membro, lista, len(itens)), "total": len(itens),
            "items": _para_tela(db, membro, itens)}


@router.delete("/lists/{list_id}", status_code=204)
@limiter.limit("20/minute")
def excluir_lista(request: Request, list_id: ListId, db: Session = Depends(get_db),
                  membro: Member = Depends(membro_atual)):
    lista = _lista(db, membro, list_id)
    if membro.role != "admin" and lista.user_id != membro.user_id:
        raise HTTPException(status_code=403,
                            detail="Só quem criou a lista ou um administrador pode excluí-la.")
    # O SQLite não aplica a cascata.
    db.query(CompanyListItem).filter(CompanyListItem.list_id == lista.id).delete(
        synchronize_session=False)
    db.delete(lista)
    db.commit()


@router.post("/lists/{list_id}/items")
@limiter.limit("40/minute")
def por_na_lista(request: Request, list_id: ListId, body: Escolhidas,
                 db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    _lista(db, membro, list_id)
    db.commit()
    itens = [base.item(l) for l in _da_base(body.companies)]
    travar_organizacao(db, membro)
    lista = _lista(db, membro, list_id)
    la = {c for (c,) in db.query(CompanyListItem.cnpj).filter(CompanyListItem.list_id == lista.id)}
    novos = [e for e in _sem_bloqueados(db, itens) if e["cnpj"] not in la]
    if len(la) + len(novos) > MAX_NA_LISTA:
        raise HTTPException(status_code=409, detail=(
            f"Cada lista guarda até {MAX_NA_LISTA} empresas. Crie outra para continuar."))
    db.add_all(CompanyListItem(list_id=lista.id, cnpj=e["cnpj"], uf=e["uf"], data=e)
               for e in novos)
    db.commit()
    return {"added": len(novos), "count": len(la) + len(novos)}


@router.delete("/lists/{list_id}/items/{cnpj}", status_code=204)
@limiter.limit("60/minute")
def tirar_da_lista(request: Request, list_id: ListId, cnpj: Annotated[str, Path(max_length=30)],
                   db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    lista = _lista(db, membro, list_id)
    apagadas = db.query(CompanyListItem).filter(
        CompanyListItem.list_id == lista.id,
        CompanyListItem.cnpj == normalizar_cnpj(cnpj)).delete(synchronize_session=False)
    if not apagadas:
        raise HTTPException(status_code=404, detail="Esta empresa não está na lista.")
    db.commit()
