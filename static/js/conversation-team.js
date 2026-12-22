/* Atendimento em equipe nas conversas.
   Usa de app.js: authFetch, esc, loadConversas, voltarParaLista, inserirEmoji e
   _conversaAberta; de deals.js: funnelApi. */

let _ctFiltro={mostrar:'todas',etiqueta:'',ordem:'recentes'};
let _ctTags=null;   // etiquetas da equipe

const _CT_MOSTRAR=[['todas','Todas'],['minhas','Do meu número'],['transferidas','Transferidas para mim'],
  ['nao_respondidas','Não respondidas'],['adiadas','Adiadas'],['prioridade','Com prioridade']];

const _ctApi=(id,parte='',method,body)=>funnelApi(`/api/conversation-team/${id}${parte}`,method,body);

/* HTML só é trocado quando muda: o recarregamento de 15 s não derruba o foco. */
function _ctPor(el,html){
  if(el&&el._ctHtml!==html){el._ctHtml=html;el.innerHTML=html;}
}

function _ctData(iso){
  return new Date(iso).toLocaleString('pt-BR',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
}

async function _ctCarregarTags(){
  try{_ctTags=(await funnelApi('/api/tags')).tags;}catch(_){}
}

/* ══════ FILTROS DA LISTA ══════ */
function conversationTeamQuery(busca){
  const p=new URLSearchParams(),m=_ctFiltro.mostrar;
  if(m==='minhas'||m==='transferidas')p.set('de',m);
  else if(m!=='todas')p.set(m,'true');
  if(_ctFiltro.etiqueta)p.set('etiqueta',_ctFiltro.etiqueta);
  if(_ctFiltro.ordem!=='recentes')p.set('ordem',_ctFiltro.ordem);
  if(busca&&busca.trim())p.set('q',busca.trim().slice(0,100));
  const s=p.toString();
  return s?'?'+s:'';
}

function conversationTeamHasFilter(){
  return _ctFiltro.mostrar!=='todas'||!!_ctFiltro.etiqueta;
}

async function conversationTeamFilters(el){
  if(!el)return;
  const desenhar=()=>{
    const op=(lista,atual)=>lista.map(([v,t])=>`<option value="${v}"${String(v)===atual?' selected':''}>${esc(t)}</option>`).join('');
    _ctPor(el,`<label>Mostrar<select onchange="conversationTeamFilter('mostrar',this.value)">${op(_CT_MOSTRAR,_ctFiltro.mostrar)}</select></label>
      <label>Etiqueta<select onchange="conversationTeamFilter('etiqueta',this.value)">${op([['','Todas'],...(_ctTags||[]).map(t=>[t.id,t.name])],_ctFiltro.etiqueta)}</select></label>
      <label class="ct-larga">Ordem<select onchange="conversationTeamFilter('ordem',this.value)">${op([['recentes','Mais recentes'],['espera','Esperando há mais tempo']],_ctFiltro.ordem)}</select></label>`);
  };
  desenhar();
  await _ctCarregarTags();
  desenhar();
}

function conversationTeamFilter(campo,valor){
  _ctFiltro[campo]=valor;
  loadConversas();
}

/* ══════ NA LISTA ══════ */
function conversationTeamMarks(c){
  const marcas=[];
  if(c.prioridade)marcas.push('<span class="ct-marca urgente">Prioridade</span>');
  if(c.para_mim)marcas.push('<span class="ct-marca">Transferida para você</span>');
  else if(c.responsavel)marcas.push(`<span class="ct-marca">Com ${esc(c.responsavel)}</span>`);
  if(c.adiada_ate)marcas.push(`<span class="ct-marca">Adiada até ${esc(_ctData(c.adiada_ate))}</span>`);
  (c.etiquetas||[]).forEach(t=>marcas.push(`<span class="ct-marca cor-${esc(t.color)}">${esc(t.name)}</span>`));
  return marcas.length?`<span class="ct-marcas">${marcas.join('')}</span>`:'';
}

/* ══════ RESPOSTAS PRONTAS ══════ */
function conversationTeamTemplateButton(){
  if(typeof messageTemplatePicker!=='function')return '';
  return `<button type="button" class="cv-btn ct-pronta" onclick="conversationTeamTemplate()">Respostas prontas</button>`;
}

/* Só escreve no campo: quem envia é a pessoa. */
function conversationTeamTemplate(){
  const id=_conversaAberta;
  messageTemplatePicker({canal:'whatsapp',aoEscolher:m=>{
    if(_conversaAberta===id&&m.body)inserirEmoji('cv-texto',m.body);
  }});
}

/* ══════ PAINEL DA CONVERSA ══════ */
function conversationTeamPanel(el){
  if(!el)return;
  if(!el.firstElementChild){
    el.className='cv-ficha-sec ct-painel';
    el.innerHTML=`<div class="cv-ficha-sec-tit">Atendimento em equipe</div>
      <p class="ct-status" role="status">Carregando…</p>
      <button type="button" class="cv-btn ct-repetir" hidden>Tentar de novo</button>
      <div class="ct-corpo" hidden>
        <div class="ct-quem"></div>
        <label class="ct-check"><input type="checkbox" class="ct-prio"> Prioridade</label>
        <div class="ct-adiar">
          <p class="ct-adiada" hidden></p>
          <label class="ct-campo">Adiar até<input type="datetime-local" class="ct-quando"></label>
          <div class="ct-botoes">
            <button type="button" class="cv-btn ct-adiar-ok">Adiar</button>
            <button type="button" class="cv-btn ct-voltar" hidden>Voltar agora</button>
          </div>
        </div>
        <details class="ct-etiquetas"><summary>Etiquetas</summary><div class="ct-tags"></div></details>
        <div class="ct-notas-bloco">
          <div class="cv-ficha-sec-tit">Notas internas (o cliente não vê)</div>
          <ul class="ct-notas"></ul>
          <label class="ct-campo">Nova nota<textarea class="ct-nota" rows="2" maxlength="2000"></textarea></label>
          <button type="button" class="cv-btn ct-anotar">Guardar nota</button>
        </div>
      </div>`;
    const q=s=>el.querySelector(s);
    q('.ct-repetir').onclick=()=>conversationTeamPanel(el);
    q('.ct-prio').onchange=e=>_ctAcao(el,'/priority','PUT',{priority:e.target.checked});
    q('.ct-adiar-ok').onclick=()=>{
      const v=q('.ct-quando').value;
      if(!v){_ctAviso(el,'Escolha a data e a hora.',true);q('.ct-quando').focus();return;}
      _ctAcao(el,'/snooze','PUT',{until:new Date(v).toISOString()},()=>{q('.ct-quando').value='';});
    };
    q('.ct-voltar').onclick=()=>_ctAcao(el,'/snooze','PUT',{until:null});
    q('.ct-tags').onchange=()=>_ctAcao(el,'/tags','PUT',
      {tag_ids:[...el.querySelectorAll('.ct-tags input:checked')].map(i=>Number(i.value))});
    q('.ct-anotar').onclick=()=>{
      const campo=q('.ct-nota');
      if(!campo.value.trim()){_ctAviso(el,'Escreva a nota antes de guardar.',true);campo.focus();return;}
      _ctAcao(el,'/notes','POST',{body:campo.value},()=>{campo.value='';});
    };
    q('.ct-quem').onclick=e=>{
      const botao=e.target.closest('button');
      if(!botao)return;
      const sel=el.querySelector('.ct-destino');
      _ctAcao(el,'/assignee','PUT',{user_id:botao.dataset.devolver?null:(sel.value||null)});
    };
  }
  _ctAtualizar(el);
}

function _ctAviso(el,texto,erro){
  const p=el.querySelector('.ct-status');
  p.textContent=texto;p.hidden=!texto;p.classList.toggle('sub-err',!!erro);
}

async function _ctAtualizar(el){
  const vez=el._ctVez=(el._ctVez||0)+1;
  try{
    if(!_ctTags)await _ctCarregarTags();
    const d=await _ctApi(el.dataset.id);
    if(vez!==el._ctVez)return;
    if(el._ctFalhou){el._ctFalhou=false;_ctAviso(el,'');}
    _ctDesenhar(el,d);
  }catch(e){
    if(vez!==el._ctVez||e.message==='not_authenticated')return;
    el._ctFalhou=true;
    _ctAviso(el,e.message,true);
    el.querySelector('.ct-repetir').hidden=false;
  }
}

async function _ctAcao(el,parte,method,body,depois){
  if(el._ctOcupado)return;
  el._ctOcupado=true;el._ctVez=(el._ctVez||0)+1;
  _ctAviso(el,'Salvando…');
  try{
    const d=await _ctApi(el.dataset.id,parte,method,body);
    if(depois)depois();
    if(d.returned){voltarParaLista();}
    else{_ctAviso(el,'Salvo.');_ctDesenhar(el,d);}
    loadConversas();
  }catch(e){
    if(e.message!=='not_authenticated'){_ctAviso(el,e.message,true);_ctAtualizar(el);}
  }finally{el._ctOcupado=false;}
}

function _ctDesenhar(el,d){
  const q=s=>el.querySelector(s);
  if(q('.ct-status').textContent==='Carregando…')_ctAviso(el,'');
  q('.ct-corpo').hidden=false;
  q('.ct-repetir').hidden=true;

  const atual=d.assignee?d.assignee.id:'';
  const colegas=[...d.members];
  if(d.assignee&&!colegas.some(m=>m.id===atual))colegas.push(d.assignee);
  _ctPor(q('.ct-quem'),d.is_owner
    ?(colegas.length
      ?`<label class="ct-campo">Quem atende<select class="ct-destino">
          <option value="">Eu (dono do número)</option>
          ${colegas.map(m=>`<option value="${esc(m.id)}"${m.id===atual?' selected':''}>${esc(m.name)}</option>`).join('')}
        </select></label><button type="button" class="cv-btn">Transferir</button>`
      :'<p class="ct-nada">Não há colegas ativos para transferir.</p>')
    :`<p>Conversa do número de <strong>${esc(d.owner.name)}</strong>, transferida para você.</p>
      <button type="button" class="cv-btn" data-devolver="1">Devolver ao dono</button>`);

  q('.ct-prio').checked=d.priority;
  const adiada=q('.ct-adiada');
  adiada.hidden=!d.snoozed_until;
  adiada.textContent=d.snoozed_until?`Adiada até ${_ctData(d.snoozed_until)}. Volta antes se o cliente responder.`:'';
  q('.ct-voltar').hidden=!d.snoozed_until;

  const marcadas=new Set(d.tags.map(t=>t.id));
  q('.ct-etiquetas summary').textContent=d.tags.length?`Etiquetas: ${d.tags.map(t=>t.name).join(', ')}`:'Etiquetas';
  _ctPor(q('.ct-tags'),!_ctTags
    ?'<p class="ct-nada">Não foi possível carregar as etiquetas.</p>'
    :_ctTags.length
      ?_ctTags.map(t=>`<label class="ct-check"><input type="checkbox" value="${t.id}"${marcadas.has(t.id)?' checked':''}> ${esc(t.name)}</label>`).join('')
      :'<p class="ct-nada">A equipe ainda não tem etiquetas.</p>');

  _ctPor(q('.ct-notas'),d.notes.length
    ?d.notes.map(n=>`<li><span class="ct-nota-quem">${esc(n.author)} · ${esc(_ctData(n.created_at))}</span>${esc(n.body)}</li>`).join('')
    :'<li class="ct-nada">Nenhuma nota ainda.</li>');
}
