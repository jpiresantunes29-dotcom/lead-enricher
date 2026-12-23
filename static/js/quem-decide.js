/* Com quem falar: o CEO (ou quem manda mais) em destaque na ficha.
   O telefone da empresa fica embaixo, marcado como geral.
   O telefone pago aparece só para quem pagou, até salvar no CRM. Usa de creditos.js: credQtd e
   loadSaldoCreditos; de encontrar-pessoas.js: salvarPessoaNoCrm. */
let _qd=null;

async function quemDecide(el,opts){
  const id=opts.leadId;
  _qd={id,el,dados:null};
  try{
    const resp=await authFetch(`/api/leads/${id}/quem-decide`);
    if(!resp.ok||_qd.id!==id)return;
    _qd.dados=await resp.json();
    _qdDesenhar();
    await _qdCusto(id);
  }catch(e){if(e.message!=='not_authenticated')console.error('quemDecide',e);}
}

/* O custo e o que esta pessoa já pagou vêm do servidor. Ler não gasta crédito. */
async function _qdCusto(id){
  const p=_qd.dados.pessoa;
  if(!p||p.revealed||(p.phone&&!p.phone_geral))return;
  const resp=await authFetch(`/api/decision-makers/${p.id}/reveal`);
  if(!resp.ok||_qd.id!==id)return;
  _qd.custo=await resp.json();
  _qdDesenhar();
}

function _qdDesenhar(){
  const {el,dados,id,custo:c}=_qd,d=currentLeadData||{};
  if(!dados||currentLeadId!==id||!el.isConnected)return;
  const p=c?.contact?{...dados.pessoa,...c.contact}:dados.pessoa,s=dados.socio;
  const zap=p&&_podeWhatsapp(p)?_waHref(p.phone):'';
  // Com as abas, o WhatsApp fica no alto da ficha e não se repete aqui.
  const noTopo=typeof companyWhatsapp==='function'&&companyWhatsapp(zap,p?.name);
  const geral=d.phone?`<p class="qd-geral">Telefone geral da empresa: <a href="${esc(_telHref(d.phone))}">${esc(d.phone)}</a></p>`:'';
  if(!p&&!s){
    el.innerHTML=`<section class="qd" aria-labelledby="qd-t"><h4 id="qd-t">Quem decide</h4>
      <p class="qd-vazio">Ainda não sabemos quem decide aqui. <button type="button" class="btn-link" onclick="qdAdicionar()">Adicionar contato</button></p>${geral}</section>`;
    return;
  }
  const nome=(p||s).name,cargo=p?dados.cargo:s.title;
  const pessoal=p&&p.phone&&!p.phone_geral;
  const li=p?_linkedinHref(p.linkedin_url):'';
  const custo=c&&c.fields.length&&(c.connected||!c.lookup)?c.credits:null;
  const semSaldo=custo!==null&&c.limit!=null&&c.used_month+custo>c.limit;
  const acoes=[
    pessoal?`<a class="mc-act call" href="${esc(_telHref(p.phone))}">${IC_PHONE} ${esc(p.phone)}</a>`:'',
    zap&&!noTopo?`<a class="mc-act wa" href="${esc(zap)}" target="_blank" rel="noopener" onclick="qdPerguntar()">${IC_CHAT} WhatsApp</a>`:'',
    p?.email?`<a class="mc-act" href="mailto:${esc(p.email)}">${IC_MAIL} ${esc(p.email)}</a>`:'',
    li?`<a class="mc-act" href="${esc(li)}" target="_blank" rel="noopener">${IC_LI_SM} LinkedIn</a>`:'',
    custo!==null&&c.connected&&!semSaldo?`<button type="button" class="set-btn ${c.lookup?'ghost':'primary'}" onclick="qdRevelar(this)">${c.lookup?`Procurar na Lusha · cerca de ${credQtd(custo)}`:`Ver ${c.fields.length>1?'telefone e e-mail':c.fields[0]==='phones'?'telefone':'e-mail'} · ${credQtd(custo)} Lusha`}</button>`:'',
    custo!==null&&!c.connected?`<button type="button" class="set-btn ghost" onclick="acctIr('integracoes')">Conecte seu Lusha</button>`:'',
    c?.contact&&!c.saved?'<button type="button" class="set-btn ghost" onclick="qdSalvar(this)">Salvar no CRM</button>':'',
    s?`<button type="button" class="set-btn ghost" onclick="qdAdicionar()">Salvar com telefone</button>`:'',
  ].filter(Boolean).join('');
  el.innerHTML=`<section class="qd" aria-labelledby="qd-t">
    <h4 id="qd-t">Quem decide</h4>
    <div class="qd-nome">${esc(nome)}</div>
    ${cargo?`<div class="qd-cargo">${esc(cargo)}${s?' · cadastro da Receita Federal':''}</div>`:''}
    ${acoes?`<div class="mc-acts">${acoes}</div>`:''}
    ${!pessoal&&custo===null?`<p class="qd-vazio">${c?.contact?'A Lusha não tinha telefone desta pessoa.':'Sem telefone próprio ainda.'}</p>`:''}
    ${semSaldo?`<p class="qd-vazio">Ver o contato usa ${credQtd(custo)} e passa do seu limite do mês. Peça a um administrador para aumentar.</p>`:''}
    ${c?.contact&&!c.saved?'<p class="qd-vazio">Só você vê este contato. Salve no CRM para dividir com a equipe.</p>':''}
    <div class="qd-pergunta" role="group" aria-label="Este número tinha WhatsApp?" hidden><span>Tinha WhatsApp?</span>
      <button type="button" class="mc-mbtn" onclick="qdResposta(true)">Sim</button>
      <button type="button" class="mc-mbtn" onclick="qdResposta(false)">Não</button></div>
    <p class="qd-erro" role="alert"></p>${geral}
  </section>`;
}

function qdPerguntar(){
  const caixa=_qd?.el.querySelector('.qd-pergunta');
  if(caixa&&_qd.dados.pessoa.whatsapp==null)caixa.hidden=false;
}

async function qdResposta(valor){
  const p=_qd?.dados?.pessoa;
  if(!p)return;
  await waResposta(p.id,valor);
  quemDecide(_qd.el,{leadId:_qd.id});
}

function qdAdicionar(){
  const s=_qd?.dados?.socio;
  if(typeof companyTab==='function')companyTab('pessoas');
  mcNovo();
  const f=document.querySelector('#mc-list .mc-form');
  if(!f)return;
  if(s){f.elements.name.value=s.name;f.elements.title.value=s.title||'';}
  f.scrollIntoView({block:'center'});
  f.elements[s?'phone':'name'].focus();
}

async function qdSalvar(btn){
  const {id,el,dados}=_qd;
  btn.disabled=true;
  try{
    await salvarPessoaNoCrm({dm_id:dados.pessoa.id},()=>{
      if(id!==currentLeadId)return;
      if(_mcEdit===null)loadManualContacts();
      quemDecide(el,{leadId:id});
    });
  }catch(e){if(e.message!=='not_authenticated')el.querySelector('.qd-erro').textContent=e.message;}
  btn.disabled=false;
}

async function qdRevelar(btn){
  const {id,el,dados,custo}=_qd;
  btn.disabled=true;
  try{
    const resp=await authFetch(`/api/decision-makers/${dados.pessoa.id}/reveal`,{method:'POST',body:JSON.stringify({lookup:custo.lookup})});
    const json=await _jsonOrNull(resp);
    if(!resp.ok){btn.disabled=false;el.querySelector('.qd-erro').textContent=_detailMsg(json,'Não foi possível revelar.');return;}
    window.loadSaldoCreditos?.();
    if(id!==currentLeadId)return;
    if(_mcEdit===null)loadManualContacts();
    quemDecide(el,{leadId:id});
  }catch(e){
    btn.disabled=false;
    if(e.message!=='not_authenticated')el.querySelector('.qd-erro').textContent='Sem conexão. Tente de novo.';
  }
}
