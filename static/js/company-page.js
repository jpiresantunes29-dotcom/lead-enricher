/* Ficha da empresa em abas (#lead-ID e #lead-ID/pessoas).
   O conteúdo nasce em renderResult (app.js); aqui ficam as abas, as ações do alto e os
   negócios, pessoas e atividades da empresa.
   Usa de app.js: esc, loadCadencia, loadPopularContacts, loadTodayFollowupsCount, _toast,
   ACT_LABELS, STEP_LABELS e OUT_LABELS; de deals.js: funnelApi, dealDialog, dealMoney,
   dealWhen, dealLocal, dealDay e _campoInvalido; de activities.js: ATV_TIPOS;
   de contacts.js: contactPhone; de tags.js: tagChips, ownerAndTags e loadChoices;
   de email-box.js: renderEmails e openEmailComposer; de custom-fields.js: customFieldsView;
   de companies.js: openCompanyForm e openCompanyMergePick. */

const CP_ABAS={resumo:'Resumo',pessoas:'Pessoas',negocios:'Negócios',atividades:'Atividades',tecnologia:'Tecnologia'};
let _cp=null;   // {id,aba,dados,erro,carga,buscou,emails}

const _cpEl=id=>document.getElementById(id);
const _cpPainel=aba=>document.querySelector(`#results-section .cp-painel[data-aba="${aba}"]`);
const _cpEspera='<div class="cp-bloco" role="status"><div class="deal-skel curto"></div><div class="deal-skel"></div><span class="sr-only">Carregando…</span></div>';

/* ══════ MONTAGEM ══════ */
/* `novo`: empresa recém-pesquisada, sempre aberta no Resumo. */
function companyPage(data,novo){
  _cp={id:data.id,aba:null,dados:null,erro:'',carga:0,buscou:false,emails:false};
  document.querySelector('#results-section .result-card').classList.add('cp');

  _cpEl('cp-abas').innerHTML=`<div class="cp-abas" role="tablist" aria-label="Partes da ficha" onkeydown="_cpTecla(event)">${
    Object.entries(CP_ABAS).map(([k,t])=>`<button type="button" role="tab" id="cp-t-${k}" aria-controls="cp-p-${k}" onclick="companyTab('${k}')">${t}<span class="cp-conta" id="cp-n-${k}"></span></button>`).join('')}</div>`;
  for(const k in CP_ABAS){
    const p=_cpPainel(k);
    p.id='cp-p-'+k;
    p.setAttribute('role','tabpanel');
    p.setAttribute('aria-labelledby','cp-t-'+k);
  }

  _cpEl('cp-acoes').insertAdjacentHTML('beforeend',`
    <button type="button" class="btn-outline" onclick="openCompanyActivity()">Agendar atividade</button>
    <button type="button" class="btn-outline" id="cp-email" onclick="openEmailComposer({leadId:_cp.id})" hidden>E-mail</button>
    <span id="cp-zap"></span>
    <details class="cp-mais" onkeydown="_cpMaisTecla(event)"><summary class="btn-outline">Mais opções</summary><div class="cp-menu"></div></details>`);
  document.querySelector('.cp-menu').append(_cpEl('lead-actions'));
  _cpEl('lead-actions').insertAdjacentHTML('beforebegin',`<div class="cp-menu-acoes">
    <button type="button" class="la-btn" id="cp-editar" onclick="openCompanyEdit()" hidden>Editar dados</button>
    <button type="button" class="la-btn" id="cp-unir" onclick="openCompanyUnion()" hidden>Unir com outra empresa</button></div>`);
  _cpEl('quem-decide').insertAdjacentHTML('afterend','<div class="cp-bloco cp-cadastro" id="cp-cadastro" hidden><p class="deal-notice" role="status" hidden></p><div id="cp-dados"></div></div>');

  _cpEl('timeline-box').insertAdjacentHTML('afterend','<div class="cp-bloco cp-emails"><h4>E-mails</h4><div id="cp-emails"></div></div>');

  _cpAltura();
  const pedida=/^#lead-(\d+)\/(\w+)$/.exec(location.hash);
  _cpAbrir(!novo&&pedida&&Number(pedida[1])===data.id&&CP_ABAS[pedida[2]]?pedida[2]:'resumo');
  companyData();
}

/* A altura da barra da tela muda com o texto dela: o alto da ficha para logo abaixo. */
function _cpAltura(){
  const topo=_cpEl('cp-topo'),barra=document.querySelector('.app-topbar');
  if(!topo||!barra)return;
  const presa=getComputedStyle(barra).position==='sticky';
  topo.parentElement.style.setProperty('--cp-barra',(presa?barra.offsetHeight:0)+'px');
}
window.addEventListener('resize',_cpAltura);

document.addEventListener('click',e=>{
  const menu=document.querySelector('.cp-mais[open]');
  if(menu&&(!menu.contains(e.target)||e.target.closest('.cp-menu button')))menu.open=false;
});

function _cpMaisTecla(e){
  if(e.key!=='Escape'||!e.currentTarget.open)return;
  e.currentTarget.open=false;
  e.currentTarget.querySelector('summary').focus();
}

/* ══════ ABAS ══════ */
function _cpAbrir(aba){
  _cp.aba=aba;
  for(const k in CP_ABAS){
    const ativa=k===aba,b=_cpEl('cp-t-'+k);
    b.setAttribute('aria-selected',ativa);
    b.tabIndex=ativa?0:-1;
    _cpEl('cp-p-'+k).hidden=!ativa;
  }
  const b=_cpEl('cp-t-'+aba),trilho=b.parentElement;
  trilho.scrollLeft=b.offsetLeft-(trilho.clientWidth-b.offsetWidth)/2;
  // Quem só passa pela aba com as setas não dispara a busca.
  const cp=_cp,abre={pessoas:_cpOutros,atividades:_cpEmails}[aba];
  if(abre)setTimeout(()=>{if(_cp===cp&&cp.aba===aba)abre();},300);
}

function companyTab(aba){
  if(!_cp||!CP_ABAS[aba]||_cp.aba===aba)return;
  _cpEl('call-feedback').classList.remove('show');
  _cpAbrir(aba);
  if(_cp.id)history.replaceState(null,'',`#lead-${_cp.id}${aba==='resumo'?'':'/'+aba}`);
  // Aba nova começa do início, sem deixar a pessoa no meio do conteúdo.
  const card=_cpEl('cp-topo').parentElement;
  if(card.getBoundingClientRect().top<0)card.scrollIntoView({block:'start'});
}

function _cpTecla(e){
  const abas=Object.keys(CP_ABAS),i=abas.indexOf(_cp.aba);
  const alvo={ArrowRight:(i+1)%abas.length,ArrowLeft:(i-1+abas.length)%abas.length,Home:0,End:abas.length-1}[e.key];
  if(alvo===undefined)return;
  e.preventDefault();
  companyTab(abas[alvo]);
  _cpEl('cp-t-'+abas[alvo]).focus({preventScroll:true});
}

/* Chamada por quem-decide.js: um só WhatsApp na tela, o da pessoa que decide. */
function companyWhatsapp(link,nome){
  const el=_cpEl('cp-zap');
  if(!el)return false;
  el.innerHTML=link?`<a class="btn-outline" href="${esc(link)}" target="_blank" rel="noopener" onclick="qdPerguntar()" title="Conversar com ${esc(nome)}" aria-label="WhatsApp de ${esc(nome)}">WhatsApp</a>`:'';
  return true;
}

/* ══════ DADOS ══════ */
/* loadTimeline (app.js) chama esta função depois de cada registro. */
async function companyData(){
  const cp=_cp;
  if(!cp||!cp.id)return;
  const carga=++cp.carga;
  if(!cp.dados){
    cp.erro='';
    for(const id of ['cp-negocios','cp-tarefas'])_cpEl(id).innerHTML=_cpEspera;
  }
  try{
    const dados=await funnelApi(`/api/leads/${cp.id}/ficha`);
    if(cp!==_cp||carga!==cp.carga)return;
    cp.dados=dados;cp.erro='';
  }catch(e){
    if(cp!==_cp||carga!==cp.carga||e.message==='not_authenticated')return;
    if(cp.dados){_toast(e.message);return;}
    cp.erro=e.message;
  }
  _cpDesenhar();
  if(!cp.dados||cp.escolhas)return;
  // As listas de etiquetas e de pessoas servem para todas as fichas.
  cp.escolhas=true;
  await loadChoices(true);
  if(cp===_cp)_cpCadastro();
}

/* ══════ RESPONSÁVEL, ETIQUETAS E CAMPOS ══════ */
TAG_ALVO.company={caminho:'/api/companies/',ficha:()=>_cp?.dados?{..._cp.dados,id:_cp.id}:null,recarregar:()=>companyData(),nome:'esta empresa'};

function _cpCadastro(){
  const d=_cp.dados,el=_cpEl('cp-cadastro');
  if(!d||!el)return;
  el.hidden=false;
  // A empresa tem regra própria: trocar o responsável não tira o acesso de quem trocou.
  _cpEl('cp-dados').innerHTML=ownerAndTags('company').replace("openOwnerChange('company')",'openCompanyOwner()')
    +(d.can_edit?'<button type="button" class="btn-link" onclick="openCompanyEdit()">Editar dados da empresa</button>':'')
    +(typeof customFieldsView==='function'?customFieldsView(d.custom_fields):'');
  _cpEl('cp-editar').hidden=!d.can_edit;
  _cpEl('cp-unir').hidden=!d.can_merge;
  _cpEl('cp-email').hidden=!d.can_email;
}

function openCompanyOwner(){
  const {id,dados}=_cp;
  dealDialog({
    titulo:'Trocar responsável',acao:'Trocar',
    campos:`${ownerField(dados.owner.id)}<p>As tarefas em aberto do responsável atual passam junto. Os negócios continuam com quem estão.</p>`,
    enviar:async form=>{
      const r=await funnelApi(`/api/companies/${id}/owner`,'PATCH',{owner_id:readOwner(form)});
      if(_cp.id===id)await _cpMudou(`Responsável agora: ${r.owner.name}.`);
    },
  });
}

/* Nome, site e telefone aparecem em toda a ficha: depois de salvar, ela abre de novo. */
function openCompanyEdit(){
  const {id,dados}=_cp;
  openCompanyForm({id,company:dados.company,custom_fields:dados.custom_fields},()=>{
    _toast('Dados salvos.');
    if(_cp.id===id)openLead(id);
  });
}

function openCompanyUnion(){
  const {id,dados:{company:c}}=_cp;
  openCompanyMergePick({id,name:c.name||c.site||'',domain:c.site},fica=>{
    _toast('Empresas unidas.');
    if(fica===id)openLead(id);
    else nav('lead-'+fica);
  });
}

function _cpDesenhar(){
  const {dados:d,erro}=_cp;
  if(!d){
    const falha=`<div class="muted-box" role="alert">${esc(erro)} <button type="button" class="empty-cta" onclick="companyData()">Tentar de novo</button></div>`;
    for(const id of ['cp-negocios','cp-tarefas','cp-contatos'])_cpEl(id).innerHTML=falha;
    _cpOutros();
    return;
  }
  const abertos=d.deals.filter(n=>n.status==='open');
  _cpEl('cp-dono').textContent=`${currentLeadData?.domain?'· ':''}Responsável: ${d.owner.name}`;
  _cpEl('cp-dono').title=`Cadastrada por ${d.created_by}`;
  _cpCadastro();
  if(d.stage&&currentLeadData?.id===_cp.id&&currentLeadData.stage!==d.stage){
    currentLeadData.stage=d.stage;
    renderTierHeader(currentLeadData);
  }
  const conta=(aba,n,rotulo)=>{_cpEl('cp-n-'+aba).innerHTML=n?`${n}<span class="sr-only"> ${rotulo}</span>`:'';};
  conta('negocios',abertos.length,'em aberto');
  conta('atividades',d.tasks.length,'em aberto');
  _cpEl('cp-negocios').innerHTML=_cpNegocios(d.deals,abertos);
  _cpEl('cp-tarefas').innerHTML=_cpTarefas(d.tasks);
  _cpEl('cp-contatos').innerHTML=_cpContatos(d.contacts);
  const linha=_cpEl('timeline-box');
  linha.style.display='block';
  linha.innerHTML=_cpHistorico(d.history);
  _cpOutros();
}

/* ══════ NEGÓCIOS ══════ */
function _cpNegocios(todos,abertos){
  if(!todos.length)return '<div class="muted-box">Nenhum negócio com esta empresa ainda. Para começar, use “Criar negócio” no alto da ficha.</div>';
  const soma=abertos.reduce((t,n)=>t+n.value_cents,0);
  return `<div class="cp-bloco"><h4>${abertos.length?`${abertos.length} em aberto, ${dealMoney(soma)}`:'Nenhum negócio em aberto'}</h4>
    <ul class="deal-events cp-lista">${todos.map(n=>{
      const atraso=n.next_due_at&&new Date(n.next_due_at)<new Date();
      const situacao={open:`<span class="deal-flag">${esc(n.pipeline)}: ${esc(n.stage)}</span>`,
        won:'<span class="deal-flag ok">Ganho</span>',
        lost:`<span class="deal-flag atraso">Perdido${n.lost_reason?`: ${esc(n.lost_reason)}`:''}</span>`}[n.status];
      return `<li><div class="cp-item"><a class="btn-link" href="#negocio-${Number(n.id)}">${esc(n.title)}</a>
        <div class="cp-meta">${situacao}<span>${esc(n.owner.name)}</span>
          ${n.status==='open'&&n.expected_close?`<span>Previsão: ${dealDay(n.expected_close)}</span>`:''}
          ${n.next_due_at?`<span class="${atraso?'cp-atraso':''}">${atraso?'Tarefa atrasada':'Próxima tarefa'}: ${dealWhen(n.next_due_at)}</span>`:''}
          ${tagChips(n.tags)}</div></div>
        <strong class="deal-num">${dealMoney(n.value_cents)}</strong></li>`;
    }).join('')}</ul></div>`;
}

/* ══════ PESSOAS ══════ */
function _cpContatos(pessoas){
  if(!pessoas.length)return '';
  return `<div class="cp-bloco"><h4>No seu cadastro de pessoas</h4>
    <ul class="deal-events cp-lista">${pessoas.map(p=>`<li><div class="cp-item">
      <a class="btn-link" href="#contato-${Number(p.id)}">${esc(p.name)}</a>
      <div class="cp-meta">${[p.job_title,contactPhone(p.phone),p.email].filter(Boolean).map(t=>`<span>${esc(t)}</span>`).join('')}</div></div></li>`).join('')}</ul></div>`;
}

/* Outros contatos: a fonte gratuita carrega ao abrir a aba. Com a Lusha ligada,
   listar gasta crédito, então a busca espera o clique com o custo à vista. */
function _cpOutros(){
  const cp=_cp;
  if(cp.buscou||cp.aba!=='pessoas'||(!cp.dados&&!cp.erro))return;
  if(cp.dados&&!cp.dados.lusha){cp.buscou=true;loadPopularContacts();return;}
  _cpEl('decisores-list').innerHTML=`<div class="cp-custo">
    <p>${cp.dados?'Buscar na sua conta Lusha usa 1 crédito.':'Se a sua conta Lusha estiver ligada, buscar usa 1 crédito.'} Trocar de página ou de filtro usa mais 1. Telefone e e-mail são cobrados à parte, e o custo aparece antes.</p>
    <button type="button" class="btn-outline" onclick="companyFindPeople()">Buscar contatos · 1 crédito</button></div>`;
}

function companyFindPeople(){_cp.buscou=true;loadPopularContacts();}

/* ══════ E-MAILS ══════ */
function _cpEmails(){
  if(_cp.emails||!_cp.id)return;
  _cp.emails=true;
  renderEmails(_cpEl('cp-emails'),{leadId:_cp.id});
}

/* O e-mail pode criar uma tarefa de retorno na empresa. */
document.addEventListener('email-enviado',()=>{
  if(_cp?.dados&&_cpEl('cp-emails'))companyData();
});

/* ══════ ATIVIDADES ══════ */
const _cpTipo=a=>STEP_LABELS[a.step]?`${STEP_LABELS[a.step]} · ${ACT_LABELS[a.type]||a.type}`:ACT_LABELS[a.type]||a.type;
const _cpNegocio=a=>a.deal?`<a class="btn-link" href="#negocio-${Number(a.deal.id)}">${esc(a.deal.title)}</a>`:'';

function _cpTarefas(tarefas){
  return `<div class="cp-bloco"><h4>Tarefas em aberto</h4>${tarefas.length?`<ul class="deal-events cp-lista">${tarefas.map(a=>{
    const id=Number(a.id),atraso=new Date(a.due_at)<new Date();
    return `<li><div class="cp-item"><strong>${esc(_cpTipo(a))}</strong> ${_cpNegocio(a)}
      <div class="cp-meta"><time class="${atraso?'cp-atraso':''}" datetime="${esc(a.due_at)}">${atraso?'Atrasada: ':''}${dealWhen(a.due_at)}</time><span>${esc(a.author)}</span></div>
      ${a.notes?`<p class="deal-note">${esc(a.notes)}</p>`:''}</div>
      ${a.can_edit?`<div class="deal-row-act"><button type="button" class="btn-outline" onclick="companyTask(${id},true,this)">Concluir</button>
        <button type="button" class="btn-outline" onclick="openCompanyReschedule(${id})">Reagendar</button>
        ${a.type==='meeting'?`<button type="button" class="btn-outline" onclick="downloadIcs(${id})">Convite .ics</button>`:''}</div>`:''}</li>`;
  }).join('')}</ul>`:'<p class="cp-vazio">Nada marcado. Use “Agendar atividade” no alto da ficha.</p>'}</div>`;
}

function _cpHistorico(itens){
  const linhas=itens.map(a=>{
    const cor=a.type==='meeting'?' ok':a.outcome==='no_answer'||a.outcome==='busy'?' warn':'';
    const quando=a.completed_at||a.created_at;
    return `<div class="tl-item${cor}"><span class="tl-dot"></span><span class="tl-content">
      <span><strong>${esc(_cpTipo(a))}</strong>${a.outcome?` · ${esc(OUT_LABELS[a.outcome]||a.outcome)}`:''} · <time datetime="${esc(quando)}">${dealWhen(quando)}</time> · ${esc(a.author)} ${_cpNegocio(a)}</span>
      ${a.notes?`<small class="deal-note">${esc(a.notes)}</small>`:''}</span>
      ${a.can_edit&&a.due_at&&a.completed_at?`<button type="button" class="btn-link" onclick="companyTask(${Number(a.id)},false,this)">Reabrir</button>`:''}</div>`;
  }).join('');
  return `<div class="tl-title">Histórico</div>${linhas?`<div class="timeline-rail">${linhas}</div>`:'<p class="cp-vazio">Nada registrado ainda. Ligações, notas e tarefas concluídas aparecem aqui.</p>'}`;
}

async function _cpMudou(aviso){
  _toast(aviso);
  loadTodayFollowupsCount();
  loadCadencia();
  await companyData();
}

async function companyTask(id,feita,botao){
  botao.disabled=true;
  try{
    await funnelApi('/api/activities/'+id,'PATCH',{completed:feita});
    await _cpMudou(feita?'Tarefa concluída.':'Tarefa reaberta.');
  }catch(e){
    botao.disabled=false;
    if(e.message!=='not_authenticated')_toast(e.message);
  }
}

function _cpData(form){
  const quando=new Date(form.elements.due_at.value);
  if(isNaN(quando))throw _campoInvalido('due_at','Escolha a data e a hora.');
  return quando.toISOString();
}

function openCompanyReschedule(id){
  const a=_cp.dados.tasks.find(x=>x.id===id);
  if(!a)return;
  dealDialog({
    titulo:'Reagendar',acao:'Salvar',
    campos:`<label>Nova data e hora<input type="datetime-local" name="due_at" required autofocus value="${dealLocal(new Date(a.due_at))}"></label>`,
    enviar:async form=>{
      await funnelApi('/api/activities/'+id,'PATCH',{due_at:_cpData(form)});
      await _cpMudou('Atividade reagendada.');
    },
  });
}

function openCompanyActivity(){
  const id=_cp.id,amanha=new Date();
  amanha.setDate(amanha.getDate()+1);amanha.setHours(9,0,0,0);
  dealDialog({
    titulo:'Agendar atividade',acao:'Agendar',
    campos:`<p>Empresa: <strong>${esc(currentLeadData?.company_name||currentLeadData?.domain||'')}</strong></p>
      <label>Tipo<select name="type" autofocus>${Object.entries(ATV_TIPOS).map(([v,t])=>`<option value="${v}">${t}</option>`).join('')}</select></label>
      <label>Data e hora<input type="datetime-local" name="due_at" required value="${dealLocal(amanha)}"></label>
      <label>Descrição<textarea name="notes" rows="3" maxlength="2000" placeholder="O que precisa ser feito"></textarea></label>`,
    enviar:async form=>{
      const {type,notes}=form.elements;
      await funnelApi(`/api/leads/${id}/activities`,'POST',{type:type.value,notes:notes.value.trim(),due_at:_cpData(form)});
      if(_cp.id===id)await _cpMudou('Atividade agendada.');
    },
  });
}
