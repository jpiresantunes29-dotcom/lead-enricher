/* Casca do sistema: áreas do menu, barra superior, busca geral, botão Criar e tela inicial.
   Usa de app.js: authFetch, esc, nav, focusSearch e loadLeadIntoView; de deals.js: funnelApi e dealMoney. */

/* ══════ ÁREAS ══════ */
/* Fonte única do menu. Item: [rota, nome, ícone, id do contador]. */
const AREAS=[
  {itens:[['inicio','Início','casa'],['conversas','Conversas','balao','nav-wa-count'],['chat','Assistente','brilho']]},
  {id:'vendas',nome:'Vendas',itens:[['negocios','Negócios','funil'],['orcamentos','Orçamentos','documento'],['contatos','Contatos','pessoas'],['history','Empresas','predio'],['produtos','Produtos','caixa']]},
  {id:'tarefas',nome:'Tarefas',itens:[['followups','Atividades','calendario'],['agenda','Fila de contato','telefone','nav-today-count'],['agendamento','Link de agendamento','calendario']]},
  {id:'prospeccao',nome:'Prospecção',itens:[['','Analisar empresa','lupa'],['lote','Análise em lote','camadas'],['import','Importar planilha','entrada'],['sheet','Planilha','tabela'],['pipeline','Estágios','colunas'],['captacao','Captação','entrada']]},
  {id:'analises',nome:'Análises',itens:[['relatorios','Relatórios','grafico'],['dashboard','Indicadores','alvo']]},
];
const ICONES={
  documento:'<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h7M9 17h7"/>',
  caixa:'<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/>',
  alvo:'<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4"/><path d="M12 12h0"/>',
  casa:'<path d="m3 11 9-8 9 8"/><path d="M5 9.5V21h14V9.5"/>',
  balao:'<path d="M21 12a8 8 0 0 1-11.6 7.1L4 21l1.7-5A8 8 0 1 1 21 12z"/>',
  brilho:'<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M19 16v4M17 18h4"/>',
  funil:'<path d="M3 4h18l-7 8.5V20l-4-2v-5.5z"/>',
  pessoas:'<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.8a3.5 3.5 0 0 1 0 6.4M18.5 14.5A6.5 6.5 0 0 1 21.5 20"/>',
  predio:'<path d="M4 21V4h10v17M14 9h6v12M2 21h20"/><path d="M8 8h2M8 12h2M8 16h2M17 13h0M17 17h0"/>',
  calendario:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4M16 3v4M3 10h18"/>',
  telefone:'<path d="M5 3h4l2 5-2.5 1.5a11 11 0 0 0 6 6L16 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 5a2 2 0 0 1 2-2z"/>',
  lupa:'<circle cx="11" cy="11" r="7"/><path d="m21 21-4.5-4.5"/>',
  camadas:'<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>',
  entrada:'<path d="M12 3v12M7 10l5 5 5-5M4 21h16"/>',
  tabela:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M9 10v10"/>',
  colunas:'<rect x="3" y="4" width="5" height="16" rx="1"/><rect x="10" y="4" width="5" height="10" rx="1"/><rect x="17" y="4" width="4" height="13" rx="1"/>',
  grafico:'<path d="M4 20V10M10 20V4M16 20v-7M21 20H3"/>',
  ajustes:'<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
};
const icone=nome=>`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONES[nome]}</svg>`;

/* ══════ MENU LATERAL ══════ */
const _fechadas=new Set(JSON.parse(localStorage.getItem('le_menu_fechado')||'[]'));
const _itemDoMenu=([rota,nome,ic,contador])=>`<button type="button" class="app-nav-btn" data-route="${rota}" onclick="irPara('${rota}')" title="${nome}">
  ${icone(ic)}<span class="nav-lbl">${nome}</span>${contador?`<span id="${contador}" class="nav-badge" style="display:none"></span>`:''}</button>`;

function desenharMenu(){
  document.getElementById('app-nav').innerHTML=AREAS.map(a=>a.id
    ?`<section class="nav-area${_fechadas.has(a.id)?' fechada':''}" data-area="${a.id}">
        <button type="button" class="nav-area-btn" aria-expanded="${!_fechadas.has(a.id)}" aria-controls="area-${a.id}" onclick="alternarArea('${a.id}')">${a.nome}<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m7 10 5 5 5-5"/></svg></button>
        <div class="nav-area-itens" id="area-${a.id}">${a.itens.map(_itemDoMenu).join('')}</div></section>`
    :a.itens.map(_itemDoMenu).join('')).join('');
  document.getElementById('nav-ajustes').innerHTML=_itemDoMenu(['settings','Configurações','ajustes']);
}

function alternarArea(id){
  const fechou=!_fechadas.has(id);
  fechou?_fechadas.add(id):_fechadas.delete(id);
  localStorage.setItem('le_menu_fechado',JSON.stringify([..._fechadas]));
  const area=document.querySelector(`[data-area="${id}"]`);
  area.classList.toggle('fechada',fechou);
  area.firstElementChild.setAttribute('aria-expanded',!fechou);
}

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
desenharMenu();
document.body.classList.toggle('menu-estreito',!!localStorage.getItem('le_menu_estreito'));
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
