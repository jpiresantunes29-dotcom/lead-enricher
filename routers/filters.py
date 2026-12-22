"""Filtros avançados: campos disponíveis e filtros salvos de negócios e pessoas."""
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from models.database import Member, SavedFilter, get_db
from routers.deals import membro_atual, travar_organizacao, utc_na_saida
from services.entrada import texto
from services.equipe import membros_da_organizacao, nome_do_membro
from services.filtros import (
    MAX_CONDICOES, MAX_DIAS, MAX_GRUPOS, OPERADORES, Definicao, Entidade, FiltroInvalido,
    campos_da_entidade, conferir, filtro_visivel,
)

router = APIRouter(prefix="/api/filters", tags=["filters"])

LIMITE_POR_PESSOA = 100

#: Em data, "é igual a" soa estranho.
_NA_DATA = {"eq": "é no dia", "neq": "não é no dia"}


# ── Entrada ──────────────────────────────────────────────────────────────────
Nome = Annotated[str, Field(max_length=80), AfterValidator(texto)]
FilterId = Annotated[int, Path(ge=1, le=2 ** 31 - 1)]


class FilterCreate(BaseModel):
    entity: Entidade
    name: Nome
    definition: Definicao
    shared: bool = False


class FilterUpdate(BaseModel):
    name: Optional[Nome] = None
    definition: Optional[Definicao] = None
    shared: Optional[bool] = None


# ── Acesso ───────────────────────────────────────────────────────────────────
def _pode_editar(membro: Member, f: SavedFilter) -> bool:
    return membro.role == "admin" or f.user_id == membro.user_id


def _para_editar(db: Session, membro: Member, filter_id: int) -> SavedFilter:
    salvo = filtro_visivel(db, membro, filter_id)
    if not _pode_editar(membro, salvo):
        raise HTTPException(status_code=403,
                            detail="Só quem criou o filtro ou um administrador pode mudá-lo.")
    return salvo


def _exigir_valida(db: Session, membro: Member, entidade: str, definicao: Definicao) -> None:
    """Ao salvar, item excluído também é recusado: a pessoa está na tela para corrigir."""
    try:
        avisos = conferir(entidade, definicao, membro, db)
    except FiltroInvalido as e:
        raise HTTPException(status_code=422, detail=str(e))
    if avisos:
        raise HTTPException(status_code=422, detail=avisos[0])


def _exigir_nome_livre(db: Session, org_id: str, user_id: str, entidade: str, nome: str,
                       menos: Optional[int] = None) -> None:
    consulta = db.query(SavedFilter.id).filter(
        SavedFilter.org_id == org_id, SavedFilter.user_id == user_id,
        SavedFilter.entity == entidade, func.lower(SavedFilter.name) == func.lower(nome))
    if menos is not None:
        consulta = consulta.filter(SavedFilter.id != menos)
    if consulta.first():
        raise HTTPException(status_code=409, detail="Já existe um filtro com esse nome.")


# ── Saída ────────────────────────────────────────────────────────────────────
def _avisos(f: SavedFilter, campos: dict, membro: Member, db: Session) -> list[str]:
    try:
        return conferir(f.entity, f.definition, membro, db, campos)
    except FiltroInvalido as e:
        return [str(e)]


def _saida(f: SavedFilter, membro: Member, autor: str, avisos: list[str]) -> dict:
    return {"id": f.id, "entity": f.entity, "name": f.name, "definition": f.definition,
            "shared": f.shared, "mine": f.user_id == membro.user_id, "author": autor,
            "can_edit": _pode_editar(membro, f), "warnings": avisos,
            "updated_at": utc_na_saida(f.updated_at)}


def _saida_de_um(db: Session, f: SavedFilter, membro: Member) -> dict:
    autor = db.query(Member).filter(
        Member.user_id == f.user_id, Member.org_id == membro.org_id).first()
    return _saida(f, membro, nome_do_membro(autor) if autor else "Sem nome",
                  _avisos(f, campos_da_entidade(f.entity, membro, db), membro, db))


# ── Rotas ────────────────────────────────────────────────────────────────────
@router.get("/fields")
def campos(entity: Entidade = Query(...), db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    def operador(tipo, op):
        rotulo, valores = OPERADORES[op]
        return {"key": op, "label": _NA_DATA.get(op, rotulo) if tipo == "date" else rotulo,
                "values": valores}

    return {
        "entity": entity,
        "limits": {"groups": MAX_GRUPOS, "conditions": MAX_CONDICOES, "days": MAX_DIAS},
        "fields": [{"key": c.chave, "label": c.rotulo, "type": c.tipo,
                    "custom": c.chave.startswith("custom:"), "options": c.opcoes,
                    "suggestions": c.sugestoes,
                    "operators": [operador(c.tipo, op) for op in c.operadores]}
                   for c in campos_da_entidade(entity, membro, db).values()],
    }


@router.get("")
def listar(entity: Entidade = Query(...), db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    salvos = (db.query(SavedFilter)
              .filter(SavedFilter.org_id == membro.org_id, SavedFilter.entity == entity,
                      or_(SavedFilter.user_id == membro.user_id, SavedFilter.shared.is_(True)))
              .order_by(func.lower(SavedFilter.name), SavedFilter.id).all())
    if not salvos:
        return {"filters": []}
    disponiveis = campos_da_entidade(entity, membro, db)
    nomes = {m.user_id: nome_do_membro(m)
             for m in membros_da_organizacao(db, membro.org_id, so_ativos=False)}
    return {"filters": [_saida(f, membro, nomes.get(f.user_id, "Sem nome"),
                               _avisos(f, disponiveis, membro, db)) for f in salvos]}


@router.post("", status_code=201)
def criar(body: FilterCreate, db: Session = Depends(get_db),
          membro: Member = Depends(membro_atual)):
    # A trava faz dois cliques seguidos não criarem dois filtros iguais.
    travar_organizacao(db, membro)
    if db.query(SavedFilter.id).filter(
        SavedFilter.org_id == membro.org_id, SavedFilter.user_id == membro.user_id,
    ).count() >= LIMITE_POR_PESSOA:
        raise HTTPException(status_code=409, detail=(
            f"Você já tem {LIMITE_POR_PESSOA} filtros salvos. Exclua algum antes."))
    _exigir_nome_livre(db, membro.org_id, membro.user_id, body.entity, body.name)
    _exigir_valida(db, membro, body.entity, body.definition)
    salvo = SavedFilter(org_id=membro.org_id, user_id=membro.user_id, entity=body.entity,
                        name=body.name, definition=body.definition.model_dump(), shared=body.shared)
    db.add(salvo)
    db.commit()
    return _saida_de_um(db, salvo, membro)


@router.patch("/{filter_id}")
def editar(filter_id: FilterId, body: FilterUpdate, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    travar_organizacao(db, membro)
    salvo = _para_editar(db, membro, filter_id)
    if body.name is not None:
        _exigir_nome_livre(db, membro.org_id, salvo.user_id, salvo.entity, body.name, salvo.id)
        salvo.name = body.name
    if body.definition is not None:
        _exigir_valida(db, membro, salvo.entity, body.definition)
        salvo.definition = body.definition.model_dump()
    if body.shared is not None:
        salvo.shared = body.shared
    db.commit()
    return _saida_de_um(db, salvo, membro)


@router.delete("/{filter_id}", status_code=204)
def excluir(filter_id: FilterId, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    # Sem a trava, uma edição simultânea tentaria gravar um filtro que já saiu.
    travar_organizacao(db, membro)
    db.delete(_para_editar(db, membro, filter_id))
    db.commit()
