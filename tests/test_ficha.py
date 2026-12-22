"""
A ficha depois do enriquecimento, rodando o app.js de verdade no Node com uma
página falsa, e o caminho da empresa pesquisada até a Planilha.
"""
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from models.database import Company, ImportBatch
from tests.test_api import client, clean_db, _Session, MOCK_ENRICH_RESULT  # noqa: F401

RAIZ = Path(__file__).resolve().parents[1]

PAGINA = r"""
const vm=require('vm'),fs=require('fs'),assert=require('assert');
const els={};
const novo=()=>({innerHTML:'',textContent:'',value:'',hidden:false,style:{},dataset:{},attrs:{},
  classList:{s:new Set(),add(c){this.s.add(c);},remove(c){this.s.delete(c);},contains(c){return this.s.has(c);},
    toggle(c,v){v?this.s.add(c):this.s.delete(c);}},
  setAttribute(k,v){this.attrs[k]=v;},removeAttribute(k){delete this.attrs[k];},getAttribute(k){return this.attrs[k];},
  addEventListener(){},contains(){return false;},focus(){},select(){},closest(){return null;},remove(){},
  querySelector(){return null;},querySelectorAll(){return [];},appendChild(){}});
const document={getElementById:id=>els[id]||(els[id]=novo()),querySelector:()=>null,querySelectorAll:()=>[],
  addEventListener(){},createElement:novo,body:novo(),documentElement:novo(),head:novo(),activeElement:null};
const chamadas=[];
let respostas={};
const responde=(status,corpo)=>({ok:status<300,status,json:async()=>corpo});
const ctx={document,console,setTimeout:()=>0,setInterval:()=>0,clearTimeout(){},clearInterval(){},URLSearchParams,URL,Intl,
  location:{hash:'',pathname:'/app',search:'',href:'',origin:''},history:{replaceState(){}},
  localStorage:{getItem:()=>null,setItem(){},removeItem(){}},sessionStorage:{getItem:()=>null,setItem(){},removeItem(){}},
  navigator:{},matchMedia:()=>({matches:false,addEventListener(){}}),addEventListener(){},scrollTo(){},
  confirm:m=>{ctx.perguntas.push(m);return true;},alert(){},perguntas:[],fetch:async()=>responde(200,{}),
  // A entrada na conta (auth.js e Supabase) não faz parte destes testes.
  Conta:new Proxy({},{get:(_,k)=>k==='lerRetorno'?()=>({}):()=>false}),
  supabase:{createClient:()=>({auth:{onAuthStateChange(){},getSession:async()=>({data:{}})}})},
  chamadas,els,assert,espera:()=>new Promise(r=>setImmediate(()=>setImmediate(r))),responde};
ctx.window=ctx;ctx.globalThis=ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync('static/js/app.js','utf8'),ctx);
vm.runInContext(`
  let respostas={};
  authFetch=async(url,opts={})=>{
    chamadas.push([opts.method||'GET',url,opts.body?JSON.parse(opts.body):null]);
    const chave=Object.keys(respostas).find(k=>url.includes(k));
    const r=chave?respostas[chave]:responde(200,[]);
    if(r instanceof Error)throw r;
    return r;
  };
  const resumos=()=>chamadas.filter(c=>c[1].includes('/ai-summary'));
  const LEAD={id:7,company_name:'Padaria <b>Sol</b>',domain:'sol.com.br',website:'https://sol.com.br',status:'enriched',
    mx_provider:'Google Workspace',hosting_provider:'AWS',phone:'+55 11 3333-4444',phone_is_mobile:false,created_at:'2026-01-01',
    mx_records:[{priority:1,host:'aspmx.l.google.com'}],dns_report:{spf:'v=spf1',dmarc:'v=DMARC1'}};
  _profile={id:'u'};
  _integr={ai:true,crm_webhook:false};
  _waStatus={configurado:true};
`,ctx);
const roda=async(codigo)=>vm.runInContext('(async()=>{'+codigo+'})()',ctx);
"""


def _node(codigo: str) -> None:
    if not shutil.which("node"):
        pytest.skip("precisa do Node")
    roteiro = (PAGINA + f"roda({json.dumps(codigo)}).then(()=>process.exit(0))"
                        ".catch(e=>{console.error(e);process.exit(1);});")
    r = subprocess.run(["node", "-"], input=roteiro, cwd=RAIZ, capture_output=True,
                       text=True, encoding="utf-8", timeout=40)
    assert r.returncode == 0, r.stderr


def test_ficha_tem_so_o_que_foi_pedido():
    _node("""
      renderResult({...LEAD});await espera();
      const f=els['results-section'].innerHTML, a=els['lead-actions'].innerHTML, tudo=f+a;
      // Exportar e WhatsApp saíram da ficha geral; a Planilha ficou.
      assert(!/Exportar|openExportModal/.test(tudo));
      assert(!/WhatsApp|iniciarWhatsapp|wa\\.me/.test(tudo));
      assert(/já está na sua Planilha/.test(a)&&/verNaPlanilha\\(\\)/.test(a));
      assert(!/abordagem|gancho/i.test(tudo));
      // Ordem: nome, aviso do CRM, sobre a empresa, dados, CNPJ, domínio.
      const ordem=['result-name','id="crm-slot"','Sobre a empresa','id="lead-actions"','result-grid','id="cnpj-slot"','Domínio e hospedagem'];
      const pos=ordem.map(t=>f.indexOf(t));
      assert(pos.every((p,i)=>p>=0&&(!i||p>pos[i-1])),pos.join());
      // Telefone geral segue visível, com a origem.
      assert(/Telefone da empresa/.test(f)&&f.includes('+55 11 3333-4444')&&/Origem:/.test(f));
      assert(!f.includes('<b>Sol</b>'));
      assert(f.includes('href="https://sol.com.br"'));
    """)


def test_encaixes_recebem_a_empresa_e_falha_neles_nao_derruba_a_ficha():
    _node("""
      const visto={};
      crmMatchCard=(el,o)=>{visto.crm=o;throw new Error('quebrou');};
      cnpjCard=(el,o)=>{visto.cnpj=o;};
      console.error=()=>{};
      renderResult({...LEAD});await espera();
      assert.strictEqual(visto.crm.leadId,7);
      assert.strictEqual(visto.cnpj.leadId,7);
      assert.strictEqual(visto.cnpj.companyName,LEAD.company_name);
      assert(chamadas.some(c=>c[1].endsWith('/cadencia')));
    """)


def test_dns_a_vista_so_email_e_hospedagem_e_o_resto_sob_clique():
    _node("""
      renderResult({...LEAD});await espera();
      const h=renderInfra(LEAD);
      assert(h.includes('Google Workspace')&&h.includes('AWS'));
      assert(!/aspmx|SPF|DMARC/.test(h));
      assert(/aria-expanded="false"/.test(h)&&/id="dnsx-body"[^>]*hidden/.test(h)&&h.includes('Ver mais'));
      assert(!chamadas.some(c=>c[1].endsWith('/dns')),'o relatório não pode ser pedido ao abrir');
      // Serviço não reconhecido: mostra o servidor. Sem nada: diz que não achou.
      assert(renderInfra({...LEAD,mx_provider:null,dns_report:null}).includes('aspmx.l.google.com'));
      assert(renderInfra({domain:'x.com'}).includes('Não identificado'));

      respostas={'/dns':responde(500,{detail:'x'})};
      await toggleDnsPanel();
      assert.strictEqual(chamadas.filter(c=>c[1].endsWith('/leads/7/dns')).length,1);
      assert.strictEqual(els['dnsx-toggle'].attrs['aria-expanded'],'true');
      assert.strictEqual(els['dnsx-toggle-txt'].textContent,'Ver menos');
      assert(els['dnsx-body'].innerHTML.includes('Tentar de novo'));
      await toggleDnsPanel();
      assert.strictEqual(els['dnsx-toggle-txt'].textContent,'Ver mais');
      assert.strictEqual(els['dnsx-body'].hidden,true);
    """)


def test_resumo_gera_sozinho_so_na_empresa_recem_pesquisada():
    _node("""
      const box=()=>els['ai-box'].innerHTML;
      renderResult({...LEAD});await espera();
      assert.strictEqual(resumos().length,0,'abrir ficha antiga não gasta IA');
      assert(box().includes('Gerar resumo'));

      respostas={'/ai-summary':responde(200,{summary:'A <i>Sol</i> faz pães.',cached:false})};
      renderResult({...LEAD},true);
      assert(box().includes('Escrevendo o resumo'),'a ficha aparece antes do resumo');
      genAiSummary(true);
      await espera();
      assert.strictEqual(resumos().length,1,'um pedido por vez');
      assert(box().includes('A &lt;i&gt;Sol&lt;/i&gt; faz pães.')&&box().includes('Gerar de novo'));

      // Refazer que falha mantém o resumo bom e oferece outra tentativa.
      respostas={'/ai-summary':responde(502,{detail:'x'})};
      await genAiSummary(true);
      assert(box().includes('faz pães.')&&box().includes('Tentar de novo'));
      assert(resumos().at(-1)[1].includes('force=true'));
    """)


def test_estados_do_resumo():
    _node("""
      const box=()=>els['ai-box'].innerHTML;
      _integr={ai:false};
      renderResult({...LEAD},true);await espera();
      assert.strictEqual(resumos().length,0);
      assert(box().includes('não está ligado neste servidor')&&!box().includes('<button'));

      _integr={ai:true};
      respostas={'/ai-summary':responde(422,{detail:'Ainda não há dados.'})};
      renderResult({...LEAD},true);await espera();
      assert(box().includes('Ainda não há dados.')&&!box().includes('Tentar'));

      respostas={'/ai-summary':new Error('rede')};
      renderResult({...LEAD},true);await espera();
      assert(box().includes('Sem conexão.')&&box().includes('Tentar de novo'));

      // Trocar de ficha durante a espera não mistura as empresas.
      respostas={'/ai-summary':responde(200,{summary:'Texto da sete.'})};
      renderResult({...LEAD},true);
      renderResult({...LEAD,id:8});await espera();
      assert(!box().includes('Texto da sete.'));
    """)


def test_resumo_rapido_mostra_a_versao_limpa_do_servidor():
    _node("""
      const h=renderLeadSummary({...LEAD,ai_summary:'**Velho** com asterisco'});
      assert(h.includes('Sobre a empresa')&&!h.includes('Velho'));
      assert(!renderLeadSummary(LEAD).includes('Sobre a empresa'));
    """)


def test_whatsapp_so_no_decisor_escolhido_e_com_numero():
    _node("""
      const com={id:3,name:'Ana',phone:'+55 11 98888-7777',phone_is_mobile:true}, sem={id:4,name:'Bia'};
      respostas={'/decisores':responde(200,[com,sem]),'/wa/start':responde(502,{detail:'x'})};
      renderResult({...LEAD});await espera();
      assert(/wa\\.me\\/5511988887777/.test(_mcCardHtml(com))&&/iniciarWhatsapp\\(3\\)/.test(_mcCardHtml(com)));
      assert(!/WhatsApp|convite/i.test(_mcCardHtml(sem)));

      await iniciarWhatsapp(4);
      assert(!chamadas.some(c=>c[1]==='/api/wa/start'));
      await iniciarWhatsapp(3);
      const envio=chamadas.find(c=>c[1]==='/api/wa/start')[2];
      assert.deepStrictEqual({...envio},{lead_id:7,decision_maker_id:3,phone:com.phone});
      assert(perguntas[0].includes('Ana')&&perguntas[0].includes(com.phone)&&!perguntas[0].includes(LEAD.phone));

      // Sem WhatsApp Business conectado fica só o link comum.
      _waStatus={configurado:false};
      assert(!/iniciarWhatsapp/.test(_mcCardHtml(com))&&/wa\\.me/.test(_mcCardHtml(com)));
    """)


def test_botao_de_whatsapp_so_para_celular_da_propria_pessoa():
    _node("""
      const ana={id:3,name:'Ana',phone:'+55 11 98888-7777',phone_is_mobile:true};
      const tem=c=>/wa\\.me|iniciarWhatsapp/.test(_mcCardHtml(c));
      assert(tem(ana)&&tem({...ana,whatsapp:true}));
      for(const c of [{...ana,phone_is_mobile:false},{...ana,phone_is_mobile:null},{...ana,phone_geral:true},{...ana,whatsapp:false}]){
        assert(!tem(c),JSON.stringify(c));
        assert(/href="tel:/.test(_mcCardHtml(c)),'ligar continua');
      }
      currentLeadId=7;_mc=[{...ana,whatsapp:false}];
      await iniciarWhatsapp(3);
      assert(!chamadas.some(c=>c[1]==='/api/wa/start'));
    """)


def test_tela_pergunta_se_tinha_whatsapp_e_guarda_a_resposta():
    _node("""
      const ana={id:3,name:'Ana',phone:'+55 11 98888-7777',phone_is_mobile:true};
      currentLeadId=7;_mc=[ana];
      const card=()=>_mcCardHtml(_mc[0]);
      assert(!card().includes('Tinha WhatsApp?')&&/onclick="waPerguntar\\(3\\)"/.test(card()));
      waPerguntar(3);
      assert(card().includes('Tinha WhatsApp?'));

      respostas={'/decisores/3':responde(500,{detail:'x'})};
      await waResposta(3,false);
      assert(card().includes('Tinha WhatsApp?'),'falha não perde a pergunta');

      respostas={'/decisores/3':responde(200,{id:3,whatsapp:false})};
      await waResposta(3,false);
      const envio=chamadas.at(-1);
      assert.strictEqual(envio[0]+envio[1],'PATCH/api/decisores/3');
      assert.strictEqual(JSON.stringify(envio[2]),'{"whatsapp":false}');
      assert(!/wa\\.me/.test(card())&&card().includes('não tem WhatsApp')&&/href="tel:/.test(card()));

      respostas={'/decisores/3':responde(200,{id:3,whatsapp:true})};
      await waResposta(3,true);
      assert(/wa\\.me/.test(card())&&card().includes('WhatsApp confirmado')&&!card().includes('Tinha WhatsApp?'));
      waPerguntar(3);
      assert(!card().includes('Tinha WhatsApp?'),'confirmado não pergunta de novo');
    """)


def test_links_de_fora_so_abrem_se_forem_da_web():
    _node("""
      const p={id:1,name:'Ana',revealed:true,phone:"1');alert(1)//",linkedin_url:'javascript:alert(1)'};
      const aspas={...p,linkedin_url:'https://x.com/"onmouseover="alert(1)'};
      const bom={...p,linkedin_url:'https://linkedin.com/in/ana'};
      const lista=f=>c=>{f([c]);return els['decisores-list'].innerHTML;};
      for(const desenha of [_prospCard,_mcCardHtml,lista(renderDecisores),lista(renderDecisoresV2)]){
        assert(!/javascript:/.test(desenha(p)));
        assert(!desenha(aspas).includes('"onmouseover='));
        assert(desenha(bom).includes('href="https://linkedin.com/in/ana"'));
      }
      assert(!/prospCopiar\\('/.test(_prospCard(p)));
    """)


def test_janela_vencida_sem_resposta_nova_nao_consulta_sem_parar():
    _node("""
      const velho={configurado:true,janela:{pode_enviar:true,muda_em:'2020-01-01T00:00:00Z'}};
      _waStatus=velho;
      respostas={'/wa/status':new Error('rede'),'/decisores':responde(200,[{id:3,name:'Ana',phone:'11988887777',phone_is_mobile:true}])};
      renderResult({...LEAD});
      for(let i=0;i<20;i++)await espera();
      assert.strictEqual(chamadas.filter(c=>c[1].includes('/wa/status')).length,1);
    """)


def test_link_da_planilha_abre_em_todas_as_empresas():
    _node("""
      globalThis._sh={batch:{id:'lote'},only:'failed',sort:'x',page:3};
      renderResult({...LEAD});
      verNaPlanilha();
      assert.strictEqual(_sh.batch.id,'all');
      assert.strictEqual(_sh.q,'sol.com.br');
      assert.strictEqual(_sh.page,1);
      assert.strictEqual(_sh.only,null);
      assert.strictEqual(location.hash,'sheet');
    """)


# ── A empresa pesquisada chega à Planilha ─────────────────────────────────────

def _pesquisa(client):
    with patch("services.enrichment_service.enrich_company", return_value=MOCK_ENRICH_RESULT):
        return client.post("/api/enrich", json={"domain": "nubank.com.br"}).json()["data"]


def test_empresa_pesquisada_aparece_e_sai_na_exportacao_da_planilha(client):
    lead = _pesquisa(client)
    grade = client.get("/api/sheet").json()
    assert [linha["id"] for linha in grade["rows"]] == [lead["id"]]
    assert client.get("/api/sheet/export").status_code == 200


def test_empresa_pesquisada_aparece_mesmo_com_planilha_importada(client):
    client.get("/api/me")
    db = _Session()
    db.add(ImportBatch(id="lote-1", user_id="test-user-123", filename="a.xlsx",
                       status="committed", columns=[]))
    db.commit()
    db.close()
    lead = _pesquisa(client)
    grade = client.get("/api/sheet?batch_id=all&q=nubank.com.br").json()
    assert [linha["id"] for linha in grade["rows"]] == [lead["id"]]
    assert client.get("/api/sheet/export?batch_id=all&q=nubank.com.br").status_code == 200


# ── O número do decisor tem WhatsApp? ─────────────────────────────────────────

def _decisor(client, lead_id, nome, telefone):
    r = client.post(f"/api/leads/{lead_id}/decisores", json={"name": nome, "phone": telefone})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _lista(client, lead_id):
    return {d["id"]: d for d in client.get(f"/api/leads/{lead_id}/decisores").json()}


def test_resposta_sobre_whatsapp_fica_guardada_ate_o_telefone_mudar(client):
    lead = _pesquisa(client)
    ana = _decisor(client, lead["id"], "Ana", "(11) 98888-7777")
    assert _lista(client, lead["id"])[ana]["whatsapp"] is None

    def muda(**campos):
        r = client.patch(f"/api/decisores/{ana}", json=campos)
        assert r.status_code == 200, r.text
        return r.json()["whatsapp"]

    assert muda(whatsapp=False) is False
    assert _lista(client, lead["id"])[ana]["whatsapp"] is False
    # O formulário manda o telefone junto: o mesmo número não apaga a resposta.
    assert muda(name="Ana Lima", phone="+55 11 98888-7777") is False
    assert muda(phone="(11) 97777-6666") is None
    assert muda(whatsapp=True) is True
    assert muda(whatsapp=None) is None
    assert client.patch(f"/api/decisores/{ana}", json={"whatsapp": "talvez"}).status_code == 422


def test_telefone_da_empresa_ou_repetido_e_marcado_como_geral(client):
    lead = _pesquisa(client)
    assert client.patch(f"/api/leads/{lead['id']}", json={"phone": "(11) 96666-5555"}).status_code == 200
    db = _Session()
    empresa = db.query(Company).filter(Company.domain == "nubank.com.br").first()
    if not empresa:
        empresa = Company(domain="nubank.com.br")
        db.add(empresa)
    empresa.phones = [{"e164": "+5511955554444", "source": "site"}]
    db.commit()
    db.close()
    ids = {nome: _decisor(client, lead["id"], nome, fone) for nome, fone in {
        "da ficha": "11 96666-5555", "do site": "11 95555-4444", "repetido 1": "11 94444-3333",
        "repetido 2": "+55 11 94444 3333", "pessoal": "11 93333-2222"}.items()}
    lista = _lista(client, lead["id"])
    gerais = {nome for nome, i in ids.items() if lista[i]["phone_geral"]}
    assert gerais == {"da ficha", "do site", "repetido 1", "repetido 2"}
