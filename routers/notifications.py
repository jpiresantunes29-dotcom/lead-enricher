"""Avisos dentro do sistema e no navegador."""
import base64
import binascii
from typing import Annotated, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import Member, Notification, PushSubscription, get_db, utcnow
from routers.deals import membro_atual, utc_na_saida
from services import push
from services.notificacoes import TIPOS, preferencias, rota

router = APIRouter(prefix="/api/notifications", tags=["notifications"])

POR_PAGINA = 20
MAX_NAVEGADORES = 10


# ── Entrada ──────────────────────────────────────────────────────────────────
def _endereco(valor: str) -> str:
    if not push.endereco_permitido(valor):
        raise ValueError("este navegador usa um serviço de avisos que não reconhecemos")
    return valor


def _chave(tamanho: int):
    def validar(valor: str) -> str:
        try:
            bruto = base64.b64decode(valor + "=" * (-len(valor) % 4), altchars=b"-_", validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("chave do navegador inválida")
        if len(bruto) != tamanho:
            raise ValueError("chave do navegador inválida")
        return valor
    return validar


Endereco = Annotated[str, Field(max_length=1000), AfterValidator(_endereco)]


class Chaves(BaseModel):
    p256dh: Annotated[str, Field(max_length=200), AfterValidator(_chave(65))]
    auth: Annotated[str, Field(max_length=100), AfterValidator(_chave(16))]


class Inscricao(BaseModel):
    endpoint: Endereco
    keys: Chaves


class Desinscricao(BaseModel):
    endpoint: Annotated[str, Field(max_length=1000)]


class Canais(BaseModel):
    system: Optional[bool] = None
    computer: Optional[bool] = None


class Preferencias(BaseModel):
    types: Annotated[Dict[str, Canais], Field(max_length=50)]


# ── Lista ────────────────────────────────────────────────────────────────────
def _meus(db: Session, membro: Member):
    consulta = db.query(Notification).filter(
        Notification.org_id == membro.org_id, Notification.user_id == membro.user_id)
    calados = [k for k, v in preferencias(membro).items() if not v["system"]]
    return consulta.filter(Notification.kind.notin_(calados)) if calados else consulta


def _nao_lidos(db: Session, membro: Member) -> int:
    return _meus(db, membro).filter(Notification.read_at.is_(None)).count()


@router.get("")
def listar(unread: bool = False,
           before: Optional[int] = Query(None, ge=1, le=2**31 - 1),
           db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    consulta = _meus(db, membro)
    if unread:
        consulta = consulta.filter(Notification.read_at.is_(None))
    if before is not None:
        consulta = consulta.filter(Notification.id < before)
    avisos = consulta.order_by(Notification.id.desc()).limit(POR_PAGINA + 1).all()
    return {
        "items": [{"id": a.id, "kind": a.kind, "title": a.title, "link": rota(a.link),
                   "read": a.read_at is not None, "created_at": utc_na_saida(a.created_at)}
                  for a in avisos[:POR_PAGINA]],
        "more": len(avisos) > POR_PAGINA,
        "unread": _nao_lidos(db, membro),
    }


@router.post("/read-all")
def marcar_todas(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    _meus(db, membro).filter(Notification.read_at.is_(None)).update(
        {Notification.read_at: utcnow()}, synchronize_session=False)
    db.commit()
    return {"unread": 0}


@router.post("/{aviso_id}/read")
def marcar(aviso_id: int, db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    aviso = db.query(Notification).filter(
        Notification.id == aviso_id, Notification.org_id == membro.org_id,
        Notification.user_id == membro.user_id).first()
    if aviso is None:
        raise HTTPException(status_code=404, detail="Aviso não encontrado.")
    if aviso.read_at is None:
        aviso.read_at = utcnow()
        db.commit()
    return {"unread": _nao_lidos(db, membro)}


# ── Preferências ─────────────────────────────────────────────────────────────
def _saida_prefs(membro: Member) -> dict:
    escolhas = preferencias(membro)
    return {"types": [{"kind": k, "label": TIPOS[k][0], **escolhas[k]} for k in TIPOS],
            "push": {"available": push.configurado(), "public_key": push.chave_publica()}}


@router.get("/prefs")
def ler_preferencias(membro: Member = Depends(membro_atual)):
    return _saida_prefs(membro)


@router.put("/prefs")
def salvar_preferencias(dados: Preferencias, db: Session = Depends(get_db),
                        membro: Member = Depends(membro_atual)):
    membro = (db.query(Member).filter(Member.user_id == membro.user_id)
              .with_for_update(key_share=True).populate_existing().one())
    todas = dict(membro.preferences or {})
    avisos = dict(todas.get("notifications") or {})
    for kind, canais in dados.types.items():
        if kind in TIPOS:
            avisos[kind] = {**(avisos.get(kind) or {}), **canais.model_dump(exclude_none=True)}
    todas["notifications"] = avisos
    membro.preferences = todas
    db.commit()
    return _saida_prefs(membro)


# ── Computador ───────────────────────────────────────────────────────────────
@router.post("/push/subscribe", status_code=204)
def inscrever(dados: Inscricao, db: Session = Depends(get_db),
              membro: Member = Depends(membro_atual)):
    if not push.configurado():
        raise HTTPException(status_code=503,
                            detail="Os avisos no computador ainda não foram configurados no servidor.")
    user_id = membro.user_id
    for tentativa in (1, 2):
        inscricao = db.query(PushSubscription).filter(
            PushSubscription.endpoint == dados.endpoint).first()
        if inscricao is None:
            inscricao = PushSubscription(endpoint=dados.endpoint)
            db.add(inscricao)
        # O navegador é o mesmo: quem entrou por último é quem recebe.
        inscricao.user_id = user_id
        inscricao.p256dh, inscricao.auth = dados.keys.p256dh, dados.keys.auth
        try:
            db.commit()
            break
        except IntegrityError:
            db.rollback()
            if tentativa == 2:
                raise
    sobras = [i for (i,) in db.query(PushSubscription.id)
              .filter(PushSubscription.user_id == user_id)
              .order_by(PushSubscription.id.desc()).offset(MAX_NAVEGADORES)]
    if sobras:
        db.query(PushSubscription).filter(PushSubscription.id.in_(sobras)).delete(
            synchronize_session=False)
        db.commit()


@router.post("/push/unsubscribe", status_code=204)
def desinscrever(dados: Desinscricao, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    db.query(PushSubscription).filter(
        PushSubscription.endpoint == dados.endpoint,
        PushSubscription.user_id == membro.user_id).delete(synchronize_session=False)
    db.commit()
