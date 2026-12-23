"""
Caixa de e-mail da pessoa: conectar, enviar, ler respostas e descadastrar.

A caixa é só do dono. Das mensagens que chegam, o sistema guarda apenas as de
pessoas já cadastradas e as respostas a conversas que saíram por aqui.
"""
import base64
import hashlib
import hmac
import imaplib
import ipaddress
import logging
import os
import re
import smtplib
import socket
import ssl
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from email.header import decode_header, make_header
from email.headerregistry import Address
from email.message import EmailMessage as Mime
from email.utils import format_datetime, getaddresses, parsedate_to_datetime
from typing import List, Optional

from bs4 import BeautifulSoup
from sqlalchemy import String, and_, cast, func, literal, null, or_, select, union_all
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from models.database import (
    RELATIONSHIP_BLOCKED, RELATIONSHIP_DO_NOT_CONTACT, Activity, Contact, ContactConsent, Deal,
    DecisionMaker, EmailAccount, EmailMessage, Lead, Member, Org, utcnow,
)
from services import consentimentos, crypto, permissoes
from services.busca import contem
from services.contatos import validar_email
from services.equipe import nome_do_membro
from services.notificacoes import avisar
from services.people import optout

logger = logging.getLogger(__name__)

PORTAS_SMTP = (465, 587)
PORTAS_IMAP = (993,)
TEMPO = 10
POR_HORA = 40
POR_DIA = 200
CAIXAS_POR_PESSOA = 5

#: Leitura: quantos cabeçalhos por pedido e quanto tempo uma rodada pode durar.
LOTE = 50
TEMPO_DA_LEITURA = 25
INTERVALO_DA_LEITURA = timedelta(seconds=60)
TAMANHO_DO_TRECHO = 300_000
TAMANHO_DO_TEXTO = 20_000
CAIXAS_POR_RODADA = 50
TEMPO_DA_RODADA = 30

#: Depois disto, um envio ainda "saindo" não vai mais se resolver sozinho.
ENVIO_SEM_RESPOSTA = timedelta(minutes=2)

SERVIDORES = (
    {"id": "gmail", "name": "Gmail", "smtp_host": "smtp.gmail.com", "smtp_port": 465,
     "imap_host": "imap.gmail.com", "imap_port": 993,
     "help": "Ligue a verificação em duas etapas na conta Google e crie uma senha de aplicativo. "
             "A senha normal não funciona."},
    {"id": "outlook", "name": "Outlook e Microsoft 365", "smtp_host": "smtp.office365.com",
     "smtp_port": 587, "imap_host": "outlook.office365.com", "imap_port": 993,
     "help": "A Microsoft vem desligando este tipo de conexão. Se ela recusar a senha, peça ao "
             "administrador da conta para liberar o envio por SMTP ou use outra caixa."},
    {"id": "yahoo", "name": "Yahoo", "smtp_host": "smtp.mail.yahoo.com", "smtp_port": 465,
     "imap_host": "imap.mail.yahoo.com", "imap_port": 993,
     "help": "Crie uma senha de aplicativo na segurança da conta Yahoo."},
    {"id": "icloud", "name": "iCloud", "smtp_host": "smtp.mail.me.com", "smtp_port": 587,
     "imap_host": "imap.mail.me.com", "imap_port": 993,
     "help": "Crie uma senha de app na página da sua conta Apple."},
    {"id": "zoho", "name": "Zoho", "smtp_host": "smtp.zoho.com", "smtp_port": 465,
     "imap_host": "imap.zoho.com", "imap_port": 993,
     "help": "Ligue o acesso IMAP nas configurações do Zoho Mail."},
    {"id": "locaweb", "name": "Locaweb", "smtp_host": "email-ssl.com.br", "smtp_port": 465,
     "imap_host": "email-ssl.com.br", "imap_port": 993, "help": ""},
    {"id": "hostinger", "name": "Hostinger", "smtp_host": "smtp.hostinger.com", "smtp_port": 465,
     "imap_host": "imap.hostinger.com", "imap_port": 993, "help": ""},
    {"id": "custom", "name": "Outro servidor", "smtp_host": "", "smtp_port": 465,
     "imap_host": "", "imap_port": 993,
     "help": "Peça a quem cuida do seu e-mail os endereços de SMTP e de IMAP."},
)


class Recusa(Exception):
    """O pedido não pode seguir. O texto vai para a tela e nunca traz a resposta do servidor."""

    def __init__(self, status: int, texto: str, senha_recusada: bool = False):
        super().__init__(texto)
        self.status, self.texto, self.senha_recusada = status, texto, senha_recusada


# ── Conexão ──────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Acesso:
    address: str
    username: str
    smtp_host: str
    smtp_port: int
    imap_host: Optional[str]
    imap_port: Optional[int]
    password: str = field(repr=False)


def acesso_de(conta: EmailAccount) -> Acesso:
    if not conta.secret or conta.secret == crypto.ILEGIVEL:
        raise Recusa(409, "Não conseguimos abrir a senha guardada. Conecte a caixa de novo.")
    return Acesso(conta.address, conta.username, conta.smtp_host, conta.smtp_port,
                  conta.imap_host, conta.imap_port, conta.secret)


def _ip_conferido(host: str) -> str:
    """
    O IP público do servidor. A conexão usa este IP, e não o nome: resolver de
    novo na hora de conectar deixaria o nome apontar para a rede interna.
    """
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(info[4][0]) for info in infos]
    except (OSError, ValueError):
        ips = []
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise Recusa(422, f"Não encontramos o servidor {host} na internet. Confira o endereço.")
    return str(ips[0])


class _Smtp(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        return socket.create_connection((_ip_conferido(host), port), timeout)


class _SmtpTls(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        conexao = socket.create_connection((_ip_conferido(host), port), timeout)
        return self.context.wrap_socket(conexao, server_hostname=host)


class _Imap(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        conexao = socket.create_connection((_ip_conferido(self.host), self.port), timeout)
        return self.ssl_context.wrap_socket(conexao, server_hostname=self.host)

    def read(self, size):
        if size > 4 * TAMANHO_DO_TRECHO:
            raise self.abort("resposta grande demais")
        return super().read(size)


@contextmanager
def _falhas(parte: str):
    """Troca o erro técnico por uma frase nossa. O texto do servidor não sai daqui."""
    try:
        yield
    except Recusa:
        raise
    except smtplib.SMTPAuthenticationError:
        raise Recusa(502, f"O servidor de {parte} recusou o usuário ou a senha. "
                          "Confira se é a senha de aplicativo.", senha_recusada=True) from None
    except ssl.SSLError:
        raise Recusa(502, f"O servidor de {parte} não tem conexão segura válida.") from None
    except (OSError, imaplib.IMAP4.error, EOFError, ValueError):
        raise Recusa(502, f"O servidor de {parte} não respondeu como esperado. "
                          "Confira o endereço e a porta.") from None


def _entrar_no_smtp(a: Acesso):
    if a.smtp_port not in PORTAS_SMTP:
        raise Recusa(422, "Porta de envio não permitida.")
    contexto = ssl.create_default_context()
    opcoes = {"local_hostname": a.address.split("@")[1], "timeout": TEMPO}
    servidor = None
    try:
        with _falhas("envio"):
            if a.smtp_port == 465:
                servidor = _SmtpTls(a.smtp_host, a.smtp_port, context=contexto, **opcoes)
            else:
                servidor = _Smtp(a.smtp_host, a.smtp_port, **opcoes)
                servidor.starttls(context=contexto)
            servidor.login(a.username, a.password)
    except Recusa:
        if servidor is not None:
            servidor.close()
        raise
    return servidor


def _sair_do_smtp(servidor) -> None:
    try:
        servidor.quit()
    except (OSError, smtplib.SMTPException):
        servidor.close()


@contextmanager
def _no_imap(a: Acesso):
    if a.imap_port not in PORTAS_IMAP:
        raise Recusa(422, "Porta de leitura não permitida.")
    with _falhas("leitura"):
        servidor = _Imap(a.imap_host, a.imap_port, ssl_context=ssl.create_default_context(),
                         timeout=TEMPO)
        try:
            try:
                servidor.login(a.username, a.password)
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error:
                raise Recusa(502, "O servidor de leitura recusou o usuário ou a senha. "
                                  "Confira se o acesso IMAP está ligado na sua caixa.",
                             senha_recusada=True) from None
            yield servidor
        finally:
            try:
                servidor.logout()
            except (OSError, imaplib.IMAP4.error):
                pass


def _ultimo_uid(servidor) -> int:
    ok, dados = servidor.status("INBOX", "(UIDNEXT)")
    achado = re.search(rb"UIDNEXT (\d{1,10})", (dados[0] or b"") if ok == "OK" and dados else b"")
    if not achado:
        raise Recusa(502, "O servidor de leitura não respondeu como esperado.")
    return max(int(achado.group(1)) - 1, 0)


def testar(a: Acesso) -> Optional[int]:
    """Entra nos dois servidores. Devolve a última mensagem: só as próximas serão lidas."""
    _sair_do_smtp(_entrar_no_smtp(a))
    if not a.imap_host:
        return None
    with _no_imap(a) as servidor:
        return _ultimo_uid(servidor)


# ── Contas ───────────────────────────────────────────────────────────────────
def contas(db: Session, membro: Member) -> List[EmailAccount]:
    return (db.query(EmailAccount)
            .filter(EmailAccount.user_id == membro.user_id, EmailAccount.org_id == membro.org_id)
            .order_by(EmailAccount.id).all())


def conta_do_dono(db: Session, membro: Member, account_id: int) -> EmailAccount:
    conta = db.query(EmailAccount).filter(
        EmailAccount.id == account_id, EmailAccount.user_id == membro.user_id,
        EmailAccount.org_id == membro.org_id).first()
    if conta is None:
        raise Recusa(404, "Caixa não encontrada.")
    return conta


def conectar(db: Session, membro: Member, a: Acesso, sender_name: Optional[str],
             signature: Optional[str]) -> EmailAccount:
    """Testa e só então grava. O mesmo endereço de novo troca a senha e os servidores."""
    if not crypto.chave_configurada():
        raise Recusa(503, "O sistema ainda não está pronto para guardar senhas com segurança. "
                          "Avise o administrador.")
    user_id, org_id = membro.user_id, membro.org_id

    def _existente():
        return db.query(EmailAccount).filter(EmailAccount.user_id == user_id,
                                             EmailAccount.address == a.address).first()

    if _existente() is None and len(contas(db, membro)) >= CAIXAS_POR_PESSOA:
        raise Recusa(409, f"Você já tem {CAIXAS_POR_PESSOA} caixas. Desconecte uma antes.")
    db.commit()   # não segura o banco enquanto fala com o servidor
    ultimo = testar(a)
    conta = _existente()
    if conta is None:
        conta = EmailAccount(user_id=user_id, address=a.address)
        db.add(conta)
    elif conta.org_id == org_id and conta.imap_host == a.imap_host and conta.last_uid is not None \
            and ultimo is not None:
        ultimo = min(conta.last_uid, ultimo)
    conta.org_id = org_id
    conta.username, conta.secret = a.username, a.password
    conta.smtp_host, conta.smtp_port = a.smtp_host, a.smtp_port
    conta.imap_host = a.imap_host
    conta.imap_port = a.imap_port if a.imap_host else None
    conta.sender_name, conta.signature = sender_name, signature
    conta.active, conta.last_error, conta.last_uid = True, None, ultimo
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise Recusa(409, "Esta caixa já está sendo conectada. Atualize a tela.") from None
    return conta


def _anotar_falha(conta: EmailAccount, erro: Recusa) -> None:
    conta.last_error = erro.texto[:300]
    if erro.senha_recusada:
        # Insistir com a senha errada faz o provedor bloquear a caixa.
        conta.active = False


def testar_conta(db: Session, conta: EmailAccount) -> None:
    acesso = acesso_de(conta)
    db.commit()
    try:
        testar(acesso)
    except Recusa as erro:
        _anotar_falha(conta, erro)
        db.commit()
        raise
    conta.active, conta.last_error = True, None
    db.commit()


def desconectar(db: Session, conta: EmailAccount) -> None:
    """Apaga a caixa e a senha. O histórico das conversas fica."""
    db.query(EmailMessage).filter(EmailMessage.account_id == conta.id).update(
        {EmailMessage.account_id: None}, synchronize_session=False)
    db.delete(conta)
    db.commit()


# ── Quem vê ──────────────────────────────────────────────────────────────────
def pessoa_visivel(db: Session, membro: Member, contact_id: int) -> Contact:
    contato = db.query(Contact).filter(
        Contact.id == contact_id, Contact.org_id == membro.org_id,
        permissoes.condicao(membro, "contacts.view", Contact.owner_id)).first()
    if contato is None:
        raise Recusa(404, "Pessoa não encontrada.")
    return contato


def empresa_visivel(db: Session, membro: Member, lead_id: int) -> Lead:
    empresa = db.query(Lead).filter(
        Lead.id == lead_id, permissoes.condicao_de_empresas(membro)).first()
    if empresa is None:
        raise Recusa(404, "Empresa não encontrada.")
    return empresa


def _negocios_visiveis(membro: Member):
    return and_(Deal.org_id == membro.org_id,
                permissoes.condicao(membro, "deals.view", Deal.owner_id))


def negocio_visivel(db: Session, membro: Member, deal_id: int) -> Deal:
    negocio = db.query(Deal).filter(Deal.id == deal_id, _negocios_visiveis(membro)).first()
    if negocio is None:
        raise Recusa(404, "Negócio não encontrado.")
    return negocio


def mensagens_visiveis(membro: Member):
    """Condição: as minhas e as ligadas a empresa ou negócio que eu posso ver."""
    return and_(EmailMessage.org_id == membro.org_id, or_(
        EmailMessage.user_id == membro.user_id,
        EmailMessage.lead_id.in_(select(Lead.id).where(permissoes.condicao_de_empresas(membro))),
        EmailMessage.deal_id.in_(select(Deal.id).where(_negocios_visiveis(membro)))))


def mensagem_visivel(db: Session, membro: Member, message_id: int) -> EmailMessage:
    mensagem = db.query(EmailMessage).filter(
        EmailMessage.id == message_id, mensagens_visiveis(membro)).first()
    if mensagem is None:
        raise Recusa(404, "Mensagem não encontrada.")
    return mensagem


# ── Destino ──────────────────────────────────────────────────────────────────
@dataclass
class Destino:
    contato: Optional[Contact] = None
    empresa: Optional[Lead] = None
    negocio: Optional[Deal] = None
    resposta: Optional[EmailMessage] = None
    endereco: Optional[str] = None


def destino(db: Session, membro: Member, contact_id: Optional[int] = None,
            lead_id: Optional[int] = None, deal_id: Optional[int] = None,
            reply_to: Optional[int] = None, to: Optional[str] = None) -> Destino:
    """Com quem é a conversa e a que ela se liga. Na resposta, vale o que a conversa já diz."""
    d = Destino()
    if deal_id is not None:
        d.negocio = negocio_visivel(db, membro, deal_id)
    # Quem vê o negócio escreve por ele, mesmo sem alcançar a empresa.
    if lead_id is not None and (d.negocio is None or d.negocio.lead_id != lead_id):
        d.empresa = empresa_visivel(db, membro, lead_id)
    if reply_to is not None:
        d.resposta = r = mensagem_visivel(db, membro, reply_to)
        d.endereco = r.from_address if r.direction == "in" else r.to_address
        d.contato = db.query(Contact).filter(
            Contact.id == r.contact_id, Contact.org_id == membro.org_id).first()
        d.negocio = d.negocio or db.query(Deal).filter(
            Deal.id == r.deal_id, _negocios_visiveis(membro)).first()
        d.empresa = d.empresa or db.query(Lead).filter(
            Lead.id == r.lead_id, permissoes.condicao_de_empresas(membro)).first()
    elif contact_id is not None:
        d.contato = pessoa_visivel(db, membro, contact_id)
    elif to:
        d.endereco = to
    elif d.negocio is not None and d.negocio.contact_id is not None:
        d.contato = db.query(Contact).filter(
            Contact.id == d.negocio.contact_id, Contact.org_id == membro.org_id,
            permissoes.condicao(membro, "contacts.view", Contact.owner_id)).first()
    if d.contato is None and d.endereco:
        d.contato = _pessoa_do_endereco(db, membro, d.endereco)
    if d.contato is not None and not d.endereco:
        d.endereco = d.contato.email
    if d.empresa is None:
        ligada = (d.negocio.lead_id if d.negocio else None) or (
            d.contato.lead_id if d.contato else None)
        d.empresa = db.query(Lead).filter(
            Lead.id == ligada, permissoes.condicao_de_empresas(membro)).first()
    return d


def _pessoa_do_endereco(db: Session, membro: Member, endereco: str) -> Optional[Contact]:
    achados = db.query(Contact).filter(
        Contact.org_id == membro.org_id, Contact.email == endereco).order_by(Contact.id).all()
    vistos = [c for c in achados
              if permissoes.pode_mexer(db, membro, "contacts.view", c.owner_id)]
    if achados and not vistos:
        raise Recusa(409, "Este e-mail é de uma pessoa que está com um colega.")
    return vistos[0] if vistos else None


def _cadastrar_pessoa(db: Session, membro: Member, d: Destino) -> Contact:
    """Quem recebe e-mail precisa existir no cadastro: é lá que fica o descadastro dela."""
    permissoes.conferir(membro, "contacts.create")
    nome = d.endereco
    if d.empresa is not None:
        for decisor in db.query(DecisionMaker).filter(DecisionMaker.lead_id == d.empresa.id):
            enderecos = {str((e or {}).get("email", "")).lower()
                         for e in decisor.probable_emails or [] if isinstance(e, dict)}
            if decisor.name and d.endereco in enderecos:
                nome = decisor.name
                break
    contato = Contact(org_id=membro.org_id, owner_id=membro.user_id, name=nome[:200],
                      email=d.endereco, source="e-mail",
                      legal_basis=consentimentos.base_padrao(db, membro.org_id),
                      lead_id=d.empresa.id if d.empresa else None)
    db.add(contato)
    db.flush()
    return contato


def motivo_do_bloqueio(db: Session, org_id: str, d: Destino) -> Optional[str]:
    """Por que não dá para escrever a esta pessoa, ou None quando dá."""
    if d.endereco and optout.is_blocked(db, "email", d.endereco):
        return "Este e-mail está bloqueado por um pedido de remoção."
    if d.contato is not None:
        pode, motivo = consentimentos.pode_contatar(db, d.contato, "email")
        if not pode:
            return motivo
    if d.endereco and consentimentos.email_recusado(db, org_id, d.endereco):
        return "Outro cadastro com este e-mail pediu para não receber contato."
    empresas = [e for e in (d.empresa, d.contato.lead if d.contato else None) if e is not None]
    if any(e.relationship in (RELATIONSHIP_DO_NOT_CONTACT, RELATIONSHIP_BLOCKED)
           for e in empresas):
        return "Esta empresa está marcada para não receber contato."
    saiu = optout.saiu_da_organizacao(db, org_id, d.endereco) if d.endereco else None
    if saiu is not None:
        aceite = consentimentos.consentimentos(db, d.contato.id).get("email") if d.contato else None
        if aceite is None or aceite.status != "in" or _em_utc(aceite.updated_at) <= saiu:
            return "Esta pessoa se descadastrou pelo link do e-mail."
    return None


def _em_utc(data: datetime) -> datetime:
    return data.replace(tzinfo=UTC) if data.tzinfo is None else data


# ── Envio ────────────────────────────────────────────────────────────────────
_ID = re.compile(r"<[!-;=?-~]{1,250}>")
_CABECALHOS_INTEIROS = {"message-id", "in-reply-to", "references", "list-unsubscribe"}


class _Regras(policy.EmailPolicy):
    """O Python codifica endereços longos ao quebrar a linha, e o código deixa de ser lido."""

    def fold_binary(self, name, value):
        if name.lower() in _CABECALHOS_INTEIROS:
            return (f"{name}: " + "\r\n ".join(str(value).split()) + "\r\n").encode("ascii")
        return super().fold_binary(name, value)


@dataclass
class Carta:
    remetente: str
    nome: str
    para: str
    assunto: str
    texto: str
    message_id: str
    link: str
    organizacao: str
    em_resposta_a: Optional[str] = None
    referencias: List[str] = field(default_factory=list)


def uma_linha(texto: str) -> str:
    """Sem quebra de linha nem caractere de controle, que criariam outro cabeçalho."""
    return " ".join("".join(
        " " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c for c in texto).split())


def montar(c: Carta) -> bytes:
    m = Mime(policy=_Regras(linesep="\r\n"))
    m["From"] = Address(display_name=uma_linha(c.nome), addr_spec=c.remetente)
    m["To"] = Address(addr_spec=c.para)
    m["Subject"] = uma_linha(c.assunto)
    m["Date"] = format_datetime(utcnow())
    m["Message-ID"] = c.message_id
    if c.em_resposta_a:
        m["In-Reply-To"] = c.em_resposta_a
    if c.referencias:
        m["References"] = " ".join(c.referencias)
    m["List-Unsubscribe"] = f"<{c.link}>"
    if c.link.startswith("https://"):
        m["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    m.set_content(f"{c.texto}\n\n--\nNão quer mais receber e-mails de {uma_linha(c.organizacao)}? "
                  f"Descadastre-se: {c.link}\n")
    return m.as_bytes()


def _message_id(conta: EmailAccount, chave: str) -> str:
    """O mesmo envio tem sempre o mesmo código, e o banco não aceita dois iguais."""
    resumo = hashlib.sha256(f"{conta.id}:{conta.user_id}:{chave}".encode()).hexdigest()[:40]
    return f"<{resumo}@{conta.address.split('@')[1]}>"


def restantes(db: Session, user_id: str) -> dict:
    """Conta por pessoa, e não por caixa: desconectar e conectar de novo não zera."""
    agora = utcnow()

    def _enviados(desde):
        return db.query(func.count(EmailMessage.id)).filter(
            EmailMessage.user_id == user_id, EmailMessage.direction == "out",
            EmailMessage.status != "failed", EmailMessage.created_at >= desde).scalar()

    return {"hour": max(POR_HORA - _enviados(agora - timedelta(hours=1)), 0),
            "day": max(POR_DIA - _enviados(agora - timedelta(days=1)), 0)}


def situacao(m: EmailMessage) -> str:
    if m.status == "sending" and (
            m.error or _em_utc(m.created_at) < utcnow() - ENVIO_SEM_RESPOSTA):
        return "uncertain"
    return m.status


SEM_CERTEZA = ("Não deu para confirmar se o e-mail saiu. Olhe os enviados da sua caixa antes de "
               "mandar de novo.")


def _ja_pedido(m: EmailMessage, assunto: str, texto: str, para: Optional[str]) -> EmailMessage:
    """O mesmo pedido chegou outra vez: devolve o que saiu ou diz em que pé está."""
    if (para or "").lower() != (m.to_address or "").lower():
        raise Recusa(409, "Este pedido já foi usado para escrever a outra pessoa. "
                          "Feche e abra um novo e-mail.")
    estado = situacao(m)
    if estado == "sent":
        if m.subject != assunto or not (m.body or "").startswith(texto):
            raise Recusa(409, "Uma versão anterior deste e-mail já saiu. Veja no histórico.")
        return m
    if estado == "failed":
        raise Recusa(502, m.error or "Este envio falhou.")
    if estado == "uncertain":
        raise Recusa(504, SEM_CERTEZA)
    raise Recusa(409, "Este e-mail já está sendo enviado.")


def _retorno(db: Session, membro: Member, d: Destino, dias: Optional[int],
             assunto: str) -> Optional[Activity]:
    if not dias:
        return None
    tarefa = Activity(type="task", notes=f"Retorno do e-mail: {assunto}"[:500],
                      due_at=utcnow() + timedelta(days=dias))
    if d.negocio is not None and d.negocio.status == "open" and permissoes.pode_mexer(
            db, membro, "deals.edit", d.negocio.owner_id):
        tarefa.deal_id, tarefa.user_id = d.negocio.id, d.negocio.owner_id
    elif d.empresa is not None:
        tarefa.lead_id, tarefa.user_id = d.empresa.id, membro.user_id
    else:
        raise Recusa(422, "Para lembrar do retorno, a pessoa precisa estar ligada a uma empresa "
                          "ou a um negócio aberto.")
    return tarefa


def _conversa(db: Session, r: EmailMessage) -> tuple:
    """(chave da conversa, código respondido, códigos anteriores do mais velho ao mais novo)."""
    chave = r.thread_key or r.message_id
    ids = [i for (i,) in db.query(EmailMessage.message_id)
           .filter(EmailMessage.org_id == r.org_id, EmailMessage.thread_key == chave,
                   EmailMessage.id < r.id, EmailMessage.status != "failed")
           .order_by(EmailMessage.id.desc()).limit(8)]
    anteriores = [i for i in dict.fromkeys([chave, *reversed(ids), r.message_id])
                  if _ID.fullmatch(i)]
    return chave, r.message_id if _ID.fullmatch(r.message_id) else None, anteriores


def enviar(db: Session, membro: Member, *, account_id: int, chave: str, alvo: dict, assunto: str,
           texto: str, retorno_em: Optional[int], site: str) -> EmailMessage:
    permissoes.conferir(membro, "email.send")
    conta = conta_do_dono(db, membro, account_id)
    message_id = _message_id(conta, chave)

    def _repetido():
        return db.query(EmailMessage).filter(EmailMessage.account_id == account_id,
                                             EmailMessage.message_id == message_id).first()

    if (anterior := _repetido()) is not None:
        return _ja_pedido(anterior, assunto, texto, destino(db, membro, **alvo).endereco)
    if not conta.active:
        raise Recusa(409, "Esta caixa está com problema. Conecte de novo em Configurações.")
    acesso = acesso_de(conta)
    d = destino(db, membro, **alvo)
    if not d.endereco:
        raise Recusa(422, "Esta pessoa não tem e-mail cadastrado." if d.contato
                     else "Escolha para quem vai o e-mail.")
    if d.contato is None:
        if (motivo := motivo_do_bloqueio(db, membro.org_id, d)) is not None:
            raise Recusa(422, motivo)
        d.contato = _cadastrar_pessoa(db, membro, d)
    if (motivo := motivo_do_bloqueio(db, membro.org_id, d)) is not None:
        db.rollback()
        raise Recusa(422, motivo)
    para = d.endereco
    tarefa = _retorno(db, membro, d, retorno_em, assunto)

    # Trava a pessoa: dois envios ao mesmo tempo contam um depois do outro.
    db.query(Member.user_id).filter(Member.user_id == membro.user_id).with_for_update(key_share=True).one()
    sobra = restantes(db, membro.user_id)
    if not sobra["hour"] or not sobra["day"]:
        db.rollback()
        raise Recusa(429, f"Você chegou ao limite de {POR_HORA} e-mails por hora." if sobra["day"]
                     else f"Você chegou ao limite de {POR_DIA} e-mails por dia.")

    conversa, respondido, anteriores = (
        _conversa(db, d.resposta) if d.resposta else (message_id, None, []))
    if conta.signature:
        texto = f"{texto}\n\n{conta.signature}"
    mensagem = EmailMessage(
        org_id=membro.org_id, account_id=conta.id, user_id=membro.user_id, direction="out",
        lead_id=d.empresa.id if d.empresa else None, contact_id=d.contato.id,
        deal_id=d.negocio.id if d.negocio else None, message_id=message_id, thread_key=conversa,
        from_address=conta.address, to_address=d.endereco, subject=assunto, body=texto,
        status="sending")
    db.add(mensagem)
    try:
        db.flush()
        carta = montar(Carta(
            remetente=conta.address, nome=conta.sender_name or nome_do_membro(membro),
            para=d.endereco, assunto=assunto, texto=texto, message_id=message_id,
            link=f"{site}/sair/{codigo_de_saida(mensagem.id)}",
            organizacao=db.get(Org, membro.org_id).name,
            em_resposta_a=respondido, referencias=anteriores))
        db.commit()
    except IntegrityError:
        db.rollback()
        anterior = _repetido()
        if anterior is None:
            raise Recusa(409, "Não foi possível enviar agora. Tente de novo.") from None
        return _ja_pedido(anterior, assunto, texto, para)

    try:
        _entregar(acesso, d.endereco, carta)
    except Recusa as erro:
        mensagem.error = erro.texto[:300]
        if erro.status != 504:
            mensagem.status = "failed"
            if erro.senha_recusada:
                _anotar_falha(conta, erro)
        db.commit()
        raise
    mensagem.status, mensagem.sent_at = "sent", utcnow()
    if tarefa is not None:
        db.add(tarefa)
    db.commit()
    return mensagem


def _entregar(acesso: Acesso, para: str, carta: bytes) -> None:
    servidor = _entrar_no_smtp(acesso)
    try:
        servidor.sendmail(acesso.address, [para], carta)
    except smtplib.SMTPRecipientsRefused:
        raise Recusa(502, "O servidor não aceitou o endereço de quem ia receber.") from None
    except smtplib.SMTPResponseException:
        raise Recusa(502, "O servidor da sua caixa recusou este e-mail.") from None
    except (OSError, smtplib.SMTPException):
        raise Recusa(504, SEM_CERTEZA) from None
    finally:
        _sair_do_smtp(servidor)


# ── Leitura das respostas ────────────────────────────────────────────────────
_CAMPOS = "FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES AUTO-SUBMITTED"


def _partes(dados) -> dict:
    """{uid: conteúdo}. O número pode vir antes ou depois do conteúdo."""
    achados = {}
    for i, parte in enumerate(dados or []):
        if not isinstance(parte, tuple):
            continue
        resto = dados[i + 1] if i + 1 < len(dados) and isinstance(dados[i + 1], bytes) else b""
        uid = re.search(rb"UID (\d{1,10})", parte[0]) or re.search(rb"UID (\d{1,10})", resto)
        if uid:
            achados[int(uid.group(1))] = parte[1]
    return achados


def _gravavel(texto: str) -> str:
    """Emoji escrito em duas metades volta a ser um; o que o banco não aceita sai."""
    inteiro = texto.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return inteiro.replace("\0", "")


def _enderecos(cabecalho) -> List[str]:
    validos = []
    for _, bruto in getaddresses([_gravavel(str(v)[:10_000]) for v in cabecalho or []])[:50]:
        try:
            validos.append(validar_email(bruto[:255]))
        except ValueError:
            continue
    return [e for e in validos if len(e) <= 254]


@dataclass
class Recebida:
    uid: int
    de: str
    para: List[str]
    assunto: str
    data: datetime
    message_id: Optional[str]
    referencias: List[str]
    automatica: bool


def _ler_cabecalho(uid: int, bruto: bytes) -> Optional[Recebida]:
    m = message_from_bytes(bruto, policy=policy.compat32)
    de = _enderecos(m.get_all("From"))
    if not de:
        return None
    try:
        data = _em_utc(parsedate_to_datetime(str(m["Date"]))).astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        data = utcnow()
    if not datetime(2000, 1, 1, tzinfo=UTC) <= data <= utcnow():
        data = utcnow()
    proprio = _ID.search(_gravavel(str(m["Message-ID"] or "")))
    citados = _ID.findall(_gravavel(str(m["References"] or "")[-8000:]))[-20:]
    citados += _ID.findall(_gravavel(str(m["In-Reply-To"] or "")[:2000]))[:3]
    return Recebida(
        uid=uid, de=de[0], para=_enderecos((m.get_all("To") or []) + (m.get_all("Cc") or [])),
        assunto=uma_linha(_gravavel(_decodificar(m["Subject"])))[:300], data=data,
        message_id=proprio.group(0) if proprio else None, referencias=citados,
        automatica=str(m["Auto-Submitted"] or "no").strip().lower() != "no")


def _decodificar(valor) -> str:
    try:
        return str(make_header(decode_header(str(valor or ""))))
    except (LookupError, UnicodeError, ValueError):
        return str(valor or "")


def texto_da_mensagem(bruto: bytes) -> str:
    """Só o texto: nada de HTML, imagem ou anexo entra no sistema."""
    m = message_from_bytes(bruto, policy=policy.default)
    parte = m.get_body(preferencelist=("plain", "html"))
    if parte is None:
        return ""
    conteudo = parte.get_payload(decode=True) or b""
    try:
        texto = conteudo.decode(parte.get_content_charset() or "utf-8", "replace")
    except (LookupError, UnicodeError):
        texto = conteudo.decode("latin-1")
    if parte.get_content_subtype() == "html":
        sopa = BeautifulSoup(texto, "html.parser")
        for solta in sopa(["script", "style", "head", "title"]):
            solta.decompose()
        texto = sopa.get_text("\n")
    texto = "\n".join(linha.rstrip() for linha in _gravavel(texto).splitlines())
    return re.sub(r"\n{3,}", "\n\n", texto).strip()[:TAMANHO_DO_TEXTO]


def _escolher(db: Session, org_id: str, endereco: str, lidas: List[Recebida]) -> List[tuple]:
    """Separa o que interessa olhando só os cabeçalhos: [(mensagem, pessoa, conversa)]."""
    if not lidas:
        return []
    enderecos = {e for r in lidas for e in (r.de, *r.para)} - {endereco}
    # Só as colunas: linhas soltas continuam valendo depois do commit.
    pessoas = {c.email: c for c in db.query(
        Contact.id, Contact.name, Contact.email, Contact.lead_id,
    ).filter(Contact.org_id == org_id, Contact.email.in_(enderecos)).order_by(Contact.id.desc())}
    citados = {i for r in lidas for i in r.referencias}
    conversas = {m.message_id: m for m in db.query(
        EmailMessage.message_id, EmailMessage.thread_key, EmailMessage.contact_id,
        EmailMessage.lead_id, EmailMessage.deal_id,
    ).filter(EmailMessage.org_id == org_id, EmailMessage.message_id.in_(citados),
             ).order_by(EmailMessage.id)} if citados else {}
    escolhidas = []
    for r in lidas:
        conversa = next((conversas[i] for i in reversed(r.referencias) if i in conversas), None)
        if r.de == endereco:
            pessoa = next((pessoas[e] for e in r.para if e in pessoas), None)
            if pessoa is None:
                continue
        else:
            pessoa = pessoas.get(r.de)
        if pessoa is not None or conversa is not None:
            escolhidas.append((r, pessoa, conversa))
    return escolhidas


def _guardar(db: Session, conta: EmailAccount, r: Recebida, pessoa: Optional[Row],
             conversa: Optional[Row], texto: str) -> bool:
    message_id = r.message_id or f"sem-codigo:{conta.id}:{r.uid}"
    if db.query(EmailMessage.id).filter(EmailMessage.account_id == conta.id,
                                        EmailMessage.message_id == message_id).first():
        return False
    chegou = r.de != conta.address
    contact_id = pessoa.id if pessoa else conversa.contact_id
    deal_id = conversa.deal_id if conversa else None
    db.add(EmailMessage(
        org_id=conta.org_id, account_id=conta.id, user_id=conta.user_id,
        direction="in" if chegou else "out", status="received" if chegou else "sent",
        contact_id=contact_id, deal_id=deal_id,
        lead_id=(conversa.lead_id if conversa else None) or (pessoa.lead_id if pessoa else None),
        message_id=message_id,
        thread_key=(conversa.thread_key or conversa.message_id) if conversa else message_id,
        from_address=r.de, to_address=conta.address if chegou else pessoa.email,
        subject=r.assunto, body=texto, sent_at=r.data))
    db.flush()
    if chegou and not r.automatica:
        quem = pessoa.name if pessoa else r.de
        rota = f"negocio-{deal_id}" if deal_id else f"contato-{contact_id}" if contact_id else None
        avisar(db, conta.org_id, conta.user_id, "email_reply", f"{quem} escreveu para você", rota)
    return chegou


def ler_respostas(db: Session, conta: EmailAccount) -> dict:
    """Lê o que chegou depois da última mensagem vista, em lotes, até acabar o tempo."""
    if not conta.imap_host:
        raise Recusa(422, "Esta caixa só envia. Conecte de novo com o servidor de leitura.")
    acesso, conta_id = acesso_de(conta), conta.id
    agora = utcnow()
    minha_vez = db.query(EmailAccount).filter(
        EmailAccount.id == conta_id,
        or_(EmailAccount.last_sync_at.is_(None),
            EmailAccount.last_sync_at < agora - INTERVALO_DA_LEITURA),
    ).update({EmailAccount.last_sync_at: agora}, synchronize_session=False)
    db.commit()
    if not minha_vez:
        return {"new": 0, "more": False, "skipped": True}
    try:
        novas, sobrou = _ler(db, conta, acesso, time.monotonic() + TEMPO_DA_LEITURA)
    except Recusa as erro:
        db.rollback()
        _anotar_falha(conta, erro)
        db.commit()
        raise
    conta.last_error = None
    db.commit()
    return {"new": novas, "more": sobrou, "skipped": False}


def _ler(db: Session, conta: EmailAccount, acesso: Acesso, limite: float) -> tuple:
    org_id, endereco, visto = conta.org_id, conta.address, conta.last_uid
    db.commit()
    novas = 0
    with _no_imap(acesso) as servidor:
        ultimo = _ultimo_uid(servidor)
        if visto is None or ultimo < visto:
            # Primeira leitura, ou a caixa foi recriada e a numeração recomeçou.
            conta.last_uid = ultimo
            db.commit()
            return 0, False
        if ultimo == visto:
            return 0, False
        if servidor.select("INBOX", readonly=True)[0] != "OK":
            raise Recusa(502, "Não conseguimos abrir a caixa de entrada.")
        ok, dados = servidor.uid("SEARCH", None, f"UID {visto + 1}:*")
        if ok != "OK":
            raise Recusa(502, "Não conseguimos ler a caixa de entrada.")
        uids = sorted({int(n) for n in (dados[0] or b"").split() if n.isdigit() and int(n) > visto})
        while uids and time.monotonic() < limite:
            lote, uids = uids[:LOTE], uids[LOTE:]
            ok, dados = servidor.uid("FETCH", ",".join(map(str, lote)),
                                     f"(BODY.PEEK[HEADER.FIELDS ({_CAMPOS})])")
            if ok != "OK":
                raise Recusa(502, "Não conseguimos ler a caixa de entrada.")
            lidas = []
            for uid, bruto in sorted(_partes(dados).items()):
                try:
                    lidas.append(_ler_cabecalho(uid, bruto))
                except Exception as erro:   # mensagem torta não pode travar a caixa
                    logger.warning("Cabeçalho de e-mail ilegível (%s).", type(erro).__name__)
            escolhidas = _escolher(db, org_id, endereco, [r for r in lidas if r])
            db.commit()
            ate = lote[-1]
            for posicao, (r, pessoa, conversa) in enumerate(escolhidas):
                if posicao and time.monotonic() >= limite:
                    # O resto fica para a próxima vez, a partir da primeira não lida.
                    ate = r.uid - 1
                    uids = [n for n in lote if n > ate] + uids
                    break
                ok, corpo = servidor.uid("FETCH", str(r.uid),
                                         f"(BODY.PEEK[]<0.{TAMANHO_DO_TRECHO}>)")
                bruto = _partes(corpo).get(r.uid) if ok == "OK" else None
                if bruto is None:
                    continue
                try:
                    texto = texto_da_mensagem(bruto)
                except Exception as erro:
                    logger.warning("E-mail ilegível (%s).", type(erro).__name__)
                    texto = ""
                try:
                    with db.begin_nested():
                        novas += _guardar(db, conta, r, pessoa, conversa, texto)
                except (SQLAlchemyError, UnicodeError) as erro:
                    logger.warning("E-mail que o banco não aceitou (%s).", type(erro).__name__)
            conta.last_uid = ate
            db.commit()
    return novas, bool(uids)


def ler_todas(db: Session) -> dict:
    """Rodada agendada: as caixas ativas, da que está há mais tempo sem leitura para a mais nova."""
    limite = time.monotonic() + TEMPO_DA_RODADA
    ids = [i for (i,) in db.query(EmailAccount.id)
           .join(Member, and_(Member.user_id == EmailAccount.user_id,
                              Member.org_id == EmailAccount.org_id))
           .filter(EmailAccount.active.is_(True), EmailAccount.imap_host.isnot(None),
                   Member.active.is_(True))
           .order_by(EmailAccount.last_sync_at.isnot(None), EmailAccount.last_sync_at)
           .limit(CAIXAS_POR_RODADA)]
    resumo = {"accounts": 0, "new": 0, "failed": 0}
    for account_id in ids:
        if time.monotonic() >= limite:
            break
        conta = db.get(EmailAccount, account_id)
        if conta is None:
            continue
        resumo["accounts"] += 1
        try:
            resumo["new"] += ler_respostas(db, conta)["new"]
        except Recusa:
            resumo["failed"] += 1
        except Exception as erro:
            db.rollback()
            logger.error("Leitura da caixa %s falhou (%s).", account_id, type(erro).__name__)
            resumo["failed"] += 1
    return resumo


# ── Descadastro ──────────────────────────────────────────────────────────────
_CODIGO = re.compile(r"([0-9a-z]{1,13})-([A-Za-z0-9_-]{22})")
_ALGARISMOS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _assinatura(numero: str) -> str:
    segredo = (os.getenv("SECRETS_KEY") or "").strip().encode()
    resumo = hmac.new(segredo, f"descadastro-de-email:{numero}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(resumo).decode()[:22]


def codigo_de_saida(mensagem_id: int) -> str:
    if not crypto.chave_configurada():
        raise Recusa(503, "O sistema ainda não está pronto para enviar e-mails.")
    numero, resto = "", mensagem_id
    while resto:
        resto, algarismo = divmod(resto, 36)
        numero = _ALGARISMOS[algarismo] + numero
    return f"{numero}-{_assinatura(numero)}"


def mensagem_do_codigo(db: Session, codigo: str) -> Optional[EmailMessage]:
    achado = _CODIGO.fullmatch(codigo)
    if not achado or not crypto.chave_configurada():
        return None
    if not hmac.compare_digest(_assinatura(achado.group(1)), achado.group(2)):
        return None
    return db.query(EmailMessage).filter(EmailMessage.id == int(achado.group(1), 36),
                                         EmailMessage.direction == "out").first()


def ja_saiu(db: Session, m: EmailMessage) -> bool:
    contato = db.query(Contact).filter(Contact.id == m.contact_id,
                                       Contact.org_id == m.org_id).first()
    aceite = consentimentos.consentimentos(db, contato.id).get("email") if contato else None
    if aceite is not None and aceite.status == "out":
        return True
    saiu = optout.saiu_da_organizacao(db, m.org_id, m.to_address)
    return saiu is not None and not (
        aceite is not None and aceite.status == "in" and _em_utc(aceite.updated_at) > saiu)


def descadastrar(db: Session, m: EmailMessage) -> None:
    org_id, endereco, contact_id = m.org_id, m.to_address, m.contact_id
    for tentativa in (1, 2):
        optout.sair_da_organizacao(db, org_id, endereco)
        ids = [i for (i,) in db.query(Contact.id).filter(
            Contact.org_id == org_id, or_(Contact.id == contact_id, Contact.email == endereco))]
        registros = {c.contact_id: c for c in db.query(ContactConsent).filter(
            ContactConsent.contact_id.in_(ids), ContactConsent.channel == "email")}
        for i in ids:
            registro = registros.get(i)
            if registro is None:
                registro = ContactConsent(org_id=org_id, contact_id=i, channel="email")
                db.add(registro)
            if registro.status != "out":
                registro.status, registro.source = "out", "email_link"
                registro.note, registro.user_id = None, None
        try:
            db.commit()
            return
        except IntegrityError:
            # Dois cliques juntos: na segunda volta o registro já existe.
            db.rollback()
            if tentativa == 2:
                raise


def descadastrados(db: Session, org_id: str, busca: str, page: int, per_page: int) -> tuple:
    """Quem recusou algum canal e quem pediu para não receber contato nenhum."""
    por_canal = select(
        ContactConsent.contact_id.label("contact_id"), ContactConsent.channel.label("channel"),
        ContactConsent.source.label("source"), ContactConsent.note.label("note"),
        ContactConsent.updated_at.label("quando"),
    ).where(ContactConsent.org_id == org_id, ContactConsent.status == "out")
    todos = select(
        Contact.id, cast(literal("all"), String), cast(literal("manual"), String),
        cast(null(), String), Contact.opted_out_at,
    ).where(Contact.org_id == org_id, Contact.opted_out_at.isnot(None))
    saidas = union_all(por_canal, todos).subquery()
    consulta = (db.query(Contact.id, Contact.name, Contact.email, saidas.c.channel,
                         saidas.c.source, saidas.c.note, saidas.c.quando)
                .join(saidas, saidas.c.contact_id == Contact.id)
                .filter(Contact.org_id == org_id))
    if busca:
        consulta = consulta.filter(or_(contem(Contact.name, busca), contem(Contact.email, busca)))
    total = consulta.count()
    linhas = (consulta.order_by(saidas.c.quando.desc(), Contact.id.desc(), saidas.c.channel)
              .offset((page - 1) * per_page).limit(per_page).all())
    return linhas, total
