"""Recursos do servidor só para o dono, limite por usuário e RLS em toda tabela."""
import re
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jose import jwk, jwt
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from main import app
from middleware import auth as auth_mod
from middleware.auth import get_current_user, rate_limit_key
from middleware.limites import limiter
from models.database import Base, Lead, get_db
from services import preflight
from services.wa import credenciais

DONO = "test-user-123"
OUTRO = "outro-user-999"


@pytest.fixture
def sessao():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    yield db
    db.close()


@pytest.fixture
def entrar(sessao):
    """Cliente HTTP autenticado como o usuário pedido."""
    antes = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = lambda: sessao

    def _entrar(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return TestClient(app)

    yield _entrar
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


@pytest.fixture
def numero_do_servidor(monkeypatch):
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "do-servidor")
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "token-do-servidor")


# ── Recursos do servidor ─────────────────────────────────────────────────────
def test_numero_do_servidor_so_atende_o_dono(sessao, numero_do_servidor):
    assert credenciais.do_usuario(sessao, DONO).phone_number_id == "do-servidor"

    do_outro = credenciais.do_usuario(sessao, OUTRO)
    assert not do_outro.configurado
    assert do_outro.access_token == ""


def test_sem_dono_definido_ninguem_usa_o_numero(sessao, numero_do_servidor, monkeypatch):
    monkeypatch.delenv("SERVER_OWNER_USER_ID")
    assert not credenciais.do_usuario(sessao, DONO).configurado
    assert not credenciais.do_usuario(sessao, "").configurado


def test_mensagem_no_numero_do_servidor_e_do_dono(sessao, numero_do_servidor):
    assert credenciais.por_phone_number_id(sessao, "do-servidor")[0] == DONO
    assert credenciais.por_phone_number_id(sessao, "desconhecido")[0] is None


def test_outra_conta_nao_inicia_conversa_pelo_servidor(entrar, sessao, numero_do_servidor,
                                                       monkeypatch):
    monkeypatch.setenv("WHATSAPP_TEMPLATE_NAME", "primeiro_contato")
    lead = Lead(user_id=OUTRO, raw_input_domain="acme.com.br", domain="acme.com.br",
                company_name="Acme", status="enriched", phone="+5511988887777",
                relationship="LEAD")
    sessao.add(lead)
    sessao.commit()
    assert entrar(OUTRO).post("/api/wa/start", json={"lead_id": lead.id}).status_code == 503


def test_webhook_de_crm_do_servidor_so_atende_o_dono(entrar, monkeypatch):
    monkeypatch.setenv("CRM_WEBHOOK_URL", "https://hooks.example.com/in")
    assert entrar(DONO).get("/api/integrations/status").json()["crm_webhook"] is True
    outro = entrar(OUTRO)
    assert outro.get("/api/integrations/status").json()["crm_webhook"] is False
    assert outro.post("/api/leads/1/push").status_code == 503


def test_conferencia_avisa_quando_falta_o_dono(sessao, numero_do_servidor, monkeypatch):
    titulo = "SERVER_OWNER_USER_ID ausente"
    assert titulo not in [a.titulo for a in preflight.verificar(db=sessao).achados]
    monkeypatch.delenv("SERVER_OWNER_USER_ID")
    assert titulo in [a.titulo for a in preflight.verificar(db=sessao).achados]


# ── Limite de requisições ────────────────────────────────────────────────────
@pytest.fixture
def token_es256(monkeypatch):
    """Token assinado como o Supabase assina hoje: ES256 com chave publicada."""
    privada = ec.generate_private_key(ec.SECP256R1())
    pem = privada.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    publica = privada.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    chave = {**jwk.construct(publica, "ES256").to_dict(), "kid": "k1"}
    monkeypatch.setitem(auth_mod._jwks_cache, "chaves", [chave])

    def _token(sub, kid="k1", validade=3600):
        return jwt.encode({"sub": sub, "exp": int(time.time()) + validade}, pem,
                          algorithm="ES256", headers={"kid": kid})
    return _token


def _pedido(token=None, **cabecalhos):
    headers = [(k.replace("_", "-").encode(), v.encode()) for k, v in cabecalhos.items()]
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers,
                    "client": ("10.0.0.1", 1)})


def test_limite_conta_por_usuario_no_token_es256(token_es256):
    assert rate_limit_key(_pedido(token_es256("ana"))) == "user:ana"
    assert rate_limit_key(_pedido(token_es256("bia"))) == "user:bia"


def test_token_invalido_conta_por_ip_e_nao_vai_a_rede(token_es256, monkeypatch):
    def _rede(*_a, **_k):
        raise AssertionError("o limite não pode buscar chave na rede")
    monkeypatch.setattr(auth_mod.requests, "get", _rede)
    monkeypatch.setattr(auth_mod, "_jwks", _rede)
    for token in ("lixo", token_es256("ana", kid="outra"), token_es256("ana", validade=-60)):
        assert rate_limit_key(_pedido(token)) == "10.0.0.1"


def test_ip_real_so_vale_atras_da_vercel(monkeypatch):
    monkeypatch.delenv("VERCEL", raising=False)
    assert rate_limit_key(_pedido(x_real_ip="203.0.113.7")) == "10.0.0.1"
    monkeypatch.setenv("VERCEL", "1")
    assert rate_limit_key(_pedido(x_real_ip="203.0.113.7")) == "203.0.113.7"


@pytest.fixture
def limite_ligado(monkeypatch):
    limiter.reset()
    monkeypatch.setattr(limiter, "enabled", True)
    yield
    limiter.reset()


def _codigos(cliente, caminho, vezes, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return [cliente.get(caminho, headers=headers).status_code for _ in range(vezes)]


def test_limite_padrao_vale_e_e_separado_por_usuario(entrar, limite_ligado, token_es256):
    cliente = entrar(DONO)
    ana = _codigos(cliente, "/api/integrations/status", 61, token_es256("ana"))
    assert ana == [200] * 60 + [429]
    assert _codigos(cliente, "/api/integrations/status", 1, token_es256("bia")) == [200]


def test_trocar_o_id_do_endereco_nao_contorna_o_limite(entrar, limite_ligado, token_es256):
    cliente = entrar(DONO)
    token = token_es256("ana")
    codigos = [_codigos(cliente, f"/api/leads/{n}", 1, token)[0] for n in range(241)]
    assert 429 not in codigos[:240]
    assert codigos[240] == 429


def test_paginas_e_chamadas_de_maquina_ficam_fora(entrar, limite_ligado):
    cliente = entrar(DONO)
    for caminho in ("/health", "/api/wa/webhook", "/api/internal/jobs/run"):
        assert 429 not in _codigos(cliente, caminho, 65), caminho


# ── RLS ──────────────────────────────────────────────────────────────────────
def test_toda_tabela_tem_rls_em_alguma_migracao():
    """Tabela sem RLS fica legível pela API pública do Supabase."""
    pasta = Path(__file__).parent.parent / "alembic" / "versions"
    texto = "\n".join(
        t for t in (f.read_text(encoding="utf-8") for f in pasta.glob("*.py"))
        if "ENABLE ROW LEVEL SECURITY" in t
    )
    listas = " ".join(re.findall(r"TABELAS = \[(.*?)\]", texto, re.S))
    cobertas = set(re.findall(r'"(\w+)"', listas))
    cobertas |= set(re.findall(r"public\.(\w+) ENABLE", texto))
    assert set(Base.metadata.tables) <= cobertas
