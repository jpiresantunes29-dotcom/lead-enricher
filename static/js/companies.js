/* Empresas (#empresas): a lista da equipe, com filtros, seleção e ações em lote.
   O modo Planilha é a tela #sheet (sheet.js), que mostra o mesmo seletor de modo.
   Usa de app.js: authFetch, esc, nav, logoHtml, tierBadgeHtml, STAGE_*, _empTxt e o resumo rápido;
   de deals.js: funnelApi, dealDialog, dealNotice, dealFail, openDealForm e _campoInvalido;
   de tags.js: etiquetas, responsável e a confirmação do lote; de filters.js: o filtro avançado;
   de custom-fields.js: os campos personalizados. A ficha (company-page.js) usa daqui
   openCompanyForm e openCompanyMergePick. */

/* ══════ ESTADO ══════ */
const COMPANY_NOFILTER={q:'',stage:'',tier:'',owner_id:'',tag_id:'',created_by:'',email_provider:'',hosting:'',open_deal:'',has_cnpj:'',no_contact:'',created_from:'',created_to:''};
/* Oportunidade, ganho e perdido agora são assunto de Negócios. */
const COMPANY_OLD_STAGES=['oportunidade','ganho','perdido'];
/* Ordem: [nome, sentido ao escolher]. */
const COMPANY_SORT={created:['Mais recentes','desc'],activity:['Última atividade','desc'],name:['Nome','asc'],domain:['Site','asc'],
  tier:['Tier','asc'],stage:['Situação','asc'],employees:['Pessoas na empresa','desc']};
const COMPANY_TIERS=[['1','Tier 1'],['2','Tier 2'],['3','Tier 3'],['4','Tier 4'],['none','Sem tier'],['review','A revisar']];
let _companyFilter={...COMPANY_NOFILTER};
/* Filtro avançado em uso: {definition,saved} ou null. */
let _companyAdv=null;
let _companySort={by:'created',dir:'desc'};
let _companyPage=1;
let _companyPer=50;
let _companyMore=false;
let _companyList=null;
let _companyOptions=null;
/* Guarda a linha, para o lote valer também para o que foi marcado em outra página. */
const _companySel=new Map();
let _companyEl=null;
let _companyCarga=0;
let _companyEspera=null;

const companyApi=(path='',method,body)=>funnelApi('/api/companies'+path,method,body);
const companyCount=n=>`${n.toLocaleString('pt-BR')} ${n===1?'empresa':'empresas'}`;
const companyActive=()=>Object.keys(COMPANY_NOFILTER).filter(k=>_companyFilter[k]);
const companyDate=d=>d?new Date(d).toLocaleDateString('pt-BR',{day:'2-digit',month:'2-digit',year:'2-digit'}):'';

function companyParams(){
  const p=new URLSearchParams();
  for(const k of companyActive())p.set(k,_companyFilter[k]);
  return _companyAdv?filterQuery(p,_companyAdv.definition,_companyAdv.saved):p;
}

/* ══════ MODO ══════ */
function companyModes(atual){
  const modo=(id,rota,nome)=>`<button type="button" class="seg-btn${atual===id?' active':''}" aria-pressed="${atual===id}" onclick="nav('${rota}')">${nome}</button>`;
  return `<div class="seg company-modes" role="group" aria-label="Modo de ver as empresas">${modo('list','empresas','Lista')}${modo('sheet','sheet','Planilha')}</div>`;
}

/* ══════ CARGA ══════ */
/* Abre a tela já filtrada, a partir de outra tela. */
function openCompanies(filtros={}){
  _companyFilter={...COMPANY_NOFILTER,...filtros};
  _companyAdv=null;
  _companyPage=1;
  _companySel.clear();
  nav('empresas');
}

async function loadCompanyList(el){
  if(el)_companyEl=el;
  if(!_companyEl)return;
  _companySel.clear();
  _companyEl.innerHTML=`<p class="deal-notice" role="status" hidden></p>${companyModes('list')}
    <div data-c="filtros"></div><div data-c="avancado"></div><div data-c="aviso"></div><div data-c="lista"></div>`;
  renderCompanyFilters();
  renderCompanyAdvanced();
  await Promise.all([refreshCompanies(),loadCompanyOptions()]);
}
const _companyParte=nome=>_companyEl?.querySelector(`[data-c="${nome}"]`);

async function loadCompanyOptions(){
  try{_companyOptions=await companyApi('/options');}
  catch(_){return;/* os filtros continuam com as escolhas fixas */}
  const foco=document.activeElement?.closest?.('.company-filters')?document.activeElement.name:'';
  const digitado=_companyEl?.querySelector('.company-filters [name=q]')?.value;
  renderCompanyFilters();
  const form=_companyEl?.querySelector('.company-filters');
  if(!form)return;
  if(digitado!==undefined)form.elements.q.value=digitado;
  if(foco){
    const campo=form.elements[foco];
    campo?.focus();
    if(foco==='q')campo.setSelectionRange(campo.value.length,campo.value.length);
  }
  const sem=_companyOptions.tiers.none||0;
  _companyParte('aviso').innerHTML=sem?`<div class="classif-callout"><span><b>${companyCount(sem)} sem tier.</b></span>
    <button type="button" class="set-btn primary" onclick="classifyCompanies(this)">Classificar agora</button></div>`:'';
}

/* Recarrega só a lista: os filtros ficam como estão e o foco não se perde. */
async function refreshCompanies(silencioso=false){
  const carga=++_companyCarga,lista=_companyParte('lista');
  if(!lista)return;
  if(!silencioso)lista.innerHTML='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando empresas…</p>';
  lista.setAttribute('aria-busy','true');
  const p=companyParams();
  p.set('sort',_companySort.by);p.set('dir',_companySort.dir);
  p.set('page',_companyPage);p.set('per_page',_companyPer);
  try{
    const dados=await companyApi('?'+p);
    if(carga!==_companyCarga)return;
    if(!dados.companies.length&&dados.total&&_companyPage>1){
      _companyPage=Math.ceil(dados.total/_companyPer);
      return refreshCompanies(silencioso);
    }
    _companyList=dados;
    renderCompanyAdvanced(dados.filter_warnings);
    renderCompanies();
  }catch(e){
    if(carga!==_companyCarga||e.message==='not_authenticated')return;
    lista.innerHTML=_dealErro(e.message,'refreshCompanies()');
  }finally{
    if(carga===_companyCarga)lista.removeAttribute('aria-busy');
  }
}

async function reloadCompanies(){
  _companySel.clear();
  await Promise.all([refreshCompanies(true),loadCompanyOptions()]);
}

/* A janela do tier mudou uma empresa: a linha acompanha. */
function companyChanged(){
  if(_companyEl?.closest('.view')?.classList.contains('active')){refreshCompanies(true);loadCompanyOptions();}
}

/* ══════ FILTROS ══════ */
const _companyOpcoes=(lista,atual)=>lista.map(([v,t])=>`<option value="${esc(v)}" ${String(v)===atual?'selected':''}>${esc(t)}</option>`).join('');

/* A escolha atual continua na lista mesmo que nenhuma empresa a use mais. */
function _companyProvedores(chave,campo,vazio){
  const lista=(_companyOptions?.[chave]||[]).map(o=>[o.value,`${o.value==='none'?vazio:o.value} (${o.count})`]);
  const atual=_companyFilter[campo];
  if(atual&&!lista.some(([v])=>v===atual))lista.push([atual,atual==='none'?vazio:atual]);
  return [['','Todos'],...lista];
}

function companyStageOptions(){
  const o=_companyOptions?.stages,atual=_companyFilter.stage;
  const item=s=>[s,(STAGE_LABELS[s]||s)+(o?` (${o[s]||0})`:'')];
  const novas=STAGE_ORDER.filter(s=>!COMPANY_OLD_STAGES.includes(s));
  const antigas=COMPANY_OLD_STAGES.filter(s=>!o||o[s]||atual===s);
  return _companyOpcoes([['','Todas'],...novas.map(item)],atual)
    +(antigas.length||atual==='antigas'?`<optgroup label="Antigas, hoje em Negócios">${_companyOpcoes([['antigas','Todas as antigas'],...antigas.map(item)],atual)}</optgroup>`:'');
}

function companyPeopleOptions(campo,chave){
  const atual=_companyFilter[campo],donos=_companyOptions?.[chave]||[];
  const lista=[['','Qualquer pessoa'],['me','Eu'],...donos.filter(d=>!d.me).map(d=>[d.id,`${d.name} (${d.count})`])];
  if(atual&&!lista.some(([v])=>v===atual))lista.push([atual,'Pessoa escolhida']);
  return _companyOpcoes(lista,atual);
}

function companyTagOptions(){
  const atual=_companyFilter.tag_id,lista=[['','Todas'],...(_companyOptions?.tags||[]).map(t=>[String(t.id),`${t.name} (${t.count})`])];
  if(atual&&!lista.some(([v])=>v===atual))lista.push([atual,'Etiqueta escolhida']);
  return _companyOpcoes(lista,atual);
}

/* ══════ FILTRO AVANÇADO ══════ */
function renderCompanyAdvanced(warnings){
  const alvo=_companyParte('avancado');
  if(alvo)alvo.innerHTML=filterBar({adv:_companyAdv,entity:'company',warnings,abrir:'openCompanyAdvanced()',tirar:'setCompanyAdvanced(null)'});
}

function setCompanyAdvanced(definition,saved){
  _companyAdv=definition?{definition,saved}:null;
  _companyPage=1;
  _companySel.clear();
  renderCompanyAdvanced();
  return refreshCompanies(true);
}

function openCompanyAdvanced(){
  openFilterBuilder({entity:'company',...(_companyAdv||{}),onApply:setCompanyAdvanced});
  document.getElementById('deal-dialog-title').textContent='Filtrar empresas';
}

function renderCompanyFilters(){
  const alvo=_companyParte('filtros'),f=_companyFilter,o=_companyOptions;
  if(!alvo)return;
  const campo=(nome,rotulo,opcoes)=>`<label>${rotulo}<select name="${nome}">${opcoes}</select></label>`;
  const simNao=[['','Tanto faz'],['true','Com'],['false','Sem']];
  const tiers=COMPANY_TIERS.map(([v,t])=>[v,t+(o?` (${v==='review'?o.review:o.tiers[v]||0})`:'')]);
  alvo.innerHTML=`<form class="company-filters" role="search" onsubmit="event.preventDefault();applyCompanyFilters(this)" onchange="applyCompanyFilters(this)">
    <div class="deal-bar">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Nome, site ou CNPJ" autocomplete="off" oninput="typeCompanyFilter()"></label>
      ${campo('stage','Situação',companyStageOptions())}
      ${campo('tier','Tier',_companyOpcoes([['','Todos'],...tiers],f.tier))}
      ${campo('owner_id','Responsável',companyPeopleOptions('owner_id','owners'))}
      ${campo('tag_id','Etiqueta',companyTagOptions())}
      ${campo('sort','Ordenar por',_companyOpcoes(Object.entries(COMPANY_SORT).map(([v,[t]])=>[v,t]),_companySort.by))}
    </div>
    <details class="company-more" ${_companyMore?'open':''} ontoggle="_companyMore=this.open"><summary>Mais filtros</summary>
      <div class="deal-bar">
        ${campo('email_provider','E-mail da empresa',_companyOpcoes(_companyProvedores('email_providers','email_provider','Não encontrado'),f.email_provider))}
        ${campo('hosting','Hospedagem',_companyOpcoes(_companyProvedores('hostings','hosting','Não encontrada'),f.hosting))}
        ${campo('open_deal','Negócio aberto',_companyOpcoes(simNao,f.open_deal))}
        ${campo('has_cnpj','CNPJ',_companyOpcoes(simNao,f.has_cnpj))}
        ${campo('no_contact','Contato',_companyOpcoes([['','Tanto faz'],['true','Ainda sem contato'+(o?` (${o.no_contact})`:'')]],f.no_contact))}
        ${campo('created_by','Cadastrada por',companyPeopleOptions('created_by','creators'))}
        <label>Cadastrada de<input name="created_from" type="date" min="2000-01-01" max="2200-12-31" value="${esc(f.created_from)}"></label>
        <label>Até<input name="created_to" type="date" min="2000-01-01" max="2200-12-31" value="${esc(f.created_to)}"></label>
      </div>
    </details></form>`;
}

function typeCompanyFilter(){
  clearTimeout(_companyEspera);
  _companyEspera=setTimeout(()=>applyCompanyFilters(_companyEl.querySelector('.company-filters')),350);
}

function applyCompanyFilters(form){
  clearTimeout(_companyEspera);
  if(!form)return;
  const novo={};
  for(const k of Object.keys(COMPANY_NOFILTER))novo[k]=form.elements[k].value.trim();
  const ordem=form.elements.sort.value;
  const mudouOrdem=ordem!==_companySort.by,mudou=Object.keys(novo).some(k=>novo[k]!==_companyFilter[k]);
  if(!mudou&&!mudouOrdem)return;
  if(mudouOrdem)_companySort={by:ordem,dir:COMPANY_SORT[ordem][1]};
  if(mudou)_companySel.clear();
  _companyFilter=novo;
  _companyPage=1;
  dealNotice('');
  refreshCompanies(true);
}

function clearCompanyFilter(campo){
  if(campo)_companyFilter[campo]='';
  else{_companyFilter={...COMPANY_NOFILTER};_companyAdv=null;renderCompanyAdvanced();}
  _companyPage=1;
  _companySel.clear();
  renderCompanyFilters();
  refreshCompanies(true);
  _companyEl.querySelector('.company-filters [name=q]').focus();
}

function sortCompanies(by){
  _companySort=_companySort.by===by?{by,dir:_companySort.dir==='asc'?'desc':'asc'}:{by,dir:COMPANY_SORT[by][1]};
  _companyPage=1;
  _companyEl.querySelector('.company-filters').elements.sort.value=by;
  refreshCompanies(true).then(()=>_companyEl.querySelector(`[data-sort="${by}"]`)?.focus());
}

/* Um botão por filtro ligado: o clique tira só aquele. */
function companyChips(){
  const f=_companyFilter,dia=v=>v.split('-').reverse().join('/');
  const pessoa=(v,chave)=>v==='me'?'eu':_companyOptions?.[chave]?.find(d=>d.id===v)?.name||'pessoa escolhida';
  const nome={
    q:v=>`Busca: ${v}`,
    stage:v=>`Situação: ${v==='antigas'?'todas as antigas':STAGE_LABELS[v]||v}`,
    tier:v=>COMPANY_TIERS.find(t=>t[0]===v)?.[1]||v,
    owner_id:v=>`Responsável: ${pessoa(v,'owners')}`,
    created_by:v=>`Cadastrada por: ${pessoa(v,'creators')}`,
    tag_id:v=>`Etiqueta: ${_companyOptions?.tags?.find(t=>String(t.id)===v)?.name||'escolhida'}`,
    email_provider:v=>`E-mail: ${v==='none'?'não encontrado':v}`,
    hosting:v=>`Hospedagem: ${v==='none'?'não encontrada':v}`,
    open_deal:v=>v==='true'?'Com negócio aberto':'Sem negócio aberto',
    has_cnpj:v=>v==='true'?'Com CNPJ':'Sem CNPJ',
    no_contact:()=>'Ainda sem contato',
    created_from:v=>`Desde ${dia(v)}`,created_to:v=>`Até ${dia(v)}`,
  };
  return companyActive().map(k=>{
    const t=esc(nome[k](f[k]));
    return `<button type="button" class="company-chip" aria-label="Tirar o filtro ${t}" onclick="clearCompanyFilter('${k}')"><span>${t}</span><span aria-hidden="true">×</span></button>`;
  }).join('');
}

/* ══════ LISTA ══════ */
function companyStage(c){
  const s=c.stage||'novo',antiga=COMPANY_OLD_STAGES.includes(s);
  return `<span class="stage-chip" data-stage="${esc(s)}">${esc(STAGE_LABELS[s]||s)}</span>${
    antiga&&!c.deals?`<button type="button" class="btn-link" onclick="companyDeal(${c.id})">Criar negócio</button>`:''}`;
}

function companyDeals(c){
  if(c.open_deals===1)return `<a class="btn-link" href="#negocio-${c.open_deal_id}">1 aberto</a>`;
  if(c.open_deals)return `<a class="btn-link" href="#lead-${c.id}">${c.open_deals} abertos</a>`;
  return c.deals?`<span class="company-dim">${c.deals} ${c.deals===1?'encerrado':'encerrados'}</span>`:'';
}

function companyRow(c){
  const nome=esc(c.name||'Sem nome'),quem=c.decision_maker,pessoas=_empTxt(c);
  /* Campo vazio some no cartão do celular; na tabela mostra um traço. */
  const td=(rotulo,html,cls='')=>`<td data-l="${rotulo}" class="${cls}${html?'':' vazio'}">${html?`<div>${html}</div>`:'<span aria-hidden="true">–</span>'}</td>`;
  const segunda=t=>t?`<small title="${esc(t)}">${esc(t)}</small>`:'';
  const texto=t=>`<span title="${esc(t)}">${esc(t)}</span>`;
  return `<tr class="${_companySel.has(c.id)?'marcada':''}">
    <td class="contact-pick"><label><input type="checkbox" data-sel="${c.id}" aria-label="Selecionar ${nome}" ${_companySel.has(c.id)?'checked':''} onchange="toggleCompany(${c.id},this.checked)"></label></td>
    <td class="company-name"><div>${logoHtml(c.domain,c.name,'sm')}<span><a href="#lead-${c.id}" title="${nome}">${nome}</a>${segunda([c.domain,c.cnpj].filter(Boolean).join(' · '))}${
      c.status==='imported'?'<span class="deal-flag">Ainda não analisada</span>':''}${c.tags?.length?tagChips(c.tags,2):''}</span></div></td>
    ${td('Responsável',texto(c.owner.name))}
    ${td('Situação',companyStage(c),'company-stage')}
    ${td('Tier',tierBadgeHtml(c,{leadId:c.id}))}
    ${td('E-mail e hospedagem',(c.email_provider?texto(c.email_provider):'')+segunda(c.hosting))}
    ${td('Quem decide',quem?texto(quem.name)+segunda(quem.title):'')}
    ${td('Negócios',companyDeals(c))}
    ${td('Pessoas',pessoas?texto(pessoas):'')}
    ${td('Última atividade',companyDate(c.last_activity_at))}
    ${td('Cadastro',companyDate(c.created_at)+segunda(c.created_by))}
    <td class="company-act"><div><button type="button" class="hist-btn" aria-label="Resumo de ${nome}" onclick="companySummary(${c.id})">Resumo</button>${
      c.can_delete?`<button type="button" class="hist-btn danger" aria-label="Excluir ${nome}" title="Excluir" onclick="openCompanyDelete([${c.id}])"><span aria-hidden="true">✕</span><b>Excluir</b></button>`:''}</div></td></tr>`;
}

function renderCompanies(){
  const alvo=_companyParte('lista'),{companies,total}=_companyList;
  if(!alvo)return;
  const ativos=companyActive().length+(_companyAdv?1:0),n=_companySel.size,pode=_companyOptions?.can||{create:true,edit:true,export:true};
  const paginas=Math.max(1,Math.ceil(total/_companyPer));
  if(!total&&!ativos){
    alvo.innerHTML=`<div class="panel"><div class="muted-box">Nenhuma empresa por aqui ainda. Traga a primeira pelo site, pelo CNPJ ou por uma planilha.
      <button type="button" class="empty-cta" onclick="openAddCompanies()">Adicionar empresas</button></div></div>`;
    return;
  }
  const th=(rotulo,by)=>{
    if(!by)return `<th scope="col">${rotulo}</th>`;
    const on=_companySort.by===by,sobe=_companySort.dir==='asc';
    return `<th scope="col" ${on?`aria-sort="${sobe?'ascending':'descending'}"`:''}><button type="button" class="th-sort${on?' on':''}" data-sort="${by}" onclick="sortCompanies('${by}')">${rotulo}${on?`<span aria-hidden="true">${sobe?' ↑':' ↓'}</span>`:''}</button></th>`;
  };
  const pagina=companies.length&&companies.every(c=>_companySel.has(c.id));
  alvo.innerHTML=`
    <div class="company-tools">
      <strong role="status">${companyCount(total)}</strong>
      ${companyChips()}${ativos?'<button type="button" class="btn-link" onclick="clearCompanyFilter()">Limpar filtros</button>':''}
      ${pode.export?`<button type="button" class="btn-outline company-export" ${total?'':'disabled'} onclick="exportCompanies(this)">Exportar planilha</button>`:''}
    </div>
    ${n?`<div class="deal-bar deal-bulk" role="group" aria-label="Ações nas empresas marcadas"><strong>${n} selecionada${n>1?'s':''}</strong>
      <button type="button" class="btn-outline" onclick="openCompanyDeals()">Criar negócio</button>
      ${pode.edit?`<button type="button" class="btn-outline" onclick="openCompanyBulk('set_owner')">Trocar responsável</button>
      <button type="button" class="btn-outline" onclick="openCompanyBulk('add_tags')">Pôr etiqueta</button>
      <button type="button" class="btn-outline" onclick="openCompanyBulk('remove_tags')">Tirar etiqueta</button>`:''}
      ${pode.merge&&n===2?'<button type="button" class="btn-outline" onclick="openCompanyMergeSelected()">Unir as duas</button>':''}
      ${pode.export?'<button type="button" class="btn-outline" onclick="exportCompanies(this,true)">Exportar planilha</button>':''}
      <button type="button" class="btn-outline deal-danger" onclick="openCompanyDelete()">Excluir</button>
      <button type="button" class="btn-link" onclick="toggleCompany(null,false,true)">Limpar seleção</button></div>`:''}
    ${companies.length?`<label class="company-all"><input type="checkbox" ${pagina?'checked':''} onchange="toggleCompany(null,this.checked)">Selecionar página</label>
    <div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Lista de empresas"><table class="lead-tbl company-tbl">
      <thead><tr><th scope="col" class="contact-pick"><label><input type="checkbox" aria-label="Selecionar página" ${pagina?'checked':''} onchange="toggleCompany(null,this.checked)"></label></th>
        ${th('Empresa','name')}${th('Responsável')}${th('Situação','stage')}${th('Tier','tier')}${th('E-mail e hospedagem')}${th('Quem decide')}${th('Negócios')}${th('Pessoas','employees')}${th('Última atividade','activity')}${th('Cadastro','created')}
        <th scope="col"><span class="sr-only">Ações</span></th></tr></thead>
      <tbody>${companies.map(companyRow).join('')}</tbody></table></div>
    <div class="deal-bar contact-pages">
      <label class="company-per">Por página<select onchange="companyPerPage(Number(this.value))">${[25,50,100,200].map(q=>`<option ${q===_companyPer?'selected':''}>${q}</option>`).join('')}</select></label>
      ${paginas>1?`<button type="button" class="btn-outline" ${_companyPage>1?'':'disabled'} onclick="companyGo(${_companyPage-1})">Anterior</button>
      <span>Página ${_companyPage} de ${paginas}</span>
      <button type="button" class="btn-outline" ${_companyPage<paginas?'':'disabled'} onclick="companyGo(${_companyPage+1})">Próxima</button>`:''}</div>`
    :'<div class="panel"><div class="muted-box">Nenhuma empresa com esses filtros. <button type="button" class="empty-cta" onclick="clearCompanyFilter()">Limpar filtros</button></div></div>'}`;
}

function companyGo(n){_companyPage=n;refreshCompanies(true);window.scrollTo({top:0});}
function companyPerPage(n){_companyPer=n;_companyPage=1;refreshCompanies(true);}

function toggleCompany(id,marcar,todas=false){
  if(todas)_companySel.clear();
  else _companyList.companies.filter(c=>id===null||c.id===id).forEach(c=>marcar?_companySel.set(c.id,c):_companySel.delete(c.id));
  renderCompanies();
  const alvo=id===null?'.company-tbl thead input':`.company-tbl [data-sel="${id}"]`;
  _companyEl.querySelector(alvo)?.focus();
}

/* ══════ RESUMO RÁPIDO ══════ */
async function companySummary(id){
  const corpo=document.getElementById('lead-summary-body');
  corpo.innerHTML='<div class="muted-box" role="status">Carregando…</div>';
  document.getElementById('lead-summary-modal').classList.add('open');
  try{
    const lead=await funnelApi('/api/leads/'+Number(id));
    corpo.innerHTML=renderLeadSummary(lead);
    if(lead.ai_summary)_resumoNoPopup(lead);
  }catch(e){
    if(e.message==='not_authenticated')closeLeadSummary();
    else corpo.innerHTML=_dealErro(e.message,`companySummary(${Number(id)})`);
  }
}

/* ══════ AÇÕES ══════ */
async function classifyCompanies(botao){
  botao.disabled=true;botao.textContent='Classificando…';
  try{
    const r=await funnelApi('/api/tiers/reclassificar','POST');
    await reloadCompanies();
    dealNotice(`${companyCount(r.reclassificados)} com o tier conferido.`);
  }catch(e){
    botao.disabled=false;botao.textContent='Classificar agora';
    dealFail(e);
  }
}

function companyDeal(id){
  const c=_companyList.companies.find(x=>x.id===id);
  if(c)openDealForm({lead:{id:c.id,name:c.name||''}});
}

/* Um negócio por empresa. Quem já tem negócio aberto é pulado pelo próprio servidor. */
async function openCompanyDeals(){
  const alvo=[..._companySel.values()],n=alvo.length;
  if(n===1&&!alvo[0].open_deals){openDealForm({lead:{id:alvo[0].id,name:alvo[0].name||''}});return;}
  let funis;
  try{funis=await funnelApi('/api/pipelines');}catch(e){dealFail(e);return;}
  dealDialog({
    titulo:`Criar negócio: ${companyCount(n)}`,acao:'Criar negócios',
    campos:`<p>Cada empresa ganha um negócio com o nome dela, sem valor e com você como responsável. Quem já tem negócio aberto fica de fora.</p>
      <label>Etapa<select name="stage" autofocus>${funis.map(p=>`<optgroup label="${esc(p.name)}">${p.stages.map(s=>`<option value="${s.id}">${esc(s.name)}</option>`).join('')}</optgroup>`).join('')}</select></label>
      ${bulkConfirmField(n)}`,
    enviar:async form=>{
      checkBulkConfirm(form,n);
      const stage_id=Number(form.elements.stage.value);
      let feitos=0,pulados=0,falha='';
      for(const c of alvo){
        try{await funnelApi('/api/deals','POST',{title:(c.name||'Negócio').slice(0,200),lead_id:c.id,stage_id});feitos++;}
        catch(e){
          if(e.message==='not_authenticated')throw e;
          if(e.duplicates){pulados++;continue;}
          falha=e.message;break;
        }
      }
      await reloadCompanies();
      dealNotice(`${feitos} negócio(s) criado(s).`+(pulados?` ${pulados} já tinha(m) negócio aberto.`:'')+(falha?` Paramos aqui: ${falha}`:''),!!falha);
    },
  });
}

function openCompanyDelete(ids){
  const alvo=ids||[..._companySel.keys()],n=alvo.length;
  const uma=n===1&&(_companyList.companies.find(c=>c.id===alvo[0])||_companySel.get(alvo[0]));
  dealDialog({
    titulo:uma?`Excluir ${uma.name||'esta empresa'}?`:`Excluir ${companyCount(n)}?`,acao:'Excluir',perigo:true,
    campos:`<p>Os dados, as atividades e as conversas ${n===1?'da empresa':'das empresas'} serão apagados. Os negócios e as pessoas continuam, sem a empresa. Não dá para desfazer.</p>${ids?'':bulkConfirmField(n,true)}`,
    enviar:async form=>{
      checkBulkConfirm(form,n);
      const r=await funnelApi('/api/sheet/rows/delete','POST',{ids:alvo});
      await reloadCompanies();
      dealNotice(r.deleted===1?'Empresa excluída.':`${r.deleted} empresas excluídas.`);
    },
  });
}

/* ══════ RESPONSÁVEL E ETIQUETAS EM LOTE ══════ */
async function openCompanyBulk(action){
  const alvo=[..._companySel.values()],n=alvo.length;
  if(n>1000){dealNotice('Marque até 1000 empresas por vez.',true);return;}
  await loadChoices();
  const dono=action==='set_owner';
  dealDialog({
    titulo:`${{set_owner:'Trocar responsável',add_tags:'Pôr etiqueta',remove_tags:'Tirar etiqueta'}[action]}: ${companyCount(n)}`,
    acao:{set_owner:'Trocar',add_tags:'Pôr etiqueta',remove_tags:'Tirar etiqueta'}[action],
    campos:`${dono?`${ownerField()}<p>As tarefas em aberto do responsável atual passam junto. Os negócios continuam com quem estão.</p>`:tagPicks(action,alvo)}${bulkConfirmField(n)}`,
    enviar:async form=>{
      const corpo={ids:alvo.map(c=>c.id),action,...(dono?{owner_id:readOwner(form)}:{tag_ids:readTagPicks(form)})};
      checkBulkConfirm(form,n);
      const r=await companyApi('/bulk','POST',corpo);
      await reloadCompanies();
      dealNotice(`${companyCount(r.done)} ${r.done===1?'alterada':'alteradas'}.`+(r.skipped?` ${companyCount(r.skipped)} ficou de fora: não existe mais ou você não pode alterar.`:''));
    },
  });
}

/* ══════ CADASTRAR E EDITAR ══════ */
/* `c` é {id,company,custom_fields} da ficha; sem ele, é empresa nova. */
function openCompanyForm(c=null,aoSalvar=null){
  const antes=c?.company||{},v=k=>esc(antes[k]||'');
  dealDialog({
    titulo:c?'Editar empresa':'Nova empresa',acao:c?'Salvar':'Cadastrar',
    campos:`<label>Nome<input name="name" maxlength="200" required autofocus autocomplete="off" value="${v('name')}"></label>
      <label>Site<input name="site" maxlength="300" inputmode="url" autocomplete="off" placeholder="empresa.com.br" value="${v('site')}"></label>
      <label>CNPJ<input name="cnpj" maxlength="30" autocomplete="off" placeholder="00.000.000/0000-00" value="${v('cnpj')}"></label>
      <div data-dup role="status" hidden></div>
      <label>Telefone com DDD<input name="phone" type="tel" maxlength="40" autocomplete="off" value="${v('phone')}"></label>
      <label>Cidade<input name="city" maxlength="200" autocomplete="off" placeholder="Ex.: Curitiba, PR" value="${v('city')}"></label>
      <label>Setor<input name="sector" maxlength="200" autocomplete="off" placeholder="Ex.: Alimentação" value="${v('sector')}"></label>
      ${c?.company.site?'<p class="deal-muted">Ao trocar o site, o que a análise achou no antigo sai da ficha.</p>':''}
      ${c?customFieldsHtml(c.custom_fields):customFieldsSlot('company')}`,
    enviar:async form=>{
      const e=form.elements,dados={};
      for(const k of ['name','site','cnpj','phone','city','sector']){
        const novo=e[k].value.trim();
        // Só vai o que mudou: um dado antigo fora do formato não impede de salvar o resto.
        if(!c||novo!==(antes[k]||''))dados[k]=novo;
      }
      if(!e.name.value.trim())throw _campoInvalido('name','Informe o nome.');
      dados.custom=readCustomFields(form);
      dados.allow_duplicate=!!e.allow?.checked;
      const r=await companyApi(c?'/'+c.id:'',c?'PATCH':'POST',dados);
      if(aoSalvar)await aoSalvar(r);
      else nav('lead-'+r.id);
    },
  });
  const form=document.querySelector('#deal-dialog form');
  for(const k of ['name','site','cnpj'])form.elements[k].addEventListener('change',()=>_companyRepetidas(form,c));
}

/* Aviso enquanto preenche; quem decide mesmo é o servidor, ao salvar. */
async function _companyRepetidas(form,c){
  const alvo=form.querySelector('[data-dup]'),carga=form._dup=(form._dup||0)+1;
  const p=new URLSearchParams();
  for(const k of c?['site','cnpj']:['name','site','cnpj']){
    const v=form.elements[k].value.trim();
    if(v&&v!==(c?.company[k]||''))p.set(k,v);
  }
  if(c)p.set('except_id',c.id);
  let achadas=[];
  if([...p.keys()].some(k=>k!=='except_id')){
    try{achadas=(await companyApi('/duplicates?'+p)).duplicates;}catch(_){/* é só uma ajuda */}
  }
  if(carga!==form._dup||!alvo.isConnected)return;
  alvo.hidden=!achadas.length;
  alvo.innerHTML=achadas.length?`<div class="company-dup"><strong>Pode já estar cadastrada:</strong><ul>${achadas.map(d=>
    `<li><a class="btn-link" href="#lead-${Number(d.id)}">${esc(d.name)}</a> <span>${esc(d.reason)}</span></li>`).join('')}</ul></div>`:'';
  alvo.querySelectorAll('a').forEach(a=>{a.onclick=()=>document.getElementById('deal-dialog').close();});
}

/* ══════ UNIR REPETIDAS ══════ */
function openCompanyMergeSelected(){
  const [a,b]=[..._companySel.values()];
  openCompanyMerge(a,b,async()=>{await reloadCompanies();dealNotice('Empresas unidas.');});
}

/* Escolhe a outra empresa. Começa pelas que o sistema já acha parecidas. */
function openCompanyMergePick(c,aoUnir){
  const escolhas=new Map();
  dealDialog({
    titulo:'Unir com outra empresa',acao:'Continuar',
    campos:`<p>Procure a empresa repetida de <strong>${esc(c.name)}</strong>.</p>
      <label>Buscar<input name="q" type="search" maxlength="200" autocomplete="off" autofocus placeholder="Nome, site ou CNPJ"></label>
      <label>Empresa repetida<select name="other" size="6" class="company-pick"></select></label>
      <p class="deal-muted" data-pick role="status">Procurando parecidas…</p>`,
    enviar:async form=>{
      const outra=escolhas.get(form.elements.other.value);
      if(!outra)throw _campoInvalido('other','Escolha a empresa repetida.');
      // A janela é a mesma: a próxima abre depois que esta fechar.
      setTimeout(()=>openCompanyMerge(c,outra,aoUnir));
    },
  });
  const form=document.querySelector('#deal-dialog form'),lista=form.elements.other,aviso=form.querySelector('[data-pick]');
  let carga=0,espera=null;
  const buscar=async()=>{
    const minha=++carga,q=form.elements.q.value.trim();
    aviso.textContent=q?'Buscando…':'Procurando parecidas…';
    try{
      const p=new URLSearchParams(q?{q,per_page:20}:{name:c.name.slice(0,200),except_id:c.id});
      if(!q&&c.domain)p.set('site',c.domain);
      const r=await companyApi((q?'?':'/duplicates?')+p);
      if(minha!==carga||!lista.isConnected)return;
      const achadas=(q?r.companies:r.duplicates).filter(x=>x.id!==c.id);
      escolhas.clear();
      achadas.forEach(x=>escolhas.set(String(x.id),x));
      lista.innerHTML=achadas.map(x=>`<option value="${x.id}">${esc([x.name,x.domain,x.reason].filter(Boolean).join(' · '))}</option>`).join('');
      aviso.textContent=achadas.length?companyCount(achadas.length):q?'Nenhuma empresa encontrada.':'Nenhuma parecida. Use a busca.';
    }catch(e){if(minha===carga)aviso.textContent=e.message==='not_authenticated'?'':e.message;}
  };
  form.elements.q.oninput=()=>{clearTimeout(espera);espera=setTimeout(buscar,300);};
  buscar();
}

function openCompanyMerge(a,b,aoUnir){
  const opcao=(c,i)=>`<label class="deal-check"><input type="radio" name="keep" value="${c.id}" ${i?'':'checked autofocus'}>
    <span><strong>${esc(c.name)}</strong>${c.domain?` <small>${esc(c.domain)}</small>`:''}</span></label>`;
  dealDialog({
    titulo:'Unir empresas repetidas',acao:'Unir empresas',perigo:true,
    campos:`<fieldset class="company-keep"><legend>Qual fica?</legend>${[a,b].map(opcao).join('')}</fieldset>
      <div class="company-preview" data-previa role="status"></div>
      <label class="deal-check"><input type="checkbox" name="sure">Conferi e sei que não dá para desfazer</label>`,
    enviar:async form=>{
      if(!form._previa)throw new Error('Espere a prévia carregar.');
      if(!form.elements.sure.checked)throw _campoInvalido('sure','Marque a confirmação para continuar.');
      const [fica,sai]=escolha();
      await companyApi(`/${fica}/merge`,'POST',{source_id:sai});
      await aoUnir?.(fica);
    },
  });
  const form=document.querySelector('#deal-dialog form'),alvo=form.querySelector('[data-previa]');
  const escolha=()=>Number(form.elements.keep.value)===a.id?[a.id,b.id]:[b.id,a.id];
  let carga=0;
  const previa=async()=>{
    const minha=++carga,[fica,sai]=escolha();
    form._previa=false;
    alvo.innerHTML='<div class="deal-skel curto" aria-hidden="true"></div><span class="sr-only">Carregando a prévia…</span>';
    try{
      const r=await companyApi(`/${fica}/merge/${sai}`);
      if(minha!==carga||!alvo.isConnected)return;
      alvo.innerHTML=`${r.warnings.map(t=>`<p class="filter-warn">${esc(t)}</p>`).join('')}
        <p><strong>${esc(r.remove.name)}</strong> deixa de existir. ${r.moves.length?`Passam para <strong>${esc(r.keep.name)}</strong>:`:'Não há nada ligado a ela para mover.'}</p>
        ${r.moves.length?`<ul>${r.moves.map(m=>`<li>${esc(m.label)}</li>`).join('')}</ul>`:''}
        <p class="deal-muted">Etiquetas e campos vazios da que fica são completados com os da outra.</p>`;
      form._previa=true;
    }catch(e){
      if(minha!==carga||!alvo.isConnected||e.message==='not_authenticated')return;
      alvo.innerHTML=`<p role="alert">${esc(e.message)}</p><button type="button" class="btn-outline">Tentar de novo</button>`;
      alvo.querySelector('button').onclick=previa;
    }
  };
  form.querySelectorAll('[name=keep]').forEach(r=>{r.onchange=previa;});
  previa();
}

/* ══════ EXPORTAR ══════ */
/* Vão as marcadas ou tudo o que passa nos filtros, não só a página. */
async function exportCompanies(botao,marcadas=false){
  botao.disabled=true;
  try{
    const resp=await authFetch('/api/companies/export?'+(marcadas?'':companyParams()),{method:'POST',body:JSON.stringify(marcadas?{ids:[..._companySel.keys()]}:{})});
    if(!resp.ok)throw new Error(marcadas&&_companySel.size>1000?'Marque até 1000 empresas por vez.':resp.status===404?'Nenhuma empresa para exportar.':'Não foi possível exportar. Tente de novo.');
    const nome=/filename="([^"]+)"/.exec(resp.headers.get('content-disposition')||'')?.[1]||'empresas.xlsx';
    const url=URL.createObjectURL(await resp.blob()),a=document.createElement('a');
    a.href=url;a.download=nome;
    document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }catch(e){dealFail(e instanceof TypeError?new Error('Sem conexão. Tente de novo.'):e);}
  finally{botao.disabled=false;}
}

/* ══════ ADICIONAR EMPRESAS ══════ */
function openAddCompanies(){
  const dlg=document.getElementById('deal-dialog');
  const caminho=(rota,titulo,texto,foco='')=>`<li><button type="button" ${foco} data-rota="${rota}"><strong>${titulo}</strong><span>${texto}</span></button></li>`;
  dlg.classList.remove('largo');
  dlg.innerHTML=`<h2 id="deal-dialog-title">Adicionar empresas</h2>
    <ul class="company-add">
      ${caminho('','Uma empresa','Digite o site ou o CNPJ e veja a ficha em segundos.','autofocus')}
      ${_companyOptions?.can?.create===false?'':`<li><button type="button" data-manual><strong>Cadastrar à mão</strong><span>Preencha só o que você tem. O nome basta.</span></button></li>`}
      ${caminho('lote','Várias de uma vez','Cole uma lista de sites. A análise segue sozinha.')}
      ${caminho('import','Importar planilha','Traga um arquivo de Excel ou CSV. Cada linha vira uma empresa.')}
    </ul>
    <div class="deal-actions"><button type="button" class="btn-outline" data-cancelar>Cancelar</button></div>`;
  dlg.querySelector('[data-cancelar]').onclick=()=>dlg.close();
  dlg.querySelectorAll('[data-rota]').forEach(b=>{b.onclick=()=>{dlg.close();irPara(b.dataset.rota);if(!b.dataset.rota)setTimeout(focusSearch,60);};});
  const manual=dlg.querySelector('[data-manual]');
  if(manual)manual.onclick=()=>{dlg.close();openCompanyForm();};
  dlg.showModal();
}
