"""
Filtro avançado de negócios, pessoas e empresas: grupos de condições ligados por E ou OU.

Campo, operador e valor saem de listas fechadas; nenhum texto do usuário vira
SQL. O filtro inteiro entra na consulta como uma condição só, ligada por E à da
organização, então um OU não consegue alcançar dados de outra.
"""
import json
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, List, Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import (
    Date, Float, Numeric, String, and_, case, cast, exists, false, func, not_, or_, select, true,
)
from sqlalchemy.orm import Query, Session, aliased

from models.database import (
    Activity, Contact, CustomField, Deal, Lead, Member, Pipeline, SavedFilter, Stage,
    Tag, contact_tags, deal_tags, lead_tags, utcnow,
)
from services.activity_rules import PROSPECTING_STAGES
from services.busca import _TABELA, _sem_acento, contem
from services.cadastros import opcoes
from services.campos import COM_OPCOES, campos_da_organizacao
from services.empresas import dono
from services.entrada import texto
from services.equipe import membros_da_organizacao, nome_do_membro
from services.permissoes import condicao

FUSO = ZoneInfo("America/Sao_Paulo")
MAX_GRUPOS = 5
MAX_CONDICOES = 10
MAX_DIAS = 3650
MAX_NUMERO = 10 ** 15
#: Quem estiver usando o filtro. Faz "meus negócios" servir para a equipe toda.
EU = "me"

Entidade = Literal["deal", "contact", "company"]
MODELOS = {"deal": Deal, "contact": Contact, "company": Lead}


# ── Definição ────────────────────────────────────────────────────────────────
class Condicao(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(max_length=40)
    op: str = Field(max_length=20)
    value: Any = None


class Grupo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    match: Literal["and", "or"] = "and"
    conditions: List[Condicao] = Field(min_length=1, max_length=MAX_CONDICOES)


class Definicao(BaseModel):
    model_config = ConfigDict(extra="forbid")
    match: Literal["and", "or"] = "and"
    groups: List[Grupo] = Field(min_length=1, max_length=MAX_GRUPOS)


class FiltroInvalido(ValueError):
    """A definição está errada. Item excluído depois não conta: isso vira aviso."""


# ── Operadores ───────────────────────────────────────────────────────────────
#: operador -> (rótulo, quantos valores a tela pede)
OPERADORES = {
    "contains": ("contém", "one"), "not_contains": ("não contém", "one"),
    "eq": ("é igual a", "one"), "neq": ("é diferente de", "one"),
    "gt": ("é maior que", "one"), "lt": ("é menor que", "one"),
    "between": ("está entre", "two"),
    "before": ("é antes de", "one"), "after": ("é depois de", "one"),
    "last_days": ("nos últimos dias", "days"), "next_days": ("nos próximos dias", "days"),
    "empty": ("está vazio", "none"), "filled": ("está preenchido", "none"),
}
_TEXTO = ("contains", "not_contains", "eq", "neq")
_NUMERO = ("eq", "neq", "gt", "lt", "between")
POR_TIPO = {
    "text": _TEXTO, "phone": _TEXTO, "number": _NUMERO, "money": _NUMERO,
    "date": ("eq", "neq", "before", "after", "between", "last_days", "next_days"),
    "time": ("eq", "neq", "before", "after", "between"),
    "choice": ("eq", "neq"), "tag": ("eq", "neq"), "boolean": ("eq",),
}


@dataclass(frozen=True)
class Campo:
    chave: str
    rotulo: str
    tipo: str
    #: Expressão SQL com o valor. Relação vem como subconsulta de um valor só,
    #: que não multiplica linhas. Em etiqueta é a tabela de ligação.
    coluna: Any
    pode_vazio: bool = True
    opcoes: list = field(default_factory=list)
    sugestoes: list = field(default_factory=list)
    #: Data guardada como "AAAA-MM-DD", sem hora.
    so_dia: bool = False
    #: Lista em JSON: "é igual a" quer dizer "tem esta opção marcada".
    varias: bool = False

    @property
    def operadores(self) -> tuple:
        return POR_TIPO[self.tipo] + (("empty", "filled") if self.pode_vazio else ())

    def tem_opcao(self, valor) -> bool:
        # Compara também o tipo: para o Python, True == 1.
        return any(type(o["value"]) is type(valor) and o["value"] == valor for o in self.opcoes)


# ── Campos ───────────────────────────────────────────────────────────────────
def _da_relacao(coluna, *ligacao, pai):
    """Valor de outra tabela. `correlate` só no pai: a consulta de fora pode já ter a outra."""
    return select(coluna).where(*ligacao).correlate(pai).scalar_subquery()


def _nome_da_empresa(modelo):
    lead = aliased(Lead)
    return _da_relacao(func.coalesce(func.nullif(lead.company_name, ""), lead.domain),
                       lead.id == modelo.lead_id, pai=modelo)


def _da_pessoa(coluna):
    pessoa = aliased(Contact)
    return _da_relacao(getattr(pessoa, coluna), pessoa.id == Deal.contact_id,
                       pessoa.org_id == Deal.org_id, pai=Deal)


def _funil():
    etapa = aliased(Stage)
    return _da_relacao(etapa.pipeline_id, etapa.id == Deal.stage_id, pai=Deal)


def _ultima_atividade():
    """Só o que já aconteceu: nota escrita ou tarefa concluída."""
    a = aliased(Activity)
    return _da_relacao(func.max(func.coalesce(a.completed_at, a.created_at)),
                       a.deal_id == Deal.id, or_(a.type == "note", a.completed_at.isnot(None)),
                       pai=Deal)


def _tem_tarefa_aberta():
    a = aliased(Activity)
    return exists().where(a.deal_id == Deal.id, a.type != "note", a.completed_at.is_(None),
                          a.due_at.isnot(None)).correlate(Deal)


def _tem_negocio_aberto(membro: Member):
    n = aliased(Deal)
    return exists().where(n.lead_id == Lead.id, n.org_id == Lead.org_id,
                          n.status == "open",
                          condicao(membro, "deals.view", n.owner_id)).correlate(Lead)


def _funcionarios():
    """A quantidade exata ou, sem ela, o começo da faixa."""
    porte = Lead.employee_count
    return func.coalesce(cast(porte["exact"].as_string(), Numeric),
                         cast(porte["min"].as_string(), Numeric))


#: Os que se comparam como outro tipo.
_COMO_TEXTO = {"email": "text", "link": "text", "longtext": "text", "multi": "choice"}


def _personalizado(modelo, f: CustomField) -> Campo:
    # `cast`: o SQLite devolve número e sim/não com o tipo deles, o Postgres como texto.
    valor = func.nullif(cast(modelo.custom[str(f.id)].as_string(), String), "")
    if f.kind in ("number", "money"):
        # Um valor que não seja número viraria erro no Postgres e derrubaria a lista.
        valor = case((valor.regexp_match(r"^-?[0-9]{1,20}(\.[0-9]{1,20})?$"), cast(valor, Float)))
    elif f.kind == "date":
        valor = case((valor.regexp_match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), valor))
    elif f.kind == "time":
        valor = case((valor.regexp_match(r"^[0-9]{2}:[0-9]{2}"), func.substr(valor, 1, 5)))
    elif f.kind == "boolean":
        valor = valor.in_(("true", "1"))
    elif f.kind == "multi":
        valor = func.nullif(valor, "[]")
    lista = [_opcao(str(o), str(o)) for o in f.options or []] if f.kind in COM_OPCOES else []
    return Campo(f"custom:{f.id}", f.label, _COMO_TEXTO.get(f.kind, f.kind), valor, opcoes=lista,
                 so_dia=f.kind == "date", varias=f.kind == "multi")


def _opcao(valor, rotulo, **extra) -> dict:
    return {"value": valor, "label": rotulo, **extra}


SITUACOES = [_opcao("open", "Aberto"), _opcao("won", "Ganho"), _opcao("lost", "Perdido")]
TIERS = [_opcao(str(n), f"Tier {n}") for n in range(1, 5)]
ESTAGIOS = [_opcao(s, nome) for s, nome in zip(PROSPECTING_STAGES, (
    "Novo", "Contatado", "Reunião agendada"))]
CONTATO = [_opcao("allowed", "Pode contatar"), _opcao("opted_out", "Não quer contato")]


def campos_da_entidade(entidade: str, membro: Member, db: Session) -> dict[str, Campo]:
    """Os campos que esta organização pode usar, com as opções atuais."""
    org_id = membro.org_id
    # Quem saiu da equipe continua na lista: os registros dele não somem.
    pessoas = [_opcao(EU, "Eu (quem está usando)")] + [
        _opcao(m.user_id, nome_do_membro(m) + ("" if m.active else " (desativado)"))
        for m in membros_da_organizacao(db, org_id, so_ativos=False)]
    etiquetas = [_opcao(i, nome) for i, nome in db.query(Tag.id, Tag.name)
                 .filter(Tag.org_id == org_id).order_by(Tag.key)]
    origens = opcoes(db, org_id, "source")

    if entidade == "deal":
        etapas = (db.query(Stage.id, Stage.name, Pipeline.id, Pipeline.name)
                  .join(Pipeline, Pipeline.id == Stage.pipeline_id)
                  .filter(Pipeline.org_id == org_id).order_by(Pipeline.id, Stage.position).all())
        funis = {funil_id: funil for _, _, funil_id, funil in etapas}
        campos = [
            Campo("title", "Nome do negócio", "text", Deal.title, pode_vazio=False),
            Campo("company", "Empresa", "text", _nome_da_empresa(Deal)),
            Campo("person", "Pessoa", "text", _da_pessoa("name")),
            Campo("pipeline", "Funil", "choice", _funil(), pode_vazio=False,
                  opcoes=[_opcao(i, nome) for i, nome in funis.items()]),
            Campo("stage", "Etapa", "choice", Deal.stage_id, pode_vazio=False,
                  opcoes=[_opcao(i, nome, group=funil) for i, nome, _, funil in etapas]),
            Campo("status", "Situação", "choice", Deal.status, pode_vazio=False, opcoes=SITUACOES),
            Campo("value", "Valor", "money", Deal.value_cents, pode_vazio=False),
            Campo("expected_close", "Previsão de fechamento", "date", Deal.expected_close),
            Campo("source", "Origem do negócio", "text", Deal.source, sugestoes=origens),
            Campo("person_source", "Origem da pessoa", "text", _da_pessoa("source"),
                  sugestoes=origens),
            Campo("lost_reason", "Motivo de perda", "text", Deal.lost_reason,
                  sugestoes=opcoes(db, org_id, "lost_reason")),
            Campo("owner", "Responsável", "choice", Deal.owner_id, pode_vazio=False,
                  opcoes=pessoas),
            Campo("tag", "Etiqueta", "tag", deal_tags, opcoes=etiquetas),
            Campo("created_at", "Criado em", "date", Deal.created_at, pode_vazio=False),
            Campo("closed_at", "Encerrado em", "date", Deal.closed_at),
            Campo("last_activity", "Última atividade", "date", _ultima_atividade()),
            Campo("open_task", "Tem tarefa aberta", "boolean", _tem_tarefa_aberta(),
                  pode_vazio=False),
        ]
    elif entidade == "company":
        campos = [
            Campo("name", "Nome", "text", func.coalesce(
                func.nullif(Lead.company_name, ""), Lead.domain, Lead.raw_input_domain),
                pode_vazio=False),
            Campo("domain", "Site", "text", Lead.domain),
            Campo("phone", "Telefone", "phone", Lead.phone),
            Campo("sector", "Setor", "text", Lead.sector),
            Campo("location", "Cidade", "text", Lead.location),
            Campo("stage", "Situação", "choice", Lead.stage, opcoes=ESTAGIOS),
            Campo("tier", "Tier", "choice", cast(Lead.tier, String), opcoes=TIERS),
            Campo("employees", "Funcionários", "number", _funcionarios()),
            Campo("email_provider", "E-mail da empresa", "text", Lead.mx_provider),
            Campo("hosting", "Hospedagem", "text", Lead.hosting_provider),
            Campo("open_deal", "Tem negócio aberto", "boolean", _tem_negocio_aberto(membro),
                  pode_vazio=False),
            Campo("owner", "Responsável", "choice", dono(), pode_vazio=False, opcoes=pessoas),
            Campo("tag", "Etiqueta", "tag", lead_tags, opcoes=etiquetas),
            Campo("created_at", "Cadastrada em", "date", Lead.created_at, pode_vazio=False),
        ]
    else:
        campos = [
            Campo("name", "Nome", "text", Contact.name, pode_vazio=False),
            Campo("email", "E-mail", "text", Contact.email),
            Campo("phone", "Telefone", "phone", Contact.phone_e164),
            Campo("job_title", "Cargo", "text", Contact.job_title),
            Campo("company", "Empresa", "text", _nome_da_empresa(Contact)),
            Campo("source", "Origem", "text", Contact.source, pode_vazio=False,
                  sugestoes=origens),
            Campo("contact_status", "Situação de contato", "choice",
                  case((Contact.opted_out_at.is_(None), "allowed"), else_="opted_out"),
                  pode_vazio=False, opcoes=CONTATO),
            Campo("owner", "Responsável", "choice", Contact.owner_id, pode_vazio=False,
                  opcoes=pessoas),
            Campo("tag", "Etiqueta", "tag", contact_tags, opcoes=etiquetas),
            Campo("created_at", "Criada em", "date", Contact.created_at, pode_vazio=False),
        ]
    campos += [_personalizado(MODELOS[entidade], f)
               for f in campos_da_organizacao(db, org_id, entidade, so_ativos=True)]
    return {c.chave: c for c in campos}


# ── Valores ──────────────────────────────────────────────────────────────────
def _ler_texto(valor) -> str:
    if not isinstance(valor, str) or len(valor) > 200:
        raise ValueError("escreva até 200 letras")
    valor.encode()  # Meio caractere (surrogate) derrubaria o banco.
    return texto(valor)


def _ler_telefone(valor) -> str:
    digitos = re.sub(r"[^0-9]", "", _ler_texto(valor))
    if not digitos:
        raise ValueError("informe os números do telefone")
    return digitos


def _ler_numero(valor) -> float:
    if type(valor) not in (int, float) or not math.isfinite(valor) or abs(valor) > MAX_NUMERO:
        raise ValueError("informe um número")
    return valor


def _ler_centavos(valor) -> int:
    if type(valor) is not int or not 0 <= valor <= MAX_NUMERO:
        raise ValueError("informe um valor em dinheiro")
    return valor


def _ler_dia(valor) -> date:
    try:
        dia = datetime.strptime(valor, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError("informe uma data")
    if not 1900 <= dia.year <= 2200:
        raise ValueError("data fora do intervalo aceito")
    return dia


def _ler_hora(valor) -> str:
    if not isinstance(valor, str) or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", valor):
        raise ValueError("informe um horário")
    return valor


def _ler_sim_ou_nao(valor) -> bool:
    if type(valor) is not bool:
        raise ValueError("escolha sim ou não")
    return valor


def _ler_dias(valor) -> int:
    if type(valor) is not int or not 1 <= valor <= MAX_DIAS:
        raise ValueError(f"informe de 1 a {MAX_DIAS} dias")
    return valor


def _ler_opcao(valor):
    if type(valor) not in (int, str):
        raise ValueError("escolha uma opção")
    return valor


_LEITORES = {"text": _ler_texto, "phone": _ler_telefone, "number": _ler_numero,
             "money": _ler_centavos, "date": _ler_dia, "time": _ler_hora,
             "boolean": _ler_sim_ou_nao, "choice": _ler_opcao, "tag": _ler_opcao}


def _ler_valor(campo: Campo, op: str, valor):
    quantos = OPERADORES[op][1]
    if quantos == "none":
        if valor is not None:
            raise ValueError("esta comparação não usa valor")
        return None
    if quantos == "days":
        return _ler_dias(valor)
    ler = _LEITORES[campo.tipo]
    if quantos == "one":
        return ler(valor)
    if not isinstance(valor, list) or len(valor) != 2:
        raise ValueError("informe o começo e o fim")
    inicio, fim = map(ler, valor)
    if inicio > fim:
        raise ValueError("o fim vem antes do começo")
    return inicio, fim


# ── Condição ─────────────────────────────────────────────────────────────────
def _limite(campo: Campo, dia: date):
    """Começo do dia em Brasília, no formato em que o campo é guardado."""
    if isinstance(campo.coluna.type, Date):
        return dia
    if campo.so_dia:
        return dia.isoformat()
    return datetime.combine(dia, time.min, FUSO).astimezone(UTC)


def _na_data(campo: Campo, op: str, valor):
    """Toda comparação de data é um trecho de dias inteiros: [começo, fim)."""
    um, hoje = timedelta(days=1), utcnow().astimezone(FUSO).date()
    inicio, fim = {
        "eq": lambda: (valor, valor + um), "neq": lambda: (valor, valor + um),
        "before": lambda: (None, valor), "after": lambda: (valor + um, None),
        "between": lambda: (valor[0], valor[1] + um),
        # Os dois contam hoje: "últimos 7 dias" são hoje e os 6 anteriores.
        "last_days": lambda: (hoje - timedelta(days=valor - 1), hoje + um),
        "next_days": lambda: (hoje, hoje + timedelta(days=valor)),
    }[op]()
    partes = []
    if inicio:
        partes.append(campo.coluna >= _limite(campo, inicio))
    if fim:
        partes.append(campo.coluna < _limite(campo, fim))
    return _ou_vazio(campo.coluna, not_(and_(*partes))) if op == "neq" else and_(*partes)


def _ou_vazio(coluna, condicao):
    """
    "Diferente de X" e "não contém X" incluem quem está sem valor. Para o SQL,
    comparar com vazio não dá nem sim nem não, e o registro sumiria da lista.
    """
    return or_(coluna.is_(None), condicao)


def _com_etiqueta(modelo, ligacao, *condicoes):
    t = ligacao.alias()
    registro = t.c[{Deal: "deal_id", Contact: "contact_id", Lead: "lead_id"}[modelo]]
    return exists().where(registro == modelo.id, *(c(t) for c in condicoes)).correlate(modelo)


def _tem_marcada(coluna, opcao: str):
    """
    A opção entre aspas dentro da lista em JSON. O banco pode guardar o acento
    como letra ou como código, conforme quem gravou.
    """
    formas = {json.dumps(opcao, ensure_ascii=forma) for forma in (True, False)}
    return or_(*(coluna.contains(f, autoescape=True) for f in sorted(formas)))


def _expressao(modelo, campo: Campo, op: str, valor):
    if campo.tipo == "tag":
        tem = _com_etiqueta(modelo, campo.coluna,
                            *([lambda t: t.c.tag_id == valor] if op in ("eq", "neq") else []))
        return tem if op in ("eq", "filled") else not_(tem)

    coluna = campo.coluna
    if campo.tipo in ("text", "phone"):
        coluna = func.nullif(coluna, "")
    if op == "empty":
        return coluna.is_(None)
    if op == "filled":
        return coluna.isnot(None)
    if campo.tipo == "date":
        return _na_data(campo, op, valor)
    if campo.tipo == "boolean":
        return coluna if valor else not_(coluna)

    if campo.tipo == "text":
        igual = _sem_acento(coluna) == valor.lower().translate(_TABELA)
        tem = contem(coluna, valor)
    elif campo.tipo == "phone":
        for sinal in "+()-. ":
            coluna = func.replace(coluna, sinal, "")
        igual, tem = coluna.in_((valor, "55" + valor)), coluna.contains(valor)
    elif campo.varias:
        igual, tem = _tem_marcada(coluna, valor), None
    else:
        igual, tem = coluna == valor, None
    if op in ("eq", "contains"):
        return igual if op == "eq" else tem
    if op in ("neq", "not_contains"):
        return _ou_vazio(coluna, not_(igual if op == "neq" else tem))
    if op == "between":
        return coluna.between(*valor)
    return coluna > valor if op in ("gt", "after") else coluna < valor


def _resolver(modelo, campos: dict, c: Condicao, membro: Member):
    """A condição em SQL e, se ela usa algo que foi excluído, o aviso."""
    campo = campos.get(c.field)
    if campo is None:
        if re.fullmatch(r"custom:[0-9]{1,18}", c.field):
            # Falso, e não "ignorar": uma condição a menos mostraria registros a mais.
            return false(), ("Um campo personalizado deste filtro foi excluído ou desativado. "
                             "A condição não encontra nada.")
        raise FiltroInvalido("Campo desconhecido no filtro.")
    if c.op not in campo.operadores:
        raise FiltroInvalido(f"{campo.rotulo}: essa comparação não vale para este campo.")
    try:
        valor = _ler_valor(campo, c.op, c.value)
    except ValueError as e:
        motivo = "use só letras válidas" if isinstance(e, UnicodeError) else e
        raise FiltroInvalido(f"{campo.rotulo}: {motivo}.")
    if campo.tipo in ("choice", "tag") and c.op in ("eq", "neq"):
        if not campo.tem_opcao(valor):
            # Nada está ligado ao que não existe: "igual" não acha, "diferente" acha todos.
            return (false() if c.op == "eq" else true()), (
                f"{campo.rotulo}: a opção escolhida neste filtro não existe mais.")
        if c.field == "owner" and valor == EU:
            valor = membro.user_id
    return _expressao(modelo, campo, c.op, valor), None


def _avaliar(entidade: str, definicao: Definicao, campos: dict, membro: Member):
    juntar, avisos, grupos = {"and": and_, "or": or_}, [], []
    for grupo in definicao.groups:
        partes = []
        for condicao in grupo.conditions:
            parte, aviso = _resolver(MODELOS[entidade], campos, condicao, membro)
            partes.append(parte)
            if aviso and aviso not in avisos:
                avisos.append(aviso)
        grupos.append(juntar[grupo.match](*partes))
    return juntar[definicao.match](*grupos), avisos


# ── Busca da base nacional ───────────────────────────────────────────────────
MAX_CHAVES_DA_BUSCA = 40
MAX_ITENS_DA_BUSCA = 200
MAX_TAMANHO_DA_BUSCA = 4000


def _valor_da_busca(valor, na_lista: bool = False) -> bool:
    if isinstance(valor, str):
        valor.encode()  # Meio caractere (surrogate) derrubaria o banco.
        return "\0" not in valor
    if isinstance(valor, list) and not na_lista:
        return len(valor) <= MAX_ITENS_DA_BUSCA and all(_valor_da_busca(v, True) for v in valor)
    if isinstance(valor, float):
        return math.isfinite(valor)
    return valor is None and not na_lista or isinstance(valor, (bool, int))


def ler_busca(dados) -> dict:
    """
    Os filtros da busca de empresas: {"nome": valor simples ou lista deles}.
    Quem entende os nomes é a busca; aqui só se garante que é pequeno e simples.
    """
    try:
        if (isinstance(dados, dict) and 1 <= len(dados) <= MAX_CHAVES_DA_BUSCA
                and all(isinstance(k, str) and re.fullmatch(r"[A-Za-z0-9_]{1,40}", k)
                        and _valor_da_busca(v) for k, v in dados.items())
                and len(json.dumps(dados, ensure_ascii=False)) <= MAX_TAMANHO_DA_BUSCA):
            return dados
    except (UnicodeError, ValueError):
        pass
    raise FiltroInvalido("Não foi possível salvar esta busca. Use menos filtros e tente de novo.")


# ── Uso ──────────────────────────────────────────────────────────────────────
def ler_definicao(dados) -> Definicao:
    """Aceita o dicionário guardado no banco ou o JSON que vem no endereço."""
    try:
        return (Definicao.model_validate_json(dados) if isinstance(dados, (str, bytes))
                else Definicao.model_validate(dados))
    except (ValidationError, UnicodeError):
        raise FiltroInvalido(
            f"Filtro inválido. Use até {MAX_GRUPOS} grupos com até {MAX_CONDICOES} condições.")


def conferir(entidade: str, definicao, membro: Member, db: Session,
             campos: Optional[dict] = None) -> list[str]:
    """
    Avisos sobre etapa, etiqueta, opção ou campo que deixou de existir. Levanta
    FiltroInvalido se a definição estiver errada.
    """
    if not isinstance(definicao, Definicao):
        definicao = ler_definicao(definicao)
    campos = campos or campos_da_entidade(entidade, membro, db)
    return _avaliar(entidade, definicao, campos, membro)[1]


def aplicar_filtro(consulta: Query, entidade: str, definicao, membro: Member,
                   db: Session) -> Query:
    """A mesma consulta com as condições do filtro. Sem definição, volta igual."""
    if definicao is None:
        return consulta
    if not isinstance(definicao, Definicao):
        definicao = ler_definicao(definicao)
    condicao, _ = _avaliar(entidade, definicao, campos_da_entidade(entidade, membro, db), membro)
    return consulta.filter(MODELOS[entidade].org_id == membro.org_id, condicao)


def filtro_visivel(db: Session, membro: Member, filter_id: int) -> SavedFilter:
    """O filtro salvo, se for do próprio membro ou compartilhado com a equipe dele."""
    salvo = db.query(SavedFilter).filter(
        SavedFilter.id == filter_id, SavedFilter.org_id == membro.org_id,
        or_(SavedFilter.user_id == membro.user_id, SavedFilter.shared.is_(True))).first()
    if salvo is None:
        raise HTTPException(status_code=404, detail="Este filtro não existe mais.")
    return salvo


def filtro_pedido(entidade: str, texto_json: Optional[str], filter_id: Optional[int],
                  membro: Member, db: Session) -> tuple[Optional[Definicao], list[str]]:
    """
    Para as listagens: lê os parâmetros `filter` e `filter_id` e devolve a
    definição pronta para `aplicar_filtro`, com os avisos para a tela.
    """
    if texto_json and filter_id is not None:
        raise HTTPException(status_code=422, detail="Use um filtro de cada vez.")
    if not texto_json and filter_id is None:
        return None, []
    dados = texto_json
    if filter_id is not None:
        salvo = filtro_visivel(db, membro, filter_id)
        if salvo.entity != entidade:
            raise HTTPException(status_code=404, detail="Este filtro não existe mais.")
        dados = salvo.definition
    try:
        definicao = ler_definicao(dados)
        return definicao, conferir(entidade, definicao, membro, db)
    except FiltroInvalido as e:
        raise HTTPException(status_code=422, detail=str(e))
