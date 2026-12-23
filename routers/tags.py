"""Etiquetas da organização: todos listam e aplicam, só o administrador muda o cadastro."""
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import (
    Member, Tag, contact_tags, conversation_tags, deal_tags, get_db, lead_tags,
)
from routers.deals import membro_atual, travar_organizacao
from services.entrada import texto
from services.etiquetas import (
    LIMITE_DE_ETIQUETAS, TAMANHO_MAXIMO, chave_da_etiqueta, contar_uso, excluir_etiqueta, resumo,
)
from services.permissoes import pode

router = APIRouter(prefix="/api/tags", tags=["tags"])

REPETIDA = "Já existe uma etiqueta com esse nome."


# ── Entrada ──────────────────────────────────────────────────────────────────
def _nome(valor: str) -> str:
    valor = texto(valor)
    chave_da_etiqueta(valor)
    return valor


Nome = Annotated[str, Field(max_length=TAMANHO_MAXIMO), AfterValidator(_nome)]
Cor = Literal["gray", "green", "blue", "amber", "red", "purple"]


class TagCreate(BaseModel):
    name: Nome
    color: Cor = "gray"


class TagUpdate(BaseModel):
    name: Optional[Nome] = None
    color: Optional[Cor] = None


# ── Acesso ───────────────────────────────────────────────────────────────────
def _so_admin(membro: Member) -> None:
    if not pode(membro, "crm.manage"):
        raise HTTPException(status_code=403, detail="Só um administrador pode mudar as etiquetas.")


def _etiqueta(db: Session, membro: Member, tag_id: int) -> Tag:
    etiqueta = (db.query(Tag).filter(Tag.id == tag_id, Tag.org_id == membro.org_id)
                .with_for_update().first())
    if etiqueta is None:
        raise HTTPException(status_code=404, detail="Etiqueta não encontrada.")
    return etiqueta


def _gravar(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=REPETIDA)


def _em_uso(negocios: int, pessoas: int, conversas: int, empresas: int) -> str:
    partes = [f"{n} {um if n == 1 else varios}" for n, um, varios in (
        (negocios, "negócio", "negócios"), (empresas, "empresa", "empresas"),
        (pessoas, "pessoa", "pessoas"), (conversas, "conversa", "conversas")) if n]
    return " e ".join(partes)


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("")
def listar(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    etiquetas = db.query(Tag).filter(Tag.org_id == membro.org_id).order_by(Tag.key).all()
    ids = [t.id for t in etiquetas]
    negocios, pessoas, empresas = (
        contar_uso(db, ligacao, ids) for ligacao in (deal_tags, contact_tags, lead_tags))
    return {"tags": [{**resumo(t), "deals": negocios.get(t.id, 0),
                      "contacts": pessoas.get(t.id, 0),
                      "companies": empresas.get(t.id, 0)} for t in etiquetas],
            "can_manage": pode(membro, "crm.manage")}


@router.post("", status_code=201)
def criar(body: TagCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    if db.query(Tag).filter(Tag.org_id == membro.org_id).count() >= LIMITE_DE_ETIQUETAS:
        raise HTTPException(status_code=409, detail=(
            f"O limite é de {LIMITE_DE_ETIQUETAS} etiquetas. Exclua uma antes de criar outra."))
    etiqueta = Tag(org_id=membro.org_id, name=body.name, key=chave_da_etiqueta(body.name),
                   color=body.color)
    db.add(etiqueta)
    _gravar(db)
    return resumo(etiqueta)


@router.patch("/{tag_id}")
def editar(tag_id: int, body: TagUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    etiqueta = _etiqueta(db, membro, tag_id)
    if body.name is not None:
        etiqueta.name, etiqueta.key = body.name, chave_da_etiqueta(body.name)
    if body.color is not None:
        etiqueta.color = body.color
    _gravar(db)
    return resumo(etiqueta)


@router.delete("/{tag_id}", status_code=204)
def excluir(tag_id: int, confirm: bool = Query(False), db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Etiqueta em uso só sai com confirmação: a recusa diz em quantos registros ela está."""
    _so_admin(membro)
    etiqueta = _etiqueta(db, membro, tag_id)
    uso = _em_uso(*(contar_uso(db, ligacao, [tag_id]).get(tag_id, 0)
                    for ligacao in (deal_tags, contact_tags, conversation_tags, lead_tags)))
    if uso and not confirm:
        raise HTTPException(status_code=409, detail=f"Esta etiqueta está em {uso}.")
    excluir_etiqueta(db, etiqueta)
    db.commit()
