"""Caixa de e-mail: conectar, escrever, ler respostas, histórico e descadastro."""
import os
import re
from contextlib import contextmanager
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import AfterValidator, BaseModel, Field, ValidationError, model_validator
from sqlalchemy.orm import Session

from middleware.limites import limiter
from models.database import Contact, EmailAccount, EmailMessage, Member, Org, get_db, utcnow
from routers.deals import membro_atual, nomes_da_equipe, utc_na_saida
from routers.internal import require_cron_secret
from services import crypto, permissoes
from services import email_box as caixa
from services.contatos import validar_email
from services.entrada import sem_nulo
from services.paginas import templates

router = APIRouter(tags=["email_box"])

_CABECALHOS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
               "X-Robots-Tag": "noindex, nofollow"}


# ── Entrada ──────────────────────────────────────────────────────────────────
_HOST = re.compile(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")


def _host(valor: str) -> str:
    valor = valor.strip().lower().rstrip(".")
    if not _HOST.fullmatch(valor):
        raise ValueError("servidor inválido. Use o formato smtp.empresa.com.br")
    return valor


def _usuario(valor: str) -> str:
    valor = valor.strip()
    if not re.fullmatch(r"[!#-\[\]-~]+", valor):
        raise ValueError("usuário inválido")
    return valor


def _senha(valor: str) -> str:
    if not re.fullmatch(r"[ -~]+", valor):
        raise ValueError("a senha tem um caractere que servidores de e-mail não aceitam")
    return valor


def _texto_longo(valor: str) -> str:
    return sem_nulo(valor).replace("\r\n", "\n").replace("\r", "\n").strip()


def _obrigatorio(valor: str) -> str:
    if not valor:
        raise ValueError("não pode ficar em branco")
    return valor


Id = Annotated[int, Field(ge=1, le=2**31 - 1)]
Host = Annotated[str, Field(max_length=253), AfterValidator(_host)]
Nome = Annotated[str, Field(max_length=120), AfterValidator(caixa.uma_linha)]
Assinatura = Annotated[str, Field(max_length=2000), AfterValidator(_texto_longo)]
Endereco = Annotated[str, Field(max_length=254), AfterValidator(validar_email)]


class Conexao(BaseModel):
    address: Endereco
    username: Optional[Annotated[str, Field(max_length=254), AfterValidator(_usuario)]] = None
    password: Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_senha)]
    smtp_host: Host
    smtp_port: Literal[465, 587]
    imap_host: Optional[Host] = None
    imap_port: Literal[993] = 993
    sender_name: Nome = ""
    signature: Assinatura = ""


class Ajustes(BaseModel):
    sender_name: Optional[Nome] = None
    signature: Optional[Assinatura] = None


class Envio(BaseModel):
    account_id: Id
    #: Um código por mensagem escrita: repetir o pedido não manda de novo.
    key: Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{16,64}$")]
    contact_id: Optional[Id] = None
    lead_id: Optional[Id] = None
    deal_id: Optional[Id] = None
    reply_to: Optional[Id] = None
    to: Optional[Endereco] = None
    subject: Annotated[str, Field(max_length=300), AfterValidator(caixa.uma_linha),
                       AfterValidator(_obrigatorio)]
    body: Annotated[str, Field(max_length=10000), AfterValidator(_texto_longo),
                    AfterValidator(_obrigatorio)]
    follow_up_days: Optional[Annotated[int, Field(ge=1, le=180)]] = None

    @model_validator(mode="after")
    def _um_destino(self):
        if not any((self.contact_id, self.lead_id, self.deal_id, self.reply_to, self.to)):
            raise ValueError("escolha para quem vai o e-mail")
        return self


@contextmanager
def _recusas(db: Session):
    try:
        yield
    except caixa.Recusa as erro:
        db.rollback()
        raise HTTPException(status_code=erro.status, detail=erro.texto) from None


def _site_url(request: Request) -> str:
    return (os.getenv("SITE_URL") or "").strip().rstrip("/") or str(request.base_url).rstrip("/")


# ── Saída ────────────────────────────────────────────────────────────────────
def _conta(c: EmailAccount) -> dict:
    """Nunca inclui a senha, nem diz qual é o tamanho dela."""
    return {"id": c.id, "address": c.address, "sender_name": c.sender_name,
            "username": c.username, "smtp_host": c.smtp_host, "smtp_port": c.smtp_port,
            "imap_host": c.imap_host, "imap_port": c.imap_port, "signature": c.signature,
            "active": c.active, "last_error": c.last_error,
            "last_sync_at": utc_na_saida(c.last_sync_at)}


def _mensagem(m: EmailMessage, membro: Member, nomes: dict, pessoas: dict, fora: dict) -> dict:
    escondida = fora.get(m.contact_id) if m.user_id != membro.user_id else None
    return {"id": m.id, "direction": m.direction, "status": caixa.situacao(m), "error": m.error,
            "from": m.from_address if m.direction == "out" else escondida or m.from_address,
            "to": m.to_address if m.direction == "in" else escondida or m.to_address,
            "subject": m.subject, "body": m.body,
            "sent_at": utc_na_saida(m.sent_at), "mine": m.user_id == membro.user_id,
            "owner_name": nomes.get(m.user_id),
            "contact": pessoas.get(m.contact_id),
            "unread": m.direction == "in" and m.read_at is None and m.user_id == membro.user_id}


def _saida(db: Session, membro: Member, mensagens: list) -> list:
    ids = {m.contact_id for m in mensagens if m.contact_id}
    pessoas = {c.id: {"id": c.id, "name": c.name} for c in db.query(Contact.id, Contact.name)
               .filter(Contact.id.in_(ids), Contact.org_id == membro.org_id)} if ids else {}
    nomes = nomes_da_equipe(db, membro.org_id)
    fora = permissoes.nomes_escondidos(db, membro, mensagens)
    return [_mensagem(m, membro, nomes, pessoas, fora) for m in mensagens]


# ── Contas ───────────────────────────────────────────────────────────────────
@router.get("/api/email-box/accounts")
def listar_contas(db: Session = Depends(get_db), membro: Member = Depends(membro_atual)):
    return {"accounts": [_conta(c) for c in caixa.contas(db, membro)],
            "providers": caixa.SERVIDORES, "ready": crypto.chave_configurada(),
            "limits": {"hour": caixa.POR_HORA, "day": caixa.POR_DIA}}


@router.post("/api/email-box/accounts", status_code=201)
@limiter.limit("5/minute;30/hour")
def conectar(request: Request, body: dict = Body(...), db: Session = Depends(get_db),
             membro: Member = Depends(membro_atual)):
    try:
        dados = Conexao.model_validate(body)
    except ValidationError as erro:
        # O erro padrão devolveria o que foi digitado, com a senha junto.
        raise HTTPException(status_code=422, detail=[
            {"type": e["type"], "loc": ["body", *e["loc"]], "msg": e["msg"]}
            for e in erro.errors(include_input=False, include_url=False, include_context=False)
        ]) from None
    senha = dados.password.strip()
    if dados.smtp_host == "smtp.gmail.com":
        senha = senha.replace(" ", "")   # o Google mostra a senha de aplicativo em blocos
    with _recusas(db):
        conta = caixa.conectar(
            db, membro, caixa.Acesso(
                address=dados.address, username=dados.username or dados.address, password=senha,
                smtp_host=dados.smtp_host, smtp_port=dados.smtp_port, imap_host=dados.imap_host,
                imap_port=dados.imap_port if dados.imap_host else None),
            dados.sender_name or None, dados.signature or None)
        return _conta(conta)


@router.patch("/api/email-box/accounts/{account_id}")
def ajustar(account_id: int, body: Ajustes, db: Session = Depends(get_db),
            membro: Member = Depends(membro_atual)):
    """Nome e assinatura. Trocar servidor ou usuário pede a senha: é conectar de novo."""
    with _recusas(db):
        conta = caixa.conta_do_dono(db, membro, account_id)
        for campo, valor in body.model_dump(exclude_unset=True).items():
            setattr(conta, campo, valor or None)
        db.commit()
        return _conta(conta)


@router.post("/api/email-box/accounts/{account_id}/test")
@limiter.limit("5/minute;30/hour")
def testar(request: Request, account_id: int, db: Session = Depends(get_db),
           membro: Member = Depends(membro_atual)):
    with _recusas(db):
        conta = caixa.conta_do_dono(db, membro, account_id)
        caixa.testar_conta(db, conta)
        return _conta(conta)


@router.post("/api/email-box/accounts/{account_id}/sync")
@limiter.limit("6/minute")
def buscar_respostas(request: Request, account_id: int, db: Session = Depends(get_db),
                     membro: Member = Depends(membro_atual)):
    with _recusas(db):
        conta = caixa.conta_do_dono(db, membro, account_id)
        if not conta.active:
            raise caixa.Recusa(409, "Esta caixa está com problema. Conecte de novo.")
        return caixa.ler_respostas(db, conta)


@router.delete("/api/email-box/accounts/{account_id}", status_code=204)
def desconectar(account_id: int, db: Session = Depends(get_db),
                membro: Member = Depends(membro_atual)):
    with _recusas(db):
        caixa.desconectar(db, caixa.conta_do_dono(db, membro, account_id))


# ── Escrever ─────────────────────────────────────────────────────────────────
@router.get("/api/email-box/compose")
def preparar(
    contact_id: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    lead_id: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    deal_id: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    reply_to: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    db: Session = Depends(get_db),
    membro: Member = Depends(permissoes.exigir("email.send")),
):
    """Tudo o que a janela de escrever precisa: caixas, pessoas, bloqueio e quanto falta."""
    with _recusas(db):
        d = caixa.destino(db, membro, contact_id, lead_id, deal_id, reply_to)
        pessoas = {}
        if d.contato is not None:
            pessoas[d.contato.id] = d.contato
        if d.empresa is not None and reply_to is None:
            for c in (db.query(Contact)
                      .filter(Contact.org_id == membro.org_id, Contact.lead_id == d.empresa.id,
                              Contact.email.isnot(None),
                              permissoes.condicao(membro, "contacts.view", Contact.owner_id))
                      .order_by(Contact.name, Contact.id).limit(50)):
                pessoas.setdefault(c.id, c)
        assunto = ""
        if d.resposta is not None:
            assunto = d.resposta.subject or ""
            if not re.match(r"(re|res|enc|fwd?)\s*:", assunto, re.IGNORECASE):
                assunto = f"Re: {assunto}"[:300]
        return {
            "accounts": [{"id": c.id, "address": c.address, "sender_name": c.sender_name,
                          "signature": c.signature}
                         for c in caixa.contas(db, membro) if c.active],
            "recipients": [{"id": c.id, "name": c.name, "email": c.email}
                           for c in pessoas.values()],
            "contact_id": d.contato.id if d.contato else None, "to": d.endereco,
            "company": (d.empresa.company_name or d.empresa.domain) if d.empresa else None,
            "deal": d.negocio.title if d.negocio else None,
            "deal_id": d.negocio.id if d.negocio else None, "subject": assunto,
            "blocked": caixa.motivo_do_bloqueio(db, membro.org_id, d),
            "can_follow_up": d.empresa is not None or bool(
                d.negocio and d.negocio.status == "open" and permissoes.pode_mexer(
                    db, membro, "deals.edit", d.negocio.owner_id)),
            "left": caixa.restantes(db, membro.user_id),
        }


@router.post("/api/email-box/send", status_code=201)
@limiter.limit("20/minute")
def enviar(request: Request, body: Envio, db: Session = Depends(get_db),
           membro: Member = Depends(permissoes.exigir("email.send"))):
    with _recusas(db):
        mensagem = caixa.enviar(
            db, membro, account_id=body.account_id, chave=body.key,
            alvo=body.model_dump(include={"contact_id", "lead_id", "deal_id", "reply_to", "to"}),
            assunto=body.subject, texto=body.body, retorno_em=body.follow_up_days,
            site=_site_url(request))
        return _saida(db, membro, [mensagem])[0]


# ── Histórico ────────────────────────────────────────────────────────────────
@router.get("/api/email-box/messages")
def historico(
    contact_id: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    lead_id: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    deal_id: Optional[int] = Query(None, ge=1, le=2**31 - 1),
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    if contact_id is None and lead_id is None and deal_id is None:
        raise HTTPException(status_code=422, detail="Diga de quem é o histórico.")
    with _recusas(db):
        consulta = db.query(EmailMessage).filter(caixa.mensagens_visiveis(membro))
        for valor, conferir, coluna in (
                (contact_id, caixa.pessoa_visivel, EmailMessage.contact_id),
                (lead_id, caixa.empresa_visivel, EmailMessage.lead_id),
                (deal_id, caixa.negocio_visivel, EmailMessage.deal_id)):
            if valor is not None:
                conferir(db, membro, valor)
                consulta = consulta.filter(coluna == valor)
    total = consulta.count()
    mensagens = (consulta.order_by(EmailMessage.sent_at.desc(), EmailMessage.id.desc())
                 .offset((page - 1) * per_page).limit(per_page).all())
    minhas = [c for c in caixa.contas(db, membro) if c.active]
    velhas = utcnow() - 5 * caixa.INTERVALO_DA_LEITURA
    return {"messages": _saida(db, membro, mensagens), "total": total, "page": page,
            "per_page": per_page, "can_send": permissoes.pode(membro, "email.send"),
            "has_account": bool(minhas),
            # Caixas que a tela pode mandar ler agora, sem repetir a toda hora.
            "stale_accounts": [c.id for c in minhas if c.imap_host and (
                c.last_sync_at is None or utc_na_saida(c.last_sync_at) < velhas)]}


@router.post("/api/email-box/messages/{message_id}/read", status_code=204)
def marcar_como_lida(message_id: int, db: Session = Depends(get_db),
                     membro: Member = Depends(membro_atual)):
    with _recusas(db):
        mensagem = caixa.mensagem_visivel(db, membro, message_id)
        if mensagem.user_id == membro.user_id and mensagem.direction == "in":
            mensagem.read_at = mensagem.read_at or utcnow()
            db.commit()


# ── Descadastrados (administrador) ───────────────────────────────────────────
@router.get("/api/email-box/opt-outs")
def descadastrados(
    q: Annotated[str, Query(max_length=200), AfterValidator(sem_nulo)] = "",
    page: int = Query(1, ge=1, le=100000),
    per_page: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
    membro: Member = Depends(membro_atual),
):
    if membro.role != "admin":
        raise HTTPException(status_code=403, detail="Só um administrador vê esta lista.")
    linhas, total = caixa.descadastrados(db, membro.org_id, q.strip(), page, per_page)
    return {"total": total, "page": page, "per_page": per_page, "items": [
        {"contact_id": r.id, "name": r.name, "email": r.email, "channel": r.channel,
         "source": r.source, "note": r.note, "date": utc_na_saida(r.quando)} for r in linhas]}


# ── Tarefa agendada ──────────────────────────────────────────────────────────
@router.api_route("/api/internal/email-box/sync", methods=["GET", "POST"],
                  dependencies=[Depends(require_cron_secret)], include_in_schema=False)
def ler_todas_as_caixas(db: Session = Depends(get_db)):
    return {"ok": True, **caixa.ler_todas(db)}


# ── Página pública de descadastro ────────────────────────────────────────────
def _por_codigo(request: Request) -> str:
    """
    O limite é por link: o aviso de um clique chega dos poucos endereços do
    Gmail e do Yahoo, e contar por endereço recusaria pedidos legítimos.
    """
    return "sair:" + request.path_params.get("codigo", "")[:40]


def _disfarcar(endereco: str) -> str:
    nome, _, dominio = endereco.partition("@")
    return f"{nome[:1]}***@{dominio}"


def _pagina(request: Request, db: Session, mensagem: Optional[EmailMessage], saiu: bool):
    contexto = {"achou": mensagem is not None}
    if mensagem is not None:
        contexto.update(saiu=saiu, endereco=_disfarcar(mensagem.to_address),
                        empresa=db.query(Org.name).filter(Org.id == mensagem.org_id).scalar())
    return templates.TemplateResponse(request, "descadastro-email.html", contexto,
                                      status_code=200 if mensagem else 404, headers=_CABECALHOS)


@router.get("/sair/{codigo}", response_class=HTMLResponse, include_in_schema=False)
@limiter.limit("30/minute", key_func=_por_codigo)
def pagina_de_saida(request: Request, codigo: str, db: Session = Depends(get_db)):
    """Só mostra: antivírus e prévias abrem links de e-mail sozinhos."""
    mensagem = caixa.mensagem_do_codigo(db, codigo)
    return _pagina(request, db, mensagem, bool(mensagem) and caixa.ja_saiu(db, mensagem))


@router.post("/sair/{codigo}", response_class=HTMLResponse, include_in_schema=False)
@limiter.limit("30/minute", key_func=_por_codigo)
def sair(request: Request, codigo: str, db: Session = Depends(get_db)):
    """O botão da página e o descadastro de um clique dos provedores de e-mail."""
    mensagem = caixa.mensagem_do_codigo(db, codigo)
    if mensagem is not None:
        caixa.descadastrar(db, mensagem)
    return _pagina(request, db, mensagem, True)
