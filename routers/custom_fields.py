"""Campos personalizados de negócios, pessoas e empresas: todos leem, quem configura o CRM muda."""
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from models.database import CustomField, Member, get_db
from routers.deals import membro_atual, travar_organizacao
from services.campos import (
    COM_OPCOES, LIMITE_DE_CAMPOS, LIMITE_DE_OPCOES, SEPARADOR, ErroDeCampo,
    campos_da_organizacao, saida_do_campo, uso_dos_campos,
)
from services.contatos import nome_comparavel
from services.entrada import texto
from services.permissoes import pode

router = APIRouter(prefix="/api/custom-fields", tags=["custom-fields"])


# ── Entrada ──────────────────────────────────────────────────────────────────
def _sem_repeticao(opcoes: List[str]) -> List[str]:
    if len({nome_comparavel(o) for o in opcoes}) != len(opcoes):
        raise ValueError("há opções repetidas na lista")
    return opcoes


Entidade = Literal["deal", "contact", "company"]
Tipo = Literal["text", "longtext", "number", "money", "date", "time", "phone", "email", "link",
               "boolean", "choice", "multi"]
Nome = Annotated[str, Field(max_length=80), AfterValidator(texto)]
Opcoes = Annotated[List[Nome], Field(max_length=LIMITE_DE_OPCOES), AfterValidator(_sem_repeticao)]


class FieldCreate(BaseModel):
    entity: Entidade
    label: Nome
    kind: Tipo
    options: Opcoes = []
    required: bool = False
    active: bool = True


class FieldUpdate(BaseModel):
    label: Optional[Nome] = None
    kind: Optional[Tipo] = None
    options: Optional[Opcoes] = None
    required: Optional[bool] = None
    active: Optional[bool] = None


class FieldOrder(BaseModel):
    entity: Entidade
    ids: List[int] = Field(max_length=LIMITE_DE_CAMPOS)


# ── Acesso ───────────────────────────────────────────────────────────────────
def _so_admin(membro: Member) -> None:
    if not pode(membro, "crm.manage"):
        raise HTTPException(status_code=403,
                            detail="Só um administrador pode mudar os campos personalizados.")


def _campo(db: Session, membro: Member, field_id: int) -> CustomField:
    # A trava espera quem está gravando um valor neste campo agora.
    campo = db.query(CustomField).filter(
        CustomField.id == field_id, CustomField.org_id == membro.org_id
    ).with_for_update().first()
    if campo is None:
        raise HTTPException(status_code=404, detail="Campo não encontrado.")
    return campo


def _exigir_nome_livre(campos: List[CustomField], nome: str, menos: Optional[int] = None) -> None:
    if any(nome_comparavel(c.label) == nome_comparavel(nome) for c in campos if c.id != menos):
        raise HTTPException(status_code=409, detail="Já existe um campo com esse nome.")


def _opcoes(tipo: str, opcoes: List[str]) -> List[str]:
    if tipo not in COM_OPCOES:
        return []
    if not opcoes:
        raise ErroDeCampo([("options", "escreva ao menos uma opção")])
    if tipo == "multi" and any(SEPARADOR in o for o in opcoes):
        raise ErroDeCampo([("options", "não use ponto e vírgula no nome de uma opção")])
    return opcoes


def _uso(db: Session, membro: Member, campo: CustomField) -> int:
    return uso_dos_campos(db, membro.org_id, campo.entity, [campo])[campo.id]


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("")
def listar(
    entity: Entidade = Query(...),
    all: bool = Query(False),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    """Os ativos, para os formulários; com `all`, também os desativados e o uso de cada um."""
    if all:
        _so_admin(membro)
    campos = campos_da_organizacao(db, membro.org_id, entity, so_ativos=not all)
    uso = uso_dos_campos(db, membro.org_id, entity, campos) if all else {}
    return {"fields": [{**saida_do_campo(c), **({"used_by": uso[c.id]} if all else {})}
                       for c in campos],
            "limit": LIMITE_DE_CAMPOS, "can_manage": pode(membro, "crm.manage")}


@router.post("", status_code=201)
def criar(body: FieldCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    campos = campos_da_organizacao(db, membro.org_id, body.entity)
    if len(campos) >= LIMITE_DE_CAMPOS:
        raise HTTPException(status_code=409, detail=(
            f"O limite é de {LIMITE_DE_CAMPOS} campos, contando os desativados."))
    _exigir_nome_livre(campos, body.label)
    dados = body.model_dump()
    dados["options"] = _opcoes(body.kind, body.options)
    campo = CustomField(org_id=membro.org_id, **dados,
                        position=max((c.position for c in campos), default=-1) + 1)
    db.add(campo)
    db.commit()
    return {**saida_do_campo(campo), "used_by": 0}


@router.put("/order")
def ordenar(body: FieldOrder, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Recebe todos os ids do tipo de registro, na ordem desejada."""
    _so_admin(membro)
    travar_organizacao(db, membro)
    campos = {c.id: c for c in campos_da_organizacao(db, membro.org_id, body.entity)}
    if sorted(body.ids) != sorted(campos):
        raise HTTPException(status_code=409,
                            detail="Os campos mudaram enquanto você ordenava. Abra de novo.")
    for posicao, field_id in enumerate(body.ids):
        campos[field_id].position = posicao
    db.commit()
    return {"ids": body.ids}


@router.patch("/{field_id}")
def editar(field_id: int, body: FieldUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    campo = _campo(db, membro, field_id)
    mudancas = body.model_dump(exclude_unset=True, exclude_none=True)
    if "label" in mudancas:
        _exigir_nome_livre(campos_da_organizacao(db, membro.org_id, campo.entity),
                           mudancas["label"], menos=campo.id)
    uso = _uso(db, membro, campo)
    tipo = mudancas.get("kind", campo.kind)
    if tipo != campo.kind and uso:
        raise HTTPException(status_code=409, detail=(
            "O tipo não pode mudar: já há registros com este campo preenchido."))
    if tipo != campo.kind or "options" in mudancas:
        mudancas["options"] = _opcoes(tipo, mudancas.get("options", campo.options))
    for nome, valor in mudancas.items():
        setattr(campo, nome, valor)
    db.commit()
    return {**saida_do_campo(campo), "used_by": uso}


@router.delete("/{field_id}")
def excluir(field_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Sem uso, some; com valor em algum registro, só é desativado e nada se perde."""
    _so_admin(membro)
    travar_organizacao(db, membro)
    campo = _campo(db, membro, field_id)
    usado = _uso(db, membro, campo) > 0
    if usado:
        campo.active = False
    else:
        db.delete(campo)
    db.commit()
    return {"deleted": not usado}
