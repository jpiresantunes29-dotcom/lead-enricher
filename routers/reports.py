"""Relatórios: vendas, atividades, equipe e orçamentos, cada um com exportação em CSV."""
import csv
import io
import unicodedata
from datetime import UTC, date, datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import and_, case, exists, func, literal, or_
from sqlalchemy.orm import Session, aliased, selectinload

from models.database import (
    Activity, Contact, Deal, DealEvent, Lead, Member, Pipeline, Quote, QuoteItem, Stage,
    get_db, utcnow,
)
from routers.deals import _funil, membro_atual
from services.cadence import TZ
from services.equipe import membros_da_organizacao, nome_do_membro
from services.exporter import _sanitize
from services.permissoes import alcance, condicao, exigir

router = APIRouter(prefix="/api/reports", tags=["reports"])

PERIODO_PADRAO = 90
PERIODO_MAXIMO = 731
LIMITE_DO_CSV = 5000
LIMITE_DE_MOTIVOS = 15
LIMITE_DE_PRODUTOS = 10
SITUACOES = {"draft": "Rascunho", "sent": "Enviado", "approved": "Aprovado",
             "rejected": "Recusado"}
TIPOS = {"call": "Ligações", "email": "E-mails", "meeting": "Reuniões", "task": "Tarefas"}


# ── Período ──────────────────────────────────────────────────────────────────
class Periodo:
    def __init__(self, start: Optional[date] = Query(None), end: Optional[date] = Query(None)):
        if any(d and not 2000 <= d.year <= 2100 for d in (start, end)):
            raise HTTPException(status_code=422, detail="Use datas entre 2000 e 2100.")
        self.fim = end or datetime.now(TZ).date()
        self.inicio = start or self.fim - timedelta(days=PERIODO_PADRAO - 1)
        if self.inicio > self.fim:
            raise HTTPException(status_code=422, detail="O início precisa vir antes do fim.")
        if (self.fim - self.inicio).days > PERIODO_MAXIMO:
            raise HTTPException(status_code=422, detail="Escolha um período de até 2 anos.")
        self.de = _instante(self.inicio)
        self.ate = _instante(self.fim + timedelta(days=1))

    def contem(self, coluna):
        return and_(coluna >= self.de, coluna < self.ate)

    def meses(self) -> list:
        primeiro = self.inicio.year * 12 + self.inicio.month - 1
        ultimo = self.fim.year * 12 + self.fim.month - 1
        return [date(n // 12, n % 12 + 1, 1) for n in range(primeiro, ultimo + 1)]


def _instante(dia: date) -> datetime:
    """Meia-noite local do dia, em UTC, que é como as datas estão gravadas."""
    return datetime.combine(dia, time(), TZ).astimezone(UTC)


def _funis(db: Session, membro: Member, pipeline_id: Optional[int]) -> tuple:
    todos = (db.query(Pipeline).options(selectinload(Pipeline.stages))
             .filter(Pipeline.org_id == membro.org_id).order_by(Pipeline.id).all())
    if pipeline_id is None:
        return todos, todos
    return todos, [_funil(db, membro, pipeline_id)]


def _nos_numeros(membro: Member, dono):
    """Os totais somam o que a pessoa vê e, com "resultados da equipe", os dessas pessoas."""
    return or_(condicao(membro, "deals.view", dono), condicao(membro, "reports.team", dono))


def _negocios(db: Session, membro: Member, ids: list, *colunas):
    return (db.query(*colunas).select_from(Deal).join(Stage, Stage.id == Deal.stage_id)
            .filter(Deal.org_id == membro.org_id, Stage.pipeline_id.in_(ids),
                    _nos_numeros(membro, Deal.owner_id)))


# ── Agregações ───────────────────────────────────────────────────────────────
def _soma() -> dict:
    return {"count": 0, "value_cents": 0}


def _resultado(db: Session, membro: Member, ids: list, periodo: Periodo) -> tuple:
    criados, valor = _negocios(
        db, membro, ids, func.count(Deal.id), func.sum(Deal.value_cents)
    ).filter(periodo.contem(Deal.created_at)).one()

    # O mês é o do fuso local: os limites saem daqui para valer igual nos dois bancos.
    meses = periodo.meses()
    limites = [(Deal.closed_at < _instante(m), i) for i, m in enumerate(meses[1:])]
    indice = case(*limites, else_=len(meses) - 1) if limites else literal(0)
    base = _negocios(
        db, membro, ids, Deal.status.label("situacao"), indice.label("mes"),
        Deal.value_cents.label("valor"),
        (func.extract("epoch", Deal.closed_at)
         - func.extract("epoch", Deal.created_at)).label("ciclo"),
    ).filter(Deal.status.in_(("won", "lost")), periodo.contem(Deal.closed_at)).subquery()

    por_mes = [{"month": m.strftime("%Y-%m"), "won": _soma(), "lost": _soma()} for m in meses]
    totais = {"won": _soma(), "lost": _soma()}
    segundos = 0.0
    for mes, situacao, qtd, soma, ciclo in db.query(
        base.c.mes, base.c.situacao, func.count(), func.sum(base.c.valor), func.sum(base.c.ciclo)
    ).group_by(base.c.mes, base.c.situacao):
        por_mes[mes][situacao] = {"count": qtd, "value_cents": int(soma or 0)}
        totais[situacao]["count"] += qtd
        totais[situacao]["value_cents"] += int(soma or 0)
        if situacao == "won":
            segundos += float(ciclo or 0)

    ganhos, perdidos = totais["won"]["count"], totais["lost"]["count"]
    resumo = {
        "created": {"count": criados, "value_cents": int(valor or 0)},
        **totais,
        "win_rate": ganhos / (ganhos + perdidos) if ganhos + perdidos else None,
        "avg_ticket_cents": round(totais["won"]["value_cents"] / ganhos) if ganhos else None,
        "avg_cycle_days": round(segundos / ganhos / 86400, 1) if ganhos else None,
    }
    return resumo, por_mes


def _abertos_por_etapa(db: Session, membro: Member, ids: list) -> dict:
    linhas = db.query(
        Deal.stage_id, func.count(Deal.id), func.sum(Deal.value_cents),
        func.avg(func.extract("epoch", Deal.stage_since)),
    ).join(Stage, Stage.id == Deal.stage_id).filter(
        Deal.org_id == membro.org_id, Deal.status == "open", Stage.pipeline_id.in_(ids),
        _nos_numeros(membro, Deal.owner_id),
    ).group_by(Deal.stage_id)
    return {etapa: (qtd, int(valor or 0), float(desde)) for etapa, qtd, valor, desde in linhas}


def _alcance(db: Session, membro: Member, ids: list, periodo: Periodo) -> tuple:
    """
    Até que etapa chegou cada negócio criado no período. O histórico guarda só o
    nome da etapa, então ele é casado com os nomes atuais do funil; a etapa em
    que o negócio está hoje vem do id e sempre conta.
    """
    coorte = _negocios(
        db, membro, ids, Deal.id.label("id"), Stage.pipeline_id.label("funil"),
        Stage.position.label("atual"),
    ).filter(periodo.contem(Deal.created_at)).subquery()
    nomes = [DealEvent.detail[chave].as_string() for chave in ("stage", "from", "to")]

    visitada = aliased(Stage)
    maior = func.coalesce(func.max(visitada.position), coorte.c.atual)
    por_negocio = (
        db.query(coorte.c.funil.label("funil"),
                 case((maior > coorte.c.atual, maior), else_=coorte.c.atual).label("ate"))
        .select_from(coorte)
        .outerjoin(DealEvent, and_(DealEvent.deal_id == coorte.c.id,
                                   DealEvent.kind.in_(("created", "moved"))))
        .outerjoin(visitada, and_(visitada.pipeline_id == coorte.c.funil,
                                  or_(*(visitada.name == nome for nome in nomes))))
        .group_by(coorte.c.id, coorte.c.funil, coorte.c.atual)
        .subquery()
    )
    alcance = {}
    for funil, ate, qtd in db.query(
        por_negocio.c.funil, por_negocio.c.ate, func.count()
    ).group_by(por_negocio.c.funil, por_negocio.c.ate):
        alcance.setdefault(funil, {})[ate] = qtd

    def sumiu(nome):
        outra = aliased(Stage)
        return and_(nome.isnot(None), ~exists().where(
            outra.pipeline_id == coorte.c.funil, outra.name == nome).correlate(DealEvent, coorte))

    fora = dict(
        db.query(coorte.c.funil, func.count(DealEvent.id))
        .select_from(coorte).join(DealEvent, DealEvent.deal_id == coorte.c.id)
        .filter(DealEvent.kind.in_(("created", "moved")), or_(*map(sumiu, nomes)))
        .group_by(coorte.c.funil).all())
    return alcance, fora


def _por_funil(db: Session, membro: Member, funis: list, periodo: Periodo) -> list:
    ids = [f.id for f in funis]
    abertos = _abertos_por_etapa(db, membro, ids)
    alcance, fora = _alcance(db, membro, ids, periodo)
    agora = utcnow().timestamp()
    saida = []
    for funil in funis:
        etapas, anterior = [], None
        for etapa in funil.stages:
            qtd, valor, desde = abertos.get(etapa.id, (0, 0, None))
            chegaram = sum(n for posicao, n in alcance.get(funil.id, {}).items()
                           if posicao >= etapa.position)
            etapas.append({
                "id": etapa.id, "name": etapa.name, "open": qtd, "value_cents": valor,
                "forecast_cents": valor * etapa.win_probability // 100,
                "avg_days": round(max(agora - desde, 0) / 86400, 1) if qtd else None,
                "reached": chegaram,
                "conversion": chegaram / anterior if anterior else None,
            })
            anterior = chegaram
        saida.append({"id": funil.id, "name": funil.name, "stages": etapas,
                      "unmatched_events": fora.get(funil.id, 0)})
    return saida


def _sem_acento(valor: str) -> str:
    base = unicodedata.normalize("NFKD", " ".join(valor.split()).casefold())
    return "".join(c for c in base if not unicodedata.combining(c))


def _motivos(db: Session, membro: Member, ids: list, periodo: Periodo) -> list:
    linhas = _negocios(
        db, membro, ids, Deal.lost_reason, func.count(Deal.id), func.sum(Deal.value_cents)
    ).filter(Deal.status == "lost", periodo.contem(Deal.closed_at)).group_by(Deal.lost_reason)
    grupos = {}
    # A grafia mostrada é a mais usada de cada grupo.
    for motivo, qtd, valor in sorted(linhas.all(), key=lambda l: (-l[1], l[0] or "")):
        grupo = grupos.setdefault(_sem_acento(motivo or ""), {
            "reason": motivo or "Sem motivo", "count": 0, "value_cents": 0})
        grupo["count"] += qtd
        grupo["value_cents"] += int(valor or 0)
    ordem = sorted(grupos.values(), key=lambda g: (-g["count"], -g["value_cents"], g["reason"]))
    if len(ordem) > LIMITE_DE_MOTIVOS:
        resto = ordem[LIMITE_DE_MOTIVOS - 1:]
        ordem = ordem[:LIMITE_DE_MOTIVOS - 1] + [{
            "reason": "Outros motivos", "count": sum(g["count"] for g in resto),
            "value_cents": sum(g["value_cents"] for g in resto)}]
    return ordem


def _atividades(db: Session, membro: Member, ids: list, periodo: Periodo,
                so_do_funil: bool) -> list:
    do_funil = Activity.deal_id.in_(_negocios(db, membro, ids, Deal.id).scalar_subquery())
    # Atividade de empresa não tem funil: só entra na visão de todos.
    escopo = do_funil if so_do_funil else or_(do_funil, and_(
        Activity.deal_id.is_(None), _nos_numeros(membro, Activity.user_id),
        Activity.user_id.in_(
            db.query(Member.user_id).filter(Member.org_id == membro.org_id).scalar_subquery())))
    linhas = (db.query(Activity.type, func.count(Activity.id))
              .filter(escopo, periodo.contem(Activity.completed_at))
              .group_by(Activity.type))
    return [{"type": tipo, "count": qtd} for tipo, qtd in sorted(linhas, key=lambda l: -l[1])]


# ── Atividades, equipe e orçamentos ──────────────────────────────────────────
def _quantos(*condicoes):
    return func.sum(case((and_(*condicoes), 1), else_=0))


def _visiveis(db: Session, membro: Member) -> list:
    """De quem são as linhas por pessoa: sem papel, o vendedor só enxerga a própria."""
    todos = membros_da_organizacao(db, membro.org_id, so_ativos=False)
    donos = alcance(db, membro, "reports", "team")
    return [m for m in todos if donos is None or m.user_id in donos]


def _linhas_de_atividade(db: Session, membro: Member, periodo: Periodo) -> list:
    """(pessoa, tipo, criadas, concluídas, atrasadas), sem notas."""
    da_organizacao = or_(
        Activity.deal_id.in_(db.query(Deal.id).filter(
            Deal.org_id == membro.org_id, _nos_numeros(membro, Deal.owner_id)).scalar_subquery()),
        and_(Activity.deal_id.is_(None), _nos_numeros(membro, Activity.user_id),
             Activity.user_id.in_(
            db.query(Member.user_id).filter(Member.org_id == membro.org_id).scalar_subquery())))
    criada = periodo.contem(Activity.created_at)
    concluida = periodo.contem(Activity.completed_at)
    atrasada = and_(Activity.completed_at.is_(None), periodo.contem(Activity.due_at),
                    Activity.due_at < utcnow())
    return (db.query(Activity.user_id, Activity.type, _quantos(criada), _quantos(concluida),
                     _quantos(atrasada))
            .filter(da_organizacao, Activity.type != "note", or_(criada, concluida, atrasada))
            .group_by(Activity.user_id, Activity.type).all())


def _atividades_do_periodo(db: Session, membro: Member, periodo: Periodo) -> dict:
    chaves = ("created", "completed", "overdue")
    totais, tipos, pessoas = dict.fromkeys(chaves, 0), {}, {}
    for usuario, tipo, *numeros in _linhas_de_atividade(db, membro, periodo):
        alvos = (totais, tipos.setdefault(tipo, dict.fromkeys(chaves, 0)),
                 pessoas.setdefault(usuario, dict.fromkeys(chaves, 0)))
        for chave, numero in zip(chaves, numeros):
            for alvo in alvos:
                alvo[chave] += int(numero or 0)

    def ordem(item):
        return (-item["completed"], -item["created"], item.get("name") or item.get("type"))

    return {
        "start": periodo.inicio, "end": periodo.fim, "totals": totais,
        "types": sorted(({"type": t, **n} for t, n in tipos.items()), key=ordem),
        "people": sorted(({"name": nome_do_membro(m), "active": m.active, **pessoas[m.user_id]}
                          for m in _visiveis(db, membro) if m.user_id in pessoas), key=ordem),
    }


def _equipe(db: Session, membro: Member, periodo: Periodo) -> dict:
    aberto = Deal.status == "open"
    ganho = and_(Deal.status == "won", periodo.contem(Deal.closed_at))
    perdido = and_(Deal.status == "lost", periodo.contem(Deal.closed_at))
    valor = lambda condicao: func.sum(case((condicao, Deal.value_cents), else_=0))  # noqa: E731
    negocios = {
        dono: [int(n or 0) for n in numeros] for dono, *numeros in db.query(
            Deal.owner_id, _quantos(aberto), valor(aberto), _quantos(ganho), valor(ganho),
            _quantos(perdido), valor(perdido),
        ).filter(Deal.org_id == membro.org_id).group_by(Deal.owner_id)
    }
    concluidas = {}
    for usuario, _, _, feitas, _ in _linhas_de_atividade(db, membro, periodo):
        concluidas[usuario] = concluidas.get(usuario, 0) + int(feitas or 0)

    linhas = []
    for m in _visiveis(db, membro):
        abertos, v_aberto, ganhos, v_ganho, perdidos, v_perdido = negocios.get(m.user_id, [0] * 6)
        feitas = concluidas.get(m.user_id, 0)
        if not (m.active or abertos or ganhos or perdidos or feitas):
            continue
        linhas.append({
            "name": nome_do_membro(m), "active": m.active,
            "open": {"count": abertos, "value_cents": v_aberto},
            "won": {"count": ganhos, "value_cents": v_ganho},
            "lost": {"count": perdidos, "value_cents": v_perdido},
            "win_rate": ganhos / (ganhos + perdidos) if ganhos + perdidos else None,
            "completed": feitas,
        })
    linhas.sort(key=lambda l: (-l["won"]["value_cents"], -l["open"]["value_cents"], l["name"]))
    return {"start": periodo.inicio, "end": periodo.fim, "people": linhas}


def _orcamentos(db: Session, membro: Member, periodo: Periodo) -> dict:
    do_periodo = (
        Quote.org_id == membro.org_id, periodo.contem(Quote.created_at),
        Quote.deal_id.in_(db.query(Deal.id).filter(
            Deal.org_id == membro.org_id, _nos_numeros(membro, Deal.owner_id)).scalar_subquery()))
    situacoes = {s: _soma() for s in SITUACOES}
    for situacao, qtd, soma in db.query(
        Quote.status, func.count(Quote.id), func.sum(Quote.total_cents)
    ).filter(*do_periodo).group_by(Quote.status):
        situacoes[situacao] = {"count": qtd, "value_cents": int(soma or 0)}

    avulso = case((QuoteItem.product_id.is_(None), QuoteItem.description))
    # Multiplicar por 0,01 evita a divisão inteira do SQLite; o centavo fecha por linha.
    valor = func.sum(func.round(QuoteItem.quantity * QuoteItem.unit_cents
                                * (100 - QuoteItem.discount_pct) * 0.01))
    produtos = (db.query(func.max(QuoteItem.description), func.sum(QuoteItem.quantity), valor)
                .join(Quote, Quote.id == QuoteItem.quote_id)
                .filter(*do_periodo, Quote.status == "approved")
                .group_by(QuoteItem.product_id, avulso)
                .order_by(valor.desc(), func.max(QuoteItem.description))
                .limit(LIMITE_DE_PRODUTOS).all())
    aprovados, recusados = situacoes["approved"]["count"], situacoes["rejected"]["count"]
    return {
        "start": periodo.inicio, "end": periodo.fim,
        "total": {chave: sum(s[chave] for s in situacoes.values()) for chave in _soma()},
        "statuses": [{"status": s, **n} for s, n in situacoes.items()],
        "approval_rate": aprovados / (aprovados + recusados) if aprovados + recusados else None,
        "products": [{"name": nome, "quantity": float(qtd), "value_cents": int(soma)}
                     for nome, qtd, soma in produtos],
    }


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("/sales")
def vendas(periodo: Periodo = Depends(), pipeline_id: Optional[int] = Query(None),
           db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    todos, escolhidos = _funis(db, membro, pipeline_id)
    ids = [f.id for f in escolhidos]
    resumo, meses = _resultado(db, membro, ids, periodo)
    return {
        "start": periodo.inicio, "end": periodo.fim, "pipeline_id": pipeline_id,
        "pipelines": [{"id": f.id, "name": f.name} for f in todos],
        "summary": resumo, "months": meses,
        "funnels": _por_funil(db, membro, escolhidos, periodo),
        "loss_reasons": _motivos(db, membro, ids, periodo),
        "activities": _atividades(db, membro, ids, periodo, pipeline_id is not None),
    }


def _data(valor: datetime) -> str:
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=UTC)
    return valor.astimezone(TZ).strftime("%d/%m/%Y")


@router.get("/activities")
def atividades(periodo: Periodo = Depends(), db: Session = Depends(get_db),
               membro: Member = Depends(membro_atual)):
    return _atividades_do_periodo(db, membro, periodo)


@router.get("/team")
def equipe(periodo: Periodo = Depends(), db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    return _equipe(db, membro, periodo)


@router.get("/quotes")
def orcamentos(periodo: Periodo = Depends(), db: Session = Depends(get_db),
               membro: Member = Depends(membro_atual)):
    return _orcamentos(db, membro, periodo)


def _reais(centavos: int) -> str:
    return f"{centavos // 100},{centavos % 100:02d}"


def _arquivo(nome: str, periodo: Periodo, linhas: list, cabecalhos: Optional[dict] = None):
    saida = io.StringIO()
    csv.writer(saida, delimiter=";").writerows(
        [_sanitize(c) if isinstance(c, str) else c for c in linha] for linha in linhas)
    return Response(
        saida.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="{nome}_{periodo.inicio}_{periodo.fim}.csv"',
                 **(cabecalhos or {})})


def _pessoa(p: dict) -> str:
    return _sanitize(p["name"]) + ("" if p["active"] else " (desativado)")


@router.get("/activities.csv")
def atividades_csv(periodo: Periodo = Depends(), db: Session = Depends(get_db),
                   membro: Member = Depends(exigir("reports.export"))):
    d = _atividades_do_periodo(db, membro, periodo)
    grupos = [("Tipo", TIPOS.get(t["type"], t["type"]), t) for t in d["types"]]
    grupos += [("Pessoa", _pessoa(p), p) for p in d["people"]]
    return _arquivo("atividades", periodo, [["Grupo", "Nome", "Criadas", "Concluídas", "Atrasadas"]]
                    + [[g, n, x["created"], x["completed"], x["overdue"]] for g, n, x in grupos])


@router.get("/team.csv")
def equipe_csv(periodo: Periodo = Depends(), db: Session = Depends(get_db),
               membro: Member = Depends(exigir("reports.export"))):
    linhas = [["Responsável", "Abertos", "Valor aberto (R$)", "Ganhos", "Valor ganho (R$)",
               "Perdidos", "Valor perdido (R$)", "Taxa de ganho (%)", "Atividades concluídas"]]
    for p in _equipe(db, membro, periodo)["people"]:
        taxa = p["win_rate"]
        linhas.append([
            _pessoa(p),
            *(v for k in ("open", "won", "lost")
              for v in (p[k]["count"], _reais(p[k]["value_cents"]))),
            "" if taxa is None else f"{taxa * 100:.1f}".replace(".", ","), p["completed"]])
    return _arquivo("equipe", periodo, linhas)


@router.get("/quotes.csv")
def orcamentos_csv(periodo: Periodo = Depends(), db: Session = Depends(get_db),
                   membro: Member = Depends(exigir("reports.export"))):
    d = _orcamentos(db, membro, periodo)
    linhas = [["Grupo", "Nome", "Quantidade", "Valor (R$)"]]
    linhas += [["Situação", SITUACOES[s["status"]], s["count"], _reais(s["value_cents"])]
               for s in d["statuses"]]
    linhas += [["Produto aprovado", p["name"], f'{p["quantity"]:g}'.replace(".", ","),
                _reais(p["value_cents"])] for p in d["products"]]
    return _arquivo("orcamentos", periodo, linhas)


@router.get("/sales.csv")
def vendas_csv(periodo: Periodo = Depends(), pipeline_id: Optional[int] = Query(None),
               db: Session = Depends(get_db),
               membro: Member = Depends(exigir("reports.export"))):
    """Negócios encerrados no período, do mais recente para o mais antigo."""
    ids = [f.id for f in _funis(db, membro, pipeline_id)[1]]
    linhas = (
        _negocios(db, membro, ids, Deal, Lead.company_name, Lead.domain, Contact.name,
                  Pipeline.name, Stage.name)
        .join(Pipeline, Pipeline.id == Stage.pipeline_id)
        .outerjoin(Lead, Lead.id == Deal.lead_id)
        .outerjoin(Contact, and_(Contact.id == Deal.contact_id, Contact.org_id == membro.org_id))
        .filter(Deal.status.in_(("won", "lost")), periodo.contem(Deal.closed_at),
                condicao(membro, "deals.view", Deal.owner_id))
        .order_by(Deal.closed_at.desc(), Deal.id.desc())
        .limit(LIMITE_DO_CSV + 1).all()
    )
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";")
    escritor.writerow(["Negócio", "Empresa", "Pessoa", "Funil", "Etapa", "Situação",
                       "Valor (R$)", "Criado em", "Encerrado em", "Ciclo (dias)",
                       "Motivo da perda"])
    for n, empresa, dominio, pessoa, funil, etapa in linhas[:LIMITE_DO_CSV]:
        textos = [n.title, empresa or dominio or "", pessoa or "", funil, etapa]
        escritor.writerow([
            *(_sanitize(t) for t in textos),
            "Ganho" if n.status == "won" else "Perdido",
            f"{n.value_cents // 100},{n.value_cents % 100:02d}",
            _data(n.created_at), _data(n.closed_at), (n.closed_at - n.created_at).days,
            _sanitize(n.lost_reason or ""),
        ])
    cabecalhos = {"Content-Disposition":
                  f'attachment; filename="vendas_{periodo.inicio}_{periodo.fim}.csv"'}
    if len(linhas) > LIMITE_DO_CSV:
        cabecalhos["X-Truncated"] = str(LIMITE_DO_CSV)
    return Response(saida.getvalue().encode("utf-8-sig"),
                    media_type="text/csv; charset=utf-8", headers=cabecalhos)
