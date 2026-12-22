/* Casca do sistema: barra superior, busca geral, botão Criar e tela inicial.
   Usa de app.js: authFetch, esc, nav, focusSearch e loadLeadIntoView; de deals.js: funnelApi e dealMoney. */

/* ══════ NAVEGAÇÃO ══════ */
function irPara(rota){fecharGaveta();nav(rota);if(!rota)focusSearch();}

const _celular=matchMedia('(max-width:860px)');
/* No computador o botão estreita o menu; no celular ele abre como gaveta. */
function alternarMenu(){
  if(_celular.matches){
    const abriu=document.body.classList.toggle('gaveta-aberta');
    document.getElementById('menu-btn').setAttribute('aria-expanded',abriu);
    if(abriu)document.querySelector('#app-nav button').focus();
    return;
  }
  const estreito=document.body.classList.toggle('menu-estreito');
  localStorage.setItem('le_menu_estreito',estreito?'1':'');
  document.getElementById('menu-btn').setAttribute('aria-expanded',!estreito);
}
function fecharGaveta(){
  if(!document.body.classList.contains('gaveta-aberta'))return false;
  document.body.classList.remove('gaveta-aberta');
  document.getElementById('menu-btn').setAttribute('aria-expanded','false');
  return true;
}

/* ══════ BOTÃO CRIAR ══════ */
const CRIAR=[
  ['Negócio','funil',()=>openDealForm()],
  ['Pessoa','pessoas',()=>openContactForm()],
  ['Atividade','calendario',()=>openActivityForm()],
  ['Análise de empresa','lupa',()=>irPara('')],
  ['Importar planilha','entrada',()=>irPara('import')],
];
function criarNovo(i){
  document.getElementById('criar-menu').hidePopover();
  if(!_profile){openAuthModal();return;}
  CRIAR[i][2]();
}

/* ══════ BUSCA GERAL ══════ */
const BUSCA_TIPOS=[
  ['deals','Negócios','funil',id=>nav('negocio-'+id)],
  ['contacts','Contatos','pessoas',id=>nav('contato-'+id)],
  ['companies','Empresas','predio',id=>loadLeadIntoView(id)],
];
let _buscaEspera,_buscaCarga=0;

function abrirBusca(){
  if(!_profile){openAuthModal();return;}
  const d=document.getElementById('busca');
  if(d.open)return;
  d.showModal();
  d.querySelector('input').select();
}

function digitarBusca(campo){
  clearTimeout(_buscaEspera);
  const carga=++_buscaCarga,q=campo.value.trim(),lista=document.getElementById('busca-lista');
  if(q.length<2){lista.innerHTML='<p>Digite pelo menos 2 letras do nome, e-mail ou site.</p>';return;}
  _buscaEspera=setTimeout(async()=>{
    try{
      const r=await funnelApi('/api/search?q='+encodeURIComponent(q));
      if(carga!==_buscaCarga)return;
      lista.innerHTML=BUSCA_TIPOS.map(([tipo,nome,ic],t)=>r[tipo].length?`<h3>${nome}</h3>${r[tipo].map(i=>
        `<button type="button" onclick="abrirAchado(${t},${i.id})">${icone(ic)}<span>${esc(i.name)}</span><small>${esc(i.detail||'')}</small></button>`).join('')}`:'').join('')
        ||`<p>Nada encontrado para “${esc(q)}”.</p>`;
    }catch(e){if(carga===_buscaCarga&&e.message!=='not_authenticated')lista.innerHTML=`<p role="alert">${esc(e.message)}</p>`;}
  },200);
}

function abrirAchado(tipo,id){document.getElementById('busca').close();BUSCA_TIPOS[tipo][3](id);}

function teclaDaBusca(e){
  if(e.key!=='ArrowDown'&&e.key!=='ArrowUp')return;
  e.preventDefault();
  const alvos=[...document.querySelectorAll('#busca input,#busca-lista button')];
  const i=alvos.indexOf(document.activeElement)+(e.key==='ArrowDown'?1:-1);
  alvos[(i+alvos.length)%alvos.length].focus();
}

/* ══════ TELA INICIAL ══════ */
let _inicioCarga=0;
async function loadInicio(){
  const carga=++_inicioCarga,body=document.getElementById('inicio-body');
  dealNotice('');
  if(!body.querySelector('.ini-num'))body.innerHTML='<div aria-hidden="true"><div class="deal-skel"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando o resumo…</p>';
  try{
    const d=await funnelApi('/api/home');
    if(carga===_inicioCarga)renderInicio(d);
  }catch(e){
    if(carga!==_inicioCarga||e.message==='not_authenticated')return;
    body.innerHTML=_dealErro(e.message,'loadInicio()');
  }
}

function abrirNegociosCom(atencao){
  _dealFilter={q:'',min:'',max:'',attention:atencao};_dealStatus='open';
  nav('negocios');
}

function renderInicio(d){
  const t=d.tasks,maior=Math.max(1,...d.pipeline.stages.map(s=>s.value_cents)),agora=Date.now();
  const numero=(rotulo,valor,nota,acao,alerta)=>`<button type="button" class="ini-num${alerta?' alerta':''}" onclick="${acao}"><span>${rotulo}</span><strong>${valor}</strong><small>${nota}</small></button>`;
  const negocios=n=>`${n} ${n===1?'negócio':'negócios'}`;
  const tarefas=t.items.map(a=>{
    const vence=new Date(a.due_at),origem=a.deal
      ?`<a class="btn-link" href="#negocio-${a.deal.id}">${esc(a.deal.title)}</a>`
      :a.lead?`<button type="button" class="btn-link" onclick="loadLeadIntoView(${a.lead.id})">${esc(a.lead.name)}</button>`:'';
    return `<li><span class="ini-tipo">${DEAL_ACT[a.type]||'Tarefa'}</span><span class="ini-que">${origem}${a.notes?` <span>${esc(a.notes)}</span>`:''}</span>
      <time class="${vence<agora?'deal-late':''}" datetime="${esc(a.due_at)}">${vence.toLocaleString('pt-BR',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'})}</time></li>`;}).join('');
  document.getElementById('inicio-body').innerHTML=`
    <div class="ini-nums">
      ${numero('Em negociação',dealMoney(d.open.value_cents),negocios(d.open.count),"abrirNegociosCom('')")}
      ${numero('Ganho no mês',dealMoney(d.won_month.value_cents),negocios(d.won_month.count),"_dealStatus='won';nav('negocios')")}
      ${numero('Tarefas atrasadas',t.overdue,`${t.today} para hoje`,"nav('followups')",t.overdue)}
      ${numero('Sem próxima tarefa',d.no_task,'negócios abertos',"abrirNegociosCom('no_task')",d.no_task)}
    </div>
    <div class="ini-cols">
      <section class="panel"><header class="ini-tit"><h2>Para fazer agora</h2><a class="btn-link" href="#followups">Ver atividades</a></header>
        ${tarefas?`<ul class="ini-tarefas">${tarefas}</ul>`:`<div class="muted-box">Nenhuma tarefa atrasada ou para hoje. <button type="button" class="empty-cta" onclick="openActivityForm()">Marcar atividade</button></div>`}</section>
      <section class="panel"><header class="ini-tit"><h2>${esc(d.pipeline.name)}</h2><a class="btn-link" href="#negocios">Abrir o funil</a></header>
        ${d.open.count?`<ol class="ini-funil">${d.pipeline.stages.map(s=>`<li><span>${esc(s.name)}</span><small>${negocios(s.count)}</small><b>${dealMoney(s.value_cents)}</b>
          ${s.value_cents?`<i style="width:${Math.round(s.value_cents/maior*100)}%"></i>`:''}</li>`).join('')}</ol>`
          :'<div class="muted-box">O funil está vazio. <button type="button" class="empty-cta" onclick="openDealForm()">Criar o primeiro negócio</button></div>'}</section>
    </div>
    <section class="ini-areas" aria-label="Áreas do sistema">${AREAS.filter(a=>a.id).map(a=>`<div><h2>${a.nome}</h2>${a.itens.map(([rota,nome,ic])=>
      `<button type="button" onclick="irPara('${rota}')">${icone(ic)}${nome}</button>`).join('')}</div>`).join('')}</section>`;
}

/* ══════ LIGAÇÃO ══════ */
document.getElementById('menu-btn').setAttribute('aria-expanded',!_celular.matches&&!document.body.classList.contains('menu-estreito'));
document.getElementById('criar-menu').innerHTML=CRIAR.map(([nome,ic],i)=>
  `<button type="button" class="sb-menu-item" onclick="criarNovo(${i})">${icone(ic)}${nome}</button>`).join('');
document.addEventListener('keydown',e=>{
  if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();abrirBusca();}
  if(e.key!=='Escape')return;
  if(fecharGaveta()){document.getElementById('menu-btn').focus();return;}
  const menu=document.querySelector('.menu-sys[open]');
  if(menu){menu.open=false;menu.firstElementChild.focus();}
});
document.addEventListener('click',e=>{
  document.querySelectorAll('.menu-sys[open]').forEach(m=>{if(!m.contains(e.target))m.open=false;});
  if(document.body.classList.contains('gaveta-aberta')&&!e.target.closest('.app-sidebar,#menu-btn'))fecharGaveta();
});
