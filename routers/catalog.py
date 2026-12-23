"""Cadastros da organização: motivos de perda e origens."""
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.orm import Session

from models.database import CatalogItem, Member, get_db
from routers.deals import membro_atual, travar_organizacao
from services.cadastros import (
    DO_SISTEMA, LIMITE_DE_ITENS, PADROES, TAMANHO_DO_NOME, itens, opcoes, personalizar, renomear,
    uso_dos_nomes,
)
from services.contatos import nome_comparavel
from services.entrada import texto
from services.permissoes import pode

router = APIRouter(prefix="/api/catalog", tags=["catalog"])


# ── Entrada ──────────────────────────────────────────────────────────────────
Tipo = Literal["lost_reason", "source"]
Nome = Annotated[str, Field(max_length=TAMANHO_DO_NOME), AfterValidator(texto)]


class ItemCreate(BaseModel):
    name: Nome


class ItemUpdate(BaseModel):
    name: Optional[Nome] = None
    active: Optional[bool] = None


class ItemOrder(BaseModel):
    ids: List[int] = Field(max_length=LIMITE_DE_ITENS)


# ── Acesso ───────────────────────────────────────────────────────────────────
def _so_admin(membro: Member) -> None:
    if not pode(membro, "crm.manage"):
        raise HTTPException(status_code=403, detail="Só um administrador pode mudar os cadastros.")


def _item(lista: List[CatalogItem], item_id: int) -> CatalogItem:
    item = next((i for i in lista if i.id == item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Opção não encontrada.")
    return item


def _exigir_nome_livre(tipo: str, lista: List[CatalogItem], nome: str,
                       menos: Optional[int] = None) -> None:
    chave = nome_comparavel(nome)
    if chave in {nome_comparavel(n) for n in DO_SISTEMA[tipo]}:
        raise HTTPException(status_code=409, detail="Esse nome é usado pelo próprio sistema.")
    if any(nome_comparavel(i.name) == chave for i in lista if i.id != menos):
        raise HTTPException(status_code=409, detail="Já existe uma opção com esse nome.")


def _exigir_outra_ativa(lista: List[CatalogItem], item: CatalogItem) -> None:
    if item.active and not any(i.active for i in lista if i is not item):
        raise HTTPException(status_code=409,
                            detail="A lista precisa de ao menos uma opção ativa.")


def _saida(item: CatalogItem, uso: dict) -> dict:
    return {"id": item.id, "name": item.name, "active": item.active,
            "used_by": uso.get(nome_comparavel(item.name), 0)}


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("/{kind}")
def listar_opcoes(kind: Tipo, db: Session = Depends(get_db),
                  membro: Member = Depends(membro_atual)):
    """Para os formulários. `free_text`: a organização ainda aceita qualquer texto."""
    return {"options": opcoes(db, membro.org_id, kind),
            "free_text": not itens(db, membro.org_id, kind),
            "can_manage": pode(membro, "crm.manage")}


@router.get("/{kind}/items")
def listar_itens(kind: Tipo, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    gravados = itens(db, membro.org_id, kind)
    uso = uso_dos_nomes(db, membro.org_id, kind)
    lista = [_saida(i, uso) for i in gravados] or [
        {"id": None, "name": nome, "active": True, "used_by": uso.get(nome_comparavel(nome), 0)}
        for nome in PADROES[kind]]
    return {"items": lista, "customized": bool(gravados), "limit": LIMITE_DE_ITENS}


@router.post("/{kind}/customize")
def personalizar_lista(kind: Tipo, db: Session = Depends(get_db),
                       membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    personalizar(db, membro.org_id, kind)
    db.commit()
    return listar_itens(kind, db, membro)


@router.post("/{kind}", status_code=201)
def criar(kind: Tipo, body: ItemCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    lista = personalizar(db, membro.org_id, kind)
    if len(lista) >= LIMITE_DE_ITENS:
        raise HTTPException(status_code=409, detail=f"O limite é de {LIMITE_DE_ITENS} opções.")
    _exigir_nome_livre(kind, lista, body.name)
    item = CatalogItem(org_id=membro.org_id, kind=kind, name=body.name, active=True,
                       position=max(i.position for i in lista) + 1)
    db.add(item)
    db.commit()
    return _saida(item, uso_dos_nomes(db, membro.org_id, kind))


@router.put("/{kind}/order")
def ordenar(kind: Tipo, body: ItemOrder, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Recebe todos os ids da lista, na ordem desejada."""
    _so_admin(membro)
    travar_organizacao(db, membro)
    lista = {i.id: i for i in itens(db, membro.org_id, kind)}
    if sorted(body.ids) != sorted(lista):
        raise HTTPException(status_code=409,
                            detail="A lista mudou enquanto você ordenava. Abra de novo.")
    for posicao, item_id in enumerate(body.ids):
        lista[item_id].position = posicao
    db.commit()
    return {"ids": body.ids}


@router.patch("/{kind}/{item_id}")
def editar(kind: Tipo, item_id: int, body: ItemUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    travar_organizacao(db, membro)
    lista = itens(db, membro.org_id, kind)
    item = _item(lista, item_id)
    if body.name is not None and body.name != item.name:
        _exigir_nome_livre(kind, lista, body.name, menos=item.id)
        renomear(db, item, body.name)
    if body.active is not None:
        if not body.active:
            _exigir_outra_ativa(lista, item)
        item.active = body.active
    db.commit()
    return _saida(item, uso_dos_nomes(db, membro.org_id, kind))


@router.delete("/{kind}/{item_id}")
def excluir(kind: Tipo, item_id: int, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Sem uso, some; usada em algum registro, só é desativada."""
    _so_admin(membro)
    travar_organizacao(db, membro)
    lista = itens(db, membro.org_id, kind)
    item = _item(lista, item_id)
    _exigir_outra_ativa(lista, item)
    usado = uso_dos_nomes(db, membro.org_id, kind).get(nome_comparavel(item.name), 0) > 0
    if usado:
        item.active = False
    else:
        db.delete(item)
    db.commit()
    return {"deleted": not usado}
