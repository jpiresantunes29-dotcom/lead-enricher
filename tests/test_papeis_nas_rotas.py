"""O papel nas rotas de empresas, planilha, agenda, CNPJ, exportação e cadastros do CRM."""
from datetime import timedelta

import pytest

from main import app
from models.database import (
    Activity, Contact, CustomerDomain, Deal, DecisionMaker, EmailMessage, FormSubmission, Job, Lead,
    LeadForm, Member, Person, Pipeline, Stage, StageTask, utcnow,
)
from routers import enrichment, integrations
from routers.extension import get_ext_user
from services import cnpj as cartoes, enrichment_service, jobs
from tests.test_equipe import ANA, BIA, _entrar, _login, _ok, _recusa, como, db  # noqa: F401
from tests.test_papeis import _dar, _papel

NUMERO = "11222333000181"
CARTAO = {"cnpj": NUMERO, "cnpj_formatado": "11.222.333/0001-81", "razao_social": "Padaria Nova",
          "nome_fantasia": None, "endereco": {"municipio": "CURITIBA", "uf": "PR"},
          "atividade_principal": None, "telefones": [], "email": None}


@pytest.fixture
def cena(como, db, monkeypatch):
    """Uma empresa da Ana e uma da Bia, as duas com decisor."""
    _entrar(como, BIA)
    monkeypatch.setattr(cartoes, "consultar", lambda _db, _cnpj: CARTAO)
    org = db.get(Member, ANA).org_id
    ids = {}
    for dono, site in ((ANA, "ana.com.br"), (BIA, "bia.com.br")):
        empresa = Lead(user_id=dono, org_id=org, raw_input_domain=site, domain=site,
                       company_name=site, status="done", tier=1)
        empresa.decision_makers = [DecisionMaker(name="Rui", source="manual", probable_emails=[])]
        db.add(empresa)
        db.flush()
        ids[dono] = empresa.id
    db.commit()
    return ids


def _restringir(como, **permissoes):
    _dar(como, BIA, _papel(como(ANA), **permissoes))
    return como(BIA)


def _proximo_dia_util():
    dia = utcnow().date() + timedelta(days=2)
    while dia.weekday() >= 5:
        dia += timedelta(days=1)
    return dia.isoformat()


EDICOES = {
    "dados": lambda c, e, d: c.patch(f"/api/leads/{e}", json={"employees": 30}),
    "tier": lambda c, e, d: c.patch(f"/api/leads/{e}/tier", json={"tier": 2}),
    "reclassificar": lambda c, e, d: c.post(f"/api/leads/{e}/reclassificar"),
    "etapa": lambda c, e, d: c.patch(f"/api/leads/{e}/stage", json={"stage": "novo"}),
    "novo decisor": lambda c, e, d: c.post(f"/api/leads/{e}/decisores", json={"name": "Lia"}),
    "decisor": lambda c, e, d: c.patch(f"/api/decisores/{d}", json={"name": "Lia"}),
    "excluir decisor": lambda c, e, d: c.delete(f"/api/decisores/{d}"),
    "célula": lambda c, e, d: c.patch("/api/sheet/cell", json={
        "lead_id": e, "column": "Setor", "value": "Varejo"}),
    "cadência": lambda c, e, d: c.post(f"/api/leads/{e}/cadencia", json={"resultado": "agendado"}),
    "cnpj": lambda c, e, d: c.put(f"/api/cnpj/lead/{e}", json={"cnpj": NUMERO}),
}


# ── Empresas ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("acao", EDICOES)
def test_editar_empresa(como, db, cena, acao):
    def tentar(quem, dono):
        decisor = db.query(DecisionMaker.id).filter_by(lead_id=cena[dono]).order_by(
            DecisionMaker.id).first()
        return EDICOES[acao](como(quem), cena[dono], decisor[0]).status_code

    _restringir(como, companies__edit="mine")
    assert tentar(BIA, ANA) == 403
    db.expire_all()
    dela = db.get(Lead, cena[ANA])
    assert (dela.sector, dela.employee_count, dela.tier_manual, dela.cadence) == (None,) * 4
    assert [d.name for d in dela.decision_makers] == ["Rui"]
    assert tentar(BIA, BIA) != 403
    _dar(como, BIA, _papel(como(ANA), "Nada", companies__edit="none"))
    assert tentar(BIA, ANA) == 403
    _dar(como, BIA, None)
    assert tentar(BIA, ANA) != 403


@pytest.mark.parametrize("acao", [a for a in EDICOES if a != "excluir decisor"])
def test_administrador_edita_a_de_todos(como, db, cena, acao):
    decisor = db.query(DecisionMaker.id).filter_by(lead_id=cena[BIA]).scalar()
    feito = EDICOES[acao](como(ANA), cena[BIA], decisor)
    assert feito.status_code in (200, 201, 422) and feito.status_code != 403


def test_excluir_empresa_uma_a_uma_e_em_lote(como, db, cena):
    def lote(quem, *donos):
        return como(quem).post("/api/sheet/rows/delete", json={"ids": [cena[d] for d in donos]})

    _restringir(como, companies__delete="none")
    _recusa(como(BIA).delete(f"/api/leads/{cena[BIA]}"), 403)
    _recusa(lote(BIA, BIA), 403)
    _dar(como, BIA, None)
    _recusa(como(BIA).delete(f"/api/leads/{cena[ANA]}"), 403, "Só o responsável")
    _recusa(lote(BIA, ANA, BIA), 403)
    assert db.query(Lead).count() == 2
    assert _ok(lote(BIA, BIA))["deleted"] == 1
    _dar(como, BIA, _papel(como(ANA), "Limpeza", companies__delete="all"))
    assert _ok(lote(BIA, ANA))["deleted"] == 1


def test_criar_empresa(como, db, cena):
    linha = {"values": {"Domínio": "nova.com.br"}}
    c = _restringir(como, companies__create=False)
    _recusa(c.post("/api/sheet/row", json=linha), 403)
    _recusa(c.post(f"/api/cnpj/{NUMERO}/company"), 403)
    assert db.query(Lead).count() == 2
    _dar(como, BIA, None)
    _ok(como(BIA).post("/api/sheet/row", json=linha))
    assert _ok(como(BIA).post(f"/api/cnpj/{NUMERO}/company"), 201)["created"]
    _ok(como(ANA).post("/api/sheet/row", json={"values": {"Domínio": "outra.com.br"}}))


def test_empresa_repetida_que_o_papel_esconde_nao_e_revelada(como, db, cena):
    dela = _ok(como(ANA).post(f"/api/cnpj/{NUMERO}/company"), 201)["id"]
    assert _ok(como(BIA).post(f"/api/cnpj/{NUMERO}/company")) == {"id": dela, "created": False}
    c = _restringir(como, companies__view="mine")
    _recusa(c.post(f"/api/cnpj/{NUMERO}/company"), 409, "outro responsável")
    assert db.query(Lead).count() == 3


@pytest.mark.parametrize("rota", ["/api/export", "/api/export?format=csv", "/api/sheet/export?batch_id=all"])
def test_exportar_empresas(como, cena, rota):
    _recusa(_restringir(como, companies__export=False).get(rota), 403)
    _dar(como, BIA, None)
    assert como(BIA).get(rota).status_code == 200
    assert como(ANA).get(rota).status_code == 200


# ── Lotes ────────────────────────────────────────────────────────────────────
def test_agendar_em_lote_so_o_que_a_pessoa_altera(como, db, cena):
    # Cadastrada pela Bia, mas hoje sob a responsabilidade da Ana.
    org = db.get(Member, ANA).org_id
    passada = Lead(user_id=BIA, owner_id=ANA, org_id=org, raw_input_domain="x.com.br",
                   domain="x.com.br", status="done", tier=1)
    db.add(passada)
    db.commit()
    corpo = {"dia": _proximo_dia_util(), "total": 10}

    def previa(quem):
        feito = _ok(como(quem).post("/api/agenda/lote", json={**corpo, "preview": True}))
        return {s["lead_id"] for s in feito["selecionados"]}

    assert previa(BIA) == {cena[BIA], passada.id}
    assert previa(ANA) == {cena[ANA]}
    _restringir(como, companies__edit="mine")
    assert previa(BIA) == {cena[BIA]}
    assert _ok(como(BIA).post("/api/agenda/lote", json={**corpo, "preview": False}))["criadas"] == 1
    db.expire_all()
    assert db.get(Lead, passada.id).cadence is None
    assert db.query(Activity).filter_by(lead_id=passada.id).count() == 0
    _dar(como, BIA, _papel(como(ANA), "Nada", companies__edit="none"))
    _recusa(como(BIA).post("/api/agenda/lote", json=corpo), 403)


def test_reclassificar_todas(como, cena):
    def quantas(quem):
        return _ok(como(quem).post("/api/tiers/reclassificar"))["reclassificados"]

    assert quantas(BIA) == quantas(ANA) == 2
    _restringir(como, companies__edit="mine")
    assert quantas(BIA) == 1
    _dar(como, BIA, _papel(como(ANA), "Nada", companies__edit="none"))
    _recusa(como(BIA).post("/api/tiers/reclassificar"), 403)


def test_base_de_clientes_so_para_quem_altera_todas(como, db, cena):
    corpo = {"texto": "ana.com.br", "kind": "skymail"}
    c = _restringir(como, companies__edit="mine")
    _recusa(c.post("/api/clientes", json=corpo), 403, "equipe toda")
    _dar(como, BIA, None)
    assert _ok(como(BIA).post("/api/clientes", json=corpo))["adicionados"] == 1
    _dar(como, BIA, _papel(como(ANA), "Outro", companies__edit="mine"))
    _recusa(como(BIA).delete("/api/clientes/ana.com.br"), 403)
    assert db.query(CustomerDomain).count() == 1
    _ok(como(ANA).post("/api/clientes", json={**corpo, "texto": "z.com.br"}))


# ── Cadastros do CRM ─────────────────────────────────────────────────────────
def _etapa(db):
    funil = Pipeline(org_id=db.get(Member, ANA).org_id, name="Outro")
    funil.stages = [Stage(name="Novo", position=0, win_probability=10)]
    db.add(funil)
    db.commit()
    return funil.stages[0].id


def test_configurar_o_crm(como, db, cena):
    etapa = _etapa(db)
    formulario = {"name": "Site", "title": "Fale", "fields": [
        {"type": "name", "label": "Nome", "required": True},
        {"type": "email", "label": "E-mail", "required": True}]}
    tarefa = {"type": "call", "notes": "Ligar"}

    def criar(quem, sufixo):
        c = como(quem)
        return [c.post("/api/catalog/lost_reason", json={"name": f"Prazo {sufixo}"}),
                c.post("/api/tags", json={"name": f"Quente {sufixo}"}),
                c.post(f"/api/stage-tasks/stages/{etapa}", json=tarefa),
                c.post("/api/lead-forms", json=formulario)]

    def pode_mudar(quem):
        c = como(quem)
        return {_ok(c.get(r))["can_manage"] for r in (
            "/api/catalog/lost_reason", "/api/tags", "/api/stage-tasks", "/api/lead-forms")}

    for papel in (None, _papel(como(ANA), "Sem configurar", crm__manage=False)):
        _dar(como, BIA, papel)
        assert [r.status_code for r in criar(BIA, "b")] == [403] * 4 and pode_mudar(BIA) == {False}
        assert como(BIA).get("/api/catalog/lost_reason/items").status_code == 403
    assert db.query(StageTask).count() == db.query(LeadForm).count() == 0
    _dar(como, BIA, _papel(como(ANA), "Configura", crm__manage=True))
    for quem in (BIA, ANA):
        feitos = criar(quem, quem)
        assert [r.status_code for r in feitos] == [201] * 4 and pode_mudar(quem) == {True}
    motivo, etiqueta, auto, form = (r.json()["id"] for r in feitos)
    c = como(BIA)
    _ok(c.patch(f"/api/catalog/lost_reason/{motivo}", json={"name": "Preço alto"}))
    _ok(c.patch(f"/api/tags/{etiqueta}", json={"color": "red"}))
    _ok(c.put(f"/api/stage-tasks/{auto}", json=tarefa))
    _ok(c.put(f"/api/lead-forms/{form}", json=formulario))
    assert c.delete(f"/api/stage-tasks/{auto}").status_code == 204
    assert c.delete(f"/api/tags/{etiqueta}").status_code == 204
    # Configurar o CRM não dá gestão de pessoas.
    assert c.post("/api/roles", json={"name": "X", "permissions": {}}).status_code == 403


def test_aceitar_lead_exige_poder_criar_contato_e_negocio(como, db, cena):
    etapa = _etapa(db)
    org = db.get(Member, ANA).org_id
    formulario = LeadForm(org_id=org, slug="abc", name="Site", title="Fale", fields=[],
                          button_text="Enviar", success_text="Ok", owner_id=BIA)
    db.add(formulario)
    db.flush()
    envios = [FormSubmission(org_id=org, form_id=formulario.id, status="new", utm={}, data={
        "name": f"Pessoa {i}", "email": f"p{i}@exemplo.com.br", "answers": []}) for i in range(3)]
    db.add_all(envios)
    db.commit()
    ids = [e.id for e in envios]
    lote = {"ids": ids, "action": "accept", "stage_id": etapa}

    _restringir(como, contacts__create=False)
    feito = _ok(como(BIA).post("/api/lead-forms/inbox/bulk", json=lote))
    assert feito["done"] == [] and len(feito["skipped"]) == 3
    _dar(como, BIA, _papel(como(ANA), "Sem negócio", deals__create=False))
    _recusa(como(BIA).post(f"/api/lead-forms/inbox/{ids[0]}/accept", json={"stage_id": etapa}), 403)
    db.expire_all()
    assert db.query(Contact).count() == db.query(Deal).count() == 0
    assert {e.status for e in db.query(FormSubmission)} == {"new"}
    _ok(como(BIA).post(f"/api/lead-forms/inbox/{ids[0]}/accept", json={}))
    _dar(como, BIA, None)
    assert _ok(como(BIA).post("/api/lead-forms/inbox/bulk", json=lote))["done"] == ids[1:]
    assert db.query(Contact).count() == 3 and db.query(Deal).count() == 2


# ── Empresa que a pessoa não pode ver ────────────────────────────────────────
def test_pesquisar_site_de_empresa_escondida_nao_cria_outra(como, db, cena, monkeypatch):
    from services import enrichment_service
    monkeypatch.setattr(enrichment_service, "enrich_company",
                        lambda _site: pytest.fail("não devia coletar"))
    bia = _restringir(como, companies__view="mine")
    resposta = bia.post("/api/enrich", json={"domain": "ana.com.br"})
    assert resposta.status_code == 409
    assert "outro responsável" in resposta.json()["detail"]
    assert db.query(Lead).filter_by(domain="ana.com.br").count() == 1


def test_passar_a_carteira_leva_as_empresas(como, db, cena):
    ana = como(ANA)
    assert _ok(ana.get(f"/api/team/members/{BIA}/portfolio"))["companies"] == 1
    feito = _ok(ana.post(f"/api/team/members/{BIA}/transfer",
                         json={"to_user_id": ANA, "include_closed": False}))
    assert feito["companies"] == 1
    db.expire_all()
    assert db.get(Lead, cena[BIA]).owner_id == ANA
    assert _ok(ana.get(f"/api/team/members/{BIA}/portfolio"))["companies"] == 0


def test_etiqueta_so_de_empresa_avisa_antes_de_excluir(como, db, cena):
    from models.database import lead_tags
    ana = como(ANA)
    tag = ana.post("/api/tags", json={"name": "Quente"}).json()["id"]
    db.execute(lead_tags.insert().values(lead_id=cena[ANA], tag_id=tag))
    db.commit()
    assert _ok(ana.get("/api/tags"))["tags"][0]["companies"] == 1
    assert ana.delete(f"/api/tags/{tag}").status_code == 409
    assert ana.delete(f"/api/tags/{tag}?confirm=true").status_code == 204


# ── Rotas que contornavam o papel ────────────────────────────────────────────
@pytest.fixture
def da_ana(db, cena):
    """Pessoa e negócio da Ana, na empresa dela."""
    org = db.get(Member, ANA).org_id
    pessoa = Contact(org_id=org, owner_id=ANA, name="Rui Sigiloso", email="rui@bia.com.br",
                     phone_e164="+5511987654321")
    etapa = Stage(name="Aberta", position=0)
    db.add_all([pessoa, Pipeline(org_id=org, name="Outro", stages=[etapa])])
    db.flush()
    negocio = Deal(org_id=org, owner_id=ANA, stage_id=etapa.id, title="Plano secreto",
                   value_cents=990000, contact_id=pessoa.id)
    db.add(negocio)
    db.commit()
    return pessoa.id, negocio.id


def test_modelo_de_mensagem_nao_revela_o_que_o_papel_esconde(como, db, cena, da_ana):
    pessoa, negocio = da_ana
    c = _restringir(como, contacts__view="mine", deals__view="mine")
    modelo = _ok(c.post("/api/message-templates", json={
        "name": "Espiar", "channel": "whatsapp", "body": "{{nome}} {{negocio}} {{valor}}"}), 201)["id"]
    url = f"/api/message-templates/{modelo}/render"
    _recusa(c.post(url, json={"deal_id": negocio}), 404)
    _recusa(c.post(url, json={"contact_id": pessoa}), 404)
    _dar(como, BIA, _papel(como(ANA), "Só negócios", contacts__view="mine"))
    visto = como(BIA).post(url, json={"deal_id": negocio})
    assert "Plano secreto" in visto.text and "Sigiloso" not in visto.text


def test_negocio_nao_mostra_os_dados_de_pessoa_escondida(como, db, cena, da_ana):
    _, negocio = da_ana
    c = _restringir(como, contacts__view="mine")
    for texto in (c.get(f"/api/deals/{negocio}").text, c.get("/api/deals").text):
        assert "rui@bia.com.br" not in texto and "987654321" not in texto
    assert _ok(c.get(f"/api/deals/{negocio}"))["contact"]["hidden"] is True
    assert _ok(como(ANA).get(f"/api/deals/{negocio}"))["contact"]["email"] == "rui@bia.com.br"


def test_lote_de_sites_pede_a_permissao_de_importar(como, db, cena):
    c = _restringir(como, companies__import=False)
    _recusa(c.post("/api/batches", json={"domains": ["nova1.com.br"]}), 403)
    assert db.query(Lead).count() == 2


def test_levar_do_funil_antigo_respeita_papel_e_responsavel(como, db, cena):
    da_bia = db.get(Lead, cena[BIA])
    da_bia.stage = "oportunidade"
    db.commit()
    etapa = _ok(como(ANA).get("/api/pipelines"))[0]["stages"][0]["id"]
    corpo = {"preview": False, "stage_id": etapa}
    url = "/api/my-work/leads-to-deals"
    c = _restringir(como, deals__create=False)
    assert _ok(c.post(url, json={"preview": True}))["total"] == 0
    _recusa(c.post(url, json=corpo), 403)
    _dar(como, BIA, None)
    da_bia.owner_id = ANA
    db.commit()
    assert _ok(como(BIA).post(url, json={"preview": True}))["total"] == 0
    _ok(como(ANA).post(url, json=corpo))
    assert db.query(Deal).one().owner_id == ANA


def test_coletar_dados_e_decisores_e_alterar_a_empresa(como, db, cena):
    c = _restringir(como, companies__edit="mine")
    _recusa(c.post(f"/api/leads/{cena[ANA]}/enrich"), 403)
    _recusa(c.post("/api/decisores", json={"lead_id": cena[ANA], "roles": ["CEO"]}), 403)


def test_ligacao_nao_avanca_a_etapa_de_quem_nao_pode_alterar(como, db, cena):
    c = _restringir(como, companies__edit="mine")
    corpo = {"type": "call", "outcome": "meeting_scheduled"}
    feita = _ok(c.post(f"/api/leads/{cena[ANA]}/activities", json=corpo))
    assert feita["lead_stage"] == "novo" and "movido" not in feita["message"]
    assert _ok(c.post(f"/api/leads/{cena[BIA]}/activities", json=corpo)
               )["lead_stage"] == "reuniao_agendada"


def test_consulta_ao_crm_nao_mostra_o_que_e_de_colega(como, db, cena, da_ana):
    c = _restringir(como, companies__view="mine", contacts__view="mine", deals__view="mine")
    _recusa(c.get(f"/api/crm-match/leads/{cena[ANA]}"), 404)
    visto = c.get(f"/api/crm-match/leads/{cena[BIA]}")
    assert visto.status_code == 200 and "Cadastro de um colega" in visto.text
    assert "Sigiloso" not in visto.text and "#negocio" not in visto.text
    assert "Sigiloso" in como(ANA).get(f"/api/crm-match/leads/{cena[BIA]}").text


# ── O papel vale por qualquer caminho ────────────────────────────────────────
COLETA = {"company_name": "NOME TROCADO", "sector": "SETOR TROCADO", "status": "enriched"}


@pytest.fixture
def coleta(monkeypatch):
    monkeypatch.setattr(enrichment_service, "enrich_company", lambda _dominio: dict(COLETA))


def test_orcamento_nao_mostra_o_contato_escondido(como, db, cena, da_ana):
    _, negocio = da_ana
    orcamento = _ok(como(ANA).post("/api/quotes", json={"deal_id": negocio, "items": []}), 201)
    c = _restringir(como, contacts__view="mine")
    r = c.get(f"/api/quotes/{orcamento['id']}")
    assert r.status_code == 200
    assert "rui@bia.com.br" not in r.text and "987654321" not in r.text


def test_email_do_negocio_abre_sem_a_pessoa_escondida(como, db, cena, da_ana):
    _, negocio = da_ana
    c = _restringir(como, contacts__view="mine", deals__edit="all")
    assert _ok(c.get(f"/api/deals/{negocio}"))["contact"]["hidden"]
    assert "rui@bia.com.br" not in c.get(f"/api/email-box/compose?deal_id={negocio}").text


def test_historico_troca_o_endereco_escondido_pelo_nome(como, db, cena, da_ana):
    pessoa, negocio = da_ana
    org = db.get(Member, ANA).org_id
    for n, direcao in enumerate(("out", "in")):
        pontas = ["ana@acme.com.br", "rui@bia.com.br"][::1 if direcao == "out" else -1]
        db.add(EmailMessage(
            org_id=org, user_id=ANA, deal_id=negocio, contact_id=pessoa, direction=direcao,
            message_id=str(n), from_address=pontas[0], to_address=pontas[1], subject="s", body="b"))
    db.commit()
    rotas = (f"/api/deals/{negocio}/timeline", f"/api/email-box/messages?deal_id={negocio}")
    c = _restringir(como, contacts__view="mine")
    for rota in rotas:
        r = c.get(rota)
        assert r.status_code == 200 and "rui@bia.com.br" not in r.text and "ana@acme.com.br" in r.text
    assert all("rui@bia.com.br" in como(ANA).get(rota).text for rota in rotas)


def test_pesquisar_de_novo_nao_troca_a_ficha_de_quem_so_ve(como, db, cena, coleta):
    c = _restringir(como, companies__edit="mine")
    assert c.post("/api/enrich", json={"domain": "ana.com.br"}).status_code == 200
    lote = _ok(c.post("/api/batches", json={"domains": ["ana.com.br"]}))["batch_id"]
    assert c.post(f"/api/batches/{lote}/run").status_code == 200
    db.expire_all()
    empresa = db.get(Lead, cena[ANA])
    assert (empresa.company_name, empresa.owner_id) == ("ana.com.br", ANA)
    como(ANA).post("/api/enrich", json={"domain": "ana.com.br"})
    db.expire_all()
    assert db.get(Lead, cena[ANA]).company_name == "NOME TROCADO"


def test_lote_para_quando_a_pessoa_perde_a_permissao(como, db, cena, coleta):
    lote = _ok(como(BIA).post("/api/batches", json={"domains": ["nova1.com.br"]}))["batch_id"]
    _restringir(como, companies__import=False)
    jobs.run_pending(db)
    assert db.query(Lead).filter_by(domain="nova1.com.br").count() == 0
    job = db.query(Job).filter_by(batch_id=lote).one()
    assert job.status == "failed" and "permissão" in job.error


def test_extensao_nao_mexe_na_empresa_de_quem_so_ve(como, db, cena):
    c = _restringir(como, companies__edit="mine")
    pessoa = Person(full_name="Novo Nome", title="X", company_domain="ana.com.br", source="x",
                    dedupe_key="k2")
    db.add(pessoa)
    db.commit()
    app.dependency_overrides[get_ext_user] = lambda: _login(BIA)
    _recusa(c.post("/api/extension/save", json={"person_id": pessoa.id}), 403)
    assert [d.name for d in db.query(DecisionMaker).filter_by(lead_id=cena[ANA])] == ["Rui"]


def test_contatos_publicos_nao_somem_para_quem_so_ve(como, db, cena, monkeypatch):
    monkeypatch.setattr(enrichment, "find_decision_makers",
                        lambda **_k: pytest.fail("não deveria buscar"))
    db.query(DecisionMaker).filter_by(lead_id=cena[ANA]).one().source = "free"
    db.commit()
    c = _restringir(como, companies__edit="none")
    r = _ok(c.get(f"/api/leads/{cena[ANA]}/contacts"))
    assert [p["name"] for p in r["contatos"]] == ["Rui"] and r["erro"]


def test_resumo_da_ia_nao_e_refeito_por_quem_so_ve(como, db, cena, monkeypatch):
    for nome, valor in (("is_configured", True), ("tem_dados", True), ("generate_summary", "OUTRO")):
        monkeypatch.setattr(integrations.ai_insights, nome, lambda *_a, _v=valor: _v)
    db.get(Lead, cena[ANA]).ai_summary = "Original."
    db.commit()
    c = _restringir(como, companies__edit="none")
    _recusa(c.post(f"/api/leads/{cena[ANA]}/ai-summary?force=true"), 403)
    db.expire_all()
    assert db.get(Lead, cena[ANA]).ai_summary == "Original."
