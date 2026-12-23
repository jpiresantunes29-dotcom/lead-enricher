"""
Encontrar pessoas: a busca paga do Lusha e o caminho grátis, pelos sócios da
Receita. O que a busca traz é só uma prévia; e-mail e telefone aparecem depois
do clique, para quem pagou, e viram contato da equipe quando a pessoa salva.
"""
import json
import time
from collections import OrderedDict
from typing import Annotated, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field, model_validator
from sqlalchemy import or_
from sqlalchemy.orm import Session

from middleware.limites import limiter
from models.database import (
    Company, Contact, DecisionMaker, HIDDEN_LEAD_STATUSES, Lead, Member, Profile, get_db,
)
from routers.deals import membro_atual, travar_organizacao
from routers.enrichment import _contato_visivel, _pedido_do_contato
from routers.extension import _lusha_key_utilizavel
from services import cnpj as cartoes, creditos, crypto
from services.contatos import (
    Cargo, DadosDoContato, Nome, buscar_duplicado, nome_comparavel, novo_contato, opcional,
    validar_email, validar_telefone,
)
from services.cadastro_empresas import ligar_cnpj
from services.consentimentos import base_padrao
from services.creditos import Recusa
from services.empresas import da_organizacao, empresa_parecida, nova_empresa, validar_site
from services.entrada import sem_nulo, texto
from services.people import pagos
from services.permissoes import condicao, condicao_de_empresas, exigir, pode, pode_mexer
from services.providers import lusha_prospecting
from services.providers.cnpj_receita import decision_makers_from_qsa

router = APIRouter(prefix="/api/people-search", tags=["people-search"])

#: O Lusha cobra 1 crédito a cada 25 resultados: uma página usa o crédito inteiro.
POR_PAGINA = 25
MAXIMO_DO_LUSHA = 30_000
#: Quantas empresas da equipe o caminho grátis lê.
EMPRESAS_LIDAS = 2000
#: Na base da Receita, cada página traz os sócios deste tanto de empresas.
EMPRESAS_POR_PAGINA = 50

ESTADOS = {
    "AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas", "BA": "Bahia", "CE": "Ceará",
    "DF": "Distrito Federal", "ES": "Espírito Santo", "GO": "Goiás", "MA": "Maranhão",
    "MT": "Mato Grosso", "MS": "Mato Grosso do Sul", "MG": "Minas Gerais", "PA": "Pará",
    "PB": "Paraíba", "PR": "Paraná", "PE": "Pernambuco", "PI": "Piauí", "RJ": "Rio de Janeiro",
    "RN": "Rio Grande do Norte", "RS": "Rio Grande do Sul", "RO": "Rondônia", "RR": "Roraima",
    "SC": "Santa Catarina", "SP": "São Paulo", "SE": "Sergipe", "TO": "Tocantins",
}
AREAS = {
    "Business Development": "Novos negócios", "Consulting": "Consultoria",
    "Customer Service": "Atendimento ao cliente", "Engineering & Technical": "Engenharia e técnica",
    "Finance": "Financeiro", "General Management": "Direção geral",
    "Health Care & Medical": "Saúde", "Human Resources": "Recursos humanos",
    "Information Technology": "Tecnologia da informação", "Legal": "Jurídico",
    "Marketing": "Marketing", "Operations": "Operações", "Other": "Outras", "Product": "Produto",
    "Research & Analytics": "Pesquisa e análise", "Sales": "Vendas",
}
TAMANHOS = ((1, 10), (11, 50), (51, 200), (201, 500), (501, 1000), (1001, 5000), (5001, 10000),
            (10001, None))


def _tamanho(faixa) -> str:
    return f"{faixa[0]}-{faixa[1] or ''}"


# ── Pedido ───────────────────────────────────────────────────────────────────
Texto = Annotated[Optional[str], Field(max_length=120), opcional(texto)]
Termo = Annotated[str, Field(min_length=1, max_length=120), AfterValidator(texto)]
Identidade = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(sem_nulo)]


class Busca(BaseModel):
    source: Literal["lusha", "receita"] = "lusha"
    titles: List[Termo] = Field(default=[], max_length=10)
    seniority: List[int] = Field(default=[], max_length=10)
    departments: List[Termo] = Field(default=[], max_length=20)
    uf: Optional[Literal[tuple(ESTADOS)]] = None
    city: Texto = None
    company: Texto = None
    industries: List[Termo] = Field(default=[], max_length=20)
    sizes: List[Termo] = Field(default=[], max_length=len(TAMANHOS))
    page: int = Field(1, ge=1, le=MAXIMO_DO_LUSHA // POR_PAGINA)

    @model_validator(mode="after")
    def _conferir(self):
        if self.source == "receita":
            return self
        if set(self.seniority) - {s["id"] for s in lusha_prospecting.SENIORITY}:
            raise ValueError("nível desconhecido")
        if set(self.departments) - set(lusha_prospecting.DEPARTMENTS):
            raise ValueError("área desconhecida")
        if set(self.sizes) - {_tamanho(f) for f in TAMANHOS}:
            raise ValueError("tamanho desconhecido")
        if not any((self.titles, self.seniority, self.departments, self.uf, self.city,
                    self.company, self.industries, self.sizes)):
            raise ValueError("use pelo menos um filtro: a busca gasta crédito")
        return self


class Revelar(BaseModel):
    ids: List[Identidade] = Field(min_length=1, max_length=100)
    fields: List[Literal["emails", "phones"]] = Field(default=["emails", "phones"], min_length=1)
    #: O total que a tela mostrou. Obrigatório para mais de um contato.
    confirm_credits: Optional[int] = Field(None, ge=0)
    #: O `seal` que a busca devolveu de cada pessoa.
    seals: Dict[Identidade, Annotated[str, Field(max_length=4000)]] = Field(
        default_factory=dict, max_length=100)


def _cnpj(valor: str) -> str:
    if (cnpj := cartoes.validar(valor)) is None:
        raise ValueError("CNPJ inválido")
    return cnpj


class Socio(BaseModel):
    name: Nome
    title: Cargo = None
    company_name: Texto = None
    cnpj: Annotated[Optional[str], Field(max_length=30), opcional(_cnpj)] = None


class Salvar(BaseModel):
    """De onde vem a pessoa: a busca (`id`), a ficha (`dm_id`) ou a Receita (`person`)."""
    id: Optional[Identidade] = None
    dm_id: Optional[int] = None
    person: Optional[Socio] = None
    #: O `seal` da pessoa na busca: traz o LinkedIn, que acha a compra feita na ficha.
    seal: Optional[Annotated[str, Field(max_length=4000)]] = None
    lead_id: Optional[int] = None
    allow_duplicate: bool = False

    @model_validator(mode="after")
    def _uma_origem(self):
        if sum(x is not None for x in (self.id, self.dm_id, self.person)) != 1:
            raise ValueError("escolha uma pessoa")
        return self


def _erro(e: Recusa) -> HTTPException:
    return HTTPException(status_code=e.status,
                         detail={"message": e.mensagem, **e.extra} if e.extra else e.mensagem)


def _chave_da_pessoa(db: Session, membro: Member) -> Optional[str]:
    return _lusha_key_utilizavel(db.get(Profile, membro.user_id))


# ── Memória curta ────────────────────────────────────────────────────────────
class _Memoria:
    """Repetir a mesma busca logo depois não paga de novo. Vale por processo."""

    def __init__(self, segundos: int, maximo: int):
        self.segundos, self.maximo, self.itens = segundos, maximo, OrderedDict()

    def ler(self, chave):
        item = self.itens.get(chave)
        return item[1] if item and time.monotonic() - item[0] < self.segundos else None

    def guardar(self, chave, valor):
        self.itens[chave] = (time.monotonic(), valor)
        self.itens.move_to_end(chave)
        while len(self.itens) > self.maximo:
            self.itens.popitem(last=False)
        return valor


_buscas = _Memoria(15 * 60, 300)
_valores = _Memoria(24 * 3600, 500)


def _conhecidos(user_id: str) -> Dict[str, dict]:
    """O que as buscas recentes desta pessoa mostraram de cada contato."""
    return {c["lusha_contact_id"]: c for (dono, _) in list(_buscas.itens) if dono == user_id
            for c in (_buscas.ler((dono, _)) or {}).get("contacts", [])}


def _selo(user_id: str, contato: dict) -> Optional[str]:
    """
    O preço e o LinkedIn de cada pessoa vão cifrados para a tela e voltam na
    compra. A memória acima não basta: outro servidor pode atender o clique.
    """
    if not crypto.chave_configurada():
        return None
    return crypto.cifrar(json.dumps({"user_id": user_id, **{c: contato.get(c) for c in (
        "lusha_contact_id", "linkedin_url", "can_reveal", "name", "company_name")}}))


def _dos_selos(user_id: str, selos: Dict[str, str]) -> Dict[str, dict]:
    abertos = {}
    for contact_id, selo in selos.items():
        try:
            dados = json.loads(crypto.decifrar(selo) or "") if crypto.esta_cifrado(selo) else {}
        except ValueError:
            continue
        if dados.get("user_id") == user_id and dados.get("lusha_contact_id") == contact_id:
            abertos[contact_id] = dados
    return abertos


def _pedido(contact_id: str, conhecido: Optional[dict]) -> pagos.Pedido:
    c = conhecido or {}
    return pagos.Pedido(contact_id, c.get("linkedin_url"), pagos._descricao(c) if c else None,
                        costs=pagos.custos(c.get("can_reveal")))


# ── Opções ───────────────────────────────────────────────────────────────────
def _primeiro(item: dict, *campos):
    return next((item[c] for c in campos if item.get(c) not in (None, "")), None)


def _setores(chave: str) -> List[dict]:
    """A lista é do Lusha e pode vir como texto ou como objeto com número."""
    if guardados := _valores.ler("setores"):
        return guardados
    saida = {}
    for v in lusha_prospecting.filter_values(chave, "industriesLabels", companies=True):
        if isinstance(v, str):
            valor, nome = v, v
        elif isinstance(v, dict):
            nome = _primeiro(v, "main_industry", "mainIndustry", "name", "label", "value")
            valor = _primeiro(v, "main_industry_id", "mainIndustryId", "id")
            valor = nome if valor is None else valor
        else:
            continue
        if isinstance(nome, str):
            saida[str(valor)] = nome
    setores = sorted(({"value": v, "label": n} for v, n in saida.items()), key=lambda s: s["label"])
    return _valores.guardar("setores", setores) if setores else []


@router.get("/options")
@limiter.limit("30/minute")
def opcoes(request: Request, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    chave = _chave_da_pessoa(db, membro)
    return {
        "connected": bool(chave), "can_spend": pode(membro, "credits.spend"),
        "can_save": pode(membro, "contacts.create"),
        "seniority": [{"value": s["id"], "label": s["pt"]} for s in lusha_prospecting.SENIORITY],
        "departments": [{"value": d, "label": AREAS.get(d, d)}
                        for d in lusha_prospecting.DEPARTMENTS],
        "states": [{"value": uf, "label": nome} for uf, nome in ESTADOS.items()],
        "sizes": [{"value": _tamanho(f), "label": f"{f[0]} a {f[1]}" if f[1] else f"Mais de {f[0] - 1}"}
                  for f in TAMANHOS],
        "industries": _setores(chave) if chave else [],
        "page_size": POR_PAGINA, "search_cost": creditos.custo_da_busca(POR_PAGINA),
        "costs": pagos.PRECO, "free_scope": "brasil" if _base_da_receita() else "equipe",
    }


# ── Busca no Lusha ───────────────────────────────────────────────────────────
def _lugar(chave: str, uf: Optional[str], cidade: Optional[str]) -> dict:
    """O Lusha só acha o lugar escrito como na lista dele; sem resposta, vai como foi digitado."""
    lugar = {"country": "Brazil"}
    if uf:
        lugar["state"] = ESTADOS[uf]
    if cidade:
        lugar["city"] = cidade
    procurado = cidade or (ESTADOS[uf] if uf else None)
    if not procurado:
        return lugar
    memoria = ("lugar", nome_comparavel(procurado))
    valores = _valores.ler(memoria)
    if valores is None:
        valores = lusha_prospecting.filter_values(chave, "locations", query=procurado)
        if valores:
            _valores.guardar(memoria, valores)
    for v in valores:
        if not isinstance(v, dict) or nome_comparavel(v.get("country")) not in ("brazil", "brasil"):
            continue
        estado = nome_comparavel(v.get("state"))
        if uf and estado and nome_comparavel(ESTADOS[uf]) not in estado:
            continue
        if cidade and nome_comparavel(v.get("city")) != nome_comparavel(cidade):
            continue
        if not cidade and (v.get("city") or not estado):
            continue
        return {k: v[k] for k in ("city", "state", "country") if v.get(k)}
    return lugar


def _filtros_do_lusha(chave: str, b: Busca) -> tuple[dict, dict]:
    pessoas = {"locations": [_lugar(chave, b.uf, b.city)]}
    if b.titles:
        pessoas["jobTitles"] = b.titles
    if b.seniority:
        pessoas["seniorityIds"] = b.seniority
    if b.departments:
        pessoas["departments"] = b.departments
    empresas = {}
    if b.company:
        try:
            empresas["domains"] = [validar_site(b.company)]
        except ValueError:
            empresas["names"] = [b.company]
    numeros = [int(i) for i in b.industries if i.isdigit()]
    if numeros:
        empresas["mainIndustriesIds"] = numeros
    if nomes := [i for i in b.industries if not i.isdigit()]:
        empresas["industriesLabels"] = nomes
    if b.sizes:
        empresas["sizes"] = [{"min": f[0], **({"max": f[1]} if f[1] else {})}
                             for f in TAMANHOS if _tamanho(f) in b.sizes]
    return pessoas, empresas


def _descricao_da_busca(b: Busca) -> str:
    partes = [*b.titles, *(AREAS.get(d, d) for d in b.departments), b.company, b.city, b.uf]
    return ("Busca: " + ", ".join(p for p in partes if p) if any(partes) else "Busca") + (
        f" (página {b.page})" if b.page > 1 else "")


def _dado_pago(d: Optional[dict]) -> Optional[dict]:
    return d and {
        "emails": [e["email"] for e in d["emails"]],
        "phones": [{"number": p["e164"], "do_not_call": bool(p.get("do_not_call"))}
                   for p in d["phones"]],
        "fields": sorted(pagos._campos(d))}


def _pessoas(db: Session, membro: Member, contatos: List[dict]) -> List[dict]:
    pedidos = {c["lusha_contact_id"]: _pedido(c["lusha_contact_id"], c) for c in contatos}
    livres = pagos.sem_bloqueados(db, {i: {"linkedin_url": p.linkedin_url}
                                       for i, p in pedidos.items()})
    meus = pagos.ja_pagos(db, membro.user_id, [pedidos[i] for i in livres])
    salvos = pagos.no_crm(db, membro, [pedidos[i] for i in meus], meus)
    return [{
        "id": i, "name": c.get("name"), "title": c.get("title"), "seniority": c.get("seniority"),
        "department": AREAS.get(c.get("department"), c.get("department")),
        "company_name": c.get("company_name"), "company_domain": c.get("company_domain"),
        "location": c.get("location"), "linkedin_url": c.get("linkedin_url"),
        "costs": pedidos[i].costs, "paid": _dado_pago(meus.get(i)), "contact_id": salvos.get(i),
        "seal": _selo(membro.user_id, c),
    } for c in contatos if (i := c["lusha_contact_id"]) in livres]


def _buscar_no_lusha(db: Session, membro: Member, b: Busca) -> dict:
    chave = _chave_da_pessoa(db, membro)
    if not chave:
        raise Recusa(422, creditos.SEM_CHAVE)
    pedido = b.model_dump(exclude={"source"})
    memoria = (membro.user_id, creditos.assinatura(pedido))
    resultado, gasto = _buscas.ler(memoria), 0
    if resultado is None:
        pessoas, empresas = _filtros_do_lusha(chave, b)
        resultado, erro = creditos.busca_paga(
            db, membro, chave, pedido, POR_PAGINA, _descricao_da_busca(b),
            lambda saida: lusha_prospecting.search_people(
                chave, contacts=pessoas, companies=empresas, page=b.page - 1,
                page_size=POR_PAGINA, erro_out=saida))
        if resultado is None:
            raise Recusa(502, erro.get("mensagem") or lusha_prospecting.erro_legivel(None))
        resultado["contacts"] = [c for c in resultado["contacts"] if c.get("lusha_contact_id")]
        _buscas.guardar(memoria, resultado)
        gasto = resultado["credits"]
    total = resultado["total"]
    return {"source": "lusha", "people": _pessoas(db, membro, resultado["contacts"]),
            "total": total, "page": b.page, "credits": gasto,
            "has_more": b.page * POR_PAGINA < min(total, MAXIMO_DO_LUSHA)}


# ── Sócios da Receita ────────────────────────────────────────────────────────
def _base_da_receita():
    """O módulo da base de empresas do Brasil, ou None quando ela não está ligada."""
    try:
        from services import base_empresas
    except ImportError:
        return None
    return base_empresas if base_empresas.situacao()["available"] else None


def _com_o_cargo(socios: List[dict], b: Busca) -> List[dict]:
    cargos = [nome_comparavel(t) for t in b.titles]
    return [s for s in socios
            if not cargos or any(c in nome_comparavel(s["title"]) for c in cargos)]


def _socios_do_brasil(base, b: Busca) -> dict:
    """Uma página de empresas do estado e os sócios delas. O cargo filtra depois."""
    filtros = {"city": b.city, "q": b.company}
    inicio = (b.page - 1) * EMPRESAS_POR_PAGINA
    linhas = [] if inicio >= base.ALCANCE else base.buscar(
        b.uf, filtros, "name" if b.city or b.company else "", EMPRESAS_POR_PAGINA + 1, inicio)
    mais, linhas = len(linhas) > EMPRESAS_POR_PAGINA, linhas[:EMPRESAS_POR_PAGINA]
    quadros = base.socios(b.uf, {l["raiz"] for l in linhas}) if linhas else {}
    pessoas, vistas = [], set()
    for l in linhas:
        if l["raiz"] in vistas:      # matriz e filial têm os mesmos sócios
            continue
        vistas.add(l["raiz"])
        e = base.item(l)
        for s in _com_o_cargo(decision_makers_from_qsa({"qsa": [
                {"nome": s["nome"], "qualificacao": s["qualificacao"],
                 "pessoa_fisica": {"1": False, "2": True}.get(s["tipo"])}
                for s in quadros.get(l["raiz"], [])]}), b):
            pessoas.append({
                "name": s["name"], "title": s["title"], "cnpj": e["cnpj"],
                "company_name": e["trade_name"] or e["name"] or cartoes.formatar(e["cnpj"]),
                "location": ", ".join(t for t in ((e["city"] or "").title(), e["uf"]) if t)})
    return {"people": pessoas, "total": None,
            "has_more": mais and inicio + EMPRESAS_POR_PAGINA < base.ALCANCE}


def _socios_da_equipe(db: Session, membro: Member, b: Busca) -> List[dict]:
    """Os sócios das empresas que já estão no CRM, sem consultar ninguém de fora."""
    empresas = (db.query(Lead).filter(condicao_de_empresas(membro),
                                      Lead.status.notin_(HIDDEN_LEAD_STATUSES))
                .order_by(Lead.id.desc()).limit(EMPRESAS_LIDAS).all())
    vinculo = {cartoes._chave_vinculo(e): e.id for e in empresas}
    dominios = {(e.domain or e.raw_input_domain or "").lower() for e in empresas} - {""}
    cadastros, por_cnpj = {}, {}
    chaves = [*vinculo, *dominios]
    for i in range(0, len(chaves), 500):
        for dominio, cnpj, dados in db.query(Company.domain, Company.cnpj, Company.cnpj_data).filter(
                Company.domain.in_(chaves[i:i + 500])):
            if dominio in vinculo:
                por_cnpj[vinculo[dominio]] = f"{cnpj}{cartoes.SUFIXO}"
            elif dados:
                cadastros[dominio] = dados
    ligados = sorted(set(por_cnpj.values()))
    for i in range(0, len(ligados), 500):
        cadastros.update(db.query(Company.domain, Company.cnpj_data).filter(
            Company.domain.in_(ligados[i:i + 500]), Company.cnpj_data.isnot(None)).tuples())

    achados = []
    for e in empresas:
        dados = cadastros.get(por_cnpj.get(e.id)) or cadastros.get(
            (e.domain or e.raw_input_domain or "").lower())
        if not dados:
            continue
        nome = e.company_name or e.domain or e.raw_input_domain
        if b.company and nome_comparavel(b.company) not in nome_comparavel(
                f"{nome} {e.domain or ''}"):
            continue
        endereco = dados.get("endereco") or dados
        if b.uf and (endereco.get("uf") or "").upper() != b.uf:
            continue
        if b.city and nome_comparavel(endereco.get("municipio")) != nome_comparavel(b.city):
            continue
        for s in _com_o_cargo(
                decision_makers_from_qsa({"qsa": dados.get("qsa") or dados.get("socios")}), b):
            achados.append({
                "name": s["name"], "title": s["title"], "company_name": nome, "lead_id": e.id,
                "location": ", ".join(t for t in ((endereco.get("municipio") or "").title(),
                                                  endereco.get("uf")) if t) or None})
    return achados


def _buscar_socios(db: Session, membro: Member, b: Busca) -> dict:
    # A base é dividida por estado: sem ele, a busca fica nas empresas do CRM.
    if b.uf and (base := _base_da_receita()):
        db.commit()   # devolve a conexão do banco enquanto a base responde
        try:
            return {"source": "receita", "scope": "brasil", "page": b.page, "credits": 0,
                    **_socios_do_brasil(base, b)}
        except (base.BaseIndisponivel, base.BaseDemorou) as e:
            raise Recusa(504 if isinstance(e, base.BaseDemorou) else 503, str(e))
    achados = _socios_da_equipe(db, membro, b)
    inicio = (b.page - 1) * POR_PAGINA
    return {"source": "receita", "scope": "equipe", "people": achados[inicio:inicio + POR_PAGINA],
            "total": len(achados), "page": b.page, "credits": 0,
            "has_more": inicio + POR_PAGINA < len(achados)}


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.post("")
@limiter.limit("30/minute")
def buscar(request: Request, body: Busca, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    try:
        return (_buscar_socios if body.source == "receita" else _buscar_no_lusha)(db, membro, body)
    except Recusa as e:
        raise _erro(e)


@router.post("/reveal")
@limiter.limit("30/minute")
def revelar(request: Request, body: Revelar, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    conhecidos = {**_conhecidos(membro.user_id), **_dos_selos(membro.user_id, body.seals)}
    pedidos = [_pedido(i, conhecidos.get(i)) for i in dict.fromkeys(body.ids)]
    try:
        feito = pagos.revelar(db, membro, _chave_da_pessoa(db, membro), pedidos,
                              dict.fromkeys(body.fields), body.confirm_credits)
    except Recusa as e:
        raise _erro(e)
    return {
        "people": {i: _dado_pago(d) for i, d in feito.pessoas.items()},
        "credits": feito.credits, "warning": feito.warning,
        "not_found": sorted(feito.nao_achados - set(feito.pessoas)),
    }


# ── Salvar no CRM ────────────────────────────────────────────────────────────
def _aceito(limpar, valores) -> Optional[str]:
    """O primeiro valor que o cadastro aceita."""
    for valor in valores:
        try:
            return limpar(valor)
        except ValueError:
            continue
    return None


def _origem(db: Session, membro: Member, body: Salvar):
    """(dados da pessoa, pedido da compra, contato da ficha, empresa)."""
    if body.person:
        return body.person.model_dump(), None, None, body.lead_id
    if body.dm_id is not None:
        dm = _contato_visivel(db, membro.user_id, body.dm_id)
        pedido, lead_id = _pedido_do_contato(dm), dm.lead_id
    else:
        dm = (db.query(DecisionMaker).join(Lead, DecisionMaker.lead_id == Lead.id)
              .filter(DecisionMaker.lusha_contact_id == body.id, condicao_de_empresas(membro))
              .order_by(DecisionMaker.id.desc()).first())
        conhecido = (_dos_selos(membro.user_id, {body.id: body.seal or ""}).get(body.id)
                     or _conhecidos(membro.user_id).get(body.id)
                     or (dm and {"linkedin_url": dm.linkedin_url}))
        pedido = _pedido(body.id, conhecido)
        lead_id = body.lead_id or (dm.lead_id if dm else None)
    dados = pagos.ja_pagos(db, membro.user_id, [pedido]).get(pedido.id)
    if dados is None:
        raise HTTPException(status_code=404, detail="Revele o contato antes de salvar.")
    if dm is not None:
        dados = {**dados, "name": dados.get("name") or dm.name,
                 "title": dados.get("title") or dm.title_found}
    return dados, pedido, dm, lead_id


def _empresa(db: Session, membro: Member, dados: dict, lead_id: Optional[int]) -> Optional[int]:
    if lead_id is not None:
        if not db.query(Lead.id).filter(Lead.id == lead_id, condicao_de_empresas(membro)).first():
            raise HTTPException(status_code=422, detail="Empresa não encontrada.")
        return lead_id
    nome = (dados.get("company_name") or "").strip()[:200]
    if not nome:
        return None
    cnpj = dados.get("cnpj")
    if cnpj:
        ids, dominios = cartoes.fichas_do_cnpj(db, cnpj)
        achadas = db.query(Lead.id).filter(
            da_organizacao(membro.user_id), Lead.status.notin_(HIDDEN_LEAD_STATUSES),
            or_(Lead.id.in_(ids), Lead.domain.in_(dominios))).order_by(Lead.id)
        if achadas.first():
            # A que a pessoa não pode ver fica sem vínculo, em vez de virar uma repetida.
            visivel = achadas.filter(condicao_de_empresas(membro)).first()
            return visivel.id if visivel else None
    dominio = _aceito(validar_site, [dados.get("company_domain") or ""])
    # Com CNPJ, nome igual não basta: há muita empresa com o mesmo nome.
    if not cnpj and (igual := empresa_parecida(db, membro.user_id, nome, dominio)):
        visivel = db.query(Lead.id).filter(Lead.id == igual.id, condicao_de_empresas(membro)).first()
        return igual.id if visivel else None
    if not pode(membro, "companies.create"):
        return None
    empresa = nova_empresa(membro.user_id, nome, dominio)
    db.add(empresa)
    db.flush()
    if cnpj:
        ligar_cnpj(db, empresa, cnpj)
    return empresa.id


def _mesma_pessoa(db: Session, membro: Member, novo: DadosDoContato) -> Optional[Contact]:
    """E-mail igual é a mesma pessoa. Telefone pode ser o da empresa: o nome também conta."""
    iguais = [c for c in (novo.email and Contact.email == novo.email,
                          novo.phone and Contact.phone_e164 == novo.phone) if c is not None]
    if not iguais:
        return None
    achados = (db.query(Contact).filter(Contact.org_id == membro.org_id, or_(*iguais))
               .order_by(Contact.id).with_for_update().all())
    nome = nome_comparavel(novo.name)
    return next((c for c in achados if novo.email and c.email == novo.email), None) or next(
        (c for c in achados if nome_comparavel(c.name) == nome
         and not (novo.email and c.email)), None)


@router.post("/save", status_code=201)
@limiter.limit("60/minute")
def salvar(request: Request, body: Salvar, db: Session = Depends(get_db),
           membro: Member = Depends(exigir("contacts.create"))):
    travar_organizacao(db, membro)
    dados, pedido, dm, lead_id = _origem(db, membro, body)
    novo = DadosDoContato(
        name=(dados.get("name") or "").strip()[:200] or "Sem nome",
        job_title=(dados.get("title") or "").strip()[:120] or None,
        email=_aceito(validar_email, [e["email"] for e in dados.get("emails") or []]),
        phone=_aceito(validar_telefone, [p["e164"] for p in dados.get("phones") or []]),
        source="Lusha" if pedido else "Receita Federal",
        legal_basis=base_padrao(db, membro.org_id))

    contato = _mesma_pessoa(db, membro, novo)
    criado = contato is None
    if criado and not body.allow_duplicate and (
            igual := buscar_duplicado(db, membro.org_id, novo.model_dump())):
        visivel = db.query(Contact.id).filter(
            Contact.id == igual.id, condicao(membro, "contacts.view", Contact.owner_id)).first()
        raise HTTPException(status_code=409, detail={
            "message": "Já existe um cadastro com este nome ou telefone no CRM.",
            "duplicate": {"id": igual.id, "name": igual.name} if visivel else {"id": None}})
    if not criado and not pode_mexer(db, membro, "contacts.edit", contato.owner_id):
        raise HTTPException(status_code=409, detail=(
            "Esta pessoa já está no CRM com outro responsável. Fale com um administrador."))

    lead_id = _empresa(db, membro, dados, lead_id)
    if criado:
        contato = novo_contato(membro, novo, lead_id)
        db.add(contato)
    else:
        for campo, valor in (("lead_id", lead_id), ("email", novo.email),
                             ("phone_e164", novo.phone), ("job_title", novo.job_title)):
            if valor and not getattr(contato, campo):
                setattr(contato, campo, valor)
    db.flush()
    if pedido:
        pagos.anotar_no_extrato(db, membro, pedido, dados, contato.id, lead_id)
    if dm is not None and pedido:
        # A pessoa escolheu dividir com a equipe: a ficha passa a mostrar para todos.
        dm.revealed = True
        dm.phone = novo.phone or dm.phone
        if dados.get("emails"):
            dm.probable_emails = [{"email": e["email"], "status": e.get("status", "unknown"),
                                   "confidence": e.get("confidence")} for e in dados["emails"]]
    db.commit()
    return {"contact_id": contato.id, "lead_id": contato.lead_id, "created": criado}
