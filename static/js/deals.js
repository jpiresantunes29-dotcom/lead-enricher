/* Funil de negócios: quadro (#negocios) e detalhe (#negocio-ID).
   Usa de app.js: authFetch, esc, nav, logoHtml e loadLeadIntoView; de tags.js: etiquetas,
   responsável e a confirmação das ações em lote.

   Para abrir o formulário de outra tela: openDealForm({lead:{id,name}}) já traz a empresa
   escolhida e openDealForm({contact:{id,name,email,phone,lead}}) já traz a pessoa. Ao salvar,
   vai para a ficha do negócio criado. Sem nada, a pessoa procura ou cria os dois na janela.

   E-mail e arquivos são de outros arquivos e podem faltar: window.renderEmails,
   window.openEmailComposer e window.renderDealFiles. */

const DEAL_STATUS={open:'Abertos',won:'Ganhos',lost:'Perdidos'};
let _dealStatus='open';
let _dealView=localStorage.getItem('le_deals_view')==='list'?'list':'board';
let _dealPipe=null;
const DEAL_NOFILTER={q:'',min:'',max:'',attention:'',tag:'',owner:'',adv:null};
let _dealFilter={...DEAL_NOFILTER};
let _dealSel=new Set();
let _dealSort={campo:'',asc:true};
/* O que a pessoa pode, segundo o papel dela. Se falhar, a tela oferece e o servidor decide. */
async function dealImportButton(){
  const botao=document.getElementById('btn-import-deals');
  if(!botao)return;
  try{botao.hidden=(await funnelApi('/api/roles/me')).permissions['deals.import']===false;}catch(_){}
}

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
const dealApi=(path,method,body)=>funnelApi('/api/deals'+path,method,body);

async function funnelApi(url,method='GET',body){
  let resp;
  try{
    resp=await authFetch(url,{method,...(body?{body:JSON.stringify(body)}:{})});
  }catch(e){
    if(e.message==='not_authenticated')throw e;
    throw new Error('Sem conexão. Tente de novo.');
  }
  if(resp.status===204)return null;
  const j=await resp.json().catch(()=>null);
  if(resp.ok&&j)return j;
  const invalido=Array.isArray(j?.detail)?j.detail[0]:null;
  if(invalido?.msg?.startsWith('Value error, ')){
    const msg=invalido.msg.slice(13);
    throw _campoInvalido(invalido.loc.slice(1).join('.'),msg[0].toUpperCase()+msg.slice(1)+'.');
  }
  const erro=new Error(typeof j?.detail==='string'?j.detail
    :j?.detail?.message?j.detail.message
    :resp.status===429?'Muitas ações seguidas. Espere um minuto.'
    :'Não foi possível concluir. Tente de novo.');
  erro.status=resp.status;
  const d=j?.detail;
  erro.credits=d?.credits;
  erro.duplicates=d?.duplicates||(d?.duplicate?[{kind:'contact',...d.duplicate}]:null);
  throw erro;
}

/* `desfazer` acrescenta o botão que reverte a ação recém-feita. */
function dealNotice(txt,erro=false,desfazer=null){
  const el=document.querySelector('.view.active .deal-notice');
  if(!el)return;
  el.textContent=txt;
  if(desfazer){
    const b=document.createElement('button');
    b.type='button';b.className='btn-link';b.textContent='Desfazer';b.onclick=desfazer;
    el.append(' ',b);
  }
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
  if(!silencioso)dealImportButton();
  if(!silencioso){dealNotice('');body.innerHTML=_dealSkeleton;}
  const f=_dealFilter,p=new URLSearchParams({status:_dealStatus});
  if(_dealPipe)p.set('pipeline_id',_dealPipe);
  if(f.q)p.set('q',f.q);
  if(f.attention)p.set('attention',f.attention);
  if(f.tag)p.set('tag_id',f.tag);
  if(f.owner)p.set('owner_id',f.owner);
  filterQuery(p,f.adv?.definition,f.adv?.saved);
  if(parseMoney(f.min))p.set('min_cents',parseMoney(f.min));
  if(f.max&&parseMoney(f.max)!==null)p.set('max_cents',parseMoney(f.max));
  try{
    const [dados]=await Promise.all([dealApi('?'+p),loadChoices(silencioso)]);
    if(carga!==_dealsCarga)return;
    _board=dados;
    _dealPipe=dados.pipeline.id;
    const visiveis=new Set(dados.deals.map(n=>n.id));
    _dealSel=new Set([..._dealSel].filter(id=>visiveis.has(id)));
    renderDeals();
  }catch(e){
    if(carga!==_dealsCarga||e.message==='not_authenticated')return;
    // Funil apagado em outra aba: volta ao primeiro em vez de travar no erro.
    if(e.status===404&&_dealPipe){_dealPipe=null;loadDeals(silencioso);return;}
    if(silencioso)dealNotice(e.message,true);
    else body.innerHTML=_dealErro(e.message,'loadDeals()');
  }
}

function setDealStatus(s){_dealStatus=s;_dealSel.clear();loadDeals();}
function setDealPipe(id){_dealPipe=id;_dealSel.clear();loadDeals();}
function setDealView(v){
  _dealView=v;_dealSel.clear();
  localStorage.setItem('le_deals_view',v);
  renderDeals();
}

function applyDealFilter(form){
  const v=n=>form.elements[n].value.trim();
  for(const campo of ['min','max']){
    const c=form.elements[campo],ruim=parseMoney(c.value)===null;
    c.toggleAttribute('aria-invalid',ruim);
    if(ruim){c.setAttribute('aria-invalid','true');dealNotice('Valor inválido. Use o formato 2.500,00.',true);c.focus();return;}
  }
  _dealFilter={q:v('q'),min:v('min'),max:v('max'),attention:v('attention'),tag:v('tag'),owner:v('owner'),adv:_dealFilter.adv};
  loadDeals();
}
function setDealAdvanced(definition,saved){
  _dealFilter.adv=definition?{definition,saved}:null;_dealSel.clear();
  return loadDeals();
}
const openDealAdvanced=()=>openFilterBuilder({entity:'deal',...(_dealFilter.adv||{}),onApply:setDealAdvanced});
function clearDealFilter(){_dealFilter={...DEAL_NOFILTER};loadDeals();}

/* Avisos do cartão: tarefa e tempo parado na etapa. */
function dealAlerts(n,stage){
  if(n.status!=='open')return '';
  const sinais=[];
  if(!n.next_due_at)sinais.push(['alerta','Sem tarefa marcada']);
  else if(new Date(n.next_due_at)<new Date())sinais.push(['atraso','Tarefa atrasada']);
  if(stage?.stale_days){
    const dias=Math.floor((Date.now()-new Date(n.stage_since))/864e5);
    if(dias>=stage.stale_days)sinais.push(['atraso',`Parado há ${dias} dias`]);
    else if(dias*2>=stage.stale_days&&dias>0)sinais.push(['alerta',`${dias} dia${dias>1?'s':''} nesta etapa`]);
  }
  return sinais.map(([c,t])=>`<span class="deal-flag ${c}">${t}</span>`).join('');
}

/* Data sem hora: tratada como texto, para o fuso não mudar o dia. */
const dealDay=s=>s.split('-').reverse().join('/');

function dealForecast(n){
  if(!n.expected_close)return '';
  const venceu=n.status==='open'&&n.expected_close<new Date().toLocaleDateString('en-CA',{timeZone:'America/Sao_Paulo'});
  const texto=`Previsão: ${dealDay(n.expected_close)}`;
  return venceu?`<span class="deal-flag atraso">${texto} (vencida)</span>`:`<span>${texto}</span>`;
}

function dealCard(n,stages){
  const aberto=n.status==='open';
  const data=aberto?`Criado em ${new Date(n.created_at).toLocaleDateString('pt-BR')}`
    :`Encerrado em ${new Date(n.closed_at).toLocaleDateString('pt-BR')}`;
  return `<li class="kb-card deal-card" ${aberto?'draggable="true"':''} data-deal="${n.id}">
    <a class="kb-name" href="#negocio-${n.id}">${esc(n.title)}</a>
    <div class="deal-value">${dealMoney(n.value_cents)}</div>
    ${tagChips(n.tags)}
    <div class="kb-lines">
      ${n.lead?`<div class="kb-line"><span title="${esc(n.lead.name)}">${esc(n.lead.name)}</span></div>`:''}
      <div class="kb-line"><span title="${esc(n.owner.name)}">Responsável: ${esc(n.owner.name)}</span></div>
      <div class="kb-line"><span>${data}</span></div>
      ${n.expected_close?`<div class="kb-line">${dealForecast(n)}</div>`:''}
      ${n.lost_reason?`<div class="kb-line"><span title="${esc(n.lost_reason)}">Motivo: ${esc(n.lost_reason)}</span></div>`:''}
    </div>
    <div class="deal-flags">${dealAlerts(n,stages.find(s=>s.id===n.stage_id))}</div>
    ${aberto?`<label class="deal-move"><span class="sr-only">Etapa de ${esc(n.title)}</span>
      <select onchange="moveDeal(${n.id},Number(this.value))">${stages.map(s=>
        `<option value="${s.id}"${s.id===n.stage_id?' selected':''}>${esc(s.name)}</option>`).join('')}</select></label>`:''}
  </li>`;
}

function dealToolbar(){
  const {pipeline,pipelines,can_configure}=_board,f=_dealFilter;
  const op=(v,t)=>`<option value="${v}"${f.attention===v?' selected':''}>${t}</option>`;
  const extras=[f.min,f.max,f.attention,f.tag,f.owner].filter(Boolean).length;
  return `<div class="deal-bar deal-barra">
    <label><span class="sr-only">Funil</span><select onchange="setDealPipe(Number(this.value))">${pipelines.map(p=>
      `<option value="${p.id}"${p.id===pipeline.id?' selected':''}>${esc(p.name)}</option>`).join('')}</select></label>
    <form role="search" onsubmit="event.preventDefault();applyDealFilter(this)">
      <label class="deal-q"><span class="sr-only">Buscar negócio ou empresa</span><input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Buscar negócio ou empresa"></label>
      <details class="menu-sys"><summary class="btn-outline">Filtros${extras?` <span class="nav-badge">${extras}</span>`:''}</summary>
        <div class="menu-sys-corpo">
          <label>Valor de<input name="min" inputmode="decimal" value="${esc(f.min)}" placeholder="0,00"></label>
          <label>até<input name="max" inputmode="decimal" value="${esc(f.max)}" placeholder="sem limite"></label>
          <label>Situação<select name="attention">${op('','Todas')}${op('overdue','Tarefa atrasada')}${op('no_task','Sem tarefa')}${op('stale','Parado na etapa')}</select></label>
          <label>Responsável<select name="owner">${ownerFilterOptions(f.owner)}</select></label>
          <label>Etiqueta<select name="tag">${tagFilterOptions(f.tag)}</select></label>
          <button type="submit" class="btn-primary">Aplicar</button>
        </div></details>
      ${Object.values(f).some(Boolean)?'<button type="button" class="btn-link" onclick="clearDealFilter()">Limpar filtros</button>':''}
    </form>
    <div class="deal-views" role="group" aria-label="Modo de exibição">
      <button type="button" class="btn-outline" aria-pressed="${_dealView==='board'}" onclick="setDealView('board')">Quadro</button>
      <button type="button" class="btn-outline" aria-pressed="${_dealView==='list'}" onclick="setDealView('list')">Lista</button></div>
    ${can_configure?`<details class="menu-sys menu-sys--dir"><summary class="btn-outline">Opções</summary>
      <div class="menu-sys-corpo">
        <button type="button" class="sb-menu-item" onclick="openPipelineForm()">Configurar funil</button>
        <button type="button" class="sb-menu-item" onclick="openPipelineNew()">Novo funil</button>
      </div></details>`:''}
  </div>`;
}

function dealBoard(){
  const {pipeline,deals}=_board;
  return `<div class="kanban-wrap"><div class="kanban">${pipeline.stages.map(s=>{
    const itens=deals.filter(n=>n.stage_id===s.id);
    const total=itens.reduce((t,n)=>t+n.value_cents,0);
    return `<section class="kb-col" data-stage-id="${s.id}" aria-label="${esc(s.name)}, ${itens.length} negócio(s)">
      <div class="kb-col-hdr"><h2 class="kb-col-name">${esc(s.name)} <span class="kb-count">${itens.length}</span></h2>
        <div class="kb-col-desc">${dealMoney(total)} · ${s.win_probability}% de chance</div></div>
      ${itens.length?`<ul class="kb-cards">${itens.map(n=>dealCard(n,pipeline.stages)).join('')}</ul>`
        :'<div class="kb-empty">Nenhum negócio aqui</div>'}
      ${_dealStatus==='open'&&_board.can_create!==false?`<button type="button" class="kb-add" onclick="openDealForm({stageId:${s.id}})">+ Criar negócio</button>`:''}
    </section>`;
  }).join('')}</div></div>`;
}

const DEAL_COLS=[['title','Negócio'],['lead','Empresa'],['stage','Etapa'],['owner','Responsável'],['value','Valor'],['next','Próxima tarefa'],['created','Criado em']];

function sortDeals(campo){
  _dealSort={campo,asc:_dealSort.campo===campo?!_dealSort.asc:true};
  renderDeals();
  document.querySelector(`[data-sort="${campo}"]`)?.focus();
}

function dealList(){
  const {pipeline,deals}=_board,{campo,asc}=_dealSort;
  const etapa=n=>pipeline.stages.findIndex(s=>s.id===n.stage_id);
  const chave={title:n=>n.title,lead:n=>n.lead?.name||'',stage:etapa,owner:n=>n.owner.name,value:n=>n.value_cents,
    next:n=>n.next_due_at||'9999',created:n=>n.created_at}[campo];
  const linhas=chave?[...deals].sort((a,b)=>{
    const x=chave(a),y=chave(b);
    return (typeof x==='number'?x-y:x.localeCompare(y,'pt-BR'))*(asc?1:-1);
  }):deals;
  const n=_dealSel.size;
  const acoes=n?`<div class="deal-bar deal-bulk"><strong>${n} selecionado${n>1?'s':''}</strong>${_dealStatus==='open'
    ?`<button type="button" class="btn-outline" onclick="openBulk('move')">Mudar etapa</button>
      <button type="button" class="btn-outline" onclick="openBulk('won')">Marcar como ganho</button>
      <button type="button" class="btn-outline" onclick="openBulk('lost')">Marcar como perdido</button>`
    :'<button type="button" class="btn-outline" onclick="openBulk(\'open\')">Reabrir</button>'}
    <button type="button" class="btn-outline" onclick="openBulk('set_owner')">Trocar responsável</button>
    <button type="button" class="btn-outline" onclick="openBulk('add_tags')">Adicionar etiquetas</button>
    <button type="button" class="btn-outline" onclick="openBulk('remove_tags')">Tirar etiquetas</button>
    ${_board.can_bulk_delete?'<button type="button" class="btn-outline deal-danger" onclick="openBulk(\'delete\')">Excluir</button>':''}</div>`:'';
  if(!linhas.length)return '<div class="panel"><div class="muted-box">Nenhum negócio nesta lista.</div></div>';
  return `${acoes}<div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Lista de negócios"><table class="lead-tbl deal-tbl">
    <thead><tr><th><input type="checkbox" aria-label="Selecionar todos" ${n===linhas.length?'checked':''} onchange="toggleDeal(null,this.checked)"></th>
      ${DEAL_COLS.map(([c,t])=>`<th ${c==="value"?`class="deal-num"`:""} aria-sort="${campo===c?(asc?'ascending':'descending'):'none'}"><button type="button" data-sort="${c}" onclick="sortDeals('${c}')">${t}${campo===c?(asc?' ↑':' ↓'):''}</button></th>`).join('')}</tr></thead>
    <tbody>${linhas.map(d=>`<tr>
      <td><input type="checkbox" data-sel="${d.id}" aria-label="Selecionar ${esc(d.title)}" ${_dealSel.has(d.id)?'checked':''} onchange="toggleDeal(${d.id},this.checked)"></td>
      <td><a class="kb-name" href="#negocio-${d.id}">${esc(d.title)}</a>${tagChips(d.tags)}<div class="deal-flags">${dealAlerts(d,pipeline.stages[etapa(d)])}</div></td>
      <td>${esc(d.lead?.name||'—')}</td><td>${esc(pipeline.stages[etapa(d)]?.name||'')}</td><td>${ownerName(d)}</td>
      <td class="deal-num">${dealMoney(d.value_cents)}</td>
      <td>${d.next_due_at?dealWhen(d.next_due_at):'—'}</td>
      <td>${new Date(d.created_at).toLocaleDateString('pt-BR')}</td></tr>`).join('')}</tbody></table></div>`;
}

function toggleDeal(id,marcado){
  const ids=id===null?_board.deals.map(n=>n.id):[id];
  ids.forEach(i=>marcado?_dealSel.add(i):_dealSel.delete(i));
  renderDeals();
  document.querySelector(id===null?'.deal-tbl thead input':`[data-sel="${id}"]`)?.focus();
}

function renderDeals(){
  const {totals,deals,forecast_cents}=_board;
  const abas=Object.entries(DEAL_STATUS).map(([s,nome])=>
    `<button type="button" aria-pressed="${s===_dealStatus}" onclick="setDealStatus('${s}')">
      ${nome} <strong>${totals[s].count}</strong><small>${dealMoney(totals[s].value_cents)}</small></button>`).join('');
  const nenhum=!totals.open.count&&!totals.won.count&&!totals.lost.count;
  const filtrado=Object.values(_dealFilter).some(Boolean);
  let corpo;
  if(nenhum&&filtrado){
    corpo=`<div class="panel"><div class="muted-box">Nenhum negócio com esses filtros.<br>
      <button type="button" class="empty-cta" onclick="clearDealFilter()">Limpar filtros</button></div></div>`;
  }else if(nenhum){
    corpo=`<div class="panel"><div class="muted-box">Você ainda não tem negócios neste funil.<br>
      Crie o primeiro aqui ou a partir da ficha de uma empresa.<br>
      <button type="button" class="empty-cta" onclick="openDealForm()">Criar negócio</button></div></div>`;
  }else corpo=_dealView==='list'?dealList():dealBoard();
  const oculto=totals[_dealStatus].count-deals.length;
  document.getElementById('negocios-body').innerHTML=
    `${dealToolbar()}${filterBar({adv:_dealFilter.adv,entity:'deal',warnings:_board.filter_warnings,abrir:'openDealAdvanced()',tirar:'setDealAdvanced(null)'})}<div class="deal-tabs" role="group" aria-label="Situação dos negócios">${abas}
      ${_dealStatus==='open'&&totals.open.count?`<span class="deal-prev" title="Cada valor multiplicado pela chance da etapa">Previsão de vendas <strong>${dealMoney(forecast_cents)}</strong></span>`:''}</div>
     ${oculto>0?`<p class="view-note">Mostrando os ${deals.length} mais recentes de ${totals[_dealStatus].count}. Use os filtros para ver os demais.</p>`:''}${corpo}`;
}

async function moveDeal(id,para){
  const n=_deal?.id===id?_deal:_board?.deals.find(x=>x.id===id);
  if(!n||n.stage_id===para)return;
  const de=n.stage_id;
  dealNotice('');
  let aviso='';
  try{
    await dealApi(`/${id}/stage`,'PATCH',{from_stage_id:de,to_stage_id:para});
  }catch(e){
    if(e.message==='not_authenticated')return;
    aviso=e.message;
  }
  // Recarrega também na recusa: a tela estava mostrando uma etapa antiga.
  const noDetalhe=_deal?.id===id;
  await (noDetalhe?loadDeal(id,true):loadDeals(true));
  if(aviso){dealNotice(aviso,true);return;}
  const etapa=(_deal||_board).pipeline.stages.find(s=>s.id===para);
  dealNotice(`Movido para ${etapa?.name||'outra etapa'}.`,false,()=>moveDeal(id,de));
  if(!noDetalhe)document.querySelector(`[data-deal="${id}"] select`)?.focus();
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
  if(!silencioso)dealImportButton();
  if(!silencioso){dealNotice('');body.innerHTML=_dealSkeleton;}
  try{
    const [dados]=await Promise.all([dealApi('/'+id),loadChoices(silencioso)]);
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
  if(ev.kind==='quote')return d.action==='viewed'?`O cliente abriu o orçamento nº ${d.number}`:`${d.by} ${d.action==='approved'?'aprovou':'recusou'} o orçamento nº ${d.number}`;
  if(ev.kind==='file')return `Arquivo ${d.name} ${d.action==='removed'?'excluído':'adicionado'}`;
  if(ev.kind==='created')return d.copied_from?`Negócio criado a partir de “${d.copied_from}”`:`Negócio criado em ${d.stage||'uma etapa'}`;
  if(ev.kind==='moved')return `Mudou de ${d.from} para ${d.to}`;
  if(ev.kind==='won')return 'Negócio ganho';
  if(ev.kind==='lost')return `Negócio perdido: ${d.reason}`;
  if(ev.kind==='reopened')return 'Negócio reaberto';
  const partes=[];
  if(d.title)partes.push(`nome de “${d.title[0]}” para “${d.title[1]}”`);
  if(d.value_cents)partes.push(`valor de ${dealMoney(d.value_cents[0])} para ${dealMoney(d.value_cents[1])}`);
  if(d.owner)partes.push(`o responsável de ${d.owner[0]} para ${d.owner[1]}`);
  if(d.expected_close){const[a,b]=d.expected_close.map(v=>v?dealDay(v):'sem data');partes.push(`a previsão de ${a} para ${b}`);}
  if(d.source){const[a,b]=d.source.map(v=>v?`“${v}”`:'não informada');partes.push(`a origem de ${a} para ${b}`);}
  if(d.custom?.length)partes.push(d.custom.join(', '));
  if(d.company){const[a,b]=d.company.map(v=>v?`“${v}”`:'sem empresa');partes.push(`a empresa de ${a} para ${b}`);}
  if(d.contact_id)partes.push(d.contact_id[1]?'a pessoa de contato':'o negócio, retirando a pessoa de contato');
  return 'Alterou '+(partes.join(' e ')||'o negócio');
}

const dealWhen=d=>new Date(d).toLocaleString('pt-BR',{dateStyle:'short',timeStyle:'short'});
const DEAL_ACT={note:'Nota',task:'Tarefa',call:'Ligação',email:'E-mail',meeting:'Reunião'};

/* Valor de <input type="datetime-local"> no horário do navegador. */
function dealLocal(d){return new Date(d-d.getTimezoneOffset()*60000).toISOString().slice(0,16);}

function dealComposer(){
  const amanha=new Date();amanha.setDate(amanha.getDate()+1);amanha.setHours(9,0,0,0);
  return `<form class="deal-composer" novalidate onsubmit="event.preventDefault();addDealActivity(this)">
    <div class="deal-bar"><label>Registrar<select name="type" onchange="dealComposerType(this.form)">
      ${Object.entries(DEAL_ACT).map(([v,t])=>`<option value="${v}">${t}</option>`).join('')}</select></label>
      <label hidden>Quando<input name="due" type="datetime-local" value="${dealLocal(amanha)}"></label>
      <label hidden>Quem faz<select name="assignee">${dealAssignees()}</select></label></div>
    <div data-so-tarefa hidden>${participantsField([])}</div>
    <label>Texto<textarea name="notes" rows="3" maxlength="5000" placeholder="O que aconteceu ou o que precisa ser feito"></textarea></label>
    <div><button type="submit" class="btn-outline">Adicionar</button></div></form>`;
}

function dealAssignees(){
  const dono=_deal.owner,equipe=_team||[];
  return [...(equipe.some(m=>m.id===dono.id)?[]:[dono]),...equipe].map(m=>
    `<option value="${esc(m.id)}"${m.id===dono.id?' selected':''}>${esc(m.name)}${m.id===dono.id?' (responsável)':''}</option>`).join('');
}

function dealComposerType(form){
  for(const campo of ['due','assignee'])form.elements[campo].closest('label').hidden=form.elements.type.value==='note';
  form.querySelector('[data-so-tarefa]').hidden=form.elements.type.value==='note';
}

async function addDealActivity(form){
  const id=_deal.id,f=form.elements,botao=form.querySelector('[type=submit]');
  const type=f.type.value,corpo={type,notes:f.notes.value};
  if(type!=='note'){
    if(!f.due.value){dealNotice('Escolha a data e a hora.',true);f.due.focus();return;}
    corpo.due_at=new Date(f.due.value).toISOString();
    if(f.assignee.value!==_deal.owner.id)corpo.assignee_id=f.assignee.value;
    corpo.participant_ids=readParticipants(form);
  }else if(!f.notes.value.trim()){dealNotice('Escreva a nota antes de salvar.',true);f.notes.focus();return;}
  botao.disabled=true;
  try{
    await dealApi(`/${id}/activities`,'POST',corpo);
    await loadDeal(id,true);
    dealNotice(`${DEAL_ACT[type]} adicionada.`.replace('E-mail adicionada','E-mail adicionado'));
    if(typeof loadTodayFollowupsCount==='function')loadTodayFollowupsCount();
  }catch(e){dealFail(e);}
  finally{botao.disabled=false;}
}

async function dealTask(id,corpo,aviso){
  try{
    await funnelApi('/api/activities/'+id,'PATCH',corpo);
    await loadDeal(_deal.id,true);
    dealNotice(aviso,false,corpo.completed?()=>dealTask(id,{completed:false},'Tarefa reaberta.'):null);
    if(typeof loadTodayFollowupsCount==='function')loadTodayFollowupsCount();
  }catch(e){dealFail(e);}
}

/* Mesma hora, em outro dia a contar de hoje. */
function dealPostponed(quando,dias=1){
  const h=new Date(quando),d=new Date();
  d.setDate(d.getDate()+dias);
  d.setHours(h.getHours(),h.getMinutes(),0,0);
  return d;
}

/* Atalhos do Reagendar: trocam só o dia do campo de data ao lado. */
const dealQuickDates=()=>`<div class="deal-actions" role="group" aria-label="Atalhos de data">${[['Amanhã',1],['Em 3 dias',3],['Em 1 semana',7]].map(([t,n])=>
  `<button type="button" class="btn-outline" onclick="dealQuickDate(this,${n})">${t}</button>`).join('')}</div>`;

function dealQuickDate(botao,dias){
  const campo=botao.closest('form').querySelector('input[type="datetime-local"]');
  campo.value=dealLocal(dealPostponed(campo.value||new Date(),dias));
  campo.focus();
}

async function dealPostpone(id){
  const antes=_deal.activities.find(x=>x.id===id).due_at,quando=dealPostponed(antes);
  const mudar=(due_at,aviso,desfazer)=>funnelApi('/api/activities/'+id,'PATCH',{due_at})
    .then(()=>loadDeal(_deal.id,true)).then(()=>dealNotice(aviso,false,desfazer)).catch(dealFail);
  await mudar(quando.toISOString(),`Adiada para ${dealWhen(quando)}.`,()=>mudar(antes,'Data anterior de volta.',null));
}

async function dealNoAnswer(id){
  try{
    const r=await funnelApi(`/api/activities/${id}/attempt`,'POST',{});
    await loadDeal(_deal.id,true);
    dealNotice(`Sem resposta. Próxima tentativa em ${dealWhen(r.next.due_at)}.`);
    if(typeof loadTodayFollowupsCount==='function')loadTodayFollowupsCount();
  }catch(e){dealFail(e);}
}

function editDealTask(id){
  const a=_deal.activities.find(x=>x.id===id);
  if(a)openActivityEdit(a,()=>loadDeal(_deal.id,true));
}

function openDealActivityDelete(id){
  dealDialog({
    titulo:'Excluir este registro?',acao:'Excluir',perigo:true,campos:'<p>Não dá para desfazer.</p>',
    enviar:async()=>{await dealApi(`/${_deal.id}/activities/${id}`,'DELETE');await loadDeal(_deal.id,true);},
  });
}

function dealTasks(n){
  const abertas=n.activities.filter(a=>a.type!=='note'&&!a.completed_at)
    .sort((a,b)=>new Date(a.due_at)-new Date(b.due_at));
  if(!abertas.length)return '<p class="deal-muted">Nenhuma tarefa marcada.</p>';
  return `<ul class="deal-events">${abertas.map(a=>{
    const atraso=new Date(a.due_at)<new Date();
    return `<li><span><strong>${DEAL_ACT[a.type]||a.type}</strong>${a.notes?`: ${esc(a.notes)}`:''}
      <span class="deal-flag ${atraso?'atraso':''}">${atraso?'Atrasada: ':''}${dealWhen(a.due_at)}</span>
      ${a.owner&&a.owner.id!==n.owner.id?`<span class="deal-flag">Com ${esc(a.owner.name)}</span>`:''}
      ${a.participants?.length?`<span class="deal-flag">${esc(participantsText(a))}</span>`:''}</span>
      ${n.can_edit||a.mine?`<span class="deal-row-act"><button type="button" class="btn-link" onclick="dealTask(${a.id},{completed:true},'Tarefa concluída.')">Concluir</button>
        <button type="button" class="btn-link" onclick="dealNoAnswer(${a.id})">Sem resposta</button>
        <button type="button" class="btn-link" aria-label="Adiar para amanhã" onclick="dealPostpone(${a.id})">Amanhã</button>
        <button type="button" class="btn-link" onclick="editDealTask(${a.id})">Editar</button>
        ${n.can_edit?`<button type="button" class="btn-link deal-danger" onclick="openDealActivityDelete(${a.id})">Excluir</button>`:''}</span>`:''}</li>`;
  }).join('')}</ul>`;
}

/* ══════ LINHA DO TEMPO ══════ */
const DEAL_LINHA={'':'Tudo',note:'Notas',activity:'Atividades',change:'Mudanças',quote:'Orçamentos',email:'E-mails',whatsapp:'WhatsApp',file:'Arquivos'};
let _dealLinha={id:null,tipo:'',itens:null,mais:false};
let _dealLinhaCarga=0;

const _linhaTexto=t=>t?`<br><span class="deal-note">${esc(t)}</span>`:'';

function _linhaItem(i){
  if(i.type==='note')return `<strong>Nota</strong>${_linhaTexto(i.text)}`;
  if(i.type==='activity')return `<strong>${esc(DEAL_ACT[i.kind]||i.kind)}: ${esc((ATV_RESULTADOS[i.outcome]||'concluída').toLowerCase())}</strong>${_linhaTexto(i.text)}`;
  if(i.type==='email'){
    const saiu=i.direction==='out';
    return `<strong>${!saiu?'E-mail recebido de':i.status==='failed'?'E-mail não enviado para':'E-mail enviado para'} ${esc(saiu?i.to:i.from)}</strong>${_linhaTexto(i.subject||'(sem assunto)')}`;
  }
  if(i.type==='whatsapp')return `<strong>Conversa no WhatsApp com ${esc(i.name||contactPhone(i.phone))}</strong>${_linhaTexto(i.text)}
    <br><button type="button" class="btn-link" onclick="openDealConversation(${Number(i.ref)})">Abrir conversa</button>`;
  if(i.kind==='quote_created')return `<a class="btn-link" href="#orcamento-${Number(i.quote_id)}">Orçamento nº ${Number(i.number)}</a> criado, ${dealMoney(i.total_cents)} ${quoteFlag(i.status)}`;
  return esc(dealEventText(i))+(i.file_id&&typeof downloadDealFile==='function'
    ?` <button type="button" class="btn-link" data-nome="${esc(i.detail.name)}" onclick="downloadDealFile(${Number(_deal.id)},${Number(i.file_id)},this.dataset.nome,this)">Baixar</button>`:'');
}

function _linhaLista(){
  const {itens,mais,tipo}=_dealLinha;
  if(!itens)return '<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel curto"></div></div><p class="sr-only" role="status">Carregando histórico…</p>';
  if(!itens.length)return `<p class="deal-muted">${tipo==='whatsapp'?'Nenhuma conversa desta empresa que você possa ver.':'Nada por aqui ainda.'}</p>`;
  return `<ol class="deal-events">${itens.map(i=>`<li><span>${_linhaItem(i)}</span>
    <span class="deal-row-act">${i.author?`<span class="deal-muted">${esc(i.author)}</span>`:''}<time datetime="${esc(i.at)}">${dealWhen(i.at)}</time>
    ${['note','activity'].includes(i.type)&&_deal.can_edit?`<button type="button" class="btn-link deal-danger" onclick="openDealActivityDelete(${Number(i.ref)})">Excluir</button>`:''}</span></li>`).join('')}</ol>
    ${mais?'<div class="deal-actions"><button type="button" class="btn-outline" onclick="loadDealTimeline(true)">Mostrar mais</button></div>':''}`;
}

function dealTimeline(){
  const {tipo}=_dealLinha;
  return `<div class="deal-linha-filtros" role="group" aria-label="Filtrar o histórico">${Object.entries(DEAL_LINHA).map(([v,t])=>
    `<button type="button" class="btn-outline" aria-pressed="${v===tipo}" onclick="setDealTimeline('${v}')">${t}</button>`).join('')}</div>
    <div id="deal-linha">${_linhaLista()}</div>`;
}

function setDealTimeline(tipo){
  _dealLinha={id:_deal.id,tipo,itens:null,mais:false};
  document.getElementById('deal-historico').innerHTML=dealTimeline();
  document.querySelector('.deal-linha-filtros [aria-pressed="true"]')?.focus();
  loadDealTimeline();
}

async function loadDealTimeline(mais=false){
  const carga=++_dealLinhaCarga,linha=_dealLinha,alvo=()=>document.getElementById('deal-linha');
  if(!alvo())return;
  if(linha.tipo==='email'&&typeof window.renderEmails==='function'){
    alvo().innerHTML='';
    window.renderEmails(alvo(),{dealId:linha.id});
    return;
  }
  const p=new URLSearchParams({limit:mais?30:Math.min(100,Math.max(30,linha.itens?.length||0))});
  if(linha.tipo)p.set('type',linha.tipo);
  if(mais)p.set('offset',linha.itens.length);
  try{
    const r=await dealApi(`/${linha.id}/timeline?${p}`);
    if(carga!==_dealLinhaCarga||linha!==_dealLinha||!alvo())return;
    linha.itens=mais?[...linha.itens,...r.items]:r.items;
    linha.mais=r.has_more;
    alvo().innerHTML=_linhaLista();
  }catch(e){
    if(carga!==_dealLinhaCarga||e.message==='not_authenticated'||!alvo())return;
    if(linha.itens)dealFail(e);
    else alvo().innerHTML=`<p class="deal-muted" role="alert">${esc(e.message)} <button type="button" class="btn-link" onclick="loadDealTimeline()">Tentar de novo</button></p>`;
  }
}

function openDealConversation(id){
  _conversaAberta=id;
  nav('conversas');
}

function renderDeal(){
  const n=_deal,aberto=n.status==='open';
  if(_dealLinha.id!==n.id)_dealLinha={id:n.id,tipo:'',itens:null,mais:false};
  n.next_due_at=n.activities.filter(a=>a.type!=='note'&&!a.completed_at&&a.due_at).map(a=>a.due_at).sort()[0]||null;
  const atual=n.pipeline.stages.findIndex(s=>s.id===n.stage_id);
  const etapas=n.pipeline.stages.map((s,i)=>`<li><button type="button" class="${i<atual?'feita':''}"
    ${i===atual?'aria-current="step"':''} ${aberto&&n.can_edit?'':'disabled'} onclick="moveDeal(${n.id},${s.id})">${esc(s.name)}</button></li>`).join('');
  const situacao=aberto?'':n.status==='won'
    ?'<p class="deal-result ganho">Negócio ganho</p>'
    :`<p class="deal-result perdido">Negócio perdido. Motivo: ${esc(n.lost_reason)}</p>`;
  const acoes=!n.can_edit?'<p class="deal-muted">Só o responsável ou um administrador pode alterar este negócio.</p>':(aberto
    ?`<button type="button" class="btn-primary" onclick="closeDeal('won')">Marcar como ganho</button>
      <button type="button" class="btn-outline" onclick="openDealLost()">Marcar como perdido</button>
      <button type="button" class="btn-outline" onclick="openDealForm({deal:true})">Editar</button>`
    :'<button type="button" class="btn-primary" onclick="closeDeal(\'open\')">Reabrir negócio</button>')
    +(n.can_create?'<button type="button" class="btn-outline" onclick="duplicateDeal(this)">Duplicar</button>':'')
    +(n.can_delete?'<button type="button" class="btn-outline deal-danger" onclick="openDealDelete()">Excluir</button>':'');
  const alertas=dealAlerts(n,n.pipeline.stages[atual]);
  const contato=[n.contact?'<button type="button" class="btn-outline" onclick="usarModelo({dealId:_deal.id},_deal.contact)">Usar modelo</button>':'',
    typeof window.openEmailComposer==='function'?'<button type="button" class="btn-outline" onclick="openDealEmail()">Escrever e-mail</button>':''].join('');
  document.getElementById('negocios-body').innerHTML=`
    <a class="btn-link" href="#negocios">Voltar ao funil</a>
    <article class="panel deal-detail">
      <header><h2>${esc(n.title)}</h2><div class="deal-value">${dealMoney(n.value_cents)}</div></header>
      ${n.lead?`<p>Empresa: <button type="button" class="btn-link" onclick="loadLeadIntoView(${n.lead.id})">${esc(n.lead.name)}</button></p>`:'<p class="deal-muted">Sem empresa vinculada</p>'}
      ${n.contact?`<p>Pessoa: ${n.contact.hidden?esc(n.contact.name):`<a class="btn-link" href="#contato-${n.contact.id}">${esc(n.contact.name)}</a>`}${n.contact.phone?`, ${esc(contactPhone(n.contact.phone))}`:''}</p>`:''}
      ${n.expected_close?`<p>${dealForecast(n)}</p>`:''}
      ${n.source?`<p>Origem: ${esc(n.source)}</p>`:''}
      ${ownerAndTags('deal')}
      ${situacao}
      ${alertas?`<div class="deal-flags">${alertas}</div>`:''}
      <ol class="deal-steps" aria-label="Etapas do funil">${etapas}</ol>
      ${contato?`<div class="deal-actions">${contato}</div>`:''}
      <div class="deal-actions">${acoes}</div>
      ${n.can_edit?dealComposer():''}
      ${typeof dealQuotesHtml==='function'?dealQuotesHtml(n):''}
      ${customFieldsView(n.custom_fields)}
      <h3>Tarefas</h3>${dealTasks(n)}
      ${typeof window.renderDealFiles==='function'?'<section id="deal-files" aria-label="Arquivos"></section>':''}
      <h3>Histórico</h3>
      <section id="deal-historico" aria-label="Histórico">${dealTimeline()}</section>
    </article>`;
  window.renderDealFiles?.(document.getElementById('deal-files'),{dealId:n.id,onChange:()=>loadDealTimeline()});
  loadDealTimeline();
}

function openDealEmail(){
  // Sem ver a pessoa, o e-mail abre só com o negócio.
  window.openEmailComposer?.({dealId:_deal.id,contactId:_deal.contact?.hidden?null:_deal.contact?.id||null,leadId:_deal.lead?.id||null});
}

/* O e-mail entra no histórico e pode criar uma tarefa de retorno. */
document.addEventListener('email-enviado',async()=>{
  if(!_deal||!document.querySelector('.view.active #deal-historico'))return;
  await loadDeal(_deal.id,true);
  dealNotice('E-mail enviado.');
});

async function duplicateDeal(botao){
  botao.disabled=true;
  try{
    const novo=await dealApi(`/${_deal.id}/duplicate`,'POST');
    nav('negocio-'+novo.id);
  }catch(e){dealFail(e);botao.disabled=false;}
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
const DEAL_DUP={deal:['Negócio aberto','negocio'],contact:['Pessoa','contato'],company:['Empresa','lead']};

/* `usarRepetido` recebe o cadastro parecido que a pessoa preferiu usar no lugar do novo. */
function dealDialog({titulo,campos,acao,perigo,enviar,largo,usarRepetido}){
  const dlg=document.getElementById('deal-dialog');
  dlg.classList.toggle('largo',!!largo);
  dlg.innerHTML=`<form method="dialog" novalidate>
    <h2 id="deal-dialog-title">${esc(titulo)}</h2>${campos}
    <div class="deal-error" role="alert" hidden></div>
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
      if(ex.duplicates){
        erro.insertAdjacentHTML('beforeend',`<ul>${ex.duplicates.map((d,i)=>`<li>${DEAL_DUP[d.kind][0]}: ${d.id
          ?`<a class="btn-link" href="#${DEAL_DUP[d.kind][1]}-${Number(d.id)}">${esc(d.name)}</a>${usarRepetido&&d.kind!=='deal'?` <button type="button" class="btn-link" data-usar="${i}">Usar este cadastro</button>`:''}`
          :'com outra pessoa da equipe'}</li>`).join('')}</ul>
          <label class="deal-check"><input type="checkbox" name="allow">Cadastrar mesmo assim</label>`);
        erro.querySelectorAll('a').forEach(a=>{a.onclick=()=>dlg.close();});
        erro.querySelectorAll('[data-usar]').forEach(b=>{b.onclick=()=>{erro.hidden=true;erro.textContent='';usarRepetido(form,ex.duplicates[b.dataset.usar]);};});
      }
      const c=ex.campo&&form.elements[ex.campo];
      if(c){c.closest('details')?.setAttribute('open','');c.setAttribute('aria-invalid','true');c.focus();}
    }finally{botao.disabled=false;botao.textContent=acao;}
  };
  dlg.showModal();
}

function _campoInvalido(campo,msg){const e=new Error(msg);e.campo=campo;return e;}

/* ══════ EMPRESA E PESSOA NO FORMULÁRIO ══════ */
/* Procura primeiro; "Criar" só aparece depois da busca, com o nome já digitado.
   Cada bloco está procurando, com um cadastro escolhido (data-id) ou com um novo. */
const DEAL_PICK={
  lead:{rotulo:'Empresa',busca:'Buscar pelo nome ou site',lista:'companies',grupo:'new_company',novo:'Empresa nova',criar:'como empresa nova',campos:[
    ['name','Nome da empresa','maxlength="200"'],['domain','Site (opcional)','maxlength="300" placeholder="empresa.com.br"'],
    ['cnpj','CNPJ (opcional)','maxlength="30"'],['phone','Telefone com DDD (opcional)','type="tel" maxlength="40"']]},
  contact:{rotulo:'Pessoa',busca:'Buscar pelo nome ou e-mail',lista:'contacts',grupo:'new_contact',novo:'Pessoa nova',criar:'como pessoa nova',campos:[
    ['name','Nome da pessoa','maxlength="200"'],['job_title','Cargo (opcional)','maxlength="120"'],
    ['email','E-mail (opcional)','type="email" maxlength="254"'],['phone','Telefone com DDD (opcional)','type="tel" maxlength="40"']]},
};
const _pickCarga={lead:0,contact:0};
let _pickEspera;

const _pickBusca=(tipo,q='')=>`<label><span class="sr-only">${DEAL_PICK[tipo].rotulo}: ${DEAL_PICK[tipo].busca}</span>
    <input type="search" name="${tipo}_q" maxlength="200" autocomplete="off" value="${esc(q)}" placeholder="${DEAL_PICK[tipo].busca}"
      oninput="dealPickSearch(this)" onkeydown="if(event.key==='Enter')event.preventDefault()"></label>
  <div class="deal-pick-lista" aria-live="polite"></div>`;

/* `criar` falso: na edição só dá para escolher cadastro que já existe. */
const _pickEscolhido=c=>`<div class="deal-pick-atual"><strong>${esc(c.name||'Sem nome')}</strong>
  <button type="button" class="btn-link" onclick="dealPickReset(this.closest('[data-pick]'))">Trocar</button></div>`;

const dealPicker=(tipo,c,criar=true)=>`<fieldset class="deal-pick" data-pick="${tipo}"${criar?'':' data-so-escolher'}${c?` data-id="${Number(c.id)}"`:''}>
  <legend>${DEAL_PICK[tipo].rotulo} (opcional)</legend><div data-pick-corpo>${c?_pickEscolhido(c):_pickBusca(tipo)}</div></fieldset>`;

function _pickMostrar(box,html,id=null){
  const tipo=box.dataset.pick;
  _pickCarga[tipo]++;
  if(id)box.dataset.id=id;else delete box.dataset.id;
  box.querySelector('[data-pick-corpo]').innerHTML=html;
}

function dealPickSearch(campo){
  clearTimeout(_pickEspera);
  const box=campo.closest('[data-pick]'),tipo=box.dataset.pick,p=DEAL_PICK[tipo],carga=++_pickCarga[tipo];
  const lista=box.querySelector('.deal-pick-lista'),q=campo.value.trim();
  if(q.length<2){lista.innerHTML='';return;}
  const criar='soEscolher' in box.dataset?'':`<button type="button" class="deal-pick-item deal-pick-novo" onclick="dealPickNew(this.closest('[data-pick]'))">Criar “${esc(q)}” ${p.criar}</button>`;
  _pickEspera=setTimeout(async()=>{
    let html;
    try{
      const achados=(await funnelApi('/api/search?q='+encodeURIComponent(q)))[p.lista];
      html=achados.map(x=>`<button type="button" class="deal-pick-item" data-nome="${esc(x.name)}" onclick="dealPickChoose(this.closest('[data-pick]'),{id:${Number(x.id)},name:this.dataset.nome})">
        <span>${esc(x.name)}</span>${x.detail&&x.detail!==x.name?`<small>${esc(x.detail)}</small>`:''}</button>`).join('')
        ||`<p class="deal-muted">Nenhum cadastro com “${esc(q)}”.</p>`;
    }catch(e){
      if(e.message==='not_authenticated')return;
      html=`<p role="alert">${esc(e.message)}</p>`;
    }
    if(carga===_pickCarga[tipo]&&lista.isConnected)lista.innerHTML=html+criar;
  },250);
}

/* O negócio sem nome recebe o da empresa. */
function _pickTitulo(box,nome){
  const titulo=box.closest('form').elements.title;
  if(box.dataset.pick==='lead'&&!titulo.value.trim())titulo.value=nome;
}

function dealPickChoose(box,c){
  _pickMostrar(box,_pickEscolhido(c),c.id);
  _pickTitulo(box,c.name||'');
  box.querySelector('button').focus();
}

function dealPickReset(box){
  _pickMostrar(box,_pickBusca(box.dataset.pick));
  box.querySelector('input').focus();
}

function dealPickNew(box){
  const p=DEAL_PICK[box.dataset.pick],nome=box.querySelector('input').value.trim();
  _pickMostrar(box,`<p><strong>${p.novo}</strong> <button type="button" class="btn-link" onclick="dealPickReset(this.closest('[data-pick]'))">Voltar para a busca</button></p>
    ${p.campos.map(([campo,texto,extra])=>`<label>${texto}<input name="${p.grupo}.${campo}" autocomplete="off" ${extra}></label>`).join('')}`);
  box.querySelector(`[name="${p.grupo}.name"]`).value=nome;
  _pickTitulo(box,nome);
  box.querySelectorAll('input')[1].focus();
}

/* {id}, {novo:{...}} ou {} quando ficou vazio. */
function readDealPick(form,tipo){
  const box=form.querySelector(`[data-pick="${tipo}"]`),{grupo}=DEAL_PICK[tipo];
  if(!box)return {};
  if(box.dataset.id)return {id:Number(box.dataset.id)};
  const campos=[...box.querySelectorAll(`[name^="${grupo}."]`)];
  if(campos.length){
    const novo=Object.fromEntries(campos.map(c=>[c.name.split('.')[1],c.value.trim()]));
    if(!novo.name)throw _campoInvalido(grupo+'.name','Informe o nome.');
    return {novo};
  }
  if(form.elements[tipo+'_q'].value.trim())throw _campoInvalido(tipo+'_q','Escolha um cadastro da lista, crie um novo ou deixe o campo vazio.');
  return {};
}

function openDealForm({stageId=null,deal=false,lead=null,contact=null}={}){
  const n=deal?_deal:null;
  dealDialog({
    titulo:n?'Editar negócio':'Novo negócio',
    acao:n?'Salvar':'Criar negócio',
    campos:`<label>Nome do negócio<input name="title" maxlength="200" required autofocus
        value="${esc(n?n.title:lead?lead.name:'')}" placeholder="Ex.: Plano anual"></label>
      <label>Valor (R$)<input name="value" inputmode="decimal" placeholder="0,00"
        value="${n?(n.value_cents/100).toLocaleString('pt-BR',{minimumFractionDigits:2}):''}"></label>
      <label>Previsão de fechamento<input type="date" name="expected_close" min="1900-01-01" max="2200-12-31"
        value="${esc(n?.expected_close||'')}"></label>
      ${catalogField('source',{name:'source',label:'Origem do negócio',placeholder:'Ex.: indicação, feira, site',vazio:'Não informada',value:n?.source||''})}
      ${n?dealPicker('lead',n.lead,false):lead?`<p>Empresa: <strong>${esc(lead.name)}</strong></p>`
        :dealPicker('lead',contact?.lead)}
      ${n?dealPicker('contact',n.contact,false):dealPicker('contact',contact)}
      ${n?customFieldsHtml(n.custom_fields):customFieldsSlot('deal')}`,
    usarRepetido:(form,d)=>dealPickChoose(form.querySelector(`[data-pick="${d.kind==='company'?'lead':'contact'}"]`),d),
    enviar:async form=>{
      const title=form.elements.title.value.trim(),cents=parseMoney(form.elements.value.value);
      if(!title)throw _campoInvalido('title','Dê um nome ao negócio.');
      if(cents===null)throw _campoInvalido('value','Valor inválido. Use o formato 2.500,00.');
      const previsao=form.elements.expected_close;
      if(!previsao.validity.valid)throw _campoInvalido('expected_close','Data inválida.');
      const expected_close=previsao.value,source=form.elements.source.value.trim();
      const custom=readCustomFields(form);
      if(n){
        await dealApi('/'+n.id,'PATCH',{title,value_cents:cents,lead_id:readDealPick(form,'lead').id||null,
          contact_id:readDealPick(form,'contact').id||null,expected_close,source,custom});
        await loadDeal(n.id,true);
        return;
      }
      const allow_duplicate=!!form.elements.allow?.checked;
      const empresa=lead?{id:lead.id}:readDealPick(form,'lead'),pessoa=readDealPick(form,'contact');
      const novo=await dealApi('','POST',{title,value_cents:cents,lead_id:empresa.id||null,contact_id:pessoa.id||null,
        new_company:empresa.novo||null,new_contact:pessoa.novo||null,allow_duplicate,custom,expected_close,source,
        stage_id:stageId||(!lead&&!contact&&_board?_board.pipeline.stages[0].id:null)});
      if(lead||contact||_deal||location.hash!=='#negocios'){nav('negocio-'+novo.id);return;}
      _dealStatus='open';
      await loadDeals(true);
      dealNotice('Negócio criado.');
    },
  });
}

const dealReasonField=()=>catalogField('lost_reason',{name:'reason',label:'Motivo',maximo:300,placeholder:'Escolha ou escreva',foco:true});

function dealReason(form){
  const motivo=form.elements.reason.value.trim();
  if(!motivo)throw _campoInvalido('reason','Informe o motivo.');
  return motivo;
}

function openDealLost(){
  dealDialog({
    titulo:'Por que o negócio foi perdido?',acao:'Marcar como perdido',
    campos:dealReasonField(),
    enviar:async form=>{
      await dealApi(`/${_deal.id}/close`,'POST',{status:'lost',reason:dealReason(form)});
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

/* ══════ AÇÕES EM LOTE ══════ */
const DEAL_BULK={
  move:['Mudar etapa','Mover'],won:['Marcar como ganho','Marcar como ganho'],
  lost:['Marcar como perdido','Marcar como perdido'],open:['Reabrir','Reabrir'],delete:['Excluir','Excluir'],
  set_owner:['Trocar responsável','Trocar'],add_tags:['Adicionar etiquetas','Adicionar'],remove_tags:['Tirar etiquetas','Tirar'],
};

function openBulk(action){
  const ids=[..._dealSel],n=ids.length,[titulo,acao]=DEAL_BULK[action];
  const alvo=`${n} negócio${n>1?'s':''}`,marcados=_board.deals.filter(d=>_dealSel.has(d.id));
  const campos={
    move:`<label>Nova etapa<select name="stage" autofocus>${_board.pipelines.map(p=>`<optgroup label="${esc(p.name)}">${p.stages.map(s=>
      `<option value="${s.id}">${esc(s.name)}</option>`).join('')}</optgroup>`).join('')}</select></label>`,
    lost:action==='lost'?dealReasonField():'',
    delete:`<p>${alvo} e o histórico serão apagados. Não dá para desfazer.</p>`,
    set_owner:`${ownerField()}<p>As tarefas em aberto passam para o novo responsável.</p>`,
    add_tags:tagPicks(action,marcados),remove_tags:tagPicks(action,marcados),
  }[action]||`<p>A ação vale para ${alvo}.</p>`;
  dealDialog({
    titulo:`${titulo}: ${alvo}`,acao,campos:campos+bulkConfirmField(n,action==='delete'),perigo:action==='delete',
    enviar:async form=>{
      const corpo={ids,action};
      if(action==='move')corpo.to_stage_id=Number(form.elements.stage.value);
      if(action==='lost')corpo.reason=dealReason(form);
      if(action==='set_owner')corpo.owner_id=readOwner(form);
      if(action.endsWith('_tags'))corpo.tag_ids=readTagPicks(form);
      checkBulkConfirm(form,n);
      const r=await dealApi('/bulk','POST',corpo);
      _dealSel.clear();
      await loadDeals(true);
      dealNotice(`${r.done} negócio(s) alterado(s).`+(r.skipped?` ${r.skipped} não puderam ser alterados.`:''),r.skipped>0);
    },
  });
}

/* ══════ CONFIGURAR FUNIL ══════ */
function stageRow(s={}){
  return `<li data-id="${s.id||''}">
    <label>Etapa<input data-c="name" maxlength="120" value="${esc(s.name||'')}"></label>
    <label>Chance (%)<input data-c="win_probability" type="number" min="0" max="100" value="${s.win_probability??0}"></label>
    <label>Parado após (dias)<input data-c="stale_days" type="number" min="1" max="3650" value="${s.stale_days??''}" placeholder="nunca"></label>
    <span class="deal-row-act"><button type="button" class="btn-outline" aria-label="Subir etapa" onclick="moveStageRow(this,-1)">↑</button>
      <button type="button" class="btn-outline" aria-label="Descer etapa" onclick="moveStageRow(this,1)">↓</button>
      <button type="button" class="btn-outline deal-danger" onclick="removeStageRow(this)">Remover</button></span></li>`;
}

function moveStageRow(botao,passo){
  const li=botao.closest('li'),outro=passo<0?li.previousElementSibling:li.nextElementSibling;
  if(!outro)return;
  if(passo<0)outro.before(li);else outro.after(li);
  botao.focus();
}

function removeStageRow(botao){
  const li=botao.closest('li'),lista=li.parentElement;
  if(lista.children.length===1)return;
  li.remove();
  lista.querySelector('input').focus();
}

function addStageRow(){
  const lista=document.getElementById('stage-rows');
  if(lista.children.length>=20)return;
  lista.insertAdjacentHTML('beforeend',stageRow());
  lista.lastElementChild.querySelector('input').focus();
}

function openPipelineForm(){
  const p=_board.pipeline;
  dealDialog({
    titulo:'Configurar funil',acao:'Salvar',largo:true,
    campos:`<label>Nome do funil<input name="name" maxlength="120" required autofocus value="${esc(p.name)}"></label>
      <ol id="stage-rows" class="stage-rows">${p.stages.map(stageRow).join('')}</ol>
      <div class="deal-actions"><button type="button" class="btn-outline" onclick="addStageRow()">Adicionar etapa</button>
        ${_board.pipelines.length>1?'<button type="button" class="btn-outline deal-danger" onclick="openPipelineDelete()">Excluir funil</button>':''}</div>`,
    enviar:async form=>{
      const name=form.elements.name.value.trim();
      if(!name)throw _campoInvalido('name','Dê um nome ao funil.');
      const invalido=(campo,msg)=>{campo.setAttribute('aria-invalid','true');campo.focus();throw new Error(msg);};
      const stages=[...form.querySelectorAll('#stage-rows li')].map(li=>{
        const c=k=>li.querySelector(`[data-c="${k}"]`);
        if(!c('name').value.trim())invalido(c('name'),'Dê um nome a cada etapa.');
        for(const k of ['win_probability','stale_days'])
          if(!c(k).checkValidity()||(k==='win_probability'&&c(k).value===''))
            invalido(c(k),k==='stale_days'?'Use de 1 a 3650 dias, ou deixe vazio.':'A chance vai de 0 a 100.');
        return {id:Number(li.dataset.id)||null,name:c('name').value,
          win_probability:Number(c('win_probability').value),stale_days:Number(c('stale_days').value)||null};
      });
      await funnelApi('/api/pipelines/'+p.id,'PUT',{name,stages});
      await loadDeals(true);
      dealNotice('Funil salvo.');
    },
  });
}

function openPipelineNew(){
  dealDialog({
    titulo:'Novo funil',acao:'Criar funil',
    campos:`<label>Nome<input name="name" maxlength="120" required autofocus placeholder="Ex.: Parcerias"></label>
      <p>Ele começa com quatro etapas, que você pode mudar depois.</p>`,
    enviar:async form=>{
      const name=form.elements.name.value.trim();
      if(!name)throw _campoInvalido('name','Dê um nome ao funil.');
      _dealPipe=(await funnelApi('/api/pipelines','POST',{name})).id;
      clearDealFilter();
    },
  });
}

function openPipelineDelete(){
  const p=_board.pipeline;
  document.getElementById('deal-dialog').close();
  dealDialog({
    titulo:`Excluir o funil ${p.name}?`,acao:'Excluir',perigo:true,campos:'<p>Não dá para desfazer.</p>',
    enviar:async()=>{await funnelApi('/api/pipelines/'+p.id,'DELETE');_dealPipe=null;await loadDeals();},
  });
}

/* Botão da ficha da empresa. */
function dealFromLead(){
  const nome=document.querySelector('[data-deal-lead]')?.dataset.dealLead||'';
  openDealForm({lead:{id:currentLeadId,name:nome}});
}
