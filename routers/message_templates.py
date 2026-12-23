"""Modelos de mensagem de e-mail e WhatsApp, escritos pela própria equipe."""
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import Contact, Deal, Member, MessageTemplate, get_db
from routers.deals import membro_atual, nomes_da_equipe, travar_organizacao, utc_na_saida
from services import modelos_de_mensagem as modelos
from services.busca import contem
from services.entrada import sem_nulo, texto
from services.permissoes import condicao

router = APIRouter(prefix="/api/message-templates", tags=["message_templates"])


# ── Entrada ──────────────────────────────────────────────────────────────────
def _corpo(valor: str) -> str:
    valor = sem_nulo(valor).replace("\r\n", "\n").strip()
    if not valor:
        raise ValueError("não pode ficar em branco")
    return modelos.exigir_variaveis_conhecidas(valor)


def _assunto(valor: str) -> str:
    return modelos.exigir_variaveis_conhecidas(" ".join(sem_nulo(valor).split()))


Canal = Literal["email", "whatsapp"]
Nome = Annotated[str, Field(max_length=80), AfterValidator(texto)]
Assunto = Annotated[str, Field(max_length=200), AfterValidator(_assunto)]
Corpo = Annotated[str, Field(max_length=max(modelos.TAMANHO_DO_CORPO.values())),
                  AfterValidator(_corpo)]
Id = Annotated[int, Field(ge=1, le=2**31 - 1)]


class TemplateCreate(BaseModel):
    channel: Canal
    name: Nome
    subject: Optional[Assunto] = None
    body: Corpo


class TemplateUpdate(BaseModel):
    channel: Optional[Canal] = None
    name: Optional[Nome] = None
    subject: Optional[Assunto] = None
    body: Optional[Corpo] = None


class Alvo(BaseModel):
    contact_id: Optional[Id] = None
    deal_id: Optional[Id] = None


# ── Acesso ───────────────────────────────────────────────────────────────────
def _pode_mudar(membro: Member, modelo: MessageTemplate) -> bool:
    return membro.role == "admin" or modelo.created_by == membro.user_id


def _modelo(db: Session, membro: Member, template_id: int, mudar: bool = False) -> MessageTemplate:
    modelo = db.query(MessageTemplate).filter(
        MessageTemplate.id == template_id, MessageTemplate.org_id == membro.org_id).first()
    if modelo is None:
        raise HTTPException(status_code=404, detail="Modelo não encontrado.")
    if mudar and not _pode_mudar(membro, modelo):
        raise HTTPException(status_code=403,
                            detail="Só quem criou ou um administrador pode mudar este modelo.")
    return modelo


def _alvo(db: Session, membro: Member, contact_id: Optional[int], deal_id: Optional[int]):
    """
    Contato e negócio que a pessoa pode ver. Sem contato informado, vale o do
    negócio; se ele for de um colega e estiver escondido, o texto sai sem ele.
    """
    contato = negocio = None
    if deal_id is not None:
        negocio = db.query(Deal).filter(
            Deal.id == deal_id, Deal.org_id == membro.org_id,
            condicao(membro, "deals.view", Deal.owner_id)).first()
        if negocio is None:
            raise HTTPException(status_code=404, detail="Negócio não encontrado.")
    pedido = contact_id if contact_id is not None else (negocio.contact_id if negocio else None)
    if pedido is not None:
        contato = db.query(Contact).filter(
            Contact.id == pedido, Contact.org_id == membro.org_id,
            condicao(membro, "contacts.view", Contact.owner_id)).first()
        if contato is None and contact_id is not None:
            raise HTTPException(status_code=404, detail="Pessoa não encontrada.")
    return contato, negocio


# ── Regras ───────────────────────────────────────────────────────────────────
def _nomes_usados(db: Session, membro: Member, canal: str, menos: Optional[int] = None) -> set:
    consulta = db.query(MessageTemplate.name).filter(
        MessageTemplate.org_id == membro.org_id, MessageTemplate.channel == canal)
    if menos is not None:
        consulta = consulta.filter(MessageTemplate.id != menos)
    return {nome.casefold() for (nome,) in consulta}


def _repetido() -> HTTPException:
    return HTTPException(status_code=409, detail="Já existe um modelo com esse nome neste canal.")


def _conferir(canal: str, assunto: Optional[str], corpo: str) -> None:
    if canal == "email" and not assunto:
        raise HTTPException(status_code=422, detail="Escreva o assunto do e-mail.")
    if canal == "whatsapp" and assunto:
        raise HTTPException(status_code=422, detail="Assunto só existe em modelo de e-mail.")
    limite = modelos.TAMANHO_DO_CORPO[canal]
    if len(corpo) > limite:
        raise HTTPException(status_code=422,
                            detail=f"A mensagem passa do limite de {limite} caracteres.")


def _exigir_vaga(db: Session, membro: Member) -> None:
    total = db.query(func.count(MessageTemplate.id)).filter(
        MessageTemplate.org_id == membro.org_id).scalar()
    if total >= modelos.LIMITE_DE_MODELOS:
        raise HTTPException(status_code=409, detail=(
            f"A equipe já tem {modelos.LIMITE_DE_MODELOS} modelos. Exclua algum antes."))


def _gravar(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _repetido()


def _saida(m: MessageTemplate, membro: Member, nomes: Optional[dict] = None) -> dict:
    return {"id": m.id, "channel": m.channel, "name": m.name, "subject": m.subject,
            "body": m.body, "created_by_name": (nomes or {}).get(m.created_by),
            "can_edit": _pode_mudar(membro, m), "updated_at": utc_na_saida(m.updated_at)}


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("")
def listar(
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    channel: Optional[Canal] = Query(None),
    contact_id: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    deal_id: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    contato, _ = _alvo(db, membro, contact_id, deal_id)
    consulta = db.query(MessageTemplate).filter(MessageTemplate.org_id == membro.org_id)
    if channel:
        consulta = consulta.filter(MessageTemplate.channel == channel)
    if termo := q.strip():
        consulta = consulta.filter(or_(*(
            contem(campo, termo) for campo in
            (MessageTemplate.name, MessageTemplate.subject, MessageTemplate.body))))
    lista = consulta.order_by(func.lower(MessageTemplate.name), MessageTemplate.id).all()
    nomes = nomes_da_equipe(db, membro.org_id)
    return {"templates": [_saida(m, membro, nomes) for m in lista], "total": len(lista),
            "limit": modelos.LIMITE_DE_MODELOS, "variables": list(modelos.VARIAVEIS),
            "blocked": bool(modelos.impedimento(db, contato, channel)) if channel
            else modelos.bloqueado(db, contato)}


@router.post("", status_code=201)
def criar(body: TemplateCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    _conferir(body.channel, body.subject, body.body)
    _exigir_vaga(db, membro)
    if body.name.casefold() in _nomes_usados(db, membro, body.channel):
        raise _repetido()
    modelo = MessageTemplate(org_id=membro.org_id, created_by=membro.user_id,
                             channel=body.channel, name=body.name,
                             subject=body.subject or None, body=body.body)
    db.add(modelo)
    _gravar(db)
    return _saida(modelo, membro, nomes_da_equipe(db, membro.org_id))


@router.patch("/{template_id}")
def editar(template_id: int, body: TemplateUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    modelo = _modelo(db, membro, template_id, mudar=True)
    mudancas = body.model_dump(exclude_unset=True)
    canal = mudancas.get("channel") or modelo.channel
    nome = mudancas.get("name") or modelo.name
    corpo = mudancas.get("body") or modelo.body
    if "subject" in mudancas:
        assunto = mudancas["subject"] or None
    else:
        # Ao virar WhatsApp, o assunto antigo sai junto.
        assunto = modelo.subject if canal == "email" else None
    _conferir(canal, assunto, corpo)
    if nome.casefold() in _nomes_usados(db, membro, canal, menos=modelo.id):
        raise _repetido()
    modelo.channel, modelo.name, modelo.subject, modelo.body = canal, nome, assunto, corpo
    _gravar(db)
    return _saida(modelo, membro, nomes_da_equipe(db, membro.org_id))


@router.post("/{template_id}/duplicate", status_code=201)
def duplicar(template_id: int, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    origem = _modelo(db, membro, template_id)
    _exigir_vaga(db, membro)
    usados = _nomes_usados(db, membro, origem.channel)
    numero = 1
    while True:
        sufixo = " (cópia)" if numero == 1 else f" (cópia {numero})"
        nome = origem.name[:80 - len(sufixo)].rstrip() + sufixo
        if nome.casefold() not in usados:
            break
        numero += 1
    copia = MessageTemplate(org_id=membro.org_id, created_by=membro.user_id,
                            channel=origem.channel, name=nome,
                            subject=origem.subject, body=origem.body)
    db.add(copia)
    _gravar(db)
    return _saida(copia, membro, nomes_da_equipe(db, membro.org_id))


@router.delete("/{template_id}", status_code=204)
def excluir(template_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    db.delete(_modelo(db, membro, template_id, mudar=True))
    db.commit()


@router.post("/{template_id}/render")
def preencher(template_id: int, body: Alvo, db: Session = Depends(get_db),
              membro: Member = Depends(membro_atual)):
    modelo = _modelo(db, membro, template_id)
    contato, negocio = _alvo(db, membro, body.contact_id, body.deal_id)
    # Quem pediu para sair não recebe texto pronto.
    if motivo := modelos.impedimento(db, contato, modelo.channel):
        return {"blocked": True, "message": motivo,
                "channel": modelo.channel, "subject": None, "body": "", "missing": []}
    valores = modelos.valores_de(membro, contato, negocio)
    assunto, vazias_assunto = modelos.preencher(modelo.subject or "", valores)
    corpo, vazias_corpo = modelos.preencher(modelo.body, valores)
    return {"blocked": False, "message": None, "channel": modelo.channel,
            "subject": assunto if modelo.channel == "email" else None, "body": corpo,
            "missing": list(dict.fromkeys(vazias_assunto + vazias_corpo))}
