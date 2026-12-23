/* Menu lateral. Carrega logo depois do próprio menu para ele nunca aparecer vazio. */

/* ══════ ÁREAS ══════ */
/* Fonte única do menu. Item: [rota, nome, ícone, id do contador]. */
const AREAS=[
  {itens:[['inicio','Início','casa'],['chat','Assistente','brilho']]},
  {id:'prospeccao',nome:'Prospecção',itens:[['encontrar','Encontrar clientes','radar'],['','Buscar empresa','lupa']]},
  {id:'crm',nome:'CRM',itens:[['captacao','Leads','entrada'],['negocios','Negócios','funil'],['orcamentos','Orçamentos','documento'],['produtos','Produtos','caixa'],['empresas','Empresas','predio'],['contatos','Pessoas','pessoas']]},
  {id:'tarefas',nome:'Tarefas',itens:[['followups','Atividades','calendario','nav-today-count']]},
  {id:'comunicacao',nome:'Comunicação',itens:[['conversas','Conversas','balao','nav-wa-count'],['agendamento','Agendamento','relogio']]},
  {id:'analises',nome:'Análises',itens:[['relatorios','Relatórios','grafico'],['dashboard','Indicadores','alvo']]},
];
const ICONES={
  documento:'<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h7M9 17h7"/>',
  caixa:'<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/>',
  radar:'<path d="M12 3a9 9 0 1 0 9 9"/><path d="M12 7.5a4.5 4.5 0 1 0 4.5 4.5"/><path d="M12 12l7-7"/>',
  alvo:'<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4"/><path d="M12 12h0"/>',
  casa:'<path d="m3 11 9-8 9 8"/><path d="M5 9.5V21h14V9.5"/>',
  balao:'<path d="M21 12a8 8 0 0 1-11.6 7.1L4 21l1.7-5A8 8 0 1 1 21 12z"/>',
  brilho:'<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M19 16v4M17 18h4"/>',
  funil:'<path d="M3 4h18l-7 8.5V20l-4-2v-5.5z"/>',
  pessoas:'<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.8a3.5 3.5 0 0 1 0 6.4M18.5 14.5A6.5 6.5 0 0 1 21.5 20"/>',
  predio:'<path d="M4 21V4h10v17M14 9h6v12M2 21h20"/><path d="M8 8h2M8 12h2M8 16h2M17 13h0M17 17h0"/>',
  calendario:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4M16 3v4M3 10h18"/>',
  relogio:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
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

/* ══════ LIGAÇÃO ══════ */
desenharMenu();
document.body.classList.toggle('menu-estreito',!!localStorage.getItem('le_menu_estreito'));
