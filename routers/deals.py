"""Funil de negócios: funis e etapas, quadro, negócio, notas e tarefas."""
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import (
    AfterValidator, AwareDatetime, BaseModel, BeforeValidator, Field, model_validator,
)
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Query as Consulta, Session, joinedload, object_session, selectinload

from middleware.auth import get_current_user
from models.database import (
    HIDDEN_LEAD_STATUSES, Activity, Company, Contact, Deal, DealEvent, DealFile, EmailMessage, Lead,
    Member, Org, Pipeline, Quote, QuoteItem, Stage, Tag, deal_tags, get_db, utcnow,
)
from models.schemas import ActivityOut
from services import cnpj as cartoes, participantes
from services.atividades import ano_razoavel
from services.busca import contem
from services.cadastros import validar_opcao
from services.campos import Valores, campos_para_tela, nomes_alterados, validar_campos
from services.consentimentos import base_padrao
from services.contatos import (
    AVISO_BLOQUEIO, DadosDoContato, Telefone, buscar_duplicado, esta_bloqueado, novo_contato,
    opcional,
)
from services.empresas import da_organizacao, empresa_parecida, nova_empresa, validar_site
from services.entrada import sem_nulo, texto
from services.equipe import atualizar_identidade, membros_da_organizacao, nome_do_membro
from services.etiquetas import desligar, exigir_etiquetas, ligar, resumo, soltar_todas
from services.filtros import aplicar_filtro, filtro_pedido
from services.linha_do_negocio import SEM_RESPONSAVEL, evento_para_tela, linha_do_tempo
from services.notificacoes import avisar
from services.permissoes import (
    alcance, condicao, condicao_de_empresas, conferir, exigir, pode, pode_mexer,
)
from services.tarefas_de_etapa import ao_entrar_na_etapa, preparar_lote
from services.orgs import etapas_padrao, membro_do_usuario

router = APIRouter(prefix="/api", tags=["deals"])

VALOR_MAXIMO = 10 ** 13
#: Teto do quadro: acima disso a tela pede filtro em vez de travar o navegador.
LIMITE_DO_QUADRO = 500


# ── Entrada ──────────────────────────────────────────────────────────────────
Titulo = Annotated[str, Field(max_length=200), AfterValidator(texto)]
Nome = Annotated[str, Field(max_length=120), AfterValidator(texto)]
Motivo = Annotated[str, Field(max_length=300), AfterValidator(sem_nulo)]
Centavos = Annotated[int, Field(ge=0, le=VALOR_MAXIMO)]
Usuario = Annotated[str, Field(min_length=1, max_length=36), AfterValidator(sem_nulo)]


def _dia(valor):
    """Só "AAAA-MM-DD": o pydantic aceitaria também número e data com hora."""
    if valor in (None, ""):
        return None
    if not isinstance(valor, str) or len(valor) != 10:
        raise ValueError("informe uma data")
    dia = date.fromisoformat(valor)
    if not 1900 <= dia.year <= 2200:
        raise ValueError("data fora do intervalo aceito")
    return dia


Previsao = Annotated[Optional[date], BeforeValidator(_dia)]
Origem = Annotated[str, Field(max_length=60), AfterValidator(sem_nulo),
                   AfterValidator(lambda v: " ".join(v.split()) or None)]


class StageIn(BaseModel):
    id: Optional[int] = None
    name: Nome
    win_probability: int = Field(0, ge=0, le=100)
    stale_days: Optional[int] = Field(None, ge=1, le=3650)


class PipelineCreate(BaseModel):
    name: Nome


class PipelineUpdate(BaseModel):
    name: Nome
    stages: List[StageIn] = Field(min_length=1, max_length=20)


def _cnpj_valido(valor: str) -> str:
    if (cnpj := cartoes.validar(valor)) is None:
        raise ValueError("CNPJ inválido. Confira os números")
    return cnpj


class NovaEmpresa(BaseModel):
    name: Titulo
    domain: Annotated[Optional[str], Field(max_length=300), opcional(validar_site)] = None
    cnpj: Annotated[Optional[str], Field(max_length=30), opcional(_cnpj_valido)] = None
    phone: Telefone = None


class DealCreate(BaseModel):
    title: Titulo
    value_cents: Centavos = 0
    stage_id: Optional[int] = None
    lead_id: Optional[int] = None
    contact_id: Optional[int] = None
    new_company: Optional[NovaEmpresa] = None
    new_contact: Optional[DadosDoContato] = None
    expected_close: Previsao = None
    source: Optional[Origem] = None
    custom: Optional[Valores] = None
    allow_duplicate: bool = False

    @model_validator(mode="after")
    def _escolhe_ou_cria(self):
        if (self.new_company and self.lead_id) or (self.new_contact and self.contact_id):
            raise ValueError("escolha um cadastro existente ou crie um novo, não os dois")
        return self


class DealUpdate(BaseModel):
    title: Optional[Titulo] = None
    value_cents: Optional[Centavos] = None
    lead_id: Optional[int] = None
    contact_id: Optional[int] = None
    expected_close: Previsao = None
    source: Optional[Origem] = None
    custom: Optional[Valores] = None


class DealMove(BaseModel):
    from_stage_id: int
    to_stage_id: int


class DealClose(BaseModel):
    status: Literal["won", "lost", "open"]
    reason: Optional[Motivo] = None


class DealBulk(BaseModel):
    ids: List[int] = Field(min_length=1, max_length=LIMITE_DO_QUADRO)
    action: Literal["move", "won", "lost", "open", "delete", "add_tags", "remove_tags", "set_owner"]
    to_stage_id: Optional[int] = None
    reason: Optional[Motivo] = None
    tag_ids: List[int] = Field(default=[], max_length=20)
    owner_id: Optional[Usuario] = None


class OwnerChange(BaseModel):
    owner_id: Usuario


class DealActivity(BaseModel):
    type: Literal["note", "task", "call", "email", "meeting"]
    notes: Annotated[str, Field(max_length=5000), AfterValidator(sem_nulo)] = ""
    due_at: Optional[Annotated[AwareDatetime, AfterValidator(ano_razoavel)]] = None
    assignee_id: Optional[Usuario] = None
    participant_ids: List[Usuario] = Field(default=[], max_length=participantes.LIMITE)


# ── Acesso ───────────────────────────────────────────────────────────────────
def _exigir_ativo(membro: Member) -> None:
    if not membro.active:
        raise HTTPException(status_code=403, detail="Seu acesso a esta equipe foi desativado.")


def membro_atual(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> Member:
    membro = membro_do_usuario(db, current_user.get("sub"))
    _exigir_ativo(membro)
    if atualizar_identidade(membro, current_user):
        db.commit()
    return membro


def _pode_editar(membro: Member, negocio: Deal, acao: str = "edit") -> bool:
    return pode_mexer(object_session(negocio), membro, f"deals.{acao}", negocio.owner_id)


def _negocio(db: Session, membro: Member, deal_id: int, editar: bool = False,
             acao: str = "edit") -> Deal:
    """
    O negócio, se for da organização e a pessoa puder ver. Para editar, a linha vem travada: duas
    mudanças simultâneas se enfileiram e a segunda enxerga a primeira.
    """
    consulta = db.query(Deal).filter(Deal.id == deal_id, Deal.org_id == membro.org_id,
                                     condicao(membro, "deals.view", Deal.owner_id))
    if editar:
        consulta = consulta.with_for_update()
    negocio = consulta.first()
    if negocio is None:
        raise HTTPException(status_code=404, detail="Negócio não encontrado.")
    if editar and not _pode_editar(membro, negocio, acao):
        conferir(membro, f"deals.{acao}")
        raise HTTPException(status_code=403, detail="Só o responsável pode alterar este negócio.")
    return negocio


def negocio_para_editar(db: Session, user_id: str, deal_id: int) -> Deal:
    membro = membro_do_usuario(db, user_id)
    _exigir_ativo(membro)
    return _negocio(db, membro, deal_id, editar=True)


def travar_organizacao(db: Session, membro: Member) -> None:
    """
    Enfileira criações e exclusões que dependem de contar o que já existe.
    Com `key_share`, quem só grava algo ligado à organização (um aviso, por
    exemplo) não espera por esta trava, e as duas partes não se prendem.
    """
    org_id = membro.org_id
    db.query(Org.id).filter(Org.id == org_id).with_for_update(key_share=True).one()
    # Na espera, a pessoa pode ter trocado de equipe ou perdido o acesso.
    db.refresh(membro)
    _exigir_ativo(membro)
    if membro.org_id != org_id:
        raise HTTPException(status_code=409, detail="Sua equipe mudou. Recarregue a página.")


def _funil(db: Session, membro: Member, pipeline_id: int, editar: bool = False) -> Pipeline:
    consulta = db.query(Pipeline).filter(
        Pipeline.id == pipeline_id, Pipeline.org_id == membro.org_id)
    if editar:
        conferir(membro, "crm.manage")
        consulta = consulta.with_for_update()
    funil = consulta.first()
    if funil is None:
        raise HTTPException(status_code=404, detail="Funil não encontrado.")
    return funil


def _etapa(db: Session, membro: Member, stage_id: Optional[int]) -> Stage:
    etapa = (
        db.query(Stage).join(Pipeline, Pipeline.id == Stage.pipeline_id)
        .filter(Stage.id == stage_id, Pipeline.org_id == membro.org_id)
        # Segura a etapa: ninguém a remove antes de o negócio ser gravado nela.
        .with_for_update(read=True, key_share=True, of=Stage).first()
    )
    if etapa is None:
        raise HTTPException(status_code=422, detail="Etapa inválida.")
    return etapa


def _exigir_empresa(db: Session, membro: Member, lead_id: Optional[int]) -> Optional[Lead]:
    if lead_id is None:
        return None
    empresa = db.query(Lead).filter(Lead.id == lead_id, condicao_de_empresas(membro)).first()
    if empresa is None:
        raise HTTPException(status_code=422, detail="Empresa não encontrada.")
    return empresa


def _exigir_contato(db: Session, membro: Member, contact_id: Optional[int]) -> None:
    if contact_id is not None and not db.query(Contact.id).filter(
        Contact.id == contact_id, Contact.org_id == membro.org_id,
        condicao(membro, "contacts.view", Contact.owner_id)
    ).first():
        raise HTTPException(status_code=422, detail="Pessoa não encontrada.")


def novo_responsavel(db: Session, membro: Member, user_id: Optional[str]) -> Member:
    """Segura o membro: ele não é desativado enquanto recebe os registros."""
    if not user_id:
        raise HTTPException(status_code=422, detail="Escolha o responsável.")
    pessoa = (db.query(Member).filter(Member.user_id == user_id, Member.org_id == membro.org_id)
              .with_for_update(read=True).first())
    if pessoa is None:
        raise HTTPException(status_code=404, detail="Responsável não encontrado na equipe.")
    if not pessoa.active:
        raise HTTPException(status_code=422, detail="Esta pessoa está desativada na equipe.")
    return pessoa


def etiquetas_do_lote(db: Session, membro: Member, tag_ids: List[int]) -> List[int]:
    if not tag_ids:
        raise HTTPException(status_code=422, detail="Escolha ao menos uma etiqueta.")
    return exigir_etiquetas(db, membro.org_id, tag_ids)


def _exigir_aberto(negocio: Deal) -> None:
    if negocio.status != "open":
        raise HTTPException(status_code=409, detail="Negócio encerrado. Reabra para alterar.")


# ── Mudanças ─────────────────────────────────────────────────────────────────
def _registrar(db: Session, negocio: Deal, membro: Member, kind: str, **detalhe) -> None:
    db.add(DealEvent(deal_id=negocio.id, user_id=membro.user_id, kind=kind, detail=detalhe))


def _mover(db: Session, membro: Member, negocio: Deal, destino: Stage) -> None:
    if destino.id == negocio.stage_id:
        return
    _registrar(db, negocio, membro, "moved", **{"from": negocio.stage.name, "to": destino.name})
    negocio.stage = destino
    negocio.stage_since = utcnow()
    ao_entrar_na_etapa(db, negocio)


def _trocar_responsavel(db: Session, membro: Member, negocios: List[Deal], novo: Member) -> None:
    mudam = [n for n in negocios if n.owner_id != novo.user_id]
    # As tarefas em aberto do responsável vão junto: elas aparecem na fila dele.
    # A que foi passada a outra pessoa da equipe continua com ela.
    dono = (select(Deal.owner_id).where(Deal.id == Activity.deal_id)
            .correlate(Activity).scalar_subquery())
    db.query(Activity).filter(
        Activity.deal_id.in_([n.id for n in mudam]), Activity.type != "note",
        Activity.completed_at.is_(None), Activity.user_id == dono,
    ).update({Activity.user_id: novo.user_id}, synchronize_session=False)
    for negocio in mudam:
        _registrar(db, negocio, membro, "edited", owner_id=[negocio.owner_id, novo.user_id])
        negocio.owner_id = novo.user_id
    if mudam and novo.user_id != membro.user_id:
        unico = len(mudam) == 1
        avisar(db, membro.org_id, novo.user_id, "deal_assigned",
               f"Você recebeu o negócio {mudam[0].title}" if unico
               else f"Você recebeu {len(mudam)} negócios",
               f"negocio-{mudam[0].id}" if unico else "negocios")


def _motivo(texto: Optional[str]) -> str:
    motivo = " ".join((texto or "").split())
    if not motivo:
        raise HTTPException(status_code=422, detail="Diga por que o negócio foi perdido.")
    return motivo


def _encerrar(db: Session, membro: Member, negocio: Deal, status: str,
              motivo: Optional[str]) -> None:
    negocio.status = status
    negocio.lost_reason = motivo
    if status == "open":
        negocio.closed_at = None
        negocio.stage_since = utcnow()
        _registrar(db, negocio, membro, "reopened")
    else:
        negocio.closed_at = utcnow()
        _registrar(db, negocio, membro, status, **({"reason": motivo} if motivo else {}))


def _apagar(db: Session, ids: List[int]) -> None:
    # O SQLite não aplica a cascata: sem isto orçamentos e arquivos ficariam soltos.
    db.query(EmailMessage).filter(EmailMessage.deal_id.in_(ids)).update(
        {EmailMessage.deal_id: None}, synchronize_session=False)
    db.query(QuoteItem).filter(QuoteItem.quote_id.in_(
        db.query(Quote.id).filter(Quote.deal_id.in_(ids)))).delete(synchronize_session=False)
    soltar_todas(db, deal_tags, ids)
    participantes.soltar(db, Activity.deal_id.in_(ids))
    for coluna in (Quote.deal_id, DealFile.deal_id, DealEvent.deal_id, Activity.deal_id, Deal.id):
        db.query(coluna.class_).filter(coluna.in_(ids)).delete(synchronize_session=False)


def _gravar_funil(db: Session, recusa: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=recusa)


# ── Saída ────────────────────────────────────────────────────────────────────
def utc_na_saida(data: Optional[datetime]) -> Optional[datetime]:
    """O SQLite devolve sem fuso; sem o "+00:00" o navegador leria hora local."""
    return data.replace(tzinfo=UTC) if data and data.tzinfo is None else data


def nomes_da_equipe(db: Session, org_id: str) -> dict:
    """Inclui os desativados: o que ficou com eles continua mostrando de quem é."""
    return {m.user_id: nome_do_membro(m)
            for m in membros_da_organizacao(db, org_id, so_ativos=False)}


def responsavel(nomes: dict, user_id: str) -> dict:
    return {"id": user_id, "name": nomes.get(user_id, SEM_RESPONSAVEL)}


def _contato_na_saida(db: Session, membro: Member, c: Optional[Contact]) -> Optional[dict]:
    """Quem vê o negócio sabe com quem ele é; os dados da pessoa, só quem pode vê-la."""
    if c is None:
        return None
    ve = pode_mexer(db, membro, "contacts.view", c.owner_id)
    return {"id": c.id, "name": c.name, "hidden": not ve, "email": c.email if ve else None,
            "phone": c.phone_e164 if ve else None, "whatsapp": c.whatsapp if ve else None}


def _saida(db: Session, membro: Member, n: Deal, proxima: Optional[datetime] = None,
           nomes: Optional[dict] = None) -> dict:
    """Na lista, `nomes` vem pronto para não consultar a equipe a cada linha."""
    nomes = nomes_da_equipe(db, n.org_id) if nomes is None else nomes
    return {
        "id": n.id, "title": n.title, "value_cents": n.value_cents, "currency": n.currency,
        "status": n.status, "stage_id": n.stage_id, "lost_reason": n.lost_reason,
        "expected_close": n.expected_close, "source": n.source,
        "created_at": utc_na_saida(n.created_at), "closed_at": utc_na_saida(n.closed_at),
        "stage_since": utc_na_saida(n.stage_since), "next_due_at": utc_na_saida(proxima),
        "lead": {"id": n.lead.id, "name": n.lead.company_name or n.lead.domain,
                 "domain": n.lead.domain} if n.lead else None,
        "contact": _contato_na_saida(db, membro, n.contact),
        "owner": responsavel(nomes, n.owner_id), "tags": [resumo(t) for t in n.tags],
    }


def _saida_do_funil(p: Pipeline) -> dict:
    return {"id": p.id, "name": p.name, "stages": [
        {"id": s.id, "name": s.name, "win_probability": s.win_probability,
         "stale_days": s.stale_days} for s in p.stages]}


# ── Equipe ───────────────────────────────────────────────────────────────────
@router.get("/members")
def listar_membros(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """Quem pode ser responsável. E-mail e papel ficam na tela de equipe."""
    return [{"id": m.user_id, "name": nome_do_membro(m), "me": m.user_id == membro.user_id}
            for m in membros_da_organizacao(db, membro.org_id)]


# ── Funis e etapas ───────────────────────────────────────────────────────────
@router.get("/pipelines")
def listar_funis(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    funis = db.query(Pipeline).filter(Pipeline.org_id == membro.org_id).order_by(Pipeline.id)
    return [_saida_do_funil(p) for p in funis]


@router.post("/pipelines", status_code=201)
def criar_funil(body: PipelineCreate, db: Session = Depends(get_db),
                membro: Member = Depends(exigir("crm.manage"))):
    funil = Pipeline(org_id=membro.org_id, name=body.name, stages=etapas_padrao())
    db.add(funil)
    _gravar_funil(db, "Já existe um funil com esse nome.")
    return _saida_do_funil(funil)


@router.put("/pipelines/{pipeline_id}")
def salvar_funil(pipeline_id: int, body: PipelineUpdate, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    """Recebe o funil inteiro: a ordem da lista é a ordem das etapas."""
    funil = _funil(db, membro, pipeline_id, editar=True)
    atuais = {s.id: s for s in funil.stages}
    enviados = [s.id for s in body.stages if s.id is not None]
    if len(set(enviados)) != len(enviados) or not set(enviados) <= set(atuais):
        raise HTTPException(status_code=409,
                            detail="As etapas mudaram enquanto você editava. Abra de novo.")
    nomes = [s.name.casefold() for s in body.stages]
    if len(set(nomes)) != len(nomes):
        raise HTTPException(status_code=422, detail="Há duas etapas com o mesmo nome.")

    saem = [s for i, s in atuais.items() if i not in enviados]
    # Trava antes de contar: quem está movendo um negócio para cá termina antes.
    db.query(Stage.id).filter(Stage.id.in_([s.id for s in saem])).with_for_update().all()
    for etapa in saem:
        if db.query(Deal.id).filter(Deal.stage_id == etapa.id).first():
            raise HTTPException(status_code=409, detail=(
                f"A etapa {etapa.name} ainda tem negócios (contando ganhos e perdidos). "
                "Mova-os antes de remover."))
    funil.name = body.name
    for etapa in saem:
        funil.stages.remove(etapa)
    # Posição é única: vai para uma faixa livre antes de assumir a definitiva.
    for etapa in funil.stages:
        etapa.position = -1 - etapa.position
    ocupado = "Já existe um funil com esse nome, ou a etapa removida recebeu um negócio agora."
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=ocupado)
    for posicao, dados in enumerate(body.stages):
        etapa = atuais.get(dados.id)
        if etapa is None:
            etapa = Stage(pipeline_id=funil.id)
            db.add(etapa)
        etapa.position = posicao
        etapa.name = dados.name
        etapa.win_probability = dados.win_probability
        etapa.stale_days = dados.stale_days
    _gravar_funil(db, ocupado)
    db.refresh(funil)
    return _saida_do_funil(funil)


@router.delete("/pipelines/{pipeline_id}", status_code=204)
def excluir_funil(pipeline_id: int, db: Session = Depends(get_db),
                  membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    funil = _funil(db, membro, pipeline_id, editar=True)
    if db.query(Pipeline).filter(Pipeline.org_id == membro.org_id).count() == 1:
        raise HTTPException(status_code=409, detail="Este é o seu único funil.")
    recusa = "Este funil ainda tem negócios. Mova-os ou exclua-os antes."
    db.query(Stage.id).filter(Stage.pipeline_id == funil.id).with_for_update().all()
    if (db.query(Deal.id).join(Stage, Stage.id == Deal.stage_id)
            .filter(Stage.pipeline_id == funil.id).first()):
        raise HTTPException(status_code=409, detail=recusa)
    db.delete(funil)
    _gravar_funil(db, recusa)


# ── Quadro e lista ───────────────────────────────────────────────────────────
def _tarefa_aberta(*condicoes):
    return exists().where(
        Activity.deal_id == Deal.id, Activity.type != "note",
        Activity.completed_at.is_(None), Activity.due_at.isnot(None), *condicoes)


def _filtro_de_atencao(atencao: str, funil: Pipeline):
    agora = utcnow()
    if atencao == "overdue":
        return _tarefa_aberta(Activity.due_at < agora)
    if atencao == "no_task":
        return ~_tarefa_aberta()
    return or_(False, *(
        and_(Deal.stage_id == s.id, Deal.stage_since < agora - timedelta(days=s.stale_days))
        for s in funil.stages if s.stale_days))


def filtros_do_quadro(
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    min_cents: Optional[int] = Query(None, ge=0, le=VALOR_MAXIMO),
    max_cents: Optional[int] = Query(None, ge=0, le=VALOR_MAXIMO),
    attention: Optional[Literal["overdue", "no_task", "stale"]] = Query(None),
    tag_id: Optional[int] = Query(None),
    owner_id: Annotated[str, Query(max_length=36), AfterValidator(sem_nulo)] = "",
    filtro_json: Optional[str] = Query(None, alias="filter", max_length=12000),
    filter_id: Optional[int] = Query(None, ge=1, le=2 ** 31 - 1),
) -> dict:
    return dict(q=q.strip(), min_cents=min_cents, max_cents=max_cents, attention=attention,
                tag_id=tag_id, owner_id=owner_id, filter=filtro_json, filter_id=filter_id)


def consulta_de_negocios(db: Session, membro: Member, funil: Pipeline, f: dict) -> Consulta:
    """Negócios do funil que passam nos filtros, em qualquer situação."""
    consulta = (db.query(Deal).join(Stage, Stage.id == Deal.stage_id)
                .outerjoin(Lead, Lead.id == Deal.lead_id)
                .filter(Deal.org_id == membro.org_id, Stage.pipeline_id == funil.id,
                        condicao(membro, "deals.view", Deal.owner_id)))
    if f["q"]:
        consulta = consulta.filter(or_(*(
            contem(campo, f["q"]) for campo in (Deal.title, Lead.company_name, Lead.domain))))
    if f["min_cents"] is not None:
        consulta = consulta.filter(Deal.value_cents >= f["min_cents"])
    if f["max_cents"] is not None:
        consulta = consulta.filter(Deal.value_cents <= f["max_cents"])
    if f["attention"]:
        consulta = consulta.filter(_filtro_de_atencao(f["attention"], funil))
    if f["tag_id"] is not None:
        consulta = consulta.filter(Deal.tags.any(Tag.id == f["tag_id"]))
    if f["owner_id"]:
        consulta = consulta.filter(Deal.owner_id == dono_do_filtro(membro, f["owner_id"]))
    filtro, f["warnings"] = filtro_pedido("deal", f["filter"], f["filter_id"], membro, db)
    return aplicar_filtro(consulta, "deal", filtro, membro, db)


def dono_do_filtro(membro: Member, owner_id: str) -> str:
    return membro.user_id if owner_id == "me" else owner_id


@router.get("/deals")
def quadro(
    status: Literal["open", "won", "lost"] = Query("open"),
    pipeline_id: Optional[int] = Query(None),
    filtros: dict = Depends(filtros_do_quadro),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """O funil com os negócios de uma situação e o total de cada situação."""
    funis = (db.query(Pipeline).filter(Pipeline.org_id == membro.org_id)
             .order_by(Pipeline.id).all())
    funil = next((p for p in funis if pipeline_id in (None, p.id)), None)
    if funil is None:
        raise HTTPException(status_code=404, detail="Funil não encontrado.")

    base = consulta_de_negocios(db, membro, funil, filtros)
    totais = {s: {"count": 0, "value_cents": 0} for s in ("open", "won", "lost")}
    for situacao, qtd, valor in (
        base.with_entities(Deal.status, func.count(Deal.id), func.sum(Deal.value_cents))
        .group_by(Deal.status)
    ):
        totais[situacao] = {"count": qtd, "value_cents": int(valor or 0)}
    previsto = (base.filter(Deal.status == "open")
                .with_entities(func.sum(Deal.value_cents * Stage.win_probability)).scalar())

    negocios = (base.filter(Deal.status == status)
                .options(joinedload(Deal.lead), joinedload(Deal.contact), selectinload(Deal.tags))
                .order_by(Deal.updated_at.desc(), Deal.id.desc())
                .limit(LIMITE_DO_QUADRO).all())
    proximas = dict(
        db.query(Activity.deal_id, func.min(Activity.due_at))
        .filter(Activity.deal_id.in_([n.id for n in negocios]), Activity.type != "note",
                Activity.completed_at.is_(None), Activity.due_at.isnot(None))
        .group_by(Activity.deal_id).all())
    nomes = nomes_da_equipe(db, membro.org_id)
    return {"pipeline": _saida_do_funil(funil),
            "pipelines": [_saida_do_funil(p) for p in funis],
            "totals": totais, "forecast_cents": int(previsto or 0) // 100,
            "can_configure": pode(membro, "crm.manage"),
            "can_create": pode(membro, "deals.create"),
            "can_bulk_delete": membro.role == "admin", "filter_warnings": filtros["warnings"],
            "deals": [_saida(db, membro, n, proximas.get(n.id), nomes) for n in negocios]}


@router.post("/deals/bulk")
def em_lote(body: DealBulk, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Aplica a ação aos que a aceitam e diz quantos ficaram de fora."""
    if body.action == "delete" and membro.role != "admin":
        raise HTTPException(status_code=403,
                            detail="Só um administrador pode excluir vários negócios de uma vez.")
    destino = _etapa(db, membro, body.to_stage_id) if body.action == "move" else None
    motivo = (validar_opcao(db, membro.org_id, "lost_reason", _motivo(body.reason))
              if body.action == "lost" else None)
    mexe_em_etiqueta = body.action in ("add_tags", "remove_tags")
    etiquetas = etiquetas_do_lote(db, membro, body.tag_ids) if mexe_em_etiqueta else []
    novo = novo_responsavel(db, membro, body.owner_id) if body.action == "set_owner" else None
    negocios = (db.query(Deal).filter(Deal.id.in_(body.ids), Deal.org_id == membro.org_id)
                .order_by(Deal.id).with_for_update().all())
    donos = alcance(db, membro, "deals", "delete" if body.action == "delete" else "edit")
    negocios = [n for n in negocios if donos is None or n.owner_id in donos]
    if body.action not in ("delete", "add_tags", "remove_tags", "set_owner"):
        negocios = [n for n in negocios if (n.status == "open") != (body.action == "open")]
    ids = [n.id for n in negocios]
    if destino:
        preparar_lote(db, [n for n in negocios if n.stage_id != destino.id], destino)
    if body.action == "delete":
        _apagar(db, ids)
    elif mexe_em_etiqueta:
        (ligar if body.action == "add_tags" else desligar)(db, deal_tags, ids, etiquetas)
    elif novo:
        _trocar_responsavel(db, membro, negocios, novo)
    else:
        for negocio in negocios:
            if destino:
                _mover(db, membro, negocio, destino)
            else:
                _encerrar(db, membro, negocio, body.action, motivo)
    db.commit()
    return {"done": len(ids), "skipped": len(set(body.ids)) - len(ids)}


# ── Um negócio ───────────────────────────────────────────────────────────────
def _parecido(db: Session, membro: Member, body: DealCreate) -> Optional[Deal]:
    """Outro negócio aberto da mesma empresa ou, sem empresa, de mesmo nome."""
    abertos = db.query(Deal).filter(Deal.org_id == membro.org_id, Deal.status == "open")
    if body.lead_id is not None:
        return abertos.filter(Deal.lead_id == body.lead_id).order_by(Deal.id.desc()).first()
    nome = body.title.casefold()
    return next((n for n in abertos.filter(Deal.lead_id.is_(None))
                 if n.title.casefold() == nome), None)


def _empresa_do_cnpj(db: Session, membro: Member, cnpj: Optional[str]) -> Optional[Lead]:
    ids, dominios = cartoes.fichas_do_cnpj(db, cnpj) if cnpj else ([], [])
    if not ids and not dominios:
        return None
    achadas = db.query(Lead).filter(
        da_organizacao(membro.user_id), or_(Lead.id.in_(ids), Lead.domain.in_(dominios)),
        Lead.status.notin_(HIDDEN_LEAD_STATUSES)).order_by(Lead.id)
    # Um vínculo trocado deixa a ficha apontando para outro CNPJ.
    return next((e for e in achadas if cartoes.cnpj_da_ficha(db, e)[0] == cnpj), None)


def _repetidos(db: Session, membro: Member, body: DealCreate) -> List[dict]:
    """
    Devolve todos de uma vez: a pessoa confirma sabendo tudo o que se repete. O
    que ela não pode ver vem sem número e sem nome.
    """
    def ve(modelo, id_, condicao_):
        return db.query(modelo.id).filter(modelo.id == id_, condicao_).first() is not None

    def achado(tipo, id_, nome, visivel):
        return {"kind": tipo, "id": id_ if visivel else None, "name": nome if visivel else None}

    achados = []
    if body.new_company:
        nova = body.new_company
        empresa = (_empresa_do_cnpj(db, membro, nova.cnpj)
                   or empresa_parecida(db, membro.user_id, nova.name, nova.domain))
        if empresa:
            achados.append(achado("company", empresa.id, empresa.company_name or empresa.domain,
                                  ve(Lead, empresa.id, condicao_de_empresas(membro))))
    elif negocio := _parecido(db, membro, body):
        achados.append(achado("deal", negocio.id, negocio.title, ve(
            Deal, negocio.id, condicao(membro, "deals.view", Deal.owner_id))))
    if body.new_contact:
        pessoa = buscar_duplicado(db, membro.org_id, body.new_contact.model_dump())
        if pessoa:
            achados.append(achado("contact", pessoa.id, pessoa.name, ve(
                Contact, pessoa.id, condicao(membro, "contacts.view", Contact.owner_id))))
    return achados


@router.post("/deals", status_code=201)
def criar(body: DealCreate, db: Session = Depends(get_db),
          membro: Member = Depends(exigir("deals.create"))):
    if body.new_company:
        conferir(membro, "companies.create")
    if body.new_contact:
        conferir(membro, "contacts.create")
    travar_organizacao(db, membro)
    if body.stage_id is not None:
        etapa = _etapa(db, membro, body.stage_id)
    else:
        etapa = (db.query(Stage).join(Pipeline, Pipeline.id == Stage.pipeline_id)
                 .filter(Pipeline.org_id == membro.org_id)
                 .order_by(Pipeline.id, Stage.position).first())
    _exigir_empresa(db, membro, body.lead_id)
    _exigir_contato(db, membro, body.contact_id)
    if body.new_contact and esta_bloqueado(db, body.new_contact.email, body.new_contact.phone):
        raise HTTPException(status_code=422, detail=AVISO_BLOQUEIO)
    custom = validar_campos(db, membro.org_id, "deal", body.custom)
    origem = validar_opcao(db, membro.org_id, "source", body.source) if body.source else None
    if body.new_contact:
        body.new_contact.source = validar_opcao(
            db, membro.org_id, "source", body.new_contact.source)
        if "legal_basis" not in body.new_contact.model_fields_set:
            body.new_contact.legal_basis = base_padrao(db, membro.org_id)
    if not body.allow_duplicate and (iguais := _repetidos(db, membro, body)):
        raise HTTPException(status_code=409, detail={
            "message": "Já existe cadastro parecido.", "duplicates": iguais})

    # Tudo no mesmo commit: se o negócio falhar, não sobra empresa nem pessoa solta.
    lead_id, contact_id = body.lead_id, body.contact_id
    if body.new_company:
        empresa = nova_empresa(membro.user_id, body.new_company.name, body.new_company.domain)
        empresa.phone = body.new_company.phone
        db.add(empresa)
        db.flush()
        lead_id = empresa.id
        if body.new_company.cnpj:
            # `cartoes.ligar` grava na hora; aqui o vínculo entra na mesma transação.
            db.add(Company(domain=cartoes._chave_vinculo(empresa), cnpj=body.new_company.cnpj))
    if body.new_contact:
        pessoa = novo_contato(membro, body.new_contact, lead_id)
        db.add(pessoa)
        db.flush()
        contact_id = pessoa.id
    negocio = Deal(org_id=membro.org_id, owner_id=membro.user_id, stage_id=etapa.id,
                   lead_id=lead_id, contact_id=contact_id, title=body.title,
                   value_cents=body.value_cents, custom=custom,
                   expected_close=body.expected_close, source=origem)
    db.add(negocio)
    db.flush()
    _registrar(db, negocio, membro, "created", stage=etapa.name)
    ao_entrar_na_etapa(db, negocio)
    db.commit()
    return _saida(db, membro, negocio)


@router.get("/deals/{deal_id}")
def detalhe(deal_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    negocio = _negocio(db, membro, deal_id)
    eventos = (db.query(DealEvent).filter(DealEvent.deal_id == negocio.id)
               .order_by(DealEvent.id.desc()).limit(200).all())
    atividades = (db.query(Activity).options(joinedload(Activity.deal))
                  .filter(Activity.deal_id == negocio.id)
                  .order_by(Activity.id.desc()).limit(500).all())
    nomes = nomes_da_equipe(db, membro.org_id)
    juntos = participantes.por_atividade(db, atividades, nomes)
    return {
        **_saida(db, membro, negocio, nomes=nomes),
        "can_edit": _pode_editar(membro, negocio),
        "can_delete": _pode_editar(membro, negocio, "delete"),
        "can_create": pode(membro, "deals.create"),
        "custom_fields": campos_para_tela(db, membro.org_id, "deal", negocio.custom),
        "pipeline": _saida_do_funil(db.get(Pipeline, negocio.stage.pipeline_id)),
        "events": [evento_para_tela(e, nomes) for e in eventos],
        "activities": [{**ActivityOut.model_validate(a).model_dump(),
                        "owner": responsavel(nomes, a.user_id), "mine": a.user_id == membro.user_id,
                        "participants": juntos[a.id]}
                       for a in atividades],
    }


@router.get("/deals/{deal_id}/timeline")
def historico(
    deal_id: int,
    tipo: Optional[Literal["note", "activity", "change", "quote", "email", "whatsapp", "file"]]
    = Query(None, alias="type"),
    offset: int = Query(0, ge=0, le=5000), limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db), membro: Member = Depends(membro_atual),
):
    """Tudo o que aconteceu, do mais novo para o mais antigo. Sem `type` vem misturado."""
    negocio = _negocio(db, membro, deal_id)
    return linha_do_tempo(db, membro, negocio, nomes_da_equipe(db, membro.org_id),
                          tipo, offset, limit)


@router.post("/deals/{deal_id}/duplicate", status_code=201)
def duplicar(deal_id: int, db: Session = Depends(get_db),
             membro: Member = Depends(exigir("deals.create"))):
    """
    Um negócio novo e aberto, na primeira etapa do mesmo funil. Vão empresa, pessoa,
    valor, origem, campos e etiquetas; notas, tarefas, orçamentos e arquivos ficam.
    """
    original = _negocio(db, membro, deal_id, editar=True)
    etapa = (db.query(Stage).filter(Stage.pipeline_id == original.stage.pipeline_id)
             .order_by(Stage.position).with_for_update(read=True, key_share=True).first())
    dono = db.get(Member, original.owner_id)
    ativo = dono is not None and dono.active and dono.org_id == membro.org_id
    sufixo = " (cópia)"
    copia = Deal(org_id=membro.org_id, owner_id=original.owner_id if ativo else membro.user_id,
                 stage=etapa, lead_id=original.lead_id, contact_id=original.contact_id,
                 title=original.title[:200 - len(sufixo)] + sufixo, status="open",
                 value_cents=original.value_cents, currency=original.currency,
                 source=original.source, custom=dict(original.custom or {}))
    db.add(copia)
    db.flush()
    if original.tags:
        ligar(db, deal_tags, [copia.id],
              exigir_etiquetas(db, membro.org_id, [t.id for t in original.tags]))
    _registrar(db, copia, membro, "created", stage=etapa.name, copied_from=original.title)
    ao_entrar_na_etapa(db, copia)
    db.commit()
    return _saida(db, membro, copia)


@router.patch("/deals/{deal_id}")
def editar(deal_id: int, body: DealUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    negocio = _negocio(db, membro, deal_id, editar=True)
    _exigir_aberto(negocio)
    mudou = {}
    for campo in ("title", "value_cents"):
        novo = getattr(body, campo)
        if novo is not None and novo != getattr(negocio, campo):
            mudou[campo] = [getattr(negocio, campo), novo]
            setattr(negocio, campo, novo)
    if "lead_id" in body.model_fields_set and body.lead_id != negocio.lead_id:
        nova = _exigir_empresa(db, membro, body.lead_id)
        mudou["company"] = [e and (e.company_name or e.domain) for e in (negocio.lead, nova)]
        negocio.lead = nova
    if "contact_id" in body.model_fields_set and body.contact_id != negocio.contact_id:
        _exigir_contato(db, membro, body.contact_id)
        mudou["contact_id"] = [negocio.contact_id, body.contact_id]
        negocio.contact_id = body.contact_id
    if ("expected_close" in body.model_fields_set
            and body.expected_close != negocio.expected_close):
        mudou["expected_close"] = [d.isoformat() if d else None
                                   for d in (negocio.expected_close, body.expected_close)]
        negocio.expected_close = body.expected_close
    if "source" in body.model_fields_set:
        origem = body.source and validar_opcao(
            db, membro.org_id, "source", body.source, negocio.source)
        if origem != negocio.source:
            mudou["source"] = [negocio.source, origem]
            negocio.source = origem
    antes = negocio.custom or {}
    custom = validar_campos(db, membro.org_id, "deal", body.custom, antes)
    if custom != antes:
        mudou["custom"] = nomes_alterados(db, membro.org_id, "deal", antes, custom)
        negocio.custom = custom
    if mudou:
        _registrar(db, negocio, membro, "edited", **mudou)
    db.commit()
    return _saida(db, membro, negocio)


@router.patch("/deals/{deal_id}/stage")
def mover(deal_id: int, body: DealMove, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    """A etapa de origem vem junto para não desfazer a mudança de outra pessoa."""
    negocio = _negocio(db, membro, deal_id, editar=True)
    _exigir_aberto(negocio)
    destino = _etapa(db, membro, body.to_stage_id)
    if negocio.stage_id != body.from_stage_id:
        raise HTTPException(status_code=409,
                            detail="Este negócio já mudou de etapa. Atualizamos o quadro.")
    _mover(db, membro, negocio, destino)
    db.commit()
    return _saida(db, membro, negocio)


@router.post("/deals/{deal_id}/close")
def encerrar(deal_id: int, body: DealClose, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    """Ganhar e perder valem para negócio aberto; reabrir, para encerrado."""
    negocio = _negocio(db, membro, deal_id, editar=True)
    if body.status == "open":
        if negocio.status == "open":
            raise HTTPException(status_code=409, detail="Este negócio já está aberto.")
    else:
        _exigir_aberto(negocio)
    _encerrar(db, membro, negocio, body.status,
              validar_opcao(db, membro.org_id, "lost_reason", _motivo(body.reason))
              if body.status == "lost" else None)
    db.commit()
    return _saida(db, membro, negocio)


# ── Responsável e etiquetas ──────────────────────────────────────────────────
# Valem também para negócio encerrado: a carteira de quem sai precisa mudar de mão.
@router.patch("/deals/{deal_id}/owner")
def trocar_responsavel(deal_id: int, body: OwnerChange, db: Session = Depends(get_db),
                       membro: Member = Depends(membro_atual)):
    novo = novo_responsavel(db, membro, body.owner_id)
    negocio = _negocio(db, membro, deal_id, editar=True)
    _trocar_responsavel(db, membro, [negocio], novo)
    db.commit()
    return _saida(db, membro, negocio)


@router.put("/deals/{deal_id}/tags/{tag_id}")
def por_etiqueta(deal_id: int, tag_id: int, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    etiquetas = exigir_etiquetas(db, membro.org_id, [tag_id])
    negocio = _negocio(db, membro, deal_id, editar=True)
    ligar(db, deal_tags, [negocio.id], etiquetas)
    db.commit()
    return _saida(db, membro, negocio)


@router.delete("/deals/{deal_id}/tags/{tag_id}")
def tirar_etiqueta(deal_id: int, tag_id: int, db: Session = Depends(get_db),
                   membro: Member = Depends(membro_atual)):
    etiquetas = exigir_etiquetas(db, membro.org_id, [tag_id])
    negocio = _negocio(db, membro, deal_id, editar=True)
    desligar(db, deal_tags, [negocio.id], etiquetas)
    db.commit()
    return _saida(db, membro, negocio)


@router.delete("/deals/{deal_id}", status_code=204)
def excluir(deal_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    _apagar(db, [_negocio(db, membro, deal_id, editar=True, acao="delete").id])
    db.commit()


# ── Notas e tarefas ──────────────────────────────────────────────────────────
@router.post("/deals/{deal_id}/activities", status_code=201, response_model=ActivityOut)
def anotar(deal_id: int, body: DealActivity, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    """Concluir e reagendar usam PATCH /api/activities/{id}, como na empresa."""
    negocio = _negocio(db, membro, deal_id, editar=True)
    texto = body.notes.strip()
    if body.type == "note":
        if not texto:
            raise HTTPException(status_code=422, detail="Escreva a nota antes de salvar.")
    elif body.due_at is None:
        raise HTTPException(status_code=422, detail="Escolha a data e a hora.")
    # A tarefa vai para a fila do responsável ou de quem foi escolhido; a nota fica com quem escreveu.
    dono = membro.user_id if body.type == "note" else negocio.owner_id
    if body.type != "note" and body.assignee_id and body.assignee_id != dono:
        dono = novo_responsavel(db, membro, body.assignee_id).user_id
        if dono != membro.user_id:
            avisar(db, membro.org_id, dono, "task_assigned",
                   f"Você recebeu uma atividade: {negocio.title}", f"negocio-{negocio.id}")
    atividade = Activity(
        deal_id=negocio.id, user_id=dono, type=body.type, notes=texto or None,
        due_at=body.due_at.astimezone(UTC) if body.due_at and body.type != "note" else None)
    db.add(atividade)
    if body.participant_ids:
        db.flush()
        participantes.definir(db, membro, atividade, body.participant_ids, negocio.title,
                              f"negocio-{negocio.id}")
    db.commit()
    return atividade


@router.delete("/deals/{deal_id}/activities/{activity_id}", status_code=204)
def excluir_atividade(deal_id: int, activity_id: int, db: Session = Depends(get_db),
                      membro: Member = Depends(membro_atual)):
    negocio = _negocio(db, membro, deal_id, editar=True)
    dela = (Activity.id == activity_id, Activity.deal_id == negocio.id)
    participantes.soltar(db, *dela)
    apagadas = db.query(Activity).filter(*dela).delete()
    if not apagadas:
        raise HTTPException(status_code=404, detail="Atividade não encontrada.")
    db.commit()
