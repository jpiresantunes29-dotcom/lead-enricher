/* Empresas (#empresas): a lista da equipe, com filtros, seleção e ações em lote.
   O modo Planilha é a tela #sheet (sheet.js), que mostra o mesmo seletor de modo.
   Usa de app.js: authFetch, esc, nav, logoHtml, tierBadgeHtml, STAGE_*, _empTxt e o resumo rápido;
   de deals.js: funnelApi, dealDialog, dealNotice, dealFail e openDealForm; de tags.js: a confirmação do lote. */

/* ══════ ESTADO ══════ */
const COMPANY_NOFILTER={q:'',stage:'',tier:'',owner_id:'',email_provider:'',hosting:'',open_deal:'',has_cnpj:'',no_contact:'',created_from:'',created_to:''};
/* Oportunidade, ganho e perdido agora são assunto de Negócios. */
const COMPANY_OLD_STAGES=['oportunidade','ganho','perdido'];
/* Ordem: [nome, sentido ao escolher]. */
const COMPANY_SORT={created:['Mais recentes','desc'],activity:['Última atividade','desc'],name:['Nome','asc'],domain:['Site','asc'],
  tier:['Tier','asc'],stage:['Situação','asc'],employees:['Pessoas na empresa','desc']};
const COMPANY_TIERS=[['1','Tier 1'],['2','Tier 2'],['3','Tier 3'],['4','Tier 4'],['none','Sem tier'],['review','A revisar']];
let _companyFilter={...COMPANY_NOFILTER};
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
  return p;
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
  _companyPage=1;
  _companySel.clear();
  nav('empresas');
}

async function loadCompanyList(el){
  if(el)_companyEl=el;
  if(!_companyEl)return;
  _companySel.clear();
  _companyEl.innerHTML=`<p class="deal-notice" role="status" hidden></p>${companyModes('list')}
    <div data-c="filtros"></div><div data-c="aviso"></div><div data-c="lista"></div>`;
  renderCompanyFilters();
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

function companyOwnerOptions(){
  const atual=_companyFilter.owner_id,donos=_companyOptions?.owners||[];
  const lista=[['','Qualquer pessoa'],['me','Eu'],...donos.filter(d=>!d.me).map(d=>[d.id,`${d.name} (${d.count})`])];
  if(atual&&!lista.some(([v])=>v===atual))lista.push([atual,'Pessoa escolhida']);
  return _companyOpcoes(lista,atual);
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
      ${campo('owner_id','Cadastrada por',companyOwnerOptions())}
      ${campo('sort','Ordenar por',_companyOpcoes(Object.entries(COMPANY_SORT).map(([v,[t]])=>[v,t]),_companySort.by))}
    </div>
    <details class="company-more" ${_companyMore?'open':''} ontoggle="_companyMore=this.open"><summary>Mais filtros</summary>
      <div class="deal-bar">
        ${campo('email_provider','E-mail da empresa',_companyOpcoes(_companyProvedores('email_providers','email_provider','Não encontrado'),f.email_provider))}
        ${campo('hosting','Hospedagem',_companyOpcoes(_companyProvedores('hostings','hosting','Não encontrada'),f.hosting))}
        ${campo('open_deal','Negócio aberto',_companyOpcoes(simNao,f.open_deal))}
        ${campo('has_cnpj','CNPJ',_companyOpcoes(simNao,f.has_cnpj))}
        ${campo('no_contact','Contato',_companyOpcoes([['','Tanto faz'],['true','Ainda sem contato'+(o?` (${o.no_contact})`:'')]],f.no_contact))}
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
  else _companyFilter={...COMPANY_NOFILTER};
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
  const nome={
    q:v=>`Busca: ${v}`,
    stage:v=>`Situação: ${v==='antigas'?'todas as antigas':STAGE_LABELS[v]||v}`,
    tier:v=>COMPANY_TIERS.find(t=>t[0]===v)?.[1]||v,
    owner_id:v=>`Cadastrada por: ${v==='me'?'eu':_companyOptions?.owners.find(d=>d.id===v)?.name||'pessoa escolhida'}`,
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
      c.status==='imported'?'<span class="deal-flag">Ainda não analisada</span>':''}</span></div></td>
    ${td('Situação',companyStage(c),'company-stage')}
    ${td('Tier',tierBadgeHtml(c,{leadId:c.id}))}
    ${td('E-mail e hospedagem',(c.email_provider?texto(c.email_provider):'')+segunda(c.hosting))}
    ${td('Quem decide',quem?texto(quem.name)+segunda(quem.title):'')}
    ${td('Negócios',companyDeals(c))}
    ${td('Pessoas',pessoas?texto(pessoas):'')}
    ${td('Última atividade',companyDate(c.last_activity_at))}
    ${td('Cadastro',companyDate(c.created_at)+segunda(c.owner.name))}
    <td class="company-act"><div><button type="button" class="hist-btn" aria-label="Resumo de ${nome}" onclick="companySummary(${c.id})">Resumo</button>${
      c.can_delete?`<button type="button" class="hist-btn danger" aria-label="Excluir ${nome}" title="Excluir" onclick="openCompanyDelete([${c.id}])"><span aria-hidden="true">✕</span><b>Excluir</b></button>`:''}</div></td></tr>`;
}

function renderCompanies(){
  const alvo=_companyParte('lista'),{companies,total}=_companyList;
  if(!alvo)return;
  const ativos=companyActive().length,n=_companySel.size;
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
      <button type="button" class="btn-outline company-export" ${total?'':'disabled'} onclick="exportCompanies(this)">Exportar planilha</button>
    </div>
    ${n?`<div class="deal-bar deal-bulk" role="group" aria-label="Ações nas empresas marcadas"><strong>${n} selecionada${n>1?'s':''}</strong>
      <button type="button" class="btn-outline" onclick="openCompanyDeals()">Criar negócio</button>
      <button type="button" class="btn-outline" onclick="exportCompanies(this,true)">Exportar planilha</button>
      <button type="button" class="btn-outline deal-danger" onclick="openCompanyDelete()">Excluir</button>
      <button type="button" class="btn-link" onclick="toggleCompany(null,false,true)">Limpar seleção</button></div>`:''}
    ${companies.length?`<label class="company-all"><input type="checkbox" ${pagina?'checked':''} onchange="toggleCompany(null,this.checked)">Selecionar página</label>
    <div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Lista de empresas"><table class="lead-tbl company-tbl">
      <thead><tr><th scope="col" class="contact-pick"><label><input type="checkbox" aria-label="Selecionar página" ${pagina?'checked':''} onchange="toggleCompany(null,this.checked)"></label></th>
        ${th('Empresa','name')}${th('Situação','stage')}${th('Tier','tier')}${th('E-mail e hospedagem')}${th('Quem decide')}${th('Negócios')}${th('Pessoas','employees')}${th('Última atividade','activity')}${th('Cadastro','created')}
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
      ${caminho('lote','Várias de uma vez','Cole uma lista de sites. A análise segue sozinha.')}
      ${caminho('import','Importar planilha','Traga um arquivo de Excel ou CSV. Cada linha vira uma empresa.')}
    </ul>
    <div class="deal-actions"><button type="button" class="btn-outline" data-cancelar>Cancelar</button></div>`;
  dlg.querySelector('[data-cancelar]').onclick=()=>dlg.close();
  dlg.querySelectorAll('[data-rota]').forEach(b=>{b.onclick=()=>{dlg.close();irPara(b.dataset.rota);if(!b.dataset.rota)setTimeout(focusSearch,60);};});
  dlg.showModal();
}
