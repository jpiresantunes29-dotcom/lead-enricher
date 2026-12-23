"""LGPD no CRM: configuração, permissão por canal, cópia dos dados e anonimização."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from main import app
from middleware.auth import get_current_user
from models.database import (
    Activity, Base, Booking, BookingPage, Contact, ContactConsent, Conversation, Deal, DealEvent,
    DecisionMaker, EmailMessage, Lead, Member, Org, WaMessage, get_db, utcnow,
)
from routers import lgpd
from services.consentimentos import CANAIS, base_padrao, pode_contatar, telefone_recusado
from services.people import optout

ANA, BIA, CAIO = "ana-111", "bia-222", "caio-333"
EMAIL, FONE = "pessoa@exemplo.com.br", "+5511900000001"

if not any(getattr(r, "path", "").startswith("/api/privacy/") for r in app.routes):
    app.include_router(lgpd.router)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessao = sessionmaker(bind=engine)()
    yield sessao
    sessao.close()


@pytest.fixture
def como(db):
    antes = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = lambda: db
    cliente = TestClient(app)

    def _como(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id}
        return cliente

    _como(ANA).get("/api/pipelines")
    db.add(Member(user_id=BIA, org_id=db.get(Member, ANA).org_id, role="seller"))
    db.commit()
    yield _como
    app.dependency_overrides.clear()
    app.dependency_overrides.update(antes)


def _pessoa(cliente, **campos):
    r = cliente.post("/api/contacts", json={"name": "Pessoa Exemplo", "email": EMAIL,
                                            "phone": FONE, **campos})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _config(**campos):
    return {"default_legal_basis": "consent", "purpose": "Falar de propostas.\nSó isso.",
            "officer_name": "Encarregada", "officer_email": "dados@exemplo.com.br",
            "require_consent": {"email": True}, **campos}


# ── Configuração ─────────────────────────────────────────────────────────────
def test_configuracao_so_admin_grava_e_as_outras_ficam(db, como):
    org = db.get(Org, db.get(Member, ANA).org_id)
    org.settings = {"outra": {"x": 1}}
    db.commit()
    assert como(BIA).put("/api/privacy/settings", json=_config()).status_code == 403
    r = como(ANA).put("/api/privacy/settings", json=_config())
    assert r.status_code == 200, r.text
    lida = como(BIA).get("/api/privacy/settings").json()
    assert lida["purpose"] == "Falar de propostas.\nSó isso." and lida["can_manage"] is False
    assert lida["require_consent"] == {"email": True, "whatsapp": False, "phone": False,
                                       "sms": False}
    db.refresh(org)
    assert org.settings["outra"] == {"x": 1}
    assert base_padrao(db, org.id) == "consent"
    # Outra organização não herda nada.
    assert como(CAIO).get("/api/privacy/settings").json()["purpose"] == ""


@pytest.mark.parametrize("ruim", [
    {"default_legal_basis": "x"}, {"officer_email": "nada"}, {"purpose": "a" * 2001},
    {"purpose": "a\0"}])
def test_configuracao_recusa_valor_invalido(como, ruim):
    assert como(ANA).put("/api/privacy/settings", json=_config(**ruim)).status_code == 422


# ── pode_contatar ────────────────────────────────────────────────────────────
def test_pode_contatar_considera_tudo(db, como):
    contato = db.get(Contact, _pessoa(como(ANA)))
    assert all(pode_contatar(db, contato, c) == (True, "") for c in CANAIS)

    como(ANA).put("/api/privacy/settings", json=_config())
    pode, motivo = pode_contatar(db, contato, "email")
    assert not pode and "aceite" in motivo
    assert pode_contatar(db, contato, "whatsapp")[0]

    def gravar(status, canal="email"):
        r = como(ANA).put(f"/api/privacy/contacts/{contato.id}/consents",
                          json={"consents": [{"channel": canal, "status": status}]})
        assert r.status_code == 200, r.text
    gravar("in")
    assert pode_contatar(db, contato, "email") == (True, "")
    gravar("out", "phone")
    assert not pode_contatar(db, contato, "phone")[0]
    assert pode_contatar(db, contato, "sms")[0]

    contato.opted_out_at = utcnow()
    db.commit()
    assert not any(pode_contatar(db, contato, c)[0] for c in CANAIS)
    with pytest.raises(ValueError):
        pode_contatar(db, contato, "carta")


def test_bloqueio_por_pedido_publico_e_descadastro_do_link(db, como):
    contato = db.get(Contact, _pessoa(como(ANA)))
    optout.register(db, "phone", FONE)
    db.commit()
    assert not pode_contatar(db, contato, "whatsapp")[0]
    assert pode_contatar(db, contato, "email")[0]
    optout.sair_da_organizacao(db, contato.org_id, EMAIL)
    db.commit()
    assert not pode_contatar(db, contato, "email")[0]
    db.add(ContactConsent(org_id=contato.org_id, contact_id=contato.id, channel="email",
                          status="in", updated_at=utcnow() + timedelta(minutes=1)))
    db.commit()
    assert pode_contatar(db, contato, "email")[0]


# ── Permissão por canal ──────────────────────────────────────────────────────
def test_consentimento_guarda_quem_e_de_onde_e_volta_a_regra_geral(db, como):
    i = _pessoa(como(ANA))
    url = f"/api/privacy/contacts/{i}/consents"
    r = como(ANA).put(url, json={"consents": [
        {"channel": "email", "status": "in", "source": "Evento", "note": "Assinou a lista"},
        {"channel": "sms", "status": "out"}]}).json()
    canais = {c["channel"]: c for c in r["channels"]}
    assert (canais["email"]["source"], canais["email"]["note"]) == ("Evento", "Assinou a lista")
    assert canais["email"]["changed_by"] and canais["email"]["updated_at"]
    assert canais["sms"]["allowed"] is False and canais["whatsapp"]["status"] is None
    como(ANA).put(url, json={"consents": [{"channel": "sms", "status": None}]})
    assert db.query(ContactConsent).count() == 1


def test_colega_registra_recusa_mas_nao_aceite(db, como):
    i = _pessoa(como(ANA))
    url = f"/api/privacy/contacts/{i}/consents"
    recusa = {"consents": [{"channel": "email", "status": "out"}]}
    assert como(BIA).put(url, json=recusa).status_code == 200
    for status in ("in", None):
        r = como(BIA).put(url, json={"consents": [{"channel": "email", "status": status}]})
        assert r.status_code == 403
    assert db.query(ContactConsent).one().user_id == BIA


def test_consentimento_recusa_entrada_ruim_e_outra_organizacao(como):
    i = _pessoa(como(ANA))
    url = f"/api/privacy/contacts/{i}/consents"
    for ruim in ([], [{"channel": "carta", "status": "in"}], [{"channel": "sms", "status": "x"}],
                 [{"channel": "sms", "status": "in"}, {"channel": "sms", "status": "out"}],
                 [{"channel": "sms", "status": "in", "note": "a" * 301}]):
        assert como(ANA).put(url, json={"consents": ruim}).status_code == 422, ruim
    ok = {"consents": [{"channel": "sms", "status": "out"}]}
    assert como(CAIO).get(url).status_code == 404
    assert como(CAIO).put(url, json=ok).status_code == 404
    for caminho in ("export", "anonymize"):
        assert como(CAIO).get(f"/api/privacy/contacts/{i}/{caminho}").status_code == 404
        assert como(BIA).get(f"/api/privacy/contacts/{i}/{caminho}").status_code == 403


# ── Pedidos do titular ───────────────────────────────────────────────────────
@pytest.fixture
def cenario(db, como):
    """Uma pessoa com negócio, agendamento, e-mails, conversas e um lugar em quem decide."""
    org_id = db.get(Member, ANA).org_id
    empresa = Lead(user_id=ANA, raw_input_domain="exemplo.com.br", company_name="Exemplo")
    db.add(empresa)
    db.commit()
    i = _pessoa(como(ANA), lead_id=empresa.id, cpf="529.982.247-25", job_title="Diretora")
    negocio = como(ANA).post("/api/deals", json={
        "title": "Plano de Pessoa Exemplo", "value_cents": 5000, "contact_id": i,
        "lead_id": empresa.id}).json()["id"]
    pagina = BookingPage(org_id=org_id, user_id=ANA, slug="ana", title="Ana")
    db.add(pagina)
    db.flush()
    agora = utcnow()

    def email(user_id, texto, n):
        return EmailMessage(org_id=org_id, user_id=user_id, contact_id=i, direction="out",
                            message_id=f"m{n}", from_address="eu@exemplo.com", to_address=EMAIL,
                            subject="Proposta", body=texto)

    def conversa(user_id):
        return Conversation(user_id=user_id, phone_e164=FONE, contact_name="Pessoa Exemplo",
                            last_message_body="oi",
                            messages=[WaMessage(direction="in", body=f"texto de {user_id}")])
    db.add_all([
        Activity(deal_id=negocio, user_id=ANA, type="note",
                 notes="Falar com PESSOA EXEMPLO no (11) 90000-0001 ou pessoa@exemplo.com.br"),
        Booking(org_id=org_id, page_id=pagina.id, user_id=ANA, contact_id=i, name="Pessoa Exemplo",
                email=EMAIL, phone=FONE, starts_at=agora, ends_at=agora + timedelta(hours=1),
                cancel_token="t"),
        email(ANA, "meu texto", 1), email(BIA, "texto da colega", 2),
        conversa(ANA), conversa(BIA),
        DecisionMaker(lead_id=empresa.id, name="Pessoa Exemplo", phone="(11) 90000-0001"),
        DecisionMaker(lead_id=empresa.id, name="Outra Pessoa")])
    db.commit()
    return i, negocio


def test_exporta_o_que_ha_sobre_a_pessoa_sem_abrir_a_caixa_dos_outros(como, cenario):
    r = como(ANA).get(f"/api/privacy/contacts/{cenario[0]}/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    dados = r.json()
    assert dados["pessoa"]["cpf"] == "52998224725" and dados["pessoa"]["empresa"] == "Exemplo"
    assert len(dados["negocios"]) == len(dados["agendamentos"]) == len(dados["quem_decide"]) == 1
    assert len(dados["emails"]) == 2
    assert "meu texto" in r.text and "texto da colega" not in r.text
    assert f"texto de {ANA}" in r.text and f"texto de {BIA}" not in r.text


def test_anonimiza_com_previa_confirmacao_e_mantem_o_negocio(db, como, cenario):
    i, deal_id = cenario
    url = f"/api/privacy/contacts/{i}/anonymize"
    previa = como(ANA).get(url).json()
    assert previa["counts"] == {"deals": 1, "bookings": 1, "form_submissions": 0, "emails": 2,
                                "conversations": 1, "decision_makers": 1}
    assert db.get(Contact, i).email == EMAIL
    assert como(ANA).post(url, json={"confirm": "sim"}).status_code == 422
    assert como(BIA).post(url, json={"confirm": "ANONIMIZAR"}).status_code == 403
    assert como(ANA).post(url, json={"confirm": "ANONIMIZAR"}).status_code == 200
    db.expire_all()

    pessoa, negocio = db.get(Contact, i), db.get(Deal, deal_id)
    assert (pessoa.name, pessoa.email, pessoa.phone_e164, pessoa.cpf, pessoa.job_title,
            pessoa.lead_id) == ("Pessoa anonimizada", None, None, None, None, None)
    assert pessoa.opted_out_at
    assert (negocio.contact_id, negocio.value_cents, negocio.status) == (i, 5000, "open")
    assert negocio.title == "Plano de [dado retirado]"
    nota = db.query(Activity).filter(Activity.deal_id == deal_id).one().notes
    assert nota == "Falar com [dado retirado] no [dado retirado] ou [dado retirado]"
    assert db.query(DealEvent).filter(DealEvent.deal_id == deal_id).count() == 1
    agendamento = db.query(Booking).one()
    assert (agendamento.email, agendamento.phone) == ("", None)
    assert all(m.body is None and m.to_address == "" and m.from_address == "eu@exemplo.com"
               for m in db.query(EmailMessage))
    por_dono = {c.user_id: c for c in db.query(Conversation)}
    assert por_dono[ANA].phone_e164 != FONE and por_dono[ANA].messages[0].body is None
    assert por_dono[BIA].phone_e164 == FONE and por_dono[BIA].messages[0].body
    assert [p.name for p in db.query(DecisionMaker)] == ["Outra Pessoa"]
    assert como(ANA).post(url, json={"confirm": "ANONIMIZAR"}).status_code == 409
    # Cadastrada de novo, continua sem receber e-mail.
    nova = db.get(Contact, _pessoa(como(ANA)))
    assert not pode_contatar(db, nova, "email")[0]


def test_anonimizar_nao_apaga_a_recusa_do_telefone(db, como):
    org = db.get(Member, ANA).org_id
    i = _pessoa(como(ANA))
    assert not telefone_recusado(db, org, FONE, respondendo=True)
    r = como(ANA).post(f"/api/privacy/contacts/{i}/anonymize", json={"confirm": "ANONIMIZAR"})
    assert r.status_code == 200, r.text
    assert telefone_recusado(db, org, FONE, respondendo=True)
    assert not telefone_recusado(db, "outra-org", FONE, respondendo=True)
    # Cadastrada de novo, só um aceite registrado depois libera o contato.
    nova = db.get(Contact, _pessoa(como(ANA)))
    assert not pode_contatar(db, nova, "whatsapp")[0]
    db.add(ContactConsent(org_id=org, contact_id=nova.id, channel="whatsapp", status="in",
                          updated_at=utcnow() + timedelta(seconds=5)))
    db.commit()
    assert pode_contatar(db, nova, "whatsapp")[0]
