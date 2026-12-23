"""Caixa de e-mail: conexão, envio, respostas, quem vê e descadastro. Nada sai para a internet."""
import hashlib
import re
import smtplib
import socket
import ssl
from datetime import timedelta
from email import message_from_bytes, policy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import (
    Activity, Base, Contact, ContactConsent, Deal, EmailAccount, EmailMessage, Lead, Member,
    Notification, OptOut, Role, get_db, utcnow,
)
from routers import email_box as rotas
from services import email_box as caixa
from services.consentimentos import telefone_recusado
from services.people import optout

ANA, BIA, CAIO = "ana-111", "bia-222", "caio-333"
SENHA = "abcd efgh ijkl mnop"
SEGREDO = "segredo-do-cron-de-teste"
IP = "142.250.0.108"

if not any(getattr(r, "path", "") == "/api/email-box/send" for r in app.routes):
    app.include_router(rotas.router)


# ── Dublês ───────────────────────────────────────────────────────────────────
class Servidor:
    """O provedor de e-mail de mentira: o que saiu, o que chegou e como ele falha."""

    def __init__(self):
        self.enviados, self.logins, self.caixa, self.pedidos = [], [], {}, []
        self.erro_no_login = self.erro_no_envio = self.erro_no_imap = None
        self.ao_enviar = None
        self.uidnext = 101

    def chega(self, cabecalhos, corpo="Oi", tipo="text/plain; charset=utf-8"):
        linhas = "".join(f"{k}: {v}\r\n" for k, v in cabecalhos.items())
        self.caixa[self.uidnext] = (linhas, f"Content-Type: {tipo}\r\n\r\n{corpo}")
        self.uidnext += 1
        return self.uidnext - 1


@pytest.fixture
def servidor(monkeypatch):
    s = Servidor()

    class Smtp:
        def __init__(self, host, port, **_):
            self.host, self.port, self.seguro = host, port, port == 465

        def starttls(self, context):
            assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
            self.seguro = True

        def login(self, usuario, senha):
            assert self.seguro, "senha sem TLS"
            s.logins.append((self.host, usuario, senha))
            if s.erro_no_login:
                raise s.erro_no_login

        def sendmail(self, de, para, dados):
            if s.ao_enviar:
                s.ao_enviar()
            if s.erro_no_envio:
                raise s.erro_no_envio
            s.enviados.append((de, para, dados))

        def quit(self):
            pass

        close = quit

    class Imap:
        def __init__(self, host, port, ssl_context, timeout):
            assert port == 993 and ssl_context.check_hostname and timeout <= 15

        def login(self, usuario, senha):
            if s.erro_no_imap:
                raise s.erro_no_imap

        def status(self, *_):
            return "OK", [f'"INBOX" (UIDNEXT {s.uidnext})'.encode()]

        def select(self, pasta, readonly):
            assert readonly is True
            return "OK", [b"1"]

        def uid(self, comando, *args):
            s.pedidos.append((comando, args))
            if comando == "SEARCH":
                inicio = int(re.search(r"UID (\d+):", args[1]).group(1))
                # Como nos servidores de verdade: "n:*" sempre traz a última.
                achados = [u for u in s.caixa if u >= inicio] or list(s.caixa)[-1:]
                return "OK", [" ".join(map(str, achados)).encode()]
            saida = []
            for uid in map(int, args[0].split(",")):
                topo, resto = s.caixa[uid]
                conteudo = (topo + "\r\n" if "HEADER.FIELDS" in args[1] else topo + resto).encode()
                saida += [(f"1 (UID {uid} BODY[] {{{len(conteudo)}}}".encode(), conteudo), b")"]
            return "OK", saida

        def logout(self):
            pass

    monkeypatch.setattr(caixa, "_Smtp", Smtp)
    monkeypatch.setattr(caixa, "_SmtpTls", Smtp)
    monkeypatch.setattr(caixa, "_Imap", Imap)
    return s


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("SECRETS_KEY", "chave-de-teste-com-mais-de-32-caracteres")
    monkeypatch.setenv("SITE_URL", "https://crm.exemplo.com.br")
    monkeypatch.setenv("CRON_SECRET", SEGREDO)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


@pytest.fixture
def como(db, servidor):
    antes = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente

    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


def _ok(r, status=200):
    assert r.status_code == status, r.text
    return r.json() if status != 204 else None


def _conectar(c, endereco="ana@acme.com.br", **campos):
    return _ok(c.post("/api/email-box/accounts", json={
        "address": endereco, "password": SENHA, "smtp_host": "smtp.gmail.com", "smtp_port": 465,
        "imap_host": "imap.gmail.com", "sender_name": "Ana Souza", **campos}), 201)


def _pessoa(db, dono=ANA, **campos):
    contato = Contact(org_id=db.get(Member, ANA).org_id, owner_id=dono,
                      **{"name": "Maria da Silva", "email": "maria@cliente.com.br", **campos})
    db.add(contato)
    db.commit()
    return contato.id


def _empresa(db, **campos):
    lead = Lead(org_id=db.get(Member, ANA).org_id, user_id=ANA, raw_input_domain="cliente.com.br",
                domain="cliente.com.br", company_name="Cliente SA", **campos)
    db.add(lead)
    db.commit()
    return lead.id


def _colega(db, user_id=BIA, **campos):
    db.add(Member(user_id=user_id, org_id=db.get(Member, ANA).org_id, role="seller", **campos))
    db.commit()


_n = iter(range(10 ** 6))


def _enviar(c, conta, **campos):
    return c.post("/api/email-box/send", json={
        "account_id": conta, "key": f"chave-de-teste-{next(_n):06d}", "subject": "Proposta",
        "body": "Olá, Maria.", **campos})


def _codigo(servidor, n=-1):
    return re.search(rb"/sair/([0-9a-z]+-[\w-]{22})", servidor.enviados[n][2]).group(1).decode()


# ── Conexão ──────────────────────────────────────────────────────────────────
def test_conectar_testa_cifra_e_nunca_devolve_a_senha(como, db, servidor):
    c = como(ANA)
    conta = _conectar(c)
    assert servidor.logins == [("smtp.gmail.com", "ana@acme.com.br", "abcdefghijklmnop")]
    gravada = db.execute(text("SELECT secret, last_uid FROM email_accounts")).one()
    assert gravada.secret.startswith("enc:v1:") and "abcdefgh" not in gravada.secret
    assert gravada.last_uid == 100
    lista = c.get("/api/email-box/accounts").text
    assert "abcdefgh" not in lista and "enc:v1" not in lista and "secret" not in lista
    assert "password" not in conta
    assert _ok(como(CAIO).get("/api/email-box/accounts"))["accounts"] == []


def test_senha_recusada_nao_grava_nem_repete_o_servidor(como, db, servidor):
    servidor.erro_no_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 detalhe interno")
    r = como(ANA).post("/api/email-box/accounts", json={
        "address": "ana@acme.com.br", "password": SENHA, "smtp_host": "smtp.gmail.com",
        "smtp_port": 465})
    assert r.status_code == 502 and "detalhe" not in r.text and "abcd" not in r.text
    assert db.query(EmailAccount).count() == 0


@pytest.mark.parametrize("campos", [
    {"smtp_port": 25}, {"smtp_port": 6379}, {"imap_port": 143}, {"smtp_host": "10.0.0.1"},
    {"smtp_host": "localhost"}, {"smtp_host": "a.com\r\nX"}, {"username": "a b"},
    {"username": 'a"\r\nLOGOUT'}, {"address": "nada"}, {"password": "a\r\nb"}, {"password": ""},
])
def test_conexao_invalida_nao_ecoa_a_senha(como, servidor, campos):
    r = como(ANA).post("/api/email-box/accounts", json={
        "address": "ana@acme.com.br", "password": "segredo-da-ana", "smtp_host": "smtp.x.com",
        "smtp_port": 465, "imap_host": "imap.x.com", **campos})
    assert r.status_code == 422 and "segredo-da-ana" not in r.text and not servidor.logins


def test_sem_chave_do_servidor_nao_guarda_senha(como, db, monkeypatch, servidor):
    monkeypatch.delenv("SECRETS_KEY")
    r = como(ANA).post("/api/email-box/accounts", json={
        "address": "ana@acme.com.br", "password": SENHA, "smtp_host": "smtp.x.com",
        "smtp_port": 465})
    assert r.status_code == 503 and db.query(EmailAccount).count() == 0 and not servidor.logins


def _resolver(monkeypatch, *ips):
    monkeypatch.setattr(caixa.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in ips])


@pytest.mark.parametrize("ips", [
    ["127.0.0.1"], ["10.1.2.3"], ["169.254.169.254"], ["100.64.0.1"], ["0.0.0.0"],
    ["224.0.0.1"], [IP, "192.168.0.5"], [],
])
@pytest.mark.parametrize("abrir", [
    lambda: caixa._entrar_no_smtp(caixa.Acesso("a@b.com", "u", "mail.b.com", 465, None, None, "s")),
    lambda: caixa._entrar_no_smtp(caixa.Acesso("a@b.com", "u", "mail.b.com", 587, None, None, "s")),
    lambda: caixa._no_imap(
        caixa.Acesso("a@b.com", "u", "mail.b.com", 465, "mail.b.com", 993, "s")).__enter__(),
])
def test_servidor_da_rede_interna_e_recusado(monkeypatch, ips, abrir):
    _resolver(monkeypatch, *ips)
    monkeypatch.setattr(caixa.socket, "create_connection",
                        lambda *a, **k: pytest.fail("tentou conectar"))
    with pytest.raises(caixa.Recusa) as erro:
        abrir()
    assert erro.value.status == 422 and not any(ip in erro.value.texto for ip in ips)


def test_conecta_no_ip_conferido_e_confere_o_certificado_pelo_nome(monkeypatch):
    _resolver(monkeypatch, IP)
    destinos, nomes = [], []

    def _conexao(destino, tempo, *_):
        destinos.append((destino, tempo))
        return object()

    def _tls(self, conexao, server_hostname=None, **_):
        nomes.append((server_hostname, self.verify_mode, self.check_hostname))
        raise ssl.SSLError("para aqui")

    monkeypatch.setattr(caixa.socket, "create_connection", _conexao)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", _tls)
    acesso = caixa.Acesso("a@b.com", "u", "mail.b.com", 465, "imap.b.com", 993, "s")
    with pytest.raises(caixa.Recusa):
        caixa._entrar_no_smtp(acesso)
    with pytest.raises(caixa.Recusa):
        with caixa._no_imap(acesso):
            pass
    assert destinos == [((IP, 465), caixa.TEMPO), ((IP, 993), caixa.TEMPO)]
    assert nomes == [("mail.b.com", ssl.CERT_REQUIRED, True), ("imap.b.com", ssl.CERT_REQUIRED, True)]


def test_ajustar_testar_e_desconectar(como, db, servidor):
    c = como(ANA)
    conta = _conectar(c)["id"]
    pessoa = _pessoa(db)
    _ok(_enviar(c, conta, contact_id=pessoa), 201)
    ajustada = _ok(c.patch(f"/api/email-box/accounts/{conta}", json={"signature": "Ana\nAcme"}))
    assert ajustada["signature"] == "Ana\nAcme" and ajustada["sender_name"] == "Ana Souza"
    servidor.erro_no_login = smtplib.SMTPAuthenticationError(535, b"x")
    assert c.post(f"/api/email-box/accounts/{conta}/test").status_code == 502
    assert _ok(c.get("/api/email-box/accounts"))["accounts"][0]["active"] is False
    assert _enviar(c, conta, contact_id=pessoa).status_code == 409
    servidor.erro_no_login = None
    assert _ok(c.post(f"/api/email-box/accounts/{conta}/test"))["active"] is True
    _colega(db)
    for r in (como(BIA).delete(f"/api/email-box/accounts/{conta}"),
              como(BIA).post(f"/api/email-box/accounts/{conta}/sync"),
              _enviar(como(BIA), conta, contact_id=pessoa)):
        assert r.status_code == 404
    _ok(como(ANA).delete(f"/api/email-box/accounts/{conta}"), 204)
    assert db.query(EmailAccount).count() == 0 and db.query(EmailMessage).count() == 1


# ── Envio ────────────────────────────────────────────────────────────────────
def test_envio_grava_antes_e_leva_descadastro(como, db, servidor):
    c = como(ANA)
    conta = _conectar(c, signature="Ana\nAcme")["id"]
    pessoa = _pessoa(db, lead_id=_empresa(db))
    estados = []
    servidor.ao_enviar = lambda: estados.append(
        db.execute(text("SELECT status FROM email_messages")).scalar())
    r = _ok(_enviar(c, conta, contact_id=pessoa, subject="Preço é ação ✓"), 201)
    assert estados == ["sending"] and r["status"] == "sent" and r["mine"] is True
    de, para, dados = servidor.enviados[0]
    assert de == "ana@acme.com.br" and para == ["maria@cliente.com.br"]
    m = message_from_bytes(dados, policy=policy.default)
    assert m["Subject"] == "Preço é ação ✓" and m["From"] == "Ana Souza <ana@acme.com.br>"
    link = f"https://crm.exemplo.com.br/sair/{_codigo(servidor)}"
    assert f"List-Unsubscribe: <{link}>\r\n".encode() in dados
    assert m["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    corpo = m.get_content().replace("\r\n", "\n")
    assert "Olá, Maria.\n\nAna\nAcme" in corpo and link in corpo
    guardada = db.query(EmailMessage).one()
    assert guardada.lead_id and guardada.contact_id == pessoa and "/sair/" not in guardada.body


def test_cabecalho_nao_pode_ser_injetado(como, db, servidor):
    c = como(ANA)
    conta = _conectar(c, sender_name="Ana\r\nBcc: x@y.com")["id"]
    _ok(_enviar(c, conta, contact_id=_pessoa(db),
                subject="Oi\r\nBcc: todos@alvo.com\u2028X-A: 1"), 201)
    m = message_from_bytes(servidor.enviados[0][2], policy=policy.default)
    assert m["Bcc"] is None and m["X-A"] is None and "Bcc: todos@alvo.com" in m["Subject"]
    assert _enviar(c, conta, to="a@b.com\r\nBcc: c@d.com").status_code == 422


def test_mesmo_pedido_nao_envia_duas_vezes(como, db, servidor):
    c = como(ANA)
    conta, pessoa, chave = _conectar(c)["id"], _pessoa(db), "k" * 20
    um = _ok(_enviar(c, conta, contact_id=pessoa, key=chave), 201)
    dois = _ok(_enviar(c, conta, contact_id=pessoa, key=chave), 201)
    assert um["id"] == dois["id"] and len(servidor.enviados) == 1
    mudou = _enviar(c, conta, contact_id=pessoa, key=chave, body="Outro texto")
    assert mudou.status_code == 409 and len(servidor.enviados) == 1
    db.query(EmailMessage).update({"status": "sending"})
    db.commit()
    assert _enviar(c, conta, contact_id=pessoa, key=chave).status_code == 409
    assert len(servidor.enviados) == 1


def test_falha_certa_e_falha_sem_confirmacao(como, db, servidor):
    c = como(ANA)
    conta, pessoa = _conectar(c)["id"], _pessoa(db, lead_id=_empresa(db))
    servidor.erro_no_envio = smtplib.SMTPDataError(554, b"motivo interno")
    r = _enviar(c, conta, contact_id=pessoa, follow_up_days=3)
    assert r.status_code == 502 and "interno" not in r.text
    servidor.erro_no_envio = TimeoutError()
    r = _enviar(c, conta, contact_id=pessoa, key="z" * 20)
    assert r.status_code == 504
    assert _enviar(c, conta, contact_id=pessoa, key="z" * 20).status_code == 504
    lista = _ok(c.get(f"/api/email-box/messages?contact_id={pessoa}"))["messages"]
    assert [m["status"] for m in lista] == ["uncertain", "failed"]
    assert db.query(Activity).count() == 0


def test_limite_por_hora_e_por_dia(como, db, servidor, monkeypatch):
    c = como(ANA)
    conta, pessoa = _conectar(c)["id"], _pessoa(db)
    monkeypatch.setattr(caixa, "POR_HORA", 2)
    monkeypatch.setattr(caixa, "POR_DIA", 3)
    for _ in range(2):
        _ok(_enviar(c, conta, contact_id=pessoa), 201)
    r = _enviar(c, conta, contact_id=pessoa)
    assert r.status_code == 429 and "hora" in r.json()["detail"]
    db.query(EmailMessage).update({"created_at": utcnow() - timedelta(hours=2)})
    db.commit()
    _ok(c.delete(f"/api/email-box/accounts/{conta}"), 204)
    conta = _conectar(c)["id"]
    _ok(_enviar(c, conta, contact_id=pessoa), 201)
    r = _enviar(c, conta, contact_id=pessoa)
    assert r.status_code == 429 and "dia" in r.json()["detail"]


def test_retorno_vira_tarefa_da_empresa_ou_do_negocio(como, db, servidor):
    c = como(ANA)
    conta, empresa = _conectar(c)["id"], _empresa(db)
    pessoa = _pessoa(db, lead_id=empresa)
    solta = _pessoa(db, email="solta@x.com", name="Solta")
    negocio = _ok(c.post("/api/deals", json={"title": "Plano", "contact_id": pessoa}), 201)["id"]
    antes = db.query(Activity).count()
    _ok(_enviar(c, conta, contact_id=pessoa, follow_up_days=5), 201)
    _ok(_enviar(c, conta, deal_id=negocio, follow_up_days=2), 201)
    tarefas = db.query(Activity).order_by(Activity.id).all()[antes:]
    assert [(t.lead_id, t.deal_id, t.type) for t in tarefas] == [
        (empresa, None, "task"), (None, negocio, "task")]
    r = _enviar(c, conta, contact_id=solta, follow_up_days=2)
    assert r.status_code == 422 and len(servidor.enviados) == 2


def test_endereco_novo_vira_pessoa_e_o_do_colega_nao_vaza(como, db, servidor):
    c = como(ANA)
    conta, empresa = _conectar(c)["id"], _empresa(db)
    _ok(_enviar(c, conta, to="Novo@Cliente.com.br", lead_id=empresa), 201)
    nova = db.query(Contact).one()
    assert (nova.email, nova.lead_id, nova.owner_id) == ("novo@cliente.com.br", empresa, ANA)
    papel = Role(org_id=nova.org_id, name="So os meus",
                 permissions={"contacts.view": "mine"})
    db.add(papel)
    db.commit()
    _colega(db, role_id=papel.id)
    da_bia = _conectar(como(BIA), "bia@acme.com.br")["id"]
    assert _enviar(como(BIA), da_bia, contact_id=nova.id).status_code == 404
    assert _enviar(como(BIA), da_bia, to="novo@cliente.com.br").status_code == 409


def test_papel_sem_permissao_de_enviar(como, db, servidor):
    _ok(como(ANA).get("/api/email-box/accounts"))
    papel = Role(org_id=db.get(Member, ANA).org_id, name="Leitura",
                 permissions={"email.send": False})
    db.add(papel)
    db.commit()
    _colega(db, role_id=papel.id)
    pessoa = _pessoa(db)
    conta = _conectar(como(BIA), "bia@acme.com.br")["id"]
    assert _enviar(como(BIA), conta, contact_id=pessoa).status_code == 403
    assert como(BIA).get(f"/api/email-box/compose?contact_id={pessoa}").status_code == 403


def test_preparar_a_partir_da_empresa_e_do_negocio(como, db, servidor):
    c = como(ANA)
    _conectar(c)
    empresa = _empresa(db)
    pessoa = _pessoa(db, lead_id=empresa)
    d = _ok(c.get(f"/api/email-box/compose?lead_id={empresa}"))
    assert [r["id"] for r in d["recipients"]] == [pessoa] and d["contact_id"] is None
    assert d["blocked"] is None and d["can_follow_up"] is True
    negocio = _ok(c.post("/api/deals", json={"title": "Plano", "contact_id": pessoa}), 201)["id"]
    d = _ok(c.get(f"/api/email-box/compose?deal_id={negocio}"))
    assert d["contact_id"] == pessoa and d["deal"] == "Plano"
    assert como(CAIO).get(f"/api/email-box/compose?lead_id={empresa}").status_code == 404


def test_escreve_pelo_negocio_mesmo_sem_ver_a_empresa(como, db, servidor):
    _ok(como(ANA).get("/api/email-box/accounts"))
    empresa, org = _empresa(db), db.get(Member, ANA).org_id
    papel = Role(org_id=org, name="Meus", permissions={"companies.view": "mine"})
    db.add(papel)
    db.commit()
    _colega(db, role_id=papel.id)
    pessoa = _pessoa(db, dono=BIA)
    negocio = _ok(como(ANA).post("/api/deals", json={
        "title": "Plano", "contact_id": pessoa, "lead_id": empresa}), 201)["id"]
    db.query(Deal).update({"owner_id": BIA})
    db.commit()
    c = como(BIA)
    conta = _conectar(c, "bia@acme.com.br")["id"]
    _ok(_enviar(c, conta, contact_id=pessoa, deal_id=negocio, lead_id=empresa), 201)
    assert _enviar(c, conta, contact_id=pessoa, lead_id=empresa).status_code == 404


# ── Respostas ────────────────────────────────────────────────────────────────
def _sincronizar(c, db, conta):
    db.query(EmailAccount).update({"last_sync_at": None})
    db.commit()
    return c.post(f"/api/email-box/accounts/{conta}/sync")


def test_le_so_conhecidos_e_respostas(como, db, servidor):
    servidor.chega({"From": "maria@cliente.com.br", "Message-ID": "<velha@x>"})
    c = como(ANA)
    conta, pessoa = _conectar(c)["id"], _pessoa(db)
    enviada = _ok(_enviar(c, conta, contact_id=pessoa), 201)
    original = db.get(EmailMessage, enviada["id"]).message_id
    u1 = servidor.chega({"From": "Banco <aviso@banco.com>", "Message-ID": "<b@x>",
                         "Subject": "Extrato"}, "sigiloso")
    u2 = servidor.chega({"From": '"Maria" <MARIA@cliente.com.br>', "Message-ID": "<m1@x>",
                         "Subject": "=?utf-8?q?Re=3A_a=C3=A7=C3=A3o?=",
                         "Date": "Mon, 21 Dec 2026 10:00:00 -0300"},
                        "<p>Quero <b>sim</b></p><script>x()</script>", "text/html; charset=utf-8")
    u3 = servidor.chega({"From": "maria.pessoal@outro.com", "Message-ID": "<m2@x>",
                         "References": f"<outra@x> {original}", "Subject": "Re: Proposta"})
    u4 = servidor.chega({"From": "maria@cliente.com.br", "Subject": "sem código"})
    r = _ok(_sincronizar(c, db, conta))
    assert r == {"new": 3, "more": False, "skipped": False}
    baixadas = [int(a[0]) for cmd, a in servidor.pedidos if cmd == "FETCH" and "BODY.PEEK[]" in a[1]]
    assert baixadas == [u2, u3, u4] and u1 not in baixadas
    recebidas = db.query(EmailMessage).filter_by(direction="in").order_by(EmailMessage.id).all()
    assert recebidas[0].subject == "Re: ação" and recebidas[0].body.split() == ["Quero", "sim"]
    assert recebidas[1].contact_id == pessoa
    assert recebidas[1].thread_key == original
    assert db.query(Notification).filter_by(user_id=ANA, kind="email_reply").count() == 3
    assert _ok(_sincronizar(c, db, conta))["new"] == 0
    assert db.query(EmailMessage).count() == 4

    resposta = _ok(_enviar(c, conta, reply_to=recebidas[1].id, subject="Re: Proposta"), 201)
    assert resposta["to"] == "maria.pessoal@outro.com"
    m = message_from_bytes(servidor.enviados[-1][2], policy=policy.default)
    assert m["In-Reply-To"] == "<m2@x>"
    assert str(m["References"]).split() == [original, "<m2@x>"]


def test_leitura_nao_repete_em_seguida_e_recomeca_se_a_caixa_mudar(como, db, servidor):
    c = como(ANA)
    conta = _conectar(c)["id"]
    _pessoa(db)
    assert _ok(_sincronizar(c, db, conta))["skipped"] is False
    assert _ok(c.post(f"/api/email-box/accounts/{conta}/sync"))["skipped"] is True
    servidor.uidnext, servidor.caixa = 5, {}
    _ok(_sincronizar(c, db, conta))
    assert db.query(EmailAccount.last_uid).scalar() == 4
    servidor.chega({"From": "maria@cliente.com.br", "Message-ID": "<n@x>"})
    assert _ok(_sincronizar(c, db, conta))["new"] == 1


def test_mensagem_torta_nao_trava_a_caixa(como, db, servidor):
    c = como(ANA)
    conta = _conectar(c)["id"]
    _pessoa(db)
    servidor.chega({"From": "", "Date": "ontem"})
    servidor.chega({"From": "maria@cliente.com.br", "Date": "nunca", "Message-ID": "sem sinais",
                    "Subject": "=?xx?q?a?="}, "a\0b", "text/plain; charset=nao-existe")
    ultimo = servidor.chega({"From": "maria@cliente.com.br", "Message-ID": "<ok@x>"})
    assert _ok(_sincronizar(c, db, conta))["new"] == 2
    assert db.query(EmailAccount.last_uid).scalar() == ultimo


def test_tempo_esgotado_continua_de_onde_parou(como, db, servidor, monkeypatch):
    c = como(ANA)
    conta = _conectar(c)["id"]
    _pessoa(db)
    monkeypatch.setattr(caixa, "LOTE", 2)
    for n in range(5):
        servidor.chega({"From": "maria@cliente.com.br", "Message-ID": f"<t{n}@x>"})
    relogio = iter([0, 1, 99] + [99] * 50)
    monkeypatch.setattr(caixa, "time", SimpleNamespace(monotonic=lambda: next(relogio)))
    r = _ok(_sincronizar(c, db, conta))
    assert r["new"] == 1 and r["more"] is True
    monkeypatch.setattr(caixa, "time", SimpleNamespace(monotonic=lambda: 0))
    r = _ok(_sincronizar(c, db, conta))
    assert r["new"] == 4 and r["more"] is False


def test_tarefa_agendada_exige_segredo_e_para_na_senha_errada(como, db, servidor):
    c = como(ANA)
    _conectar(c)
    _pessoa(db)
    url = "/api/internal/email-box/sync"
    assert c.get(url).status_code == 401
    servidor.chega({"From": "maria@cliente.com.br", "Message-ID": "<c@x>"})
    cabecalho = {"Authorization": f"Bearer {SEGREDO}"}
    assert _ok(c.get(url, headers=cabecalho)) == {"ok": True, "accounts": 1, "new": 1, "failed": 0}
    db.query(EmailAccount).update({"last_sync_at": None})
    db.commit()
    servidor.erro_no_imap = caixa.imaplib.IMAP4.error("AUTHENTICATIONFAILED detalhe")
    assert _ok(c.get(url, headers=cabecalho))["failed"] == 1
    conta = db.query(EmailAccount).one()
    db.refresh(conta)
    assert conta.active is False and "detalhe" not in conta.last_error
    assert _ok(c.get(url, headers=cabecalho))["accounts"] == 0


# ── Quem vê ──────────────────────────────────────────────────────────────────
def test_colega_ve_so_o_que_esta_ligado_a_empresa_ou_negocio(como, db, servidor):
    c = como(ANA)
    conta, empresa = _conectar(c)["id"], _empresa(db)
    solta = _pessoa(db)
    ligada = _pessoa(db, email="joao@cliente.com.br", name="João", lead_id=empresa)
    _ok(_enviar(c, conta, contact_id=solta), 201)
    da_empresa = _ok(_enviar(c, conta, contact_id=ligada), 201)["id"]
    _colega(db)
    c = como(BIA)
    assert _ok(c.get(f"/api/email-box/messages?contact_id={solta}"))["total"] == 0
    vista = _ok(c.get(f"/api/email-box/messages?lead_id={empresa}"))["messages"]
    assert [m["id"] for m in vista] == [da_empresa] and vista[0]["mine"] is False
    assert _ok(c.get("/api/email-box/accounts"))["accounts"] == []
    fora = como(CAIO)
    assert fora.get(f"/api/email-box/messages?lead_id={empresa}").status_code == 404
    assert fora.get(f"/api/email-box/messages?contact_id={solta}").status_code == 404
    assert fora.post(f"/api/email-box/messages/{da_empresa}/read").status_code == 404
    assert fora.get("/api/email-box/messages").status_code == 422


# ── Descadastro ──────────────────────────────────────────────────────────────
def test_abrir_o_link_nao_descadastra_e_confirmar_sim(como, db, servidor):
    c = como(ANA)
    conta, pessoa = _conectar(c)["id"], _pessoa(db)
    gemea = _pessoa(db, name="Maria repetida")
    _ok(_enviar(c, conta, contact_id=pessoa), 201)
    url = f"/sair/{_codigo(servidor)}"
    pagina = c.get(url)
    assert pagina.status_code == 200 and "m***@cliente.com.br" in pagina.text
    assert "maria@" not in pagina.text and pagina.headers["cache-control"] == "no-store"
    assert db.query(ContactConsent).count() == 0
    um_clique = c.post(url, data={"List-Unsubscribe": "One-Click"})
    assert um_clique.status_code == 200 and "saiu da lista" in um_clique.text
    assert c.post(url).status_code == 200 and "saiu da lista" in c.get(url).text
    registros = db.query(ContactConsent).all()
    assert {(r.contact_id, r.channel, r.status) for r in registros} == {
        (pessoa, "email", "out"), (gemea, "email", "out")}
    for quem in (pessoa, gemea):
        assert _enviar(c, conta, contact_id=quem).status_code == 422
    assert _ok(c.get(f"/api/email-box/compose?contact_id={pessoa}"))["blocked"]
    assert len(servidor.enviados) == 1


def test_descadastro_vale_mesmo_apagando_a_pessoa_e_so_nesta_organizacao(como, db, servidor):
    c = como(ANA)
    conta, pessoa = _conectar(c)["id"], _pessoa(db)
    _ok(_enviar(c, conta, contact_id=pessoa), 201)
    codigo = _codigo(servidor)
    _ok(c.delete(f"/api/contacts/{pessoa}"), 204)
    assert c.post(f"/sair/{codigo}").status_code == 200
    r = _enviar(c, conta, to="maria@cliente.com.br")
    assert r.status_code == 422 and db.query(Contact).count() == 0
    nova = _pessoa(db)
    assert _enviar(c, conta, contact_id=nova).status_code == 422
    assert optout.is_blocked(db, "email", "maria@cliente.com.br") is False
    outro = como(CAIO)
    do_caio = _conectar(outro, "caio@outra.com.br")["id"]
    _ok(_enviar(outro, do_caio, to="maria@cliente.com.br"), 201)
    db.add(ContactConsent(org_id=db.get(Member, ANA).org_id, contact_id=nova, channel="email",
                          status="in", updated_at=utcnow() + timedelta(seconds=5)))
    db.commit()
    _ok(_enviar(como(ANA), conta, contact_id=nova), 201)


def test_codigo_falso_nao_abre_nada(como, db, servidor):
    c = como(ANA)
    conta, pessoa = _conectar(c)["id"], _pessoa(db)
    _ok(_enviar(c, conta, contact_id=pessoa), 201)
    codigo = _codigo(servidor)
    numero, assinatura = codigo.split("-", 1)
    trocada = assinatura[:-1] + ("A" if assinatura[-1] != "A" else "B")
    for falso in (f"{numero}-{trocada}", f"2-{assinatura}", "x", numero, "1-" + "A" * 22):
        assert c.get(f"/sair/{falso}").status_code == 404
        assert c.post(f"/sair/{falso}").status_code == 404
    assert db.query(ContactConsent).count() == 0


@pytest.mark.parametrize("bloquear", ["opted_out", "global", "empresa"])
def test_outros_bloqueios_tambem_valem(como, db, servidor, bloquear):
    c = como(ANA)
    conta, empresa = _conectar(c)["id"], _empresa(db)
    pessoa = _pessoa(db, lead_id=empresa)
    if bloquear == "opted_out":
        db.get(Contact, pessoa).opted_out_at = utcnow()
    elif bloquear == "global":
        optout.register(db, "email", "maria@cliente.com.br")
    else:
        db.get(Lead, empresa).relationship = "DO_NOT_CONTACT"
    db.commit()
    assert _enviar(c, conta, contact_id=pessoa).status_code == 422
    assert not servidor.enviados and db.query(EmailMessage).count() == 0


def test_lista_de_descadastrados_so_para_admin(como, db, servidor):
    c = como(ANA)
    _ok(c.get("/api/email-box/accounts"))
    org = db.get(Member, ANA).org_id
    pessoa = _pessoa(db)
    _pessoa(db, name="José Alves", email="jose@x.com", opted_out_at=utcnow())
    _pessoa(db, name="Livre", email="livre@x.com")
    db.add(ContactConsent(org_id=org, contact_id=pessoa, channel="email", status="out",
                          source="email_link", updated_at=utcnow() - timedelta(days=1)))
    db.commit()
    lista = _ok(c.get("/api/email-box/opt-outs"))
    assert [(i["name"], i["channel"]) for i in lista["items"]] == [
        ("José Alves", "all"), ("Maria da Silva", "email")]
    assert _ok(c.get("/api/email-box/opt-outs?q=jose"))["total"] == 1
    _colega(db)
    assert como(BIA).get("/api/email-box/opt-outs").status_code == 403
    assert _ok(como(CAIO).get("/api/email-box/opt-outs"))["total"] == 0


def test_recusa_em_um_cadastro_vale_para_o_endereco(como, db, servidor):
    conta = _conectar(como(ANA))["id"]
    livre = _pessoa(db, email="maria@cliente.com.br")
    recusou = _pessoa(db, BIA, email="maria@cliente.com.br", opted_out_at=utcnow())
    assert _enviar(como(ANA), conta, contact_id=livre).status_code == 422
    db.get(Contact, recusou).opted_out_at = None
    db.add(ContactConsent(org_id=db.get(Member, ANA).org_id, contact_id=recusou, channel="email", status="out"))
    db.commit()
    assert _enviar(como(ANA), conta, contact_id=livre).status_code == 422
    assert not servidor.enviados


def test_mesma_chave_para_outra_pessoa_nao_finge_que_enviou(como, db, servidor):
    conta = _conectar(como(ANA))["id"]
    maria, joao = (_pessoa(db, email=f"{n}@cliente.com.br") for n in ("maria", "joao"))
    chave = "a" * 32
    assert _enviar(como(ANA), conta, contact_id=maria, key=chave).status_code == 201
    assert _enviar(como(ANA), conta, contact_id=maria, key=chave).status_code == 201
    assert _enviar(como(ANA), conta, contact_id=joao, key=chave).status_code == 409
    assert len(servidor.enviados) == 1


def test_emoji_partido_nao_trava_a_caixa(como, db, servidor, monkeypatch):
    c = como(ANA)
    conta = _conectar(c)["id"]
    _pessoa(db)
    _sincronizar(c, db, conta)
    servidor.chega({"From": "maria@cliente.com.br", "Message-ID": "<a@x>"},
                   "<p>Fechado &#55357;&#56832; e &#55357; só</p>", "text/html; charset=utf-8")
    servidor.chega({"From": "maria@cliente.com.br", "Message-ID": "<b@x>"}, "Quero comprar")
    _sincronizar(c, db, conta)
    textos = [t for (t,) in db.query(EmailMessage.body).order_by(EmailMessage.id)]
    assert textos == ["Fechado \U0001f600 e \ufffd só", "Quero comprar"]


def test_mensagem_que_o_banco_recusa_nao_segura_as_outras(como, db, servidor, monkeypatch):
    c = como(ANA)
    conta = _conectar(c)["id"]
    _pessoa(db)
    _sincronizar(c, db, conta)
    guardar = caixa._guardar

    def recusa_a_primeira(db, conta, r, *resto):
        if r.message_id == "<a@x>":
            db.execute(text("INSERT INTO tabela_que_nao_existe VALUES (1)"))
        return guardar(db, conta, r, *resto)

    monkeypatch.setattr(caixa, "_guardar", recusa_a_primeira)
    for marca in "ab":
        servidor.chega({"From": "maria@cliente.com.br", "Message-ID": f"<{marca}@x>"}, marca)
    _sincronizar(c, db, conta)
    assert [t for (t,) in db.query(EmailMessage.body)] == ["b"]


# ── A recusa não se perde ────────────────────────────────────────────────────
FONE = "+5541988887777"


@pytest.mark.parametrize("recusa", ["ficha", "canal"])
@pytest.mark.parametrize("lote", [False, True])
def test_excluir_a_pessoa_nao_apaga_a_recusa(como, db, servidor, recusa, lote):
    c = como(ANA)
    conta = _conectar(c)["id"]
    pessoa = _pessoa(db, phone_e164=FONE)
    r = c.post(f"/api/contacts/{pessoa}/opt-out") if recusa == "ficha" else c.put(
        f"/api/privacy/contacts/{pessoa}/consents", json={"consents": [
            {"channel": "email", "status": "out"}, {"channel": "whatsapp", "status": "out"}]})
    assert r.status_code == 200
    r = c.post("/api/contacts/bulk", json={"ids": [pessoa], "action": "delete"}) if lote \
        else c.delete(f"/api/contacts/{pessoa}")
    assert r.status_code in (200, 204) and db.query(Contact).filter_by(id=pessoa).count() == 0
    assert telefone_recusado(db, db.get(Member, ANA).org_id, FONE, True)
    assert _enviar(c, conta, to="maria@cliente.com.br").status_code == 422 and not servidor.enviados


def test_excluir_quem_nao_recusou_nao_bloqueia_ninguem(como, db, servidor):
    c = como(ANA)
    conta = _conectar(c)["id"]
    c.delete(f"/api/contacts/{_pessoa(db, phone_e164=FONE)}")
    assert not telefone_recusado(db, db.get(Member, ANA).org_id, FONE, True)
    assert _enviar(c, conta, to="maria@cliente.com.br").status_code == 201


@pytest.mark.parametrize("digitado", ["(41) 98888-7777", "+55 41 98888-7777"])
def test_telefone_da_remocao_vale_com_e_sem_55(como, db, digitado):
    token = optout.create_request(db, "phone", digitado, "x@y.com")
    optout.confirm_request(db, token)
    db.commit()
    assert optout.is_blocked(db, "phone", FONE) and optout.is_blocked(db, "phone", digitado)
    assert optout.blocked_hashes(db, [("phone", FONE)]) == {optout.hash_value("phone", FONE)}


def test_remocao_antiga_gravada_sem_55_continua_valendo(db):
    db.add(OptOut(kind="phone", confirmed_at=utcnow(),
                  value_hash=hashlib.sha256(b"phone:+41988887777").hexdigest()))
    db.commit()
    assert optout.is_blocked(db, "phone", FONE)
    assert optout.blocked_hashes(db, [("phone", FONE)]) == {optout.hash_value("phone", FONE)}


def test_modelo_respeita_a_recusa_do_canal(como, db):
    c = como(ANA)
    c.get("/api/email-box/accounts")
    pessoa = _pessoa(db, phone_e164=FONE)
    c.put(f"/api/privacy/contacts/{pessoa}/consents",
          json={"consents": [{"channel": "whatsapp", "status": "out"}]})
    assert c.get(f"/api/contacts/{pessoa}").json()["refused"] == ["whatsapp"]
    for canal, bloqueia in (("whatsapp", True), ("email", False)):
        modelo = c.post("/api/message-templates", json={
            "channel": canal, "name": canal, "body": "Oi {{nome}}", "subject": "s"} if canal == "email"
            else {"channel": canal, "name": canal, "body": "Oi {{nome}}"}).json()["id"]
        r = c.post(f"/api/message-templates/{modelo}/render", json={"contact_id": pessoa}).json()
        assert r["blocked"] is bloqueia
        lista = c.get(f"/api/message-templates?channel={canal}&contact_id={pessoa}").json()
        assert lista["blocked"] is bloqueia
