/* Funil de negócios: quadro (#negocios) e detalhe (#negocio-ID).
   Usa de app.js: authFetch, esc, nav, logoHtml e loadLeadIntoView. */

const DEAL_STATUS={open:'Abertos',won:'Ganhos',lost:'Perdidos'};
let _dealStatus='open';
let _board=null;
let _deal=null;
/* Cada carga recebe um número: resposta que chega depois de outra mais nova é
   descartada, senão trocar de aba rápido mostraria os negócios da aba errada. */
let _dealsCarga=0;

/* ══════ DINHEIRO ══════ */
const _brl=new Intl.NumberFormat('pt-BR',{style:'currency',currency:'BRL'});
const dealMoney=cents=>_brl.format((cents||0)/100);

/* "2.500,90", "2500.9" e "R$ 2.500" viram centavos; texto inválido vira null. */
function parseMoney(txt){
  let s=String(txt||'').replace(/R\$|\s/g,'');
  if(!s)return 0;
  if(s.includes(','))s=s.replace(/\./g,'').replace(',','.');
  else if(/^\d{1,3}(\.\d{3})+$/.test(s))s=s.replace(/\./g,'');
  if(!/^\d+(\.\d{1,2})?$/.test(s))return null;
  return Math.round(Number(s)*100);
}

/* ══════ CHAMADAS ══════ */
async function dealApi(path,method='GET',body){
  let resp;
  try{
    resp=await authFetch('/api/deals'+path,{method,...(body?{body:JSON.stringify(body)}:{})});
  }catch(e){
    if(e.message==='not_authenticated')throw e;
    throw new Error('Sem conexão. Tente de novo.');
  }
  if(resp.status===204)return null;
  const j=await resp.json().catch(()=>null);
  if(resp.ok&&j)return j;
  const erro=new Error(typeof j?.detail==='string'?j.detail
    :resp.status===429?'Muitas ações seguidas. Espere um minuto.'
    :'Não foi possível concluir. Tente de novo.');
  erro.status=resp.status;
  throw erro;
}

function dealNotice(txt,erro=false){
  const el=document.getElementById('deal-notice');
  if(!el)return;
  el.textContent=txt;
  el.classList.toggle('erro',erro);
  el.hidden=!txt;
}

function dealFail(e){
  if(e.message!=='not_authenticated')dealNotice(e.message,true);
}

const _dealSkeleton=`<div class="kanban-wrap" aria-hidden="true"><div class="kanban">${
  '<div class="kb-col"><div class="deal-skel curto"></div><div class="deal-skel"></div><div class="deal-skel"></div></div>'.repeat(4)
}</div></div><p class="sr-only" role="status">Carregando negócios…</p>`;

const _dealErro=(msg,acao)=>`<div class="panel"><div class="muted-box" role="alert">${esc(msg)}
  <button type="button" class="empty-cta" onclick="${acao}">Tentar de novo</button></div></div>`;

/* ══════ QUADRO ══════ */
async function loadDeals(silencioso=false){
  const carga=++_dealsCarga;
  const body=document.getElementById('negocios-body');
  _deal=null;
  if(!silencioso){dealNotice('');body.innerHTML=_dealSkeleton;}
  try{
    const dados=await dealApi('?status='+_dealStatus);
    if(carga!==_dealsCarga)return;
    _board=dados;
    renderDeals();
  }catch(e){
    if(carga!==_dealsCarga||e.message==='not_authenticated')return;
    if(silencioso)dealNotice(e.message,true);
    else body.innerHTML=_dealErro(e.message,'loadDeals()');
  }
}

function setDealStatus(s){_dealStatus=s;loadDeals();}

function dealCard(n,stages){
  const aberto=n.status==='open';
  const data=aberto?`Criado em ${new Date(n.created_at).toLocaleDateString('pt-BR')}`
    :`Encerrado em ${new Date(n.closed_at).toLocaleDateString('pt-BR')}`;
  return `<li class="kb-card deal-card" ${aberto?'draggable="true"':''} data-deal="${n.id}">
    <a class="kb-name" href="#negocio-${n.id}">${esc(n.title)}</a>
    <div class="deal-value">${dealMoney(n.value_cents)}</div>
    <div class="kb-lines">
      ${n.lead?`<div class="kb-line"><span title="${esc(n.lead.name)}">${esc(n.lead.name)}</span></div>`:''}
      <div class="kb-line"><span>${data}</span></div>
      ${n.lost_reason?`<div class="kb-line"><span title="${esc(n.lost_reason)}">Motivo: ${esc(n.lost_reason)}</span></div>`:''}
    </div>
    ${aberto?`<label class="deal-move"><span class="sr-only">Etapa de ${esc(n.title)}</span>
      <select onchange="moveDeal(${n.id},Number(this.value))">${stages.map(s=>
        `<option value="${s.id}"${s.id===n.stage_id?' selected':''}>${esc(s.name)}</option>`).join('')}</select></label>`:''}
  </li>`;
}

function renderDeals(){
  const {pipeline,totals,deals}=_board;
  const abas=Object.entries(DEAL_STATUS).map(([s,nome])=>
    `<button type="button" aria-pressed="${s===_dealStatus}" onclick="setDealStatus('${s}')">
      ${nome} <strong>${totals[s].count}</strong><small>${dealMoney(totals[s].value_cents)}</small></button>`).join('');
  const nenhum=!totals.open.count&&!totals.won.count&&!totals.lost.count;
  let corpo;
  if(nenhum){
    corpo=`<div class="panel"><div class="muted-box">Você ainda não tem negócios.<br>
      Crie o primeiro aqui ou a partir da ficha de uma empresa.
<br>
      <button type="button" class="empty-cta" onclick="openDealForm()">Criar negócio</button></div></div>`;
  }else{
    corpo=`<div class="kanban-wrap"><div class="kanban">${pipeline.stages.map(s=>{
      const itens=deals.filter(n=>n.stage_id===s.id);
      const total=itens.reduce((t,n)=>t+n.value_cents,0);
      return `<section class="kb-col" data-stage-id="${s.id}" aria-label="${esc(s.name)}, ${itens.length} negócio(s)">
        <div class="kb-col-hdr"><h2 class="kb-col-name">${esc(s.name)} <span class="kb-count">${itens.length}</span></h2>
          <div class="kb-col-desc">${dealMoney(total)}</div></div>
        ${itens.length?`<ul class="kb-cards">${itens.map(n=>dealCard(n,pipeline.stages)).join('')}</ul>`
          :'<div class="kb-empty">Nenhum negócio aqui</div>'}
        ${_dealStatus==='open'?`<button type="button" class="kb-add" onclick="openDealForm({stageId:${s.id}})">+ Criar negócio</button>`:''}
      </section>`;
    }).join('')}</div></div>`;
  }
  const oculto=totals[_dealStatus].count-deals.length;
  document.getElementById('negocios-body').innerHTML=
    `<div class="deal-tabs" role="group" aria-label="Situação dos negócios">${abas}</div>
     ${oculto>0?`<p class="view-note">Mostrando os ${deals.length} mais recentes de ${totals[_dealStatus].count}.</p>`:''}${corpo}`;
}

async function moveDeal(id,para){
  const n=_deal?.id===id?_deal:_board?.deals.find(x=>x.id===id);
  if(!n||n.stage_id===para)return;
  dealNotice('');
  let aviso='';
  try{
    await dealApi(`/${id}/stage`,'PATCH',{from_stage_id:n.stage_id,to_stage_id:para});
  }catch(e){
    if(e.message==='not_authenticated')return;
    aviso=e.message;
  }
  // Recarrega também na recusa: a tela estava mostrando uma etapa antiga.
  const noDetalhe=_deal?.id===id;
  await (noDetalhe?loadDeal(id,true):loadDeals(true));
  if(aviso)dealNotice(aviso,true);
  else if(!noDetalhe)document.querySelector(`[data-deal="${id}"] select`)?.focus();
}

/* Arrastar: ouvintes no corpo, que sobrevive a cada redesenho do quadro. */
(function(){
  const corpo=document.getElementById('negocios-body');
  if(!corpo)return;
  const coluna=e=>e.target.closest?.('.kb-col[data-stage-id]');
  const limpar=()=>corpo.querySelectorAll('.drag-over,.dragging').forEach(x=>x.classList.remove('drag-over','dragging'));
  corpo.addEventListener('dragstart',e=>{
    const c=e.target.closest?.('.deal-card');
    if(!c)return;
    e.dataTransfer.setData('text/plain',c.dataset.deal);
    e.dataTransfer.effectAllowed='move';
    c.classList.add('dragging');
  });
  corpo.addEventListener('dragover',e=>{
    const col=coluna(e);
    if(!col||!corpo.querySelector('.dragging'))return;
    e.preventDefault();
    corpo.querySelectorAll('.drag-over').forEach(x=>x!==col&&x.classList.remove('drag-over'));
    col.classList.add('drag-over');
  });
  corpo.addEventListener('drop',e=>{
    const col=coluna(e),id=Number(corpo.querySelector('.dragging')?.dataset.deal);
    if(!col||!id)return;
    e.preventDefault();
    limpar();
    moveDeal(id,Number(col.dataset.stageId));
  });
  corpo.addEventListener('dragend',limpar);
})();

/* ══════ DETALHE ══════ */
async function loadDeal(id,silencioso=false){
  const carga=++_dealsCarga;
  const body=document.getElementById('negocios-body');
  if(!silencioso){dealNotice('');body.innerHTML=_dealSkeleton;}
  try{
    const dados=await dealApi('/'+id);
    if(carga!==_dealsCarga)return;
    _deal=dados;
    renderDeal();
  }catch(e){
    if(carga!==_dealsCarga||e.message==='not_authenticated')return;
    body.innerHTML=e.status===404
      ?'<div class="panel"><div class="muted-box">Este negócio não existe mais. <a class="empty-cta" href="#negocios">Ver o funil</a></div></div>'
      :_dealErro(e.message,`loadDeal(${Number(id)})`);
  }
}

function dealEventText(ev){
  const d=ev.detail||{};
  if(ev.kind==='created')return `Negócio criado em ${d.stage||'uma etapa'}`;
  if(ev.kind==='moved')return `Mudou de ${d.from} para ${d.to}`;
  if(ev.kind==='won')return 'Negócio ganho';
  if(ev.kind==='lost')return `Negócio perdido: ${d.reason}`;
  if(ev.kind==='reopened')return 'Negócio reaberto';
  const partes=[];
  if(d.title)partes.push(`nome de “${d.title[0]}” para “${d.title[1]}”`);
  if(d.value_cents)partes.push(`valor de ${dealMoney(d.value_cents[0])} para ${dealMoney(d.value_cents[1])}`);
  return 'Alterou '+(partes.join(' e ')||'o negócio');
}

function renderDeal(){
  const n=_deal,aberto=n.status==='open';
  const atual=n.pipeline.stages.findIndex(s=>s.id===n.stage_id);
  const etapas=n.pipeline.stages.map((s,i)=>`<li><button type="button" class="${i<atual?'feita':''}"
    ${i===atual?'aria-current="step"':''} ${aberto?'':'disabled'} onclick="moveDeal(${n.id},${s.id})">${esc(s.name)}</button></li>`).join('');
  const situacao=aberto?'':n.status==='won'
    ?'<p class="deal-result ganho">Negócio ganho</p>'
    :`<p class="deal-result perdido">Negócio perdido. Motivo: ${esc(n.lost_reason)}</p>`;
  const acoes=aberto
    ?`<button type="button" class="btn-primary" onclick="closeDeal('won')">Marcar como ganho</button>
      <button type="button" class="btn-outline" onclick="openDealLost()">Marcar como perdido</button>
      <button type="button" class="btn-outline" onclick="openDealForm({deal:true})">Editar</button>`
    :'<button type="button" class="btn-primary" onclick="closeDeal(\'open\')">Reabrir negócio</button>';
  document.getElementById('negocios-body').innerHTML=`
    <a class="btn-link" href="#negocios">Voltar ao funil</a>
    <article class="panel deal-detail">
      <header><h2>${esc(n.title)}</h2><div class="deal-value">${dealMoney(n.value_cents)}</div></header>
      ${n.lead?`<p>Empresa: <button type="button" class="btn-link" onclick="loadLeadIntoView(${n.lead.id})">${esc(n.lead.name)}</button></p>`:'<p class="deal-muted">Sem empresa vinculada</p>'}
      ${situacao}
      <ol class="deal-steps" aria-label="Etapas do funil">${etapas}</ol>
      <div class="deal-actions">${acoes}
        <button type="button" class="btn-outline deal-danger" onclick="openDealDelete()">Excluir</button></div>
      <h3>Histórico</h3>
      <ol class="deal-events">${n.events.map(ev=>`<li><span>${esc(dealEventText(ev))}</span>
        <time datetime="${esc(ev.created_at)}">${new Date(ev.created_at).toLocaleString('pt-BR',{dateStyle:'short',timeStyle:'short'})}</time></li>`).join('')}</ol>
    </article>`;
}

async function closeDeal(status,reason){
  const id=_deal.id;
  dealNotice('');
  try{
    await dealApi(`/${id}/close`,'POST',{status,reason});
    await loadDeal(id,true);
    dealNotice({won:'Negócio marcado como ganho.',lost:'Negócio marcado como perdido.',open:'Negócio reaberto.'}[status]);
    return true;
  }catch(e){dealFail(e);return false;}
}

/* ══════ JANELAS ══════ */
/* <dialog> nativo: prende o foco, fecha com Esc e devolve o foco a quem abriu. */
function dealDialog({titulo,campos,acao,perigo,enviar}){
  const dlg=document.getElementById('deal-dialog');
  dlg.innerHTML=`<form method="dialog" novalidate>
    <h2 id="deal-dialog-title">${esc(titulo)}</h2>${campos}
    <p class="deal-error" role="alert" hidden></p>
    <div class="deal-actions"><button type="submit" class="btn-primary${perigo?' deal-danger-fill':''}">${esc(acao)}</button>
      <button type="button" class="btn-outline" data-cancelar>Cancelar</button></div></form>`;
  const form=dlg.querySelector('form'),erro=dlg.querySelector('.deal-error'),botao=form.querySelector('[type=submit]');
  form.querySelector('[data-cancelar]').onclick=()=>dlg.close();
  form.onsubmit=async e=>{
    e.preventDefault();
    if(botao.disabled)return;
    erro.hidden=true;
    form.querySelectorAll('[aria-invalid]').forEach(c=>c.removeAttribute('aria-invalid'));
    botao.disabled=true;botao.textContent='Salvando…';
    try{await enviar(form);dlg.close();}
    catch(ex){
      if(ex.message==='not_authenticated'){dlg.close();return;}
      erro.textContent=ex.message;erro.hidden=false;
      if(ex.campo){const c=form.elements[ex.campo];c.setAttribute('aria-invalid','true');c.focus();}
    }finally{botao.disabled=false;botao.textContent=acao;}
  };
  dlg.showModal();
}

function _campoInvalido(campo,msg){const e=new Error(msg);e.campo=campo;return e;}

async function openDealForm({stageId=null,deal=false,lead=null}={}){
  const n=deal?_deal:null;
  dealDialog({
    titulo:n?'Editar negócio':'Novo negócio',
    acao:n?'Salvar':'Criar negócio',
    campos:`<label>Nome do negócio<input name="title" maxlength="200" required autofocus
        value="${esc(n?n.title:lead?lead.name:'')}" placeholder="Ex.: Plano anual"></label>
      <label>Valor (R$)<input name="value" inputmode="decimal" placeholder="0,00"
        value="${n?(n.value_cents/100).toLocaleString('pt-BR',{minimumFractionDigits:2}):''}"></label>
      ${n?'':lead?`<p>Empresa: <strong>${esc(lead.name)}</strong></p>`
        :'<label>Empresa (opcional)<select name="lead"><option value="">Carregando empresas…</option></select></label>'}`,
    enviar:async form=>{
      const title=form.elements.title.value.trim(),cents=parseMoney(form.elements.value.value);
      if(!title)throw _campoInvalido('title','Dê um nome ao negócio.');
      if(cents===null)throw _campoInvalido('value','Valor inválido. Use o formato 2.500,00.');
      if(n){
        await dealApi('/'+n.id,'PATCH',{title,value_cents:cents});
        await loadDeal(n.id,true);
        return;
      }
      const lead_id=lead?lead.id:Number(form.elements.lead.value)||null;
      const novo=await dealApi('','POST',{title,value_cents:cents,lead_id,stage_id:stageId});
      if(lead||_deal){nav('negocio-'+novo.id);return;}
      _dealStatus='open';
      await loadDeals(true);
      dealNotice('Negócio criado.');
    },
  });
  const sel=document.querySelector('#deal-dialog select[name=lead]');
  if(!sel)return;
  try{
    const resp=await authFetch('/api/leads?per_page=100');
    if(!resp.ok)throw new Error();
    const leads=await resp.json();
    sel.innerHTML='<option value="">Sem empresa</option>'+leads.map(l=>
      `<option value="${l.id}">${esc(l.company_name||l.domain)}</option>`).join('');
  }catch(_){sel.innerHTML='<option value="">Não foi possível listar as empresas</option>';}
}

function openDealLost(){
  dealDialog({
    titulo:'Por que o negócio foi perdido?',acao:'Marcar como perdido',
    campos:`<label>Motivo<input name="reason" maxlength="300" required autofocus list="deal-reasons" placeholder="Escolha ou escreva"></label>
      <datalist id="deal-reasons"><option value="Preço"><option value="Escolheu um concorrente"><option value="Sem orçamento"><option value="Parou de responder"><option value="Não era o momento"></datalist>`,
    enviar:async form=>{
      const motivo=form.elements.reason.value.trim();
      if(!motivo)throw _campoInvalido('reason','Informe o motivo.');
      await dealApi(`/${_deal.id}/close`,'POST',{status:'lost',reason:motivo});
      await loadDeal(_deal.id,true);
    },
  });
}

function openDealDelete(){
  const {id,title}=_deal;
  dealDialog({
    titulo:'Excluir este negócio?',acao:'Excluir',perigo:true,
    campos:`<p>“${esc(title)}” e o histórico dele serão apagados. Não dá para desfazer.</p>`,
    enviar:async()=>{await dealApi('/'+id,'DELETE');nav('negocios');},
  });
}

/* Botão da ficha da empresa. */
function dealFromLead(){
  const nome=document.querySelector('[data-deal-lead]')?.dataset.dealLead||'';
  openDealForm({lead:{id:currentLeadId,name:nome}});
}
