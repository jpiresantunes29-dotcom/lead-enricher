/* Atividades (#followups): lista e calendário.
   Usa de deals.js: funnelApi, dealDialog, dealNotice, dealFail, dealLocal e dealWhen. */

const ATV_TIPOS={task:'Tarefa',meeting:'Reunião',call:'Ligação',email:'E-mail'};
const ATV_DIAS=['Seg','Ter','Qua','Qui','Sex','Sáb','Dom'];
const ATV_CHAVE='le_atv_view';
let _atvVisao=(()=>{try{return localStorage.getItem(ATV_CHAVE)==='calendario'?'calendario':'lista';}catch(e){return 'lista';}})();
let _atvFiltro={status:'open',type:'',period:'',q:'',page:1};
let _calModo='mes';
let _calData=new Date();
/* No celular o mês mostra só a contagem, e a lista do dia escolhido fica embaixo. */
let _calMarcado=null;
let _atvItens=[];
let _atvCarga=0;

const _atvSkeleton='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando atividades…</p>';

/* ══════ DATAS (sempre no horário do navegador) ══════ */
const atvDia=(d,soma=0)=>new Date(d.getFullYear(),d.getMonth(),d.getDate()+soma);
const atvChave=d=>`${d.getFullYear()}-${d.getMonth()+1}-${d.getDate()}`;
const atvSegunda=d=>atvDia(d,-((d.getDay()+6)%7));
const atvHora=d=>new Date(d).toLocaleTimeString('pt-BR',{hour:'2-digit',minute:'2-digit'});
const atvData=d=>d.toLocaleDateString('pt-BR',{weekday:'long',day:'numeric',month:'long'});
const atvAtrasada=a=>!a.completed_at&&new Date(a.due_at)<new Date();
const atvNome=a=>a.deal?.title||a.lead?.name||'';
const atvTipo=a=>STEP_LABELS[a.step]||ATV_TIPOS[a.type]||a.type;

/* ══════ CARGA ══════ */
function _atvParametros(){
  const f=_atvFiltro,p=new URLSearchParams({status:f.period==='late'?'open':f.status});
  if(f.type)p.set('type',f.type);
  if(f.q)p.set('q',f.q);
  const hoje=atvDia(new Date());
  if(f.period==='late')p.set('end',new Date().toISOString());
  if(f.period==='today'||f.period==='week'){
    p.set('start',hoje.toISOString());
    p.set('end',atvDia(hoje,f.period==='today'?1:7).toISOString());
  }
  return p;
}

/* Intervalo visível no calendário: [início, fim). */
function _calIntervalo(){
  if(_calModo==='dia')return [atvDia(_calData),atvDia(_calData,1)];
  if(_calModo==='semana'){const i=atvSegunda(_calData);return [i,atvDia(i,7)];}
  const inicio=atvSegunda(new Date(_calData.getFullYear(),_calData.getMonth(),1));
  const ultimo=new Date(_calData.getFullYear(),_calData.getMonth()+1,0);
  return [inicio,atvDia(atvSegunda(ultimo),7)];
}

async function _atvTudo([inicio,fim],carga){
  const itens=[];
  for(let page=1;;page++){
    const p=new URLSearchParams({status:'all',start:inicio.toISOString(),end:fim.toISOString(),page,per_page:200});
    const dados=await funnelApi('/api/activities?'+p);
    if(carga!==_atvCarga)return null;
    itens.push(...dados.activities);
    if(!dados.activities.length||itens.length>=dados.total)return itens;
  }
}

async function loadActivities(silencioso=false){
  const carga=++_atvCarga,body=document.getElementById('followups-body');
  if(!silencioso){dealNotice('');body.innerHTML=_atvAbas()+_atvSkeleton;}
  try{
    if(_atvVisao==='calendario'){
      const itens=await _atvTudo(_calIntervalo(),carga);
      if(!itens)return;
      _atvItens=itens;
      renderCalendario();
    }else{
      const p=_atvParametros();
      p.set('page',_atvFiltro.page);
      const dados=await funnelApi('/api/activities?'+p);
      if(carga!==_atvCarga)return;
      if(!dados.activities.length&&_atvFiltro.page>1){_atvFiltro.page=1;loadActivities(silencioso);return;}
      _atvItens=dados.activities;
      renderAtividades(dados);
    }
  }catch(e){
    if(carga!==_atvCarga||e.message==='not_authenticated')return;
    body.innerHTML=_atvAbas()+_dealErro(e.message,'loadActivities()');
  }
}

function _atvAbas(){
  const aba=(v,t)=>`<button type="button" aria-pressed="${_atvVisao===v}" onclick="setAtvVisao('${v}')">${t}</button>`;
  return `<div class="deal-tabs" role="group" aria-label="Como ver as atividades">${aba('lista','Lista')}${aba('calendario','Calendário')}</div>`;
}

function setAtvVisao(v){
  _atvVisao=v;
  try{localStorage.setItem(ATV_CHAVE,v);}catch(e){}
  loadActivities();
}

/* ══════ LISTA ══════ */
function _atvOrigem(a){
  if(a.deal)return `<a class="btn-link" href="#negocio-${Number(a.deal.id)}">${esc(a.deal.title)}</a>`;
  if(a.lead)return `<button type="button" class="btn-link" onclick="loadLeadIntoView(${Number(a.lead.id)})">${esc(a.lead.name||'Empresa')}</button>`;
  return '';
}

function _atvLinha(a){
  const id=Number(a.id);
  return `<li class="${a.completed_at?'atv-feita':''}">
    <div class="atv-info"><strong>${esc(atvTipo(a))}</strong> ${_atvOrigem(a)}
      <div><time datetime="${esc(a.due_at)}" class="${atvAtrasada(a)?'atraso':''}">${dealWhen(a.due_at)}</time>${a.completed_at?`<span>concluída em ${dealWhen(a.completed_at)}</span>`:''}</div>
      ${a.notes?`<p>${esc(a.notes)}</p>`:''}</div>
    <div class="deal-row-act">
      ${a.completed_at
        ?`<button type="button" class="btn-outline" onclick="atvConcluir(${id},false)">Reabrir</button>`
        :`<button type="button" class="btn-outline" onclick="atvConcluir(${id},true)">Concluir</button>
          <button type="button" class="btn-outline" onclick="atvReagendar(${id})">Reagendar</button>`}
      ${a.type==='meeting'?`<button type="button" class="btn-outline" onclick="downloadIcs(${id})">Convite .ics</button>`:''}
    </div></li>`;
}

function _atvGrupos(itens){
  if(_atvFiltro.status!=='open'&&_atvFiltro.period!=='late')
    return `<div class="panel"><ul class="deal-events atv-lista">${itens.map(_atvLinha).join('')}</ul></div>`;
  const amanha=atvDia(new Date(),1),depois=atvDia(new Date(),2);
  const grupos=[['Atrasadas',[]],['Hoje',[]],['Amanhã',[]],['Próximos dias',[]]];
  itens.forEach(a=>{
    const quando=new Date(a.due_at);
    grupos[atvAtrasada(a)?0:quando<amanha?1:quando<depois?2:3][1].push(a);
  });
  return grupos.filter(([,l])=>l.length).map(([titulo,l])=>
    `<h2 class="atv-grupo">${titulo}</h2><div class="panel"><ul class="deal-events atv-lista">${l.map(_atvLinha).join('')}</ul></div>`).join('');
}

function renderAtividades({activities,total,page,per_page}){
  const f=_atvFiltro,paginas=Math.ceil(total/per_page);
  const filtrado=f.status!=='open'||f.type||f.period||f.q;
  const opcoes=(campo,lista)=>lista.map(([v,t])=>`<option value="${v}" ${f[campo]===v?'selected':''}>${t}</option>`).join('');
  const vazio=filtrado
    ?'<div class="panel"><div class="muted-box">Nenhuma atividade com esses filtros. <button type="button" class="empty-cta" onclick="clearActivityFilter()">Limpar filtros</button></div></div>'
    :'<div class="panel"><div class="muted-box">Nada pendente. Marque o próximo passo com um negócio ou uma empresa. <button type="button" class="empty-cta" onclick="openActivityForm()">Nova atividade</button></div></div>';
  document.getElementById('followups-body').innerHTML=`${_atvAbas()}
    <form class="deal-bar" role="search" onsubmit="event.preventDefault();applyActivityFilter(this)">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Descrição, empresa ou negócio"></label>
      <label>Situação<select name="status" onchange="this.form.requestSubmit()">${opcoes('status',[['open','Abertas'],['done','Concluídas'],['all','Todas']])}</select></label>
      <label>Tipo<select name="type" onchange="this.form.requestSubmit()">${opcoes('type',[['','Todos'],...Object.entries(ATV_TIPOS)])}</select></label>
      <label>Período<select name="period" onchange="this.form.requestSubmit()">${opcoes('period',[['','Todas as datas'],['late','Atrasadas'],['today','Hoje'],['week','Próximos 7 dias']])}</select></label>
      <button type="submit" class="btn-outline">Buscar</button>
      ${filtrado?'<button type="button" class="btn-link" onclick="clearActivityFilter()">Limpar</button>':''}
      <button type="button" class="btn-outline" onclick="exportActivities(this)" ${total?'':'disabled'}>Exportar CSV</button>
    </form>
    ${activities.length?`${_atvGrupos(activities)}
      <div class="deal-bar contact-pages"><span>${total} ${total===1?'atividade':'atividades'}</span>${paginas>1?`
        <button type="button" class="btn-outline" ${page>1?'':'disabled'} onclick="activityPage(${page-1})">Anterior</button>
        <span>Página ${page} de ${paginas}</span>
        <button type="button" class="btn-outline" ${page<paginas?'':'disabled'} onclick="activityPage(${page+1})">Próxima</button>`:''}</div>`:vazio}`;
}

function applyActivityFilter(form){
  const {q,status,type,period}=form.elements;
  _atvFiltro={q:q.value.trim(),status:status.value,type:type.value,period:period.value,page:1};
  loadActivities();
}
function clearActivityFilter(){_atvFiltro={status:'open',type:'',period:'',q:'',page:1};loadActivities();}
function activityPage(n){_atvFiltro.page=n;loadActivities();window.scrollTo({top:0});}

async function exportActivities(botao){
  botao.disabled=true;
  try{
    const resp=await authFetch('/api/activities/export.csv?'+_atvParametros());
    if(!resp.ok)throw new Error('Não foi possível exportar. Tente de novo.');
    const url=URL.createObjectURL(await resp.blob());
    const a=document.createElement('a');
    a.href=url;a.download='atividades.csv';
    document.body.appendChild(a);a.click();
    setTimeout(()=>{URL.revokeObjectURL(url);a.remove();},1000);
  }catch(e){dealFail(e);}
  finally{botao.disabled=false;}
}

/* ══════ CALENDÁRIO ══════ */
function _calTitulo(){
  if(_calModo==='dia')return atvData(_calData);
  if(_calModo==='mes')return _calData.toLocaleDateString('pt-BR',{month:'long',year:'numeric'});
  const i=atvSegunda(_calData),curto=d=>d.toLocaleDateString('pt-BR',{day:'numeric',month:'short',year:'numeric'});
  return `${curto(i)} a ${curto(atvDia(i,6))}`;
}

function _calItem(a){
  const nome=atvNome(a),texto=`${atvHora(a.due_at)} ${atvTipo(a)}${nome?' · '+nome:''}`;
  const classe=a.completed_at?' atv-feita':atvAtrasada(a)?' atraso':'';
  return `<button type="button" class="atv-item${classe}" title="${esc(texto)}" onclick="atvDetalhe(${Number(a.id)})">${esc(texto)}${a.completed_at?'<span class="sr-only"> (concluída)</span>':''}</button>`;
}

function renderCalendario(){
  const [inicio,fim]=_calIntervalo(),hoje=atvChave(new Date());
  const porDia={};
  _atvItens.forEach(a=>(porDia[atvChave(new Date(a.due_at))]??=[]).push(a));
  Object.values(porDia).forEach(l=>l.sort((x,y)=>new Date(x.due_at)-new Date(y.due_at)));
  const dias=[];
  for(let d=inicio;d<fim;d=atvDia(d,1))dias.push(d);

  const celula=d=>{
    const chave=atvChave(d),lista=porDia[chave]||[],mes=_calModo==='mes';
    const classes=[mes&&d.getMonth()!==_calData.getMonth()?'fora':'',chave===hoje?'hoje':'',mes&&chave===_calMarcado?'marcado':''].join(' ');
    const rotulo=`${atvData(d)}, ${lista.length} ${lista.length===1?'atividade':'atividades'}`;
    const visiveis=mes?lista.slice(0,3):lista;
    return `<td class="${classes}" data-dia="${chave}" onclick="atvClicarDia(event,this)" ${chave===hoje?'aria-current="date"':''}>
      <button type="button" class="atv-dia" aria-label="${esc(rotulo)}" onclick="atvEscolherDia('${chave}')">${mes?'':`<span class="atv-rotulo">${ATV_DIAS[(d.getDay()+6)%7]}</span>`}${d.getDate()}</button>
      ${mes&&lista.length?`<span class="atv-conta" aria-hidden="true">${lista.length}</span>`:''}
      ${visiveis.map(_calItem).join('')}
      ${lista.length>visiveis.length?`<button type="button" class="btn-link atv-mais" onclick="atvAbrirDia('${chave}')">mais ${lista.length-visiveis.length}</button>`:''}
    </td>`;
  };

  let grade;
  if(_calModo==='dia'){
    const lista=porDia[atvChave(_calData)]||[];
    grade=lista.length
      ?`<table class="atv-cal atv-diaria"><thead><tr><th scope="col">Hora</th><th scope="col">Atividade</th></tr></thead>
        <tbody>${lista.map(a=>`<tr><th scope="row">${atvHora(a.due_at)}</th><td>${_calItem(a)}</td></tr>`).join('')}</tbody></table>
        <div class="deal-actions atv-do-dia"><button type="button" class="btn-outline" onclick="atvNovaNoDia('${atvChave(_calData)}')">Nova atividade neste dia</button></div>`
      :`<div class="panel"><div class="muted-box">Nada marcado para este dia. <button type="button" class="empty-cta" onclick="atvNovaNoDia('${atvChave(_calData)}')">Nova atividade neste dia</button></div></div>`;
  }else{
    const semanas=[];
    for(let i=0;i<dias.length;i+=7)semanas.push(`<tr>${dias.slice(i,i+7).map(celula).join('')}</tr>`);
    const cab=dias.slice(0,7).map((d,i)=>`<th scope="col">${ATV_DIAS[i]}${_calModo==='semana'?` ${d.getDate()}`:''}</th>`).join('');
    grade=`<table class="atv-cal atv-${_calModo}" aria-label="${esc(_calTitulo())}"><thead><tr>${cab}</tr></thead><tbody>${semanas.join('')}</tbody></table>`;
  }

  let doDia='';
  if(_calModo==='mes'&&_calMarcado&&_atvEstreito()&&dias.some(d=>atvChave(d)===_calMarcado)){
    const lista=porDia[_calMarcado]||[];
    doDia=`<div class="panel panel-pad atv-do-dia"><h2 class="atv-grupo">${esc(atvData(_atvDaChave(_calMarcado)))}</h2>
      ${lista.length?lista.map(_calItem).join(''):'<p class="deal-muted">Nada marcado.</p>'}
      <div class="deal-actions atv-do-dia"><button type="button" class="btn-outline" onclick="atvNovaNoDia('${_calMarcado}')">Nova atividade neste dia</button></div></div>`;
  }

  const modo=(v,t)=>`<button type="button" class="btn-outline" aria-pressed="${_calModo===v}" onclick="atvModo('${v}')">${t}</button>`;
  document.getElementById('followups-body').innerHTML=`${_atvAbas()}
    <div class="deal-bar">
      <button type="button" class="btn-outline" onclick="atvHoje()">Hoje</button>
      <button type="button" class="btn-outline" onclick="atvAndar(-1)">Anterior</button>
      <button type="button" class="btn-outline" onclick="atvAndar(1)">Próximo</button>
      <h2 class="atv-titulo" aria-live="polite">${esc(_calTitulo())}</h2>
      <div class="deal-views" role="group" aria-label="Tamanho do período">${modo('mes','Mês')}${modo('semana','Semana')}${modo('dia','Dia')}</div>
    </div>
    ${_atvItens.length||_calModo==='dia'?'':'<p class="deal-muted">Nenhuma atividade neste período.</p>'}
    ${grade}${doDia}`;
}

const _atvEstreito=()=>matchMedia('(max-width:640px)').matches;
const _atvDaChave=c=>{const [a,m,d]=c.split('-').map(Number);return new Date(a,m-1,d);};

function atvModo(m){_calModo=m;loadActivities();}
function atvHoje(){_calData=new Date();_calMarcado=atvChave(_calData);loadActivities();}
function atvAndar(n){
  const d=_calData;
  _calData=_calModo==='mes'?new Date(d.getFullYear(),d.getMonth()+n,1):atvDia(d,n*(_calModo==='semana'?7:1));
  _calMarcado=null;
  loadActivities();
}
function atvAbrirDia(chave){_calData=_atvDaChave(chave);atvModo('dia');}
function atvNovaNoDia(chave){const d=_atvDaChave(chave);d.setHours(9);openActivityForm(d);}

function atvEscolherDia(chave){
  if(_calModo==='mes'&&_atvEstreito()){
    _calMarcado=chave;
    renderCalendario();
    document.querySelector(`#followups-body [data-dia="${chave}"] .atv-dia`)?.focus();
  }else if(_atvItens.some(a=>atvChave(new Date(a.due_at))===chave))atvAbrirDia(chave);
  else atvNovaNoDia(chave);
}

/* Clique no espaço livre da célula; os botões de dentro cuidam de si. */
function atvClicarDia(ev,td){
  if(ev.target.closest('button'))return;
  const chave=td.dataset.dia;
  if(_calModo==='mes'&&_atvEstreito())atvEscolherDia(chave);
  else if(!_atvItens.some(a=>atvChave(new Date(a.due_at))===chave))atvNovaNoDia(chave);
}

/* ══════ AÇÕES ══════ */
async function _atvMudou(){
  loadTodayFollowupsCount();
  await loadActivities(true);
}

const _atvPatch=(id,corpo)=>funnelApi('/api/activities/'+Number(id),'PATCH',corpo);

async function atvConcluir(id,feita){
  try{
    await _atvPatch(id,{completed:feita});
    _atvAvisar(id,feita);
    await _atvMudou();
  }catch(e){dealFail(e);}
}

function _atvAvisar(id,feita){
  dealNotice(feita?'Atividade concluída.':'Atividade reaberta.',false,feita?()=>atvConcluir(id,false):null);
}

function atvReagendar(id){
  const a=_atvItens.find(x=>x.id===id);
  if(!a)return;
  dealDialog({
    titulo:'Reagendar',acao:'Salvar',
    campos:`<label>Nova data e hora<input type="datetime-local" name="due_at" required autofocus value="${dealLocal(new Date(a.due_at))}"></label>`,
    enviar:async form=>{
      const quando=new Date(form.elements.due_at.value);
      if(isNaN(quando))throw _campoInvalido('due_at','Escolha a data e a hora.');
      await _atvPatch(id,{due_at:quando.toISOString()});
      dealNotice('Atividade reagendada.');
      await _atvMudou();
    },
  });
}

function atvDetalhe(id){
  const a=_atvItens.find(x=>x.id===id);
  if(!a)return;
  const feita=!!a.completed_at;
  dealDialog({
    titulo:atvTipo(a),acao:feita?'Reabrir':'Concluir',
    campos:`<div class="atv-detalhe">
      <div><time datetime="${esc(a.due_at)}">${dealWhen(a.due_at)}</time>${feita?`, concluída em ${dealWhen(a.completed_at)}`:''}</div>
      <div>${_atvOrigem(a)}</div>
      ${a.notes?`<p>${esc(a.notes)}</p>`:''}
      <div class="deal-actions">
        ${feita?'':'<button type="button" class="btn-outline" data-reagendar>Reagendar</button>'}
        ${a.type==='meeting'?`<button type="button" class="btn-outline" onclick="downloadIcs(${Number(id)})">Convite .ics</button>`:''}
      </div></div>`,
    enviar:async()=>{
      await _atvPatch(id,{completed:!feita});
      _atvAvisar(id,!feita);
      await _atvMudou();
    },
  });
  const dlg=document.getElementById('deal-dialog');
  dlg.querySelector('[data-cancelar]').textContent='Fechar';
  const reagendar=dlg.querySelector('[data-reagendar]');
  if(reagendar)reagendar.onclick=()=>{dlg.close();atvReagendar(id);};
  dlg.querySelector('.atv-detalhe').addEventListener('click',e=>{
    if(e.target.closest('a,.btn-link'))dlg.close();
  });
}

/* ══════ NOVA ATIVIDADE ══════ */
async function _atvVinculos(){
  const [quadro,leads]=await Promise.all([funnelApi('/api/deals'),funnelApi('/api/leads?per_page=100')]);
  // O quadro traz um funil por vez.
  const outros=await Promise.all((quadro.pipelines||[]).filter(p=>p.id!==quadro.pipeline?.id)
    .map(p=>funnelApi('/api/deals?pipeline_id='+Number(p.id))));
  return {negocios:[quadro,...outros].flatMap(q=>q.deals),empresas:leads};
}

async function openActivityForm(data=null){
  const dlg=document.getElementById('deal-dialog'),tela=location.hash;
  let vinculos;
  try{vinculos=await _atvVinculos();}catch(e){dealFail(e);return;}
  if(dlg.open||location.hash!==tela)return;
  if(!data){data=new Date();data.setHours(data.getHours()+1,0,0,0);}
  const grupo=(rotulo,prefixo,lista,nome)=>lista.length
    ?`<optgroup label="${rotulo}">${lista.map(x=>`<option value="${prefixo}:${Number(x.id)}">${esc(nome(x))}</option>`).join('')}</optgroup>`:'';
  dealDialog({
    titulo:'Nova atividade',acao:'Criar atividade',
    campos:`<label>Tipo<select name="type">${Object.entries(ATV_TIPOS).map(([v,t])=>`<option value="${v}">${t}</option>`).join('')}</select></label>
      <label>Data e hora<input type="datetime-local" name="due_at" required value="${dealLocal(data)}"></label>
      <label>Descrição<textarea name="notes" rows="3" maxlength="2000" placeholder="O que precisa ser feito"></textarea></label>
      <label>Negócio ou empresa<select name="link" required><option value="">Escolha…</option>
        ${grupo('Negócios abertos','d',vinculos.negocios,n=>n.title)}
        ${grupo('Empresas','l',vinculos.empresas,l=>l.company_name||l.domain||'Empresa '+l.id)}</select></label>`,
    enviar:async form=>{
      const {type,due_at,notes,link}=form.elements;
      const quando=new Date(due_at.value);
      if(isNaN(quando))throw _campoInvalido('due_at','Escolha a data e a hora.');
      if(!link.value)throw _campoInvalido('link','Escolha um negócio ou uma empresa.');
      const [alvo,id]=link.value.split(':');
      await funnelApi(`/api/${alvo==='d'?'deals':'leads'}/${Number(id)}/activities`,'POST',
        {type:type.value,notes:notes.value.trim(),due_at:quando.toISOString()});
      await (location.hash==='#inicio'?loadInicio():_atvMudou());
      dealNotice('Atividade criada.');
    },
  });
}
