"""Equipe: pessoas, papel de cada uma, convites e transferência de carteira."""
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import AfterValidator, BaseModel, Field, model_validator
from sqlalchemy import func
from sqlalchemy.orm import Session

from middleware.auth import get_current_user
from middleware.limites import limiter
from models.database import Invite, Member, Org, Role, Team, TeamMember, get_db, utcnow
from routers.deals import membro_atual, travar_organizacao, utc_na_saida
from routers.privacy import _site_url
from services.conversas_da_equipe import devolver_conversas
from services import convites
from services.contatos import validar_email
from services.empresas import levar_empresas, quantas_visiveis
from services.entrada import sem_nulo, texto
from services.equipe import (
    atualizar_identidade, carteira, grupo_da_organizacao, grupos_da_organizacao,
    membros_da_organizacao, nome_do_membro, papeis_da_organizacao, papel_da_organizacao,
    sair_dos_grupos, devolver_tarefas, transferir_carteira,
)
from services.orgs import membro_do_usuario

router = APIRouter(prefix="/api/team", tags=["team"])


# ── Entrada ──────────────────────────────────────────────────────────────────
Papel = Literal["admin", "seller"]
NomeDaOrg = Annotated[str, Field(max_length=120), AfterValidator(texto)]
Email = Annotated[str, Field(max_length=254), AfterValidator(validar_email)]
IdDaPessoa = Annotated[str, Path(max_length=64), AfterValidator(sem_nulo)]
Destino = Annotated[str, Field(min_length=1, max_length=64), AfterValidator(sem_nulo)]
IdDoConvite = Annotated[int, Path(ge=1, le=2 ** 31 - 1)]
IdEscolhido = Annotated[Optional[int], Field(ge=1, le=2 ** 31 - 1)]


class OrgUpdate(BaseModel):
    name: NomeDaOrg


class PapelEscolhido(BaseModel):
    role: Papel = "seller"
    #: Papel criado pela equipe; só existe para quem não é administrador.
    role_id: IdEscolhido = None

    @model_validator(mode="after")
    def _administrador_nao_tem_papel(self):
        if self.role == "admin" and self.role_id is not None:
            raise ValueError("administrador já pode tudo e não usa papel")
        return self


class MemberUpdate(PapelEscolhido):
    role: Papel


class Transfer(BaseModel):
    to_user_id: Destino
    include_closed: bool = False


class Deactivate(BaseModel):
    transfer_to: Optional[Destino] = None
    include_closed: bool = False


class InviteCreate(PapelEscolhido):
    email: Email
    team_id: IdEscolhido = None


class InviteCode(BaseModel):
    code: Annotated[str, Field(max_length=200)]


class InviteAccept(InviteCode):
    #: A pessoa leu que a equipe vai ver as empresas dela.
    share_companies: bool = False


# ── Acesso ───────────────────────────────────────────────────────────────────
def _so_admin(membro: Member) -> None:
    if not membro.active or membro.role != "admin":
        raise HTTPException(status_code=403, detail="Só um administrador pode mudar a equipe.")


def _travar_como_admin(db: Session, membro: Member) -> None:
    """
    Toda mudança de equipe passa por aqui, uma por vez na organização. O papel é
    conferido de novo depois da espera: outra pessoa pode tê-lo mudado no meio.
    """
    _so_admin(membro)
    org_id = membro.org_id
    travar_organizacao(db, membro)
    db.refresh(membro)
    if membro.org_id != org_id:
        raise HTTPException(status_code=409, detail="Sua equipe mudou. Recarregue a página.")
    _so_admin(membro)


def _pessoa(db: Session, membro: Member, user_id: str) -> Member:
    pessoa = (db.query(Member).filter(Member.user_id == user_id, Member.org_id == membro.org_id)
              .populate_existing().first())
    if pessoa is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada na equipe.")
    return pessoa


def _convite(db: Session, membro: Member, invite_id: int) -> Invite:
    convite = (db.query(Invite)
               .filter(Invite.id == invite_id, Invite.org_id == membro.org_id,
                       Invite.accepted_at.is_(None))
               .populate_existing().first())
    if convite is None:
        raise HTTPException(status_code=404, detail="Convite não encontrado.")
    return convite


def _papel_escolhido(db: Session, membro: Member, role_id: Optional[int]) -> Optional[Role]:
    if role_id is None:
        return None
    papel = papel_da_organizacao(db, membro.org_id, role_id)
    if papel is None:
        raise HTTPException(status_code=404, detail="Este papel não existe mais. Escolha outro.")
    return papel


def _grupo_escolhido(db: Session, membro: Member, team_id: Optional[int]) -> Optional[Team]:
    if team_id is None:
        return None
    grupo = grupo_da_organizacao(db, membro.org_id, team_id)
    if grupo is None:
        raise HTTPException(status_code=404, detail="Este grupo não existe mais. Escolha outro.")
    return grupo


def _vencido(convite: Invite) -> bool:
    return utc_na_saida(convite.expires_at) <= utcnow()


# ── Saída ────────────────────────────────────────────────────────────────────
def _saida(pessoa: Member, papeis: dict) -> dict:
    return {"user_id": pessoa.user_id, "name": nome_do_membro(pessoa), "email": pessoa.email,
            "role": pessoa.role, "active": pessoa.active, "role_id": pessoa.role_id,
            "role_name": papeis.get(pessoa.role_id)}


def _nomes_dos_papeis(db: Session, org_id: str) -> dict:
    return {p.id: p.name for p in papeis_da_organizacao(db, org_id)}


def _saida_da_pessoa(db: Session, pessoa: Member) -> dict:
    return _saida(pessoa, _nomes_dos_papeis(db, pessoa.org_id))


def _saida_do_convite(convite: Invite, autor: Optional[Member],
                      papel: Optional[str] = None, grupo: Optional[str] = None) -> dict:
    vale = autor is not None and autor.active and autor.role == "admin"
    return {"id": convite.id, "email": convite.email, "role": convite.role,
            "role_name": papel, "team_name": grupo,
            "invited_by": convites.autor_na_tela(autor),
            "expires_at": utc_na_saida(convite.expires_at),
            # void: quem convidou deixou de ser administrador; é preciso reenviar.
            "status": "void" if not vale else "expired" if _vencido(convite) else "pending"}


# ── Equipe ───────────────────────────────────────────────────────────────────
@router.get("")
def ver(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    pessoas = membros_da_organizacao(db, membro.org_id, so_ativos=False)
    admin = membro.role == "admin"
    pendentes = (db.query(Invite)
                 .filter(Invite.org_id == membro.org_id, Invite.accepted_at.is_(None))
                 .order_by(Invite.id).all()) if admin else []
    por_id = {p.user_id: p for p in pessoas}
    org = db.get(Org, membro.org_id)
    papeis = _nomes_dos_papeis(db, membro.org_id)
    grupos = grupos_da_organizacao(db, membro.org_id)
    nomes_dos_grupos = {g["id"]: g["name"] for g in grupos}
    da_pessoa: dict = {}
    for grupo in grupos:
        for pessoa in grupo["members"]:
            da_pessoa.setdefault(pessoa["user_id"], []).append(
                {"id": grupo["id"], "name": grupo["name"], "leader": pessoa["leader"]})
    return {"org": {"name": org.name}, "me": membro.user_id, "can_manage": admin,
            "members": [{**_saida(p, papeis), "teams": da_pessoa.get(p.user_id, [])}
                        for p in pessoas],
            "invites": [_saida_do_convite(c, por_id.get(c.invited_by), papeis.get(c.role_id),
                                          nomes_dos_grupos.get(c.team_id)) for c in pendentes],
            "roles": [{"id": i, "name": n} for i, n in papeis.items()] if admin else [],
            "teams": [{"id": i, "name": n} for i, n in nomes_dos_grupos.items()] if admin else []}


@router.patch("/org")
def renomear(body: OrgUpdate, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    db.get(Org, membro.org_id).name = body.name
    db.commit()
    return {"name": body.name}


@router.patch("/members/{user_id}")
def mudar_papel(user_id: IdDaPessoa, body: MemberUpdate, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    pessoa = _pessoa(db, membro, user_id)
    papel = _papel_escolhido(db, membro, body.role_id)
    if body.role != "admin" and not db.query(Member.user_id).filter(
        Member.org_id == membro.org_id, Member.role == "admin", Member.active.is_(True),
        Member.user_id != pessoa.user_id,
    ).first():
        raise HTTPException(status_code=409, detail=(
            "A equipe precisa de pelo menos um administrador ativo. "
            "Passe outra pessoa para administrador antes."))
    # Sem dizer qual papel, quem já tinha um continua com ele: calar não dá mais acesso.
    if body.role == "admin" or "role_id" in body.model_fields_set:
        pessoa.role_id = papel.id if papel else None
    pessoa.role = body.role
    db.commit()
    return _saida_da_pessoa(db, pessoa)


# ── Carteira ─────────────────────────────────────────────────────────────────
def _transferir(db: Session, membro: Member, origem: Member, destino_id: str,
                incluir_encerrados: bool) -> dict:
    if destino_id == origem.user_id:
        raise HTTPException(status_code=422, detail="Escolha outra pessoa para receber.")
    destino = _pessoa(db, membro, destino_id)
    if not destino.active:
        raise HTTPException(status_code=409, detail="Quem recebe precisa estar com acesso ativo.")
    return transferir_carteira(db, membro, origem, destino, incluir_encerrados)


@router.get("/members/{user_id}/portfolio")
def ver_carteira(user_id: IdDaPessoa, db: Session = Depends(get_db),
                 membro: Member = Depends(membro_atual)):
    _so_admin(membro)
    return carteira(db, membro.org_id, _pessoa(db, membro, user_id).user_id)


@router.post("/members/{user_id}/transfer")
def transferir(user_id: IdDaPessoa, body: Transfer, db: Session = Depends(get_db),
               membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    feito = _transferir(db, membro, _pessoa(db, membro, user_id), body.to_user_id,
                        body.include_closed)
    db.commit()
    return feito


@router.post("/members/{user_id}/deactivate")
def desativar(user_id: IdDaPessoa, body: Deactivate, db: Session = Depends(get_db),
              membro: Member = Depends(membro_atual)):
    """Quem desativa é administrador ativo e não é a pessoa: sempre sobra um."""
    _travar_como_admin(db, membro)
    pessoa = _pessoa(db, membro, user_id)
    if pessoa.user_id == membro.user_id:
        raise HTTPException(status_code=409, detail="Você não pode desativar o próprio acesso.")
    # Pessoa antes das conversas, na mesma ordem de quem recebe mensagem: sem isso um
    # espera o outro. E a fila que a escolheu agora termina antes da devolução.
    db.query(Member.user_id).filter(Member.user_id == pessoa.user_id).with_for_update(
        key_share=True).one()
    feito = (_transferir(db, membro, pessoa, body.transfer_to, body.include_closed)
             if body.transfer_to else None)
    devolver_tarefas(db, pessoa)
    devolver_conversas(db, membro.org_id, pessoa.user_id)
    pessoa.active = False
    db.commit()
    return {"member": _saida_da_pessoa(db, pessoa), "transferred": feito}


@router.post("/members/{user_id}/reactivate")
def reativar(user_id: IdDaPessoa, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    pessoa = _pessoa(db, membro, user_id)
    pessoa.active = True
    db.commit()
    return _saida_da_pessoa(db, pessoa)


# ── Convites ─────────────────────────────────────────────────────────────────
def _enviar(db: Session, request: Request, membro: Member, convite: Invite) -> dict:
    """Grava antes de enviar: o e-mail nunca leva um código que o banco não tem."""
    codigo = convites.gerar_codigo(convite)
    papel, grupo = convites.escolha(db, convite)
    db.commit()
    endereco = convites.link(_site_url(request), codigo)
    enviado = convites.enviar(convite, db.get(Org, convite.org_id).name,
                              nome_do_membro(membro), endereco, papel, grupo)
    # O link só volta quando o e-mail falha; depois disso não há como lê-lo de novo.
    return {"invite": _saida_do_convite(convite, membro, papel.name if papel else None,
                                        grupo.name if grupo else None),
            "email_sent": enviado,
            "link": None if enviado else endereco}


@router.post("/invites", status_code=201)
@limiter.limit("10/minute;50/day")
def convidar(request: Request, body: InviteCreate, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    ja_esta = db.query(Member).filter(
        Member.org_id == membro.org_id, func.lower(Member.email) == body.email).first()
    if ja_esta:
        raise HTTPException(status_code=409, detail=(
            "Esta pessoa já faz parte da equipe." if ja_esta.active else
            "Esta pessoa já fez parte da equipe. Reative o acesso dela na lista."))
    abertos = [email for (email,) in db.query(Invite.email).filter(
        Invite.org_id == membro.org_id, Invite.accepted_at.is_(None))]
    if body.email in abertos:
        raise HTTPException(status_code=409, detail=(
            "Já existe um convite para este e-mail. Use Reenviar na lista."))
    if len(abertos) >= convites.MAX_PENDENTES:
        raise HTTPException(status_code=409, detail=(
            f"Há {len(abertos)} convites em aberto. Retire os que não servem mais."))
    papel = _papel_escolhido(db, membro, body.role_id)
    grupo = _grupo_escolhido(db, membro, body.team_id)
    convite = Invite(org_id=membro.org_id, email=body.email, role=body.role,
                     role_id=papel.id if papel else None, team_id=grupo.id if grupo else None,
                     invited_by=membro.user_id)
    db.add(convite)
    return _enviar(db, request, membro, convite)


@router.post("/invites/{invite_id}/resend")
@limiter.limit("10/minute;50/day")
def reenviar(request: Request, invite_id: IdDoConvite, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    convite = _convite(db, membro, invite_id)
    ultimo_envio = utc_na_saida(convite.expires_at) - convites.VALIDADE
    if utcnow() - ultimo_envio < convites.ESPERA_PARA_REENVIAR:
        raise HTTPException(status_code=429, detail="Espere um minuto para reenviar este convite.")
    convite.invited_by = membro.user_id
    return _enviar(db, request, membro, convite)


@router.delete("/invites/{invite_id}", status_code=204)
def cancelar(invite_id: IdDoConvite, db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    _travar_como_admin(db, membro)
    db.delete(_convite(db, membro, invite_id))
    db.commit()


# ── Aceite ───────────────────────────────────────────────────────────────────
def _convite_valido(db: Session, codigo: str, login: dict) -> tuple[Invite, Member]:
    convite = convites.por_codigo(db, codigo)
    if convite is None:
        raise HTTPException(status_code=404, detail=(
            "Este convite não vale mais. Peça um novo a quem convidou você."))
    if convites.email_do_login(login) != convite.email:
        raise HTTPException(status_code=403, detail=(
            "Este convite é para outro e-mail. Entre com a conta que recebeu o convite."))
    if convites.login_sem_confirmacao(login):
        raise HTTPException(status_code=403, detail=(
            "Confirme o e-mail da sua conta antes de aceitar o convite."))
    if convite.accepted_at is not None:
        raise HTTPException(status_code=409, detail="Este convite já foi usado.")
    if _vencido(convite):
        raise HTTPException(status_code=410, detail=(
            "Este convite venceu. Peça um novo a quem convidou você."))
    autor = convites.quem_convidou(db, convite)
    if autor is None or convites.papel_perdido(db, convite):
        raise HTTPException(status_code=404, detail=(
            "Este convite não vale mais. Peça um novo a um administrador da equipe."))
    return convite, autor


def _impedimento(db: Session, membro: Optional[Member], destino: Org) -> Optional[str]:
    """Por que a pessoa não pode entrar na organização, ou None se pode."""
    if membro is None:
        return None
    if membro.org_id == destino.id:
        return ("Você já faz parte desta equipe." if membro.active else
                "Seu acesso a esta equipe foi desativado. Peça a um administrador para reativar.")
    conteudo = convites.conteudo_da_organizacao(db, membro)
    if not conteudo:
        return None
    lista = " e ".join(filter(None, [", ".join(conteudo[:-1]), conteudo[-1]]))
    return (f"Sua conta já usa outra organização, {db.get(Org, membro.org_id).name}, com {lista}. "
            "Cada conta fica em uma só. Nada foi apagado nem movido. Para entrar nesta equipe, "
            "peça o convite para outro e-mail seu.")


def _aviso_das_empresas(db: Session, user_id: str, destino: Org) -> Optional[str]:
    """As empresas vão junto com a pessoa; ela precisa saber disso antes de aceitar."""
    total = quantas_visiveis(db, user_id)
    if not total:
        return None
    return (f"{'A empresa que você já tem' if total == 1 else f'As {total} empresas que você já tem'} "
            f"aqui {'vai' if total == 1 else 'vão'} junto. Toda a equipe {destino.name} poderá ver e "
            "editar os dados, os contatos e as anotações, e os administradores poderão excluir.")


@router.post("/invite/preview")
@limiter.limit("20/minute")
def ver_convite(request: Request, body: InviteCode, db: Session = Depends(get_db),
                login: dict = Depends(get_current_user)):
    """O código vem no corpo, e não no endereço, para não ficar no log de acesso."""
    convite, autor = _convite_valido(db, body.code, login)
    destino = db.get(Org, convite.org_id)
    membro = db.get(Member, login.get("sub"))
    papel, grupo = convites.escolha(db, convite)
    return {"org": destino.name, "invited_by": nome_do_membro(autor),
            "invited_by_email": autor.email, "email": convite.email, "role": convite.role,
            "role_name": papel.name if papel else None, "team_name": grupo.name if grupo else None,
            "expires_at": utc_na_saida(convite.expires_at),
            "leaving": db.get(Org, membro.org_id).name if membro else None,
            "blocked": _impedimento(db, membro, destino),
            "companies_notice": _aviso_das_empresas(db, login.get("sub"), destino)}


@router.post("/invite/accept")
@limiter.limit("20/minute")
def aceitar(request: Request, body: InviteAccept, db: Session = Depends(get_db),
            login: dict = Depends(get_current_user)):
    destino_id = _convite_valido(db, body.code, login)[0].org_id
    membro = membro_do_usuario(db, login.get("sub"))
    origem_id = membro.org_id
    # As duas organizações, sempre na mesma ordem: a de origem não ganha dados
    # nem colegas durante a troca, e a de destino não muda o convite no meio.
    (db.query(Org.id).filter(Org.id.in_([origem_id, destino_id]))
     .order_by(Org.id).with_for_update().all())
    db.refresh(membro)
    convite, _ = _convite_valido(db, body.code, login)
    if membro.org_id != origem_id:
        raise HTTPException(status_code=409, detail="Sua equipe mudou. Abra o convite de novo.")
    destino = db.get(Org, destino_id)
    if motivo := _impedimento(db, membro, destino):
        raise HTTPException(status_code=409, detail=motivo)
    aviso = _aviso_das_empresas(db, membro.user_id, destino)
    if aviso and not body.share_companies:
        raise HTTPException(status_code=409, detail=aviso + " Abra o convite de novo para confirmar.")
    levar_empresas(db, membro.user_id, origem_id, destino_id)
    papel, grupo = convites.escolha(db, convite)
    sair_dos_grupos(db, membro.user_id)
    membro.org_id = destino_id
    membro.role = convite.role
    membro.role_id = papel.id if papel else None
    membro.credit_limit = None
    if grupo:
        db.add(TeamMember(team_id=grupo.id, user_id=membro.user_id))
    # Já entregues: excluir o papel depois não apaga o registro do convite aceito.
    convite.role_id = convite.team_id = None
    atualizar_identidade(membro, login)
    convite.accepted_at = utcnow()
    db.commit()
    return {"org": destino.name, "role": membro.role}
