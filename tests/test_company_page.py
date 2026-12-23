"""Ficha da empresa em abas: a rota que junta tudo e as abas rodando no Node."""
import json
import shutil
import subprocess
from datetime import timedelta

import pytest
from sqlalchemy import event

from main import app
from models.database import (
    Activity, Contact, Deal, Lead, Member, Pipeline, Profile, Tag, utcnow,
)
from routers import company_page
from services import orgs
from tests.test_ficha import PAGINA, RAIZ
from tests.test_negocios import como, db  # noqa: F401

ANA, BIA, CAIO = "ana-111", "bia-222", "caio-333"

if not any(getattr(r, "path", "") == "/api/leads/{lead_id}/ficha" for r in app.routes):
    app.include_router(company_page.router)


# ── Rota ─────────────────────────────────────────────────────────────────────
@pytest.fixture
def empresa(db):  # noqa: F811
    ana = orgs.membro_do_usuario(db, ANA)
    ana.name = "Ana"
    db.add(Member(user_id=BIA, org_id=ana.org_id, role="seller", name="Bia"))
    lead = Lead(user_id=ANA, org_id=ana.org_id, raw_input_domain="acme.com.br",
                domain="acme.com.br", company_name="Acme", status="enriched")
    db.add(lead)
    db.commit()
    return lead


def _negocio(db, lead, dono, titulo, **campos):  # noqa: F811
    funil = db.query(Pipeline).filter(Pipeline.org_id == lead.org_id).first()
    n = Deal(org_id=lead.org_id, stage_id=funil.stages[0].id, lead_id=lead.id, owner_id=dono,
             title=titulo, **campos)
    db.add(n)
    db.commit()
    return n


def test_ficha_junta_negocios_pessoas_e_atividades(como, db, empresa):  # noqa: F811
    aberto = _negocio(db, empresa, BIA, "Plano anual", value_cents=5000)
    perdido = _negocio(db, empresa, ANA, "Antigo", status="lost", lost_reason="Preço")
    amanha = utcnow() + timedelta(days=1)
    db.add_all([
        Contact(org_id=empresa.org_id, lead_id=empresa.id, owner_id=ANA, name="Rui"),
        Activity(lead_id=empresa.id, user_id=ANA, type="task", due_at=amanha, notes="Ligar"),
        Activity(lead_id=empresa.id, user_id=BIA, type="note", notes="Pediu proposta"),
        Activity(deal_id=aberto.id, user_id=BIA, type="call", due_at=utcnow()),
        Activity(deal_id=perdido.id, user_id=ANA, type="task", due_at=amanha, notes="Sumiu"),
    ])
    db.commit()

    f = como(ANA).get(f"/api/leads/{empresa.id}/ficha").json()
    assert [n["title"] for n in f["deals"]] == ["Plano anual", "Antigo"]
    primeiro = f["deals"][0]
    assert (primeiro["value_cents"], primeiro["owner"]["name"]) == (5000, "Bia")
    assert primeiro["stage"] and primeiro["pipeline"] and primeiro["next_due_at"]
    assert [p["name"] for p in f["contacts"]] == ["Rui"]
    # Tarefa de negócio encerrado sai da fila; a de negócio aberto vem com o nome dele.
    assert [t["type"] for t in f["tasks"]] == ["call", "task"]
    assert f["tasks"][0]["deal"]["title"] == "Plano anual"
    assert [(h["notes"], h["author"]) for h in f["history"]] == [("Pediu proposta", "Bia")]
    assert (f["created_by"], f["stage"], f["lusha"]) == ("Ana", "novo", False)


def test_so_pode_mexer_no_que_e_seu(como, db, empresa):  # noqa: F811
    da_ana = _negocio(db, empresa, ANA, "Da Ana")
    db.add_all([Activity(lead_id=empresa.id, user_id=ANA, type="task", due_at=utcnow(), notes="a"),
                Activity(lead_id=empresa.id, user_id=BIA, type="task", due_at=utcnow(), notes="b"),
                Activity(deal_id=da_ana.id, user_id=ANA, type="task", due_at=utcnow(), notes="c")])
    db.commit()
    tarefas = como(BIA).get(f"/api/leads/{empresa.id}/ficha").json()["tasks"]
    assert {t["notes"]: t["can_edit"] for t in tarefas} == {"a": False, "b": True, "c": False}
    # O que a ficha promete é o que a rota de concluir aceita.
    for t in tarefas:
        r = como(BIA).patch(f"/api/activities/{t['id']}", json={"completed": True})
        assert (r.status_code == 200) is t["can_edit"]


def test_outra_equipe_nao_ve_a_ficha_nem_o_que_e_dela_aparece(como, db, empresa):  # noqa: F811
    assert como(CAIO).get(f"/api/leads/{empresa.id}/ficha").status_code == 404
    caio = orgs.membro_do_usuario(db, CAIO)
    etapa = db.query(Pipeline).filter(Pipeline.org_id == caio.org_id).first().stages[0]
    alheio = Deal(org_id=caio.org_id, stage_id=etapa.id, lead_id=empresa.id, owner_id=CAIO,
                  title="De outra equipe")
    db.add(alheio)
    db.flush()
    db.add_all([Activity(deal_id=alheio.id, user_id=CAIO, type="note", notes="segredo"),
                Contact(org_id=caio.org_id, lead_id=empresa.id, owner_id=CAIO, name="Segredo")])
    db.commit()
    f = como(ANA).get(f"/api/leads/{empresa.id}/ficha").json()
    assert (f["deals"], f["contacts"], f["history"]) == ([], [], [])

    db.query(Member).filter(Member.user_id == BIA).update({"active": False})
    db.commit()
    assert como(BIA).get(f"/api/leads/{empresa.id}/ficha").status_code == 403


def test_avisa_que_a_busca_de_contatos_gasta_credito(como, db, empresa):  # noqa: F811
    db.merge(Profile(id=ANA, lusha_api_key="chave-de-teste"))
    db.commit()
    assert como(ANA).get(f"/api/leads/{empresa.id}/ficha").json()["lusha"] is True
    assert como(BIA).get(f"/api/leads/{empresa.id}/ficha").json()["lusha"] is False


def test_numero_de_consultas_nao_cresce_com_os_negocios(como, db, empresa):  # noqa: F811
    lead_id = empresa.id

    def cria(quantos):
        empresa = db.get(Lead, lead_id)
        for i in range(quantos):
            pessoa = Contact(org_id=empresa.org_id, lead_id=empresa.id, owner_id=ANA, name=f"P{i}")
            db.add(pessoa)
            db.flush()
            n = _negocio(db, empresa, ANA, f"N{i}", contact_id=pessoa.id)
            chave = str(n.id)
            n.tags.append(Tag(org_id=empresa.org_id, name=chave, key=chave))
            db.add_all([Activity(deal_id=n.id, user_id=ANA, type="task", due_at=utcnow()),
                        Activity(deal_id=n.id, user_id=ANA, type="note", notes="x")])
        db.commit()

    def conta():
        consultas = []

        def anota(conn, cursor, sql, *resto):
            consultas.append(sql)
        event.listen(db.get_bind(), "before_cursor_execute", anota)
        try:
            db.expunge_all()
            assert como(ANA).get(url).status_code == 200
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", anota)
        return len(consultas)

    url = f"/api/leads/{lead_id}/ficha"
    cria(2)
    como(ANA).get(url)
    antes = conta()
    cria(12)
    assert conta() == antes


# ── Tela ─────────────────────────────────────────────────────────────────────
TELA = r"""
document.querySelector=s=>{const m=/data-aba="(\w+)"/.exec(s);const el=document.getElementById(m?'painel-'+m[1]:s);
  el.append=()=>{};el.insertAdjacentHTML=function(_,h){this.innerHTML+=h;};el.parentElement=el.parentElement||trilho;return el;};
const trilho={scrollLeft:0,clientWidth:0,scrollIntoView(){},getBoundingClientRect:()=>({top:0}),style:{setProperty(){}}};
const porId=document.getElementById;
document.getElementById=id=>{
  const m=/^cp-p-(\w+)$/.exec(id),el=porId(m?'painel-'+m[1]:id);
  el.parentElement=trilho;el.insertAdjacentHTML=function(_,h){this.innerHTML+=h;};return el;};
ctx.getComputedStyle=()=>({position:'sticky'});
ctx.setTimeout=(f,t)=>{if(t===300)setImmediate(f);return 0;};
ctx.history.replaceState=(a,b,h)=>{ctx.location.hash=h;};
for(const f of ['deals','tags','contacts','activities','quem-decide','custom-fields','email-box','company-page'])
  vm.runInContext(fs.readFileSync('static/js/'+f+'.js','utf8'),ctx);
vm.runInContext(`
  loadChoices=async()=>{_tags=[{id:1,name:'Quente',color:'red'},{id:2,name:'<b>Fria</b>',color:'blue'}];_team=[{id:'a',name:'Ana',me:true},{id:'b',name:'Bia'}];};
  const FICHA={company:{name:'Sol',site:'sol.com.br'},owner:{id:'a',name:'Ana'},tags:[],custom_fields:[],can_edit:true,can_merge:false,stage:'novo',created_by:'Ana',lusha:false,deals:[],contacts:[],tasks:[],history:[]};
  const aberta=()=>Object.keys(CP_ABAS).filter(k=>!els['painel-'+k].hidden).join();
  const pediu=t=>chamadas.filter(c=>c[1].includes(t)).length;
  respostas={'/ficha':responde(200,FICHA)};
`,ctx);
"""


def _tela(codigo: str) -> None:
    if not shutil.which("node"):
        pytest.skip("precisa do Node")
    roteiro = (PAGINA + TELA + f"roda({json.dumps(codigo)}).then(()=>process.exit(0))"
                               ".catch(e=>{console.error(e);process.exit(1);});")
    r = subprocess.run(["node", "-"], input=roteiro, cwd=RAIZ, capture_output=True,
                       text=True, encoding="utf-8", timeout=40)
    assert r.returncode == 0, r.stderr


def test_aba_do_endereco_abre_e_trocar_de_aba_muda_o_endereco():
    _tela("""
      location.hash='#lead-7/negocios';
      renderResult({...LEAD});await espera();
      assert.strictEqual(aberta(),'negocios');
      assert.strictEqual(els['cp-t-negocios'].attrs['aria-selected'],true);
      assert.strictEqual(els['cp-t-resumo'].tabIndex,-1);

      let evitou=0;const tecla=key=>_cpTecla({key,preventDefault(){evitou++;}});
      tecla('ArrowRight');assert.strictEqual(location.hash,'#lead-7/atividades');
      tecla('End');assert.strictEqual(aberta(),'tecnologia');
      tecla('ArrowRight');assert.strictEqual(location.hash,'#lead-7');
      tecla('ArrowLeft');assert.strictEqual(aberta(),'tecnologia');
      tecla('a');assert.strictEqual(evitou,4);

      // Endereço de outra empresa, aba desconhecida e pesquisa nova caem no Resumo.
      for(const [h,novo] of [['#lead-8/negocios'],['#lead-7/xyz'],['#lead-7'],['#lead-7/negocios',true]]){
        location.hash=h;
        renderResult({...LEAD},novo);
        assert.strictEqual(aberta(),'resumo',h);
      }
    """)


def test_contatos_so_carregam_na_aba_e_a_lusha_espera_o_clique():
    _tela("""
      const ir=async a=>{companyTab(a);await espera();await espera();};
      renderResult({...LEAD});await espera();await espera();
      assert.strictEqual(pediu('/contacts'),0);
      await ir('pessoas');
      assert.strictEqual(pediu('/contacts'),1);
      await ir('resumo');await ir('pessoas');await companyData();await espera();
      assert.strictEqual(pediu('/contacts'),1,'uma vez por ficha');

      location.hash='#lead-7';
      respostas={'/ficha':responde(200,{...FICHA,lusha:true})};
      renderResult({...LEAD});await espera();
      await ir('pessoas');
      assert.strictEqual(pediu('/contacts'),1,'com a Lusha ligada nada é gasto sozinho');
      assert(els['decisores-list'].innerHTML.includes('1 crédito'));
      companyFindPeople();await espera();
      assert.strictEqual(pediu('/contacts'),2);
      assert(!chamadas.some(c=>/\\/dns|\\/reveal/.test(c[1])));
    """)


def test_negocios_e_atividades_na_tela():
    _tela("""
      const dono={id:'b',name:'Bia <i>'};
      respostas={'/ficha':responde(200,{...FICHA,owner:dono,
        deals:[{id:4,title:'Plano <b>',value_cents:150000,status:'open',stage:'Proposta',pipeline:'Vendas',owner:dono,tags:[],next_due_at:'2020-01-01T10:00:00Z'},
          {id:5,title:'Velho',value_cents:9,status:'lost',lost_reason:'Preço',stage:'Proposta',pipeline:'Vendas',owner:dono,tags:[]}],
        contacts:[{id:9,name:'Rui',phone:'+5511988887777'}],
        tasks:[{id:1,type:'task',due_at:'2020-01-01T10:00:00Z',author:'Bia',can_edit:true,notes:'<script>'},{id:2,type:'call',due_at:'2099-01-01T10:00:00Z',author:'Ana',can_edit:false}],
        history:[{id:3,type:'call',outcome:'talked',created_at:'2026-01-01T10:00:00Z',author:'Ana',can_edit:true}]})};
      renderResult({...LEAD});await espera();await espera();
      const n=els['cp-negocios'].innerHTML,t=els['cp-tarefas'].innerHTML,h=els['timeline-box'].innerHTML;
      assert(n.includes('href="#negocio-4"')&&n.includes('Vendas: Proposta')&&n.includes('Perdido: Preço')&&n.includes('Tarefa atrasada'));
      assert(/1 em aberto, R\\$\\s1\\.500,00/.test(n));
      assert.strictEqual(els['cp-dono'].textContent,'· Responsável: Bia <i>');
      assert(t.includes('Atrasada')&&t.includes('companyTask(1,')&&!t.includes('companyTask(2,'));
      assert(h.includes('conversou')&&!h.includes('Reabrir'));
      assert(els['cp-contatos'].innerHTML.includes('(11) 98888-7777'));
      assert(!/<b>|<script>|<i>/.test(n+t+h));

      respostas={'/ficha':responde(500,{detail:'Caiu.'})};
      renderResult({...LEAD});await espera();await espera();
      for(const id of ['cp-negocios','cp-tarefas'])assert(/Caiu\\..*Tentar de novo/.test(els[id].innerHTML));
    """)


def test_whatsapp_aparece_uma_vez_so():
    _tela("""
      const ana={id:3,name:'Ana',phone:'+55 11 98888-7777',phone_is_mobile:true};
      respostas={'/ficha':responde(200,FICHA),'/quem-decide':responde(200,{pessoa:ana,cargo:'CEO'})};
      els['quem-decide']={...document.getElementById('quem-decide'),isConnected:true};
      renderResult({...LEAD});await espera();await espera();
      assert(els['cp-zap'].innerHTML.includes('wa.me/5511988887777'));
      assert(!els['quem-decide'].innerHTML.includes('wa.me')&&els['quem-decide'].innerHTML.includes('tel:'));
      respostas['/quem-decide']=responde(200,{pessoa:{...ana,whatsapp:false}});
      await quemDecide(els['quem-decide'],{leadId:7});
      assert.strictEqual(els['cp-zap'].innerHTML,'');
    """)


def test_responsavel_etiquetas_e_campos_na_ficha():
    _tela("""
      const mau='<b>x</b>';
      respostas={'/ficha':responde(200,{...FICHA,can_merge:true,owner:{id:'b',name:mau},tags:[{id:1,name:mau,color:'red'}],
        custom_fields:[{id:3,label:mau,kind:'multi',options:['A'],value:['A',mau]},
          {id:4,label:'Site do pedido',kind:'link',options:[],value:'https://a.com/"><b>'},
          {id:5,label:'Ruim',kind:'link',options:[],value:'javascript:alert(1)'},
          {id:6,label:'Vazio',kind:'email',options:[],value:null}]})};
      renderResult({...LEAD});await espera();await espera();
      const h=els['cp-dados'].innerHTML;
      assert(!h.includes('<b>')&&h.includes('openCompanyOwner()')&&!h.includes('openOwnerChange'));
      assert(h.includes("removeTag('company',1)")&&h.includes("addTag('company'"));
      assert(h.includes('href="https://a.com/')&&!h.includes('href="javascript')&&!h.includes('Vazio'));
      assert(!els['cp-unir'].hidden&&!els['cp-editar'].hidden);

      await addTag('company',2);
      assert(chamadas.some(c=>c[0]==='PUT'&&c[1]==='/api/companies/7/tags/2'));

      respostas={'/ficha':responde(200,{...FICHA,can_edit:false})};
      renderResult({...LEAD});await espera();await espera();
      assert(!/<button|<form/.test(els['cp-dados'].innerHTML));
      assert(els['cp-editar'].hidden&&els['cp-unir'].hidden);
    """)


def test_emails_da_empresa_abrem_na_aba_atividades():
    _tela("""
      const pedidos=[],escritos=[];
      renderEmails=(el,alvo)=>pedidos.push([el===els['cp-emails'],JSON.stringify(alvo)]);
      respostas={'/ficha':responde(200,{...FICHA,can_email:true})};
      renderResult({...LEAD});await espera();
      assert.strictEqual(pedidos.length,0);
      assert.strictEqual(els['cp-email'].hidden,false);
      companyTab('atividades');await espera();
      companyTab('resumo');companyTab('atividades');await espera();
      assert.deepStrictEqual(pedidos,[[true,'{"leadId":7}']]);

      respostas={'/ficha':responde(200,{...FICHA,can_email:false})};
      renderResult({...LEAD});await espera();
      assert.strictEqual(els['cp-email'].hidden,true);
    """)
