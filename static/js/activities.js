/* Atividades (#followups): Meu trabalho (my-work.js), lista e calendário.
   Usa de deals.js: funnelApi, dealDialog, dealNotice, dealFail, dealLocal, dealWhen,
   dealPostponed e dealQuickDates. De tags.js: loadChoices, ownerField, readOwner e a confirmação em lote. */

const ATV_TIPOS={task:'Tarefa',meeting:'Reunião',call:'Ligação',email:'E-mail'};
const ATV_DIAS=['Seg','Ter','Qua','Qui','Sex','Sáb','Dom'];
const ATV_CHAVE='le_atividades_aba';
const ATV_VISOES={trabalho:'Meu trabalho',lista:'Lista',calendario:'Calendário'};
let _atvVisao=(()=>{try{const v=localStorage.getItem(ATV_CHAVE);return ATV_VISOES[v]?v:'trabalho';}catch(e){return 'trabalho';}})();
const ATV_SEM_FILTRO={status:'open',type:'',period:'',q:'',owner:'me',page:1};
let _atvFiltro={...ATV_SEM_FILTRO};
/* Marcadas na lista, para as ações em lote. */
let _atvSel=new Set();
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
const _atvDono=()=>_atvFiltro.owner||'me';

function _atvParametros(){
  const f=_atvFiltro,p=new URLSearchParams({status:f.period==='late'?'open':f.status,owner:_atvDono()});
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
    const p=new URLSearchParams({status:'all',start:inicio.toISOString(),end:fim.toISOString(),owner:_atvDono(),page,per_page:200});
    if(_atvFiltro.type)p.set('type',_atvFiltro.type);
    const dados=await funnelApi('/api/activities?'+p);
    if(carga!==_atvCarga)return null;
    itens.push(...dados.activities);
    if(!dados.activities.length||itens.length>=dados.total)return itens;
  }
}

async function loadActivities(silencioso=false){
  if(_atvVisao==='trabalho')return loadMyWork(silencioso);
  const carga=++_atvCarga,body=document.getElementById('followups-body');
  if(!silencioso){dealNotice('');body.innerHTML=_atvAbas()+_atvSkeleton;}
  try{
    if(_atvVisao==='calendario'){
      const [itens]=await Promise.all([_atvTudo(_calIntervalo(),carga),loadChoices(true)]);
      if(!itens||carga!==_atvCarga)return;
      _atvItens=itens;
      renderCalendario();
    }else{
      const p=_atvParametros();
      p.set('page',_atvFiltro.page);
      const [dados]=await Promise.all([funnelApi('/api/activities?'+p),loadChoices(true)]);
      if(carga!==_atvCarga)return;
      if(!dados.activities.length&&_atvFiltro.page>1){_atvFiltro.page=1;loadActivities(silencioso);return;}
      _atvItens=dados.activities;
      const naTela=new Set(_atvItens.filter(_atvEditavel).map(a=>a.id));
      _atvSel=new Set([..._atvSel].filter(id=>naTela.has(id)));
      renderAtividades(dados);
    }
  }catch(e){
    if(carga!==_atvCarga||e.message==='not_authenticated')return;
    body.innerHTML=_atvAbas()+_dealErro(e.message,'loadActivities()');
  }
}

function _atvAbas(){
  return `<div class="deal-tabs" role="group" aria-label="Como ver as atividades">${Object.entries(ATV_VISOES).map(([v,t])=>
    `<button type="button" aria-pressed="${_atvVisao===v}" onclick="setAtvVisao('${v}')">${t}</button>`).join('')}</div>`;
}

function setAtvVisao(v){
  _atvVisao=v;
  _atvSel.clear();
  try{localStorage.setItem(ATV_CHAVE,v);}catch(e){}
  loadActivities();
  document.querySelector('#followups-body .deal-tabs [aria-pressed="true"]')?.focus();
}

/* Para abrir de outra tela já na aba certa: 'trabalho', 'lista' ou 'calendario'. */
function openActivitiesTab(v){
  _atvVisao=v;
  try{localStorage.setItem(ATV_CHAVE,v);}catch(e){}
  nav('followups');
}

/* ══════ PARTICIPANTES ══════ */
/* Colegas marcados junto com o responsável. Sem colega na equipe, nada aparece. */
function participantsField(atuais=[],dono=''){
  const fora=atuais.filter(p=>!(_team||[]).some(m=>m.id===p.id));
  const opcoes=[...fora,...(_team||[])].filter(m=>m.id!==dono);
  if(!opcoes.length)return '';
  const marcados=new Set(atuais.map(p=>p.id));
  return `<details class="atv-participantes" data-participantes><summary>Participantes <span>(${marcados.size})</span></summary>
    <div role="group" aria-label="Participantes" onchange="this.closest('details').querySelector('summary span').textContent='('+this.querySelectorAll(':checked').length+')'">
      ${opcoes.map(m=>`<label class="deal-check"><input type="checkbox" name="participant" value="${esc(m.id)}" ${marcados.has(m.id)?'checked':''}><span>${esc(m.name)}${m.me?' (você)':''}</span></label>`).join('')}</div></details>`;
}

/* undefined quando o campo não está na tela: o servidor então não mexe em quem participa. */
const readParticipants=form=>form.querySelector('[data-participantes]')
  ?[...form.querySelectorAll('[name=participant]:checked')].map(c=>c.value):undefined;

const participantsText=a=>a.participants?.length?`Participam: ${a.participants.map(p=>p.name).join(', ')}`:'';

/* ══════ LISTA ══════ */
function _atvOrigem(a){
  if(a.deal)return `<a class="btn-link" href="#negocio-${Number(a.deal.id)}">${esc(a.deal.title)}</a>`;
  if(a.lead)return `<button type="button" class="btn-link" onclick="loadLeadIntoView(${Number(a.lead.id)})">${esc(a.lead.name||'Empresa')}</button>`;
  return '';
}

/* Quem procurar e os atalhos de contato; só vêm nas tarefas do Meu trabalho. */
function _atvContato(a){
  const c=a.contato,ac=a.acao;
  if(!ac)return '';
  const link=(url,esquema,texto,fora)=>{
    const href=_safeHref(url,[esquema]);
    return href?`<a class="btn-link" href="${esc(href)}"${fora?' target="_blank" rel="noopener"':''}>${texto}</a>`:'';
  };
  return `<div class="atv-contato">${c?`<span>${esc(c.name||'Contato')}${c.title?`, ${esc(c.title)}`:''}</span>`:''}
    ${link(ac.tel_url,'tel:','Ligar')}${link(ac.whatsapp_url,'https://','WhatsApp',true)}${link(ac.mailto_url,'mailto:','E-mail')}</div>`;
}

const _atvEditavel=a=>a.can_edit!==false;
const _atvAceitaTentativa=a=>!a.completed_at&&!a.step&&a.type!=='meeting';
const _atvDeColega=a=>a.owner&&a.owner.id!==(_team||[]).find(m=>m.me)?.id?a.owner.name:'';

function _atvLinha(a){
  const id=Number(a.id),colega=_atvDeColega(a),edita=_atvEditavel(a);
  const marca=_atvVisao!=='lista'?'':`<label class="atv-marca"><input type="checkbox" ${_atvSel.has(id)?'checked':''} ${edita?'':'disabled'}
    onchange="atvMarcar(${id},this.checked)"><span class="sr-only">Marcar ${esc(atvTipo(a))} ${esc(atvNome(a))}</span></label>`;
  return `<li class="${a.completed_at?'atv-feita':''}">${marca}
    <div class="atv-info"><strong>${esc(atvTipo(a))}</strong> ${_atvOrigem(a)}
      <div><time datetime="${esc(a.due_at)}" class="${atvAtrasada(a)?'atraso':''}">${dealWhen(a.due_at)}</time>${a.completed_at?`<span>${ATV_TENTATIVAS.includes(a.outcome)?`${ATV_RESULTADOS[a.outcome].toLowerCase()} em`:'concluída em'} ${dealWhen(a.completed_at)}</span>`:''}${colega?` <span class="deal-flag">Com ${esc(colega)}</span>`:''}${a.participants?.length?` <span class="deal-flag">${esc(participantsText(a))}</span>`:''}</div>
      ${a.notes?`<p>${esc(a.notes)}</p>`:''}${_atvContato(a)}</div>
    <div class="deal-row-act">
      ${!edita?'':a.completed_at
        ?`<button type="button" class="btn-outline" onclick="atvConcluir(${id},false)">Reabrir</button>`
        :`<button type="button" class="btn-outline" onclick="atvConcluir(${id},true)">Concluir</button>
          ${_atvAceitaTentativa(a)?`<button type="button" class="btn-outline" onclick="atvSemResposta(${id})">Sem resposta</button>`:''}
          ${a.step?'':`<button type="button" class="btn-outline" onclick="atvResultado(${id})">Registrar resultado</button>`}
          <button type="button" class="btn-outline" aria-label="Adiar para amanhã" onclick="atvAdiar(${id})">Amanhã</button>
          <button type="button" class="btn-outline" onclick="atvEditar(${id})">Editar</button>`}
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
  const filtrado=f.status!=='open'||f.type||f.period||f.q||_atvDono()!=='me';
  const opcoes=(campo,lista)=>lista.map(([v,t])=>`<option value="${v}" ${f[campo]===v?'selected':''}>${t}</option>`).join('');
  const vazio=filtrado
    ?'<div class="panel"><div class="muted-box">Nenhuma atividade com esses filtros. <button type="button" class="empty-cta" onclick="clearActivityFilter()">Limpar filtros</button></div></div>'
    :'<div class="panel"><div class="muted-box">Nada pendente. Marque o próximo passo com um negócio ou uma empresa. <button type="button" class="empty-cta" onclick="openActivityForm()">Nova atividade</button></div></div>';
  document.getElementById('followups-body').innerHTML=`${_atvAbas()}
    <form class="deal-bar" role="search" onsubmit="event.preventDefault();applyActivityFilter(this)">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Descrição, empresa ou negócio"></label>
      <label>Situação<select name="status" onchange="this.form.requestSubmit()">${opcoes('status',[['open','Abertas'],['done','Concluídas'],['attempt','Sem resposta'],['all','Todas']])}</select></label>
      <label>Tipo<select name="type" onchange="this.form.requestSubmit()">${opcoes('type',[['','Todos'],...Object.entries(ATV_TIPOS)])}</select></label>
      <label>Responsável<select name="owner" onchange="this.form.requestSubmit()">${_atvDonos()}</select></label>
      <label>Período<select name="period" onchange="this.form.requestSubmit()">${opcoes('period',[['','Todas as datas'],['late','Atrasadas'],['today','Hoje'],['week','Próximos 7 dias']])}</select></label>
      <button type="submit" class="btn-outline">Buscar</button>
      ${filtrado?'<button type="button" class="btn-link" onclick="clearActivityFilter()">Limpar</button>':''}
      <button type="button" class="btn-outline" onclick="exportActivities(this)" ${total?'':'disabled'}>Exportar CSV</button>
    </form>
    <div id="atv-lote">${_atvLote()}</div>
    ${activities.length?`${_atvGrupos(activities)}
      <div class="deal-bar contact-pages"><span>${total} ${total===1?'atividade':'atividades'}</span>${paginas>1?`
        <button type="button" class="btn-outline" ${page>1?'':'disabled'} onclick="activityPage(${page-1})">Anterior</button>
        <span>Página ${page} de ${paginas}</span>
        <button type="button" class="btn-outline" ${page<paginas?'':'disabled'} onclick="activityPage(${page+1})">Próxima</button>`:''}</div>`:vazio}`;
}

function _atvDonos(){
  const dono=_atvDono(),colegas=(_team||[]).filter(m=>!m.me);
  return _choice('me','Minhas',dono)+_choice('all','Da equipe toda',dono)+colegas.map(m=>_choice(m.id,m.name,dono)).join('')
    +(['me','all'].includes(dono)||colegas.some(m=>m.id===dono)?'':_choice(dono,'Responsável escolhido',dono))
    +(_team?'':_choiceFail);
}

function applyActivityFilter(form){
  const {q,status,type,period,owner}=form.elements;
  _atvFiltro={q:q.value.trim(),status:status.value,type:type.value,period:period.value,owner:owner.value,page:1};
  _atvSel.clear();
  loadActivities();
}
function clearActivityFilter(){_atvFiltro={...ATV_SEM_FILTRO};_atvSel.clear();loadActivities();}
function activityPage(n){_atvFiltro.page=n;_atvSel.clear();loadActivities();window.scrollTo({top:0});}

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

/* ══════ LOTE ══════ */
function _atvLote(){
  const podem=_atvItens.filter(_atvEditavel);
  if(!podem.length)return '';
  const marcadas=podem.filter(a=>_atvSel.has(a.id)),n=marcadas.length;
  const abertas=marcadas.some(a=>!a.completed_at),feitas=marcadas.some(a=>a.completed_at);
  const botao=(acao,t)=>`<button type="button" class="btn-outline" onclick="openAtvLote('${acao}')">${t}</button>`;
  return `<div class="deal-bar ${n?'atv-lote':''}">
    <button type="button" class="btn-link" onclick="atvMarcarTodas(${n<podem.length})">${n<podem.length?'Marcar todas da página':'Desmarcar todas'}</button>
    ${n?`<strong role="status">${n} ${n===1?'marcada':'marcadas'}</strong>
      ${abertas?botao('complete','Concluir')+botao('reschedule','Reagendar')+botao('set_owner','Trocar responsável'):''}${feitas?botao('reopen','Reabrir'):''}`:''}</div>`;
}

function atvMarcar(id,sim){
  if(sim)_atvSel.add(id);else _atvSel.delete(id);
  document.getElementById('atv-lote').innerHTML=_atvLote();
}

function atvMarcarTodas(sim){
  _atvSel=new Set(sim?_atvItens.filter(_atvEditavel).map(a=>a.id):[]);
  document.querySelectorAll('#followups-body .atv-marca input:not(:disabled)').forEach(c=>{c.checked=sim;});
  document.getElementById('atv-lote').innerHTML=_atvLote();
  document.querySelector('#atv-lote button')?.focus();
}

const ATV_LOTE={complete:['Concluir atividades','Concluir','concluída','concluídas'],reopen:['Reabrir atividades','Reabrir','reaberta','reabertas'],
  reschedule:['Reagendar atividades','Reagendar','reagendada','reagendadas'],set_owner:['Trocar responsável','Trocar','passada adiante','passadas adiante']};

function openAtvLote(action){
  const [titulo,acao,uma,varias]=ATV_LOTE[action],ids=[..._atvSel],n=ids.length;
  if(!n)return;
  const amanha=dealLocal(atvDia(new Date(),1)).slice(0,10);
  const campos=action==='reschedule'
    ?`<label>Nova data<input type="date" name="date" required autofocus value="${amanha}"></label>
      <label>Hora (opcional)<input type="time" name="time"></label><p class="deal-muted">Sem hora, cada atividade mantém a dela.</p>`
    :action==='set_owner'?ownerField():'';
  dealDialog({
    titulo:`${titulo}: ${n}`,acao,campos:campos+bulkConfirmField(n)||'<p>Vale para todas as marcadas.</p>',
    enviar:async form=>{
      const corpo={ids,action};
      if(action==='reschedule'){
        corpo.date=form.elements.date.value;
        if(!corpo.date)throw _campoInvalido('date','Escolha a nova data.');
        if(form.elements.time.value)corpo.time=form.elements.time.value;
      }
      if(action==='set_owner')corpo.owner_id=readOwner(form);
      checkBulkConfirm(form,n);
      const r=await funnelApi('/api/activities/bulk','POST',corpo);
      _atvSel.clear();
      await _atvMudou();
      const volta={complete:'reopen',reopen:'complete'}[action];
      dealNotice(`${r.done} ${r.done===1?uma:varias}.${r.skipped?` ${r.skipped} ${r.skipped===1?'ficou':'ficaram'} de fora: já estavam assim ou não são suas.`:''}`,false,
        volta&&r.ids.length?()=>_atvDesfazerLote(r.ids,volta):null);
    },
  });
}

async function _atvDesfazerLote(ids,action){
  try{
    await funnelApi('/api/activities/bulk','POST',{ids,action});
    await _atvMudou();
    dealNotice('Desfeito.');
  }catch(e){dealFail(e);}
}

/* ══════ CALENDÁRIO ══════ */
function atvFiltrarCalendario(campo,valor){
  _atvFiltro={..._atvFiltro,[campo]:valor,page:1};
  loadActivities();
}

function _calTitulo(){
  if(_calModo==='dia')return atvData(_calData);
  if(_calModo==='mes')return _calData.toLocaleDateString('pt-BR',{month:'long',year:'numeric'});
  const i=atvSegunda(_calData),curto=d=>d.toLocaleDateString('pt-BR',{day:'numeric',month:'short',year:'numeric'});
  return `${curto(i)} a ${curto(atvDia(i,6))}`;
}

function _calItem(a){
  const colega=_atvDeColega(a),texto=[`${atvHora(a.due_at)} ${atvTipo(a)}`,atvNome(a),colega&&'com '+colega,participantsText(a)].filter(Boolean).join(' · ');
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
    <div class="deal-bar">
      <label>Tipo<select onchange="atvFiltrarCalendario('type',this.value)">${_choice('','Todos',_atvFiltro.type)}${Object.entries(ATV_TIPOS).map(([v,t])=>_choice(v,t,_atvFiltro.type)).join('')}</select></label>
      <label>Responsável<select onchange="atvFiltrarCalendario('owner',this.value)">${_atvDonos()}</select></label>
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

/* Fecha como "sem resposta"; o servidor já marca a próxima tentativa. */
async function atvSemResposta(id){
  try{
    const r=await funnelApi(`/api/activities/${Number(id)}/attempt`,'POST',{});
    await _atvMudou();
    dealNotice(`Sem resposta. Próxima tentativa em ${dealWhen(r.next.due_at)}.`);
  }catch(e){dealFail(e);}
}

async function atvAdiar(id){
  const a=_atvItens.find(x=>x.id===id);
  if(!a)return;
  const antes=a.due_at,quando=dealPostponed(antes);
  const mudar=async(due_at,aviso,desfazer)=>{
    try{
      await _atvPatch(id,{due_at});
      await _atvMudou();
      dealNotice(aviso,false,desfazer);
    }catch(e){dealFail(e);}
  };
  await mudar(quando.toISOString(),`Adiada para ${dealWhen(quando)}.`,()=>mudar(antes,'Data anterior de volta.',null));
}

/* Data, descrição e participantes. `a` vem da agenda ou da ficha do negócio. */
function openActivityEdit(a,depois){
  dealDialog({
    titulo:'Editar atividade',acao:'Salvar',
    campos:`<label>Nova data e hora<input type="datetime-local" name="due_at" required autofocus value="${dealLocal(new Date(a.due_at))}"></label>${dealQuickDates()}
      <label>Descrição<textarea name="notes" rows="3" maxlength="5000">${esc(a.notes||'')}</textarea></label>
      ${a.step?'':participantsField(a.participants,a.owner?.id)}`,
    enviar:async form=>{
      const f=form.elements,quando=new Date(f.due_at.value),corpo={participant_ids:readParticipants(form)};
      if(isNaN(quando))throw _campoInvalido('due_at','Escolha a data e a hora.');
      if(dealLocal(quando)!==dealLocal(new Date(a.due_at)))corpo.due_at=quando.toISOString();
      if(f.notes.value.trim()!==(a.notes||'').trim())corpo.notes=f.notes.value.trim();
      await _atvPatch(a.id,corpo);
      await depois();
      dealNotice('Atividade atualizada.');
    },
  });
}

function atvEditar(id){
  const a=_atvItens.find(x=>x.id===id);
  if(a)openActivityEdit(a,_atvMudou);
}

function atvDetalhe(id){
  const a=_atvItens.find(x=>x.id===id);
  if(!a)return;
  const feita=!!a.completed_at,edita=_atvEditavel(a),colega=_atvDeColega(a);
  dealDialog({
    titulo:atvTipo(a),acao:!edita?'Fechar':feita?'Reabrir':'Concluir',
    campos:`<div class="atv-detalhe">
      <div><time datetime="${esc(a.due_at)}">${dealWhen(a.due_at)}</time>${feita?`, concluída em ${dealWhen(a.completed_at)}`:''}</div>
      <div>${_atvOrigem(a)}</div>${colega?`<div>Com ${esc(colega)}</div>`:''}${a.participants?.length?`<div>${esc(participantsText(a))}</div>`:''}
      ${a.notes?`<p>${esc(a.notes)}</p>`:''}
      <div class="deal-actions">
        ${edita&&_atvAceitaTentativa(a)?'<button type="button" class="btn-outline" data-faz="atvSemResposta">Sem resposta</button>':''}
        ${edita&&!feita?`<button type="button" class="btn-outline" data-faz="atvAdiar" aria-label="Adiar para amanhã">Amanhã</button>
          <button type="button" class="btn-outline" data-faz="atvEditar">Editar</button>`:''}
        ${a.type==='meeting'?`<button type="button" class="btn-outline" onclick="downloadIcs(${Number(id)})">Convite .ics</button>`:''}
      </div></div>`,
    enviar:async()=>{
      if(!edita)return;
      await _atvPatch(id,{completed:!feita});
      _atvAvisar(id,!feita);
      await _atvMudou();
    },
  });
  const dlg=document.getElementById('deal-dialog');
  const cancelar=dlg.querySelector('[data-cancelar]');
  cancelar.textContent='Fechar';
  cancelar.hidden=!edita;
  const acoes={atvSemResposta,atvAdiar,atvEditar};
  dlg.querySelectorAll('[data-faz]').forEach(b=>{b.onclick=()=>{dlg.close();acoes[b.dataset.faz](id);};});
  dlg.querySelector('.atv-detalhe').addEventListener('click',e=>{
    if(e.target.closest('a,.btn-link'))dlg.close();
  });
}

/* ══════ RESULTADO ══════ */
const ATV_RESULTADOS={no_answer:'Não atendeu',busy:'Ocupado',voicemail:'Caixa postal',talked:'Conversei',meeting_scheduled:'Reunião marcada'};
const ATV_TENTATIVAS=['no_answer','busy','voicemail'];

/* Conclui com o que aconteceu; a próxima tentativa ou a reunião nasce no servidor. */
function atvResultado(id){
  const a=_atvItens.find(x=>x.id===id);
  if(!a)return;
  const contato=a.type==='call'||a.type==='task',nome=atvNome(a);
  dealDialog({
    titulo:'Registrar resultado',acao:'Salvar',
    campos:`<p>${esc(atvTipo(a))}${nome?`: <strong>${esc(nome)}</strong>`:''}</p>
      ${contato?`<label>O que aconteceu?<select name="outcome" autofocus onchange="this.form.elements.meeting_at.closest('label').hidden=this.value!=='meeting_scheduled'">
        <option value="">Só concluir com anotação</option>${Object.entries(ATV_RESULTADOS).map(([v,t])=>`<option value="${v}">${t}</option>`).join('')}</select></label>
      <label hidden>Data e hora da reunião<input type="datetime-local" name="meeting_at" value="${_dtLocalPadrao()}"></label>`:''}
      <label>Anotação<textarea name="notes" rows="3" maxlength="2000"${contato?'':' autofocus'} placeholder="O que foi combinado"></textarea></label>`,
    enviar:async form=>{
      const outcome=form.elements.outcome?.value||null,notes=form.elements.notes.value.trim(),corpo={outcome,notes};
      if(!outcome&&!notes)throw _campoInvalido(contato?'outcome':'notes','Diga o que aconteceu.');
      if(outcome==='meeting_scheduled'){
        const quando=new Date(form.elements.meeting_at.value);
        if(isNaN(quando))throw _campoInvalido('meeting_at','Escolha a data e a hora.');
        corpo.meeting_at=quando.toISOString();
      }
      const r=await funnelApi(`/api/my-work/activities/${Number(id)}/result`,'POST',corpo);
      await _atvMudou();
      dealNotice(r.message);
    },
  });
}

/* ══════ NOVA ATIVIDADE ══════ */
let _atvEspera,_atvBusca=0;

/* Procura no servidor: a lista de empresas pode ter milhares. */
function atvBuscarVinculo(campo){
  clearTimeout(_atvEspera);
  const carga=++_atvBusca,q=campo.value.trim(),lista=campo.form.querySelector('.atv-achados');
  const escolhido=lista.querySelector('input:checked')?.closest('label');
  const mostrar=html=>{lista.innerHTML=html;if(escolhido)lista.prepend(escolhido);};
  if(q.length<2){mostrar('');return;}
  _atvEspera=setTimeout(async()=>{
    try{
      const r=await funnelApi('/api/search?q='+encodeURIComponent(q));
      if(carga!==_atvBusca||!lista.isConnected)return;
      const opcoes=[...r.deals.map(x=>['d',x,'Negócio']),...r.companies.map(x=>['l',x,'Empresa'])]
        .filter(([p,x])=>escolhido?.firstElementChild.value!==`${p}:${x.id}`);
      mostrar(opcoes.map(([p,x,tipo])=>`<label class="deal-check"><input type="radio" name="link" value="${p}:${Number(x.id)}">
        <span>${esc(x.name)} <small>${tipo}${x.detail?`, ${esc(x.detail)}`:''}</small></span></label>`).join('')
        ||`<p class="deal-muted">Nada encontrado para “${esc(q)}”.</p>`);
    }catch(e){if(carga===_atvBusca&&e.message!=='not_authenticated')mostrar(`<p role="alert">${esc(e.message)}</p>`);}
  },200);
}

/* Abre de qualquer tela. Aceita empresa {id,name}, pessoa {id,name,lead} ou
   negócio {id,title}; `onCreated` atualiza a tela de quem chamou. */
function openNewActivity({lead=null,contact=null,deal=null,type='task',when=null,notes='',onCreated=null}={}){
  if(!_profile){openAuthModal();return;}
  const empresa=lead||contact?.lead||null;
  const fixo=deal?['deals',deal.id,'Negócio',deal.title||deal.name]:empresa?['leads',empresa.id,'Empresa',empresa.name]:null;
  if(!when){when=new Date();when.setHours(when.getHours()+1,0,0,0);}
  const texto=notes||(contact?.name?`Falar com ${contact.name}`:'');
  dealDialog({
    titulo:'Nova atividade',acao:'Criar atividade',
    campos:`${fixo?`<p>${fixo[2]}: <strong>${esc(fixo[3]||'sem nome')}</strong></p>`
      :`<div class="atv-vinculo">${contact?'<p>Esta pessoa ainda não tem empresa. Escolha onde guardar a atividade.</p>':''}
        <label>Negócio ou empresa<input type="search" name="busca" maxlength="200" autocomplete="off" autofocus placeholder="Digite pelo menos 2 letras do nome"
          oninput="atvBuscarVinculo(this)" onkeydown="if(event.key==='Enter')event.preventDefault()"></label>
        <div class="atv-achados" role="radiogroup" aria-label="Negócios e empresas encontrados" aria-live="polite"></div></div>`}
      <label>Tipo<select name="type"${fixo?' autofocus':''}>${Object.entries(ATV_TIPOS).map(([v,t])=>`<option value="${v}"${v===type?' selected':''}>${t}</option>`).join('')}</select></label>
      <label>Data e hora<input type="datetime-local" name="due_at" required value="${dealLocal(when)}"></label>
      <label>Descrição<textarea name="notes" rows="3" maxlength="2000" placeholder="O que precisa ser feito">${esc(texto)}</textarea></label><div data-colegas></div>`,
    enviar:async form=>{
      const f=form.elements,quando=new Date(f.due_at.value);
      const [alvo,id]=fixo||(form.querySelector('[name=link]:checked')?.value.replace('d:','deals:').replace('l:','leads:').split(':')||[]);
      if(!id)throw _campoInvalido('busca','Escolha um negócio ou uma empresa da lista.');
      if(isNaN(quando))throw _campoInvalido('due_at','Escolha a data e a hora.');
      await funnelApi(`/api/${alvo}/${Number(id)}/activities`,'POST',
        {type:f.type.value,notes:f.notes.value.trim(),due_at:quando.toISOString(),participant_ids:readParticipants(form)});
      await _atvCriada(onCreated);
    },
  });
  // A equipe pode não estar carregada: esta janela abre de qualquer tela.
  const colegas=document.querySelector('#deal-dialog [data-colegas]');
  loadChoices(true).then(()=>{
    if(colegas.isConnected)colegas.outerHTML=participantsField([],deal?'':(_team||[]).find(m=>m.me)?.id);
  });
}

const openActivityForm=(data=null)=>openNewActivity({when:data});

async function _atvCriada(onCreated){
  const naTela=v=>document.getElementById('view-'+v)?.classList.contains('active');
  loadTodayFollowupsCount();
  if(onCreated)await onCreated();
  else if(naTela('followups'))await loadActivities(true);
  else if(naTela('inicio'))await loadInicio();
  else if(naTela('negocios')&&_deal)await loadDeal(_deal.id,true);
  else if(location.hash.startsWith('#lead-'))loadTimeline();
  if(document.querySelector('.view.active .deal-notice'))dealNotice('Atividade criada.');
  else _toast('Atividade criada.');
}
