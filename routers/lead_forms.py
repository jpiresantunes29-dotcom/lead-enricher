"""Formulários públicos e caixa de leads."""
import json
import secrets
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from middleware.auth import _ip_do_cliente
from middleware.limites import limiter
from models.database import (Contact, FormSubmission, LeadForm, Member, Pipeline, Stage, get_db)
from routers.deals import membro_atual, novo_responsavel, travar_organizacao, utc_na_saida
from services import captacao
from services.busca import _TABELA
from services.contatos import AVISO_BLOQUEIO, esta_bloqueado
from services.entrada import sem_nulo, texto
from services.equipe import membros_da_organizacao, nome_do_membro
from services.paginas import templates
from services.permissoes import conferir, pode

router = APIRouter(tags=["lead_forms"])

#: Tamanho máximo do que o público pode enviar, em bytes.
MAXIMO_DO_ENVIO = 32_000
MAXIMO_DE_FORMULARIOS = 100
MAXIMO_DO_LOTE = 100


# ── Entrada ──────────────────────────────────────────────────────────────────
def _longo(valor: Optional[str]) -> Optional[str]:
    return sem_nulo(valor).strip() or None if valor else None


class Campo(BaseModel):
    key: Optional[str] = Field(None, max_length=20)
    type: Literal["name", "email", "phone", "company", "job_title", "message",
                  "text", "choice", "yesno"]
    label: Annotated[str, Field(max_length=120), AfterValidator(sem_nulo)] = ""
    required: bool = False
    options: List[Annotated[str, Field(max_length=100), AfterValidator(sem_nulo)]] = Field(
        default_factory=list, max_length=captacao.MAXIMO_DE_OPCOES)


class Formulario(BaseModel):
    name: Annotated[str, Field(max_length=120), AfterValidator(texto)]
    title: Annotated[str, Field(max_length=200), AfterValidator(texto)]
    description: Annotated[Optional[str], Field(max_length=1000), AfterValidator(_longo)] = None
    fields: List[Campo] = Field(default_factory=list, max_length=captacao.MAXIMO_DE_CAMPOS)
    button_text: Annotated[str, Field(max_length=60), AfterValidator(texto)] = "Enviar"
    success_text: Annotated[str, Field(max_length=500), AfterValidator(texto)] = (
        "Recebemos seus dados. Obrigado!")
    owner_id: Optional[str] = Field(None, max_length=36)
    stage_id: Optional[int] = Field(None, ge=1, le=2**31 - 1)
    active: bool = True


class Aceite(BaseModel):
    stage_id: Optional[int] = Field(None, ge=1, le=2**31 - 1)


class Lote(Aceite):
    ids: List[Annotated[int, Field(ge=1, le=2**31 - 1)]] = Field(
        min_length=1, max_length=MAXIMO_DO_LOTE)
    action: Literal["accept", "discard", "restore"]


# ── Acesso e saída ──────────────────────────────────────────────────────────
def _so_admin(membro: Member) -> None:
    if not pode(membro, "crm.manage"):
        raise HTTPException(status_code=403,
                            detail="Só um administrador pode mudar formulários.")


def _pode_tratar(membro: Member, formulario: LeadForm) -> bool:
    return membro.role == "admin" or formulario.owner_id == membro.user_id


def _saida_do_formulario(f: LeadForm, novos: int = 0) -> dict:
    return {"id": f.id, "slug": f.slug, "name": f.name, "title": f.title,
            "description": f.description, "fields": f.fields, "button_text": f.button_text,
            "success_text": f.success_text, "owner_id": f.owner_id, "stage_id": f.stage_id,
            "active": f.active, "new_count": novos, "updated_at": utc_na_saida(f.updated_at)}


def _gravar(db: Session, membro: Member, formulario: LeadForm, body: Formulario) -> dict:
    try:
        campos = captacao.arrumar_campos([c.model_dump() for c in body.fields])
    except captacao.Recusa as erro:
        raise HTTPException(status_code=422, detail=str(erro))
    if body.owner_id and body.owner_id != formulario.owner_id:
        novo_responsavel(db, membro, body.owner_id)
    if body.stage_id is not None:
        if captacao.achar_etapa(db, membro.org_id, body.stage_id) is None:
            raise HTTPException(status_code=422, detail="Etapa inválida.")
        if not body.owner_id:
            raise HTTPException(status_code=422,
                                detail="Para criar o negócio, escolha o responsável.")
    for campo, valor in body.model_dump(exclude={"fields"}).items():
        setattr(formulario, campo, valor)
    formulario.fields = campos
    db.add(formulario)
    db.commit()
    return _saida_do_formulario(formulario)


# ── Formulários ─────────────────────────────────────────────────────────────
@router.get("/api/lead-forms")
def listar(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    formularios = (db.query(LeadForm).filter(LeadForm.org_id == membro.org_id)
                   .order_by(func.lower(LeadForm.name), LeadForm.id).all())
    novos = dict(db.query(FormSubmission.form_id, func.count()).filter(
        FormSubmission.org_id == membro.org_id, FormSubmission.status == "new"
    ).group_by(FormSubmission.form_id).all())
    etapas = (db.query(Stage.id, Stage.name, Pipeline.name.label("funil"))
              .join(Pipeline, Pipeline.id == Stage.pipeline_id)
              .filter(Pipeline.org_id == membro.org_id)
              .order_by(Pipeline.id, Stage.position).all())
    return {
        "forms": [_saida_do_formulario(f, novos.get(f.id, 0)) for f in formularios],
        "new_total": sum(novos.values()),
        "can_manage": pode(membro, "crm.manage"),
        "members": [{"user_id": m.user_id, "name": nome_do_membro(m)}
                    for m in membros_da_organizacao(db, membro.org_id)],
        "stages": [{"id": e.id, "name": f"{e.funil}: {e.name}"} for e in etapas],
    }


@router.post("/api/lead-forms", status_code=201)
def criar(body: Formulario, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    total = db.query(func.count(LeadForm.id)).filter(LeadForm.org_id == membro.org_id).scalar()
    if total >= MAXIMO_DE_FORMULARIOS:
        raise HTTPException(status_code=409,
                            detail=f"O limite é de {MAXIMO_DE_FORMULARIOS} formulários.")
    formulario = LeadForm(org_id=membro.org_id, slug=secrets.token_hex(10))
    return _gravar(db, membro, formulario, body)


@router.put("/api/lead-forms/{form_id}")
def editar(form_id: int, body: Formulario, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    formulario = db.query(LeadForm).filter(
        LeadForm.id == form_id, LeadForm.org_id == membro.org_id).first()
    if formulario is None:
        raise HTTPException(status_code=404, detail="Formulário não encontrado.")
    return _gravar(db, membro, formulario, body)


# ── Caixa de leads ──────────────────────────────────────────────────────────
def _texto_de_busca(dados: dict) -> str:
    valores = [v for k, v in dados.items() if k != "answers" and isinstance(v, str)]
    valores += [r.get("value", "") for r in dados.get("answers", [])]
    return " ".join(valores).lower().translate(_TABELA)


@router.get("/api/lead-forms/inbox")
def caixa(
    status: Literal["new", "accepted", "discarded"] = "new",
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    form_id: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    filtros = [FormSubmission.org_id == membro.org_id, FormSubmission.status == status]
    if form_id is not None:
        filtros.append(FormSubmission.form_id == form_id)
    ordem = (FormSubmission.created_at.desc(), FormSubmission.id.desc())
    inicio = (page - 1) * per_page
    if termo := q.strip().lower().translate(_TABELA):
        # A busca é feita aqui porque o JSON gravado guarda os acentos codificados.
        linhas = (db.query(FormSubmission.id, FormSubmission.data).filter(*filtros)
                  .order_by(*ordem).yield_per(500))
        ids = [linha.id for linha in linhas if termo in _texto_de_busca(linha.data)]
        total = len(ids)
        filtros = [FormSubmission.org_id == membro.org_id,
                   FormSubmission.id.in_(ids[inicio:inicio + per_page])]
        inicio = 0
    else:
        total = db.query(func.count(FormSubmission.id)).filter(*filtros).scalar()
    envios = (db.query(FormSubmission).filter(*filtros).order_by(*ordem)
              .offset(inicio).limit(per_page).all())
    formularios = {f.id: f for f in db.query(LeadForm).filter(
        LeadForm.org_id == membro.org_id, LeadForm.id.in_({e.form_id for e in envios}))}
    saida = []
    for envio in envios:
        formulario = formularios[envio.form_id]
        contato = (db.query(Contact).filter(Contact.id == envio.contact_id,
                                            Contact.org_id == membro.org_id).first()
                   if envio.contact_id else captacao.achar_contato(db, membro.org_id, envio.data))
        saida.append({
            "id": envio.id, "form_id": envio.form_id, "form_name": formulario.name,
            "data": envio.data, "utm": envio.utm, "status": envio.status,
            "contact_id": envio.contact_id, "deal_id": envio.deal_id,
            "known_contact_id": contato.id if contato else None,
            "opted_out": bool(contato and contato.opted_out_at),
            "created_at": utc_na_saida(envio.created_at),
            "can_act": _pode_tratar(membro, formulario),
        })
    return {"items": saida, "total": total, "page": page, "per_page": per_page}


def _tratar(db: Session, membro: Member, envio_id: int, acao: str,
            stage_id: Optional[int] = None) -> dict:
    """Uma ação em um envio, na própria transação."""
    travar_organizacao(db, membro)
    achado = (db.query(FormSubmission, LeadForm).join(LeadForm, LeadForm.id == FormSubmission.form_id)
              .filter(FormSubmission.id == envio_id, FormSubmission.org_id == membro.org_id).first())
    if achado is None:
        raise HTTPException(status_code=404, detail="Lead não encontrado.")
    envio, formulario = achado
    if not _pode_tratar(membro, formulario):
        raise HTTPException(status_code=403,
                            detail="Só o responsável pelo formulário ou um administrador.")
    antes, depois = {"accept": ("new", "accepted"), "discard": ("new", "discarded"),
                     "restore": ("discarded", "new")}[acao]
    # Troca condicional: de dois aceites ao mesmo tempo, só um passa daqui.
    mudou = db.query(FormSubmission).filter(
        FormSubmission.id == envio.id, FormSubmission.status == antes
    ).update({FormSubmission.status: depois}, synchronize_session=False)
    if not mudou:
        raise HTTPException(status_code=409, detail="Este lead já foi tratado. Atualize a lista.")
    contato_id = negocio_id = None
    if acao == "accept":
        etapa = None
        if stage_id is not None:
            etapa = captacao.achar_etapa(db, membro.org_id, stage_id)
            if etapa is None:
                raise HTTPException(status_code=422, detail="Etapa inválida.")
        dono_id = formulario.owner_id
        if not dono_id or not db.query(Member.user_id).filter(
                Member.user_id == dono_id, Member.org_id == membro.org_id,
                Member.active.is_(True)).first():
            dono_id = membro.user_id
        contato = captacao.achar_contato(db, membro.org_id, envio.data)
        if contato is None:
            conferir(membro, "contacts.create")
            if esta_bloqueado(db, envio.data.get("email"), envio.data.get("phone")):
                raise HTTPException(status_code=422, detail=AVISO_BLOQUEIO)
            contato = captacao.criar_contato(db, envio, dono_id)
        contato_id = contato.id
        if etapa is not None:
            conferir(membro, "deals.create")
            negocio_id = captacao.criar_negocio(
                db, envio, contato, etapa, dono_id, membro.user_id).id
        db.query(FormSubmission).filter(FormSubmission.id == envio.id).update(
            {FormSubmission.contact_id: contato_id, FormSubmission.deal_id: negocio_id},
            synchronize_session=False)
    db.commit()
    return {"id": envio_id, "status": depois, "contact_id": contato_id, "deal_id": negocio_id}


@router.post("/api/lead-forms/inbox/bulk")
def em_lote(body: Lote, db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    feitos, pulados = [], []
    for envio_id in dict.fromkeys(body.ids):
        try:
            _tratar(db, membro, envio_id, body.action, body.stage_id)
            feitos.append(envio_id)
        except HTTPException as erro:
            db.rollback()
            pulados.append({"id": envio_id, "reason": erro.detail})
    return {"done": feitos, "skipped": pulados}


@router.post("/api/lead-forms/inbox/{envio_id}/accept")
def aceitar(envio_id: int, body: Aceite, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    try:
        return _tratar(db, membro, envio_id, "accept", body.stage_id)
    except HTTPException:
        db.rollback()
        raise


@router.post("/api/lead-forms/inbox/{envio_id}/discard")
def descartar(envio_id: int, db: Session = Depends(get_db),
              membro: Member = Depends(membro_atual)):
    return _tratar(db, membro, envio_id, "discard")


@router.post("/api/lead-forms/inbox/{envio_id}/restore")
def restaurar(envio_id: int, db: Session = Depends(get_db),
              membro: Member = Depends(membro_atual)):
    return _tratar(db, membro, envio_id, "restore")


# ── Página pública ──────────────────────────────────────────────────────────
#: Só esta página pode ser incorporada em outro site.
CABECALHOS_PUBLICOS = {
    "Content-Security-Policy": "frame-ancestors *; base-uri 'none'; object-src 'none'",
    "X-Robots-Tag": "noindex, nofollow",
    "Cache-Control": "no-store",
}


def _publico(db: Session, slug: str) -> Optional[LeadForm]:
    if not 1 <= len(slug) <= 60 or "\0" in slug:
        return None
    return db.query(LeadForm).filter(LeadForm.slug == slug, LeadForm.active.is_(True)).first()


async def _corpo(request: Request) -> bytes:
    """Para de ler assim que passa do limite, sem confiar no Content-Length."""
    partes = bytearray()
    async for parte in request.stream():
        partes += parte
        if len(partes) > MAXIMO_DO_ENVIO:
            raise HTTPException(status_code=413, detail="Envio grande demais.")
    return bytes(partes)


@router.get("/f/{slug}", response_class=HTMLResponse, include_in_schema=False)
@limiter.limit("60/minute", key_func=_ip_do_cliente)
def pagina(request: Request, slug: str, db: Session = Depends(get_db)):
    formulario = _publico(db, slug)
    return templates.TemplateResponse(
        request, "formulario.html", {"form": formulario},
        status_code=200 if formulario else 404, headers=CABECALHOS_PUBLICOS)


@router.post("/f/{slug}", include_in_schema=False)
@limiter.limit("5/minute;40/hour", key_func=_ip_do_cliente)
def enviar(request: Request, slug: str, corpo: bytes = Depends(_corpo),
           db: Session = Depends(get_db)):
    formulario = _publico(db, slug)
    if formulario is None:
        raise HTTPException(status_code=404, detail="Formulário não encontrado.")
    # Só JSON: um formulário de outro site não consegue enviar em nome do visitante.
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(status_code=415, detail="Envio inválido.")
    try:
        entrada = json.loads(corpo)
        # Texto com metade de um emoji não cabe no banco.
        json.dumps(entrada, ensure_ascii=False).encode("utf-8")
        valores, utm = entrada["values"], entrada.get("utm") or {}
        if not isinstance(valores, dict) or not isinstance(utm, dict):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise HTTPException(status_code=422, detail="Envio inválido.")
    ok = {"message": formulario.success_text}
    # Campo-isca: só robô preenche. A resposta é igual à de um envio aceito.
    if entrada.get("website"):
        return ok
    try:
        dados = captacao.ler_respostas(formulario.fields, valores)
    except captacao.Recusa as erro:
        return JSONResponse({"detail": str(erro), "field": erro.campo}, status_code=422)
    captacao.receber(db, formulario, dados, captacao.ler_utm(utm))
    return ok
