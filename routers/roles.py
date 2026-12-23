"""Papéis e grupos da equipe. O que cada permissão libera está em services/permissoes."""
from typing import Annotated, Dict, List, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import AfterValidator, BaseModel, Field, StrictBool, StrictStr
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from models.database import (
    HIDDEN_LEAD_STATUSES, Contact, Deal, Invite, Lead, Member, Role, Team, TeamMember, get_db,
)
from routers.deals import membro_atual
from routers.team import _so_admin, _travar_como_admin
from services.entrada import sem_nulo, texto
from services.equipe import (
    grupo_da_organizacao, grupos_da_organizacao, membros_da_organizacao, nome_do_membro,
    papeis_da_organizacao, papel_da_organizacao,
)
from services.permissoes import (
    CATALOGO, PessoaDePrevia, alcance, arrumar, catalogo_para_tela, condicao,
    condicao_de_empresas, papeis_prontos, permissoes_de,
)

router = APIRouter(prefix="/api", tags=["roles"])

LIMITE_DE_PAPEIS = 30
LIMITE_DE_GRUPOS = 50
#: Já são os nomes dos acessos que todo mundo tem.
NOMES_DO_SISTEMA = ("administrador", "vendedor")


# ── Entrada ──────────────────────────────────────────────────────────────────
def _permissoes(recebidas: dict) -> dict:
    for chave, valor in recebidas.items():
        if chave in CATALOGO and not CATALOGO[chave].aceita(valor):
            raise ValueError(f"valor inválido em {CATALOGO[chave].rotulo.lower()}")
    return recebidas


Id = Annotated[int, Path(ge=1, le=2 ** 31 - 1)]
NomeDoPapel = Annotated[str, Field(max_length=60), AfterValidator(texto)]
NomeDoGrupo = Annotated[str, Field(max_length=80), AfterValidator(texto)]
Permissoes = Annotated[
    Dict[Annotated[str, Field(max_length=60)],
         Union[StrictBool, Annotated[StrictStr, Field(max_length=10)]]],
    Field(max_length=100), AfterValidator(_permissoes)]


class RoleIn(BaseModel):
    name: NomeDoPapel
    permissions: Permissoes


class RolePreview(BaseModel):
    permissions: Permissoes
    user_id: Annotated[Optional[str], Field(max_length=64)] = None


class PessoaDoGrupo(BaseModel):
    user_id: Annotated[str, Field(min_length=1, max_length=64), AfterValidator(sem_nulo)]
    leader: bool = False


class TeamIn(BaseModel):
    name: NomeDoGrupo
    members: List[PessoaDoGrupo] = Field(default=[], max_length=200)


# ── Acesso ───────────────────────────────────────────────────────────────────
def _papel(db: Session, membro: Member, role_id: int) -> Role:
    papel = papel_da_organizacao(db, membro.org_id, role_id)
    if papel is None:
        raise HTTPException(status_code=404, detail="Papel não encontrado.")
    return papel


def _grupo(db: Session, membro: Member, team_id: int) -> Team:
    grupo = grupo_da_organizacao(db, membro.org_id, team_id)
    if grupo is None:
        raise HTTPException(status_code=404, detail="Grupo não encontrado.")
    return grupo


def _exigir_nome_livre(existentes: list, nome: str, menos: Optional[int], aviso: str) -> None:
    if any(e.id != menos and e.name.casefold() == nome.casefold() for e in existentes):
        raise HTTPException(status_code=409, detail=aviso)


def _conferir_papel(db: Session, membro: Member, nome: str, menos: Optional[int] = None) -> list:
    if nome.casefold() in NOMES_DO_SISTEMA:
        raise HTTPException(status_code=409, detail="Este nome já é usado pelo sistema.")
    existentes = papeis_da_organizacao(db, membro.org_id)
    _exigir_nome_livre(existentes, nome, menos, "Já existe um papel com esse nome.")
    return existentes


# ── Saída ────────────────────────────────────────────────────────────────────
def _saida(papel: Role) -> dict:
    return {"id": papel.id, "name": papel.name, "permissions": arrumar(papel.permissions)}


def _ignoradas(recebidas: dict) -> list:
    return sorted(set(recebidas) - set(CATALOGO))


# ── Papéis ───────────────────────────────────────────────────────────────────
@router.get("/roles")
def listar(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """Tudo o que a tela de papéis e grupos precisa, de uma vez."""
    _so_admin(membro)
    return {
        "catalog": catalogo_para_tela(), "templates": papeis_prontos(),
        "roles": [_saida(p) for p in papeis_da_organizacao(db, membro.org_id)],
        "teams": grupos_da_organizacao(db, membro.org_id),
        "members": [{"user_id": m.user_id, "name": nome_do_membro(m), "active": m.active,
                     "role": m.role, "role_id": m.role_id}
                    for m in membros_da_organizacao(db, membro.org_id, so_ativos=False)]}


@router.get("/roles/me")
def o_meu(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """O que a própria pessoa pode, para a tela não oferecer o que será recusado."""
    papel = papel_da_organizacao(db, membro.org_id, membro.role_id)
    return {"role": membro.role, "role_name": papel.name if papel else None,
            "permissions": permissoes_de(membro)}


@router.post("/roles", status_code=201)
def criar(body: RoleIn, db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    if len(_conferir_papel(db, membro, body.name)) >= LIMITE_DE_PAPEIS:
        raise HTTPException(status_code=409,
                            detail=f"Cada equipe pode ter até {LIMITE_DE_PAPEIS} papéis.")
    papel = Role(org_id=membro.org_id, name=body.name, permissions=arrumar(body.permissions))
    db.add(papel)
    db.commit()
    return {**_saida(papel), "ignored": _ignoradas(body.permissions)}


@router.put("/roles/{role_id}")
def editar(role_id: Id, body: RoleIn, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    """Vale na próxima ação de quem tem o papel."""
    _travar_como_admin(db, membro)
    papel = _papel(db, membro, role_id)
    _conferir_papel(db, membro, body.name, menos=papel.id)
    papel.name = body.name
    papel.permissions = arrumar(body.permissions)
    db.commit()
    return {**_saida(papel), "ignored": _ignoradas(body.permissions)}


@router.delete("/roles/{role_id}", status_code=204)
def excluir(role_id: Id, move_to: Optional[str] = Query(None, pattern=r"^(seller|[0-9]{1,9})$"),
            db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    """Papel em uso só sai dizendo para onde as pessoas vão: sem isso elas ganhariam o padrão."""
    _travar_como_admin(db, membro)
    papel = _papel(db, membro, role_id)
    pessoas = db.query(Member).filter(Member.org_id == membro.org_id, Member.role_id == papel.id)
    abertos = db.query(Invite).filter(Invite.org_id == membro.org_id, Invite.role_id == papel.id)
    total, esperando = pessoas.count(), abertos.count()
    if (total or esperando) and move_to is None:
        partes = [f"{n} {um if n == 1 else varios}" for n, um, varios in (
            (total, "pessoa", "pessoas"), (esperando, "convite em aberto", "convites em aberto")) if n]
        raise HTTPException(status_code=409, detail=(
            f"Este papel está em uso por {' e '.join(partes)}. Escolha o papel que fica no lugar."))
    if total or esperando:
        novo = None if move_to == "seller" else _papel(db, membro, int(move_to)).id
        if novo == papel.id:
            raise HTTPException(status_code=422, detail="Escolha outro papel para ficar no lugar.")
        pessoas.update({Member.role_id: novo}, synchronize_session=False)
        abertos.update({Invite.role_id: novo}, synchronize_session=False)
    db.delete(papel)
    db.commit()


# ── Prévia ───────────────────────────────────────────────────────────────────
def _contar(db: Session, base, condicoes: list) -> dict:
    linha = base.with_entities(
        func.count(), *(func.sum(case((c, 1), else_=0)) for c in condicoes)).one()
    return dict(zip(("total", "view", "edit", "delete"), (int(n or 0) for n in linha)))


@router.post("/roles/preview")
def previa(body: RolePreview, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    """Com uma pessoa escolhida, quantos registros ela veria e mudaria. Não grava nada."""
    _so_admin(membro)
    permissoes = arrumar(body.permissions)
    if not body.user_id:
        return {"permissions": permissoes, "counts": None, "in_team": None}
    pessoa = db.query(Member).filter(
        Member.user_id == body.user_id, Member.org_id == membro.org_id,
        Member.active.is_(True)).first()
    if pessoa is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada na equipe.")
    como = PessoaDePrevia(pessoa.user_id, pessoa.org_id, permissoes)
    acoes = ("view", "edit", "delete")
    contagem = {"companies": _contar(
        db, db.query(Lead).filter(Lead.org_id == como.org_id,
                                  Lead.status.notin_(HIDDEN_LEAD_STATUSES)),
        [condicao_de_empresas(como, a) for a in acoes])}
    for nome, modelo in (("contacts", Contact), ("deals", Deal)):
        contagem[nome] = _contar(
            db, db.query(modelo).filter(modelo.org_id == como.org_id),
            [condicao(como, f"{nome}.{a}", modelo.owner_id) for a in acoes])
    no_grupo = PessoaDePrevia(como.user_id, como.org_id, {"deals.view": "team"})
    return {"permissions": permissoes, "counts": contagem,
            "in_team": len(alcance(db, no_grupo, "deals")) > 1}


# ── Grupos ───────────────────────────────────────────────────────────────────
def _por_pessoas(db: Session, membro: Member, grupo: Team, pessoas: List[PessoaDoGrupo]) -> None:
    lideres = {p.user_id: p.leader for p in pessoas}
    if len(lideres) != len(pessoas):
        raise HTTPException(status_code=422, detail="A mesma pessoa aparece duas vezes.")
    achadas = db.query(Member.user_id).filter(
        Member.org_id == membro.org_id, Member.user_id.in_(lideres)).count()
    if achadas != len(lideres):
        raise HTTPException(status_code=404, detail="Pessoa não encontrada na equipe.")
    db.query(TeamMember).filter(TeamMember.team_id == grupo.id).delete()
    db.add_all(TeamMember(team_id=grupo.id, user_id=u, leader=lider)
               for u, lider in lideres.items())


def _conferir_grupo(db: Session, membro: Member, nome: str, menos: Optional[int] = None) -> list:
    existentes = db.query(Team).filter(Team.org_id == membro.org_id).all()
    _exigir_nome_livre(existentes, nome, menos, "Já existe um grupo com esse nome.")
    return existentes


def _saida_do_grupo(db: Session, membro: Member, team_id: int) -> dict:
    return next(g for g in grupos_da_organizacao(db, membro.org_id) if g["id"] == team_id)


@router.post("/teams", status_code=201)
def criar_grupo(body: TeamIn, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    if len(_conferir_grupo(db, membro, body.name)) >= LIMITE_DE_GRUPOS:
        raise HTTPException(status_code=409,
                            detail=f"Cada equipe pode ter até {LIMITE_DE_GRUPOS} grupos.")
    grupo = Team(org_id=membro.org_id, name=body.name)
    db.add(grupo)
    db.flush()
    _por_pessoas(db, membro, grupo, body.members)
    db.commit()
    return _saida_do_grupo(db, membro, grupo.id)


@router.put("/teams/{team_id}")
def editar_grupo(team_id: Id, body: TeamIn, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    """Recebe o grupo inteiro: quem não vem na lista sai dele."""
    _travar_como_admin(db, membro)
    grupo = _grupo(db, membro, team_id)
    _conferir_grupo(db, membro, body.name, menos=grupo.id)
    grupo.name = body.name
    _por_pessoas(db, membro, grupo, body.members)
    db.commit()
    return _saida_do_grupo(db, membro, grupo.id)


@router.delete("/teams/{team_id}", status_code=204)
def excluir_grupo(team_id: Id, db: Session = Depends(get_db),
                  membro: Member = Depends(membro_atual)):
    """As pessoas continuam na equipe. Convite que apontava para o grupo segue sem ele."""
    _travar_como_admin(db, membro)
    grupo = _grupo(db, membro, team_id)
    db.query(TeamMember).filter(TeamMember.team_id == grupo.id).delete()
    db.query(Invite).filter(Invite.team_id == grupo.id).update({Invite.team_id: None})
    db.delete(grupo)
    db.commit()
