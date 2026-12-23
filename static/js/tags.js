/* Etiquetas e responsável: peças usadas em negócios e contatos, e a gestão das etiquetas.
   Usa de deals.js: funnelApi, dealApi, dealDialog, dealNotice, dealFail e _campoInvalido. */

const TAG_COLORS={gray:'Cinza',green:'Verde',blue:'Azul',amber:'Amarelo',red:'Vermelho',purple:'Roxo'};
/* null quer dizer que a lista ainda não veio ou não pôde ser lida. */
let _tags=null;
let _team=null;

/* ══════ LISTAS DE ESCOLHA ══════ */
/* Falha aqui não derruba a tela: os campos avisam que a lista não carregou. */
async function loadChoices(usarGuardada=false){
  if(usarGuardada&&_tags&&_team)return;
  const [tags,equipe]=await Promise.allSettled([funnelApi('/api/tags'),funnelApi('/api/members')]);
  if(tags.status==='fulfilled')_tags=tags.value.tags;
  if(equipe.status==='fulfilled')_team=equipe.value;
}

const _choice=(v,t,atual)=>`<option value="${esc(v)}"${String(v)===String(atual||'')?' selected':''}>${esc(t)}</option>`;
const _choiceFail='<option value="" disabled>Não foi possível carregar a lista</option>';

function tagFilterOptions(atual){
  const lista=_tags||[];
  return _choice('','Todas',atual)+lista.map(t=>_choice(t.id,t.name,atual)).join('')
    +(atual&&!lista.some(t=>String(t.id)===String(atual))?_choice(atual,'Etiqueta escolhida',atual):'')
    +(_tags?'':_choiceFail);
}

function ownerFilterOptions(atual){
  const lista=(_team||[]).filter(m=>!m.me);
  return _choice('','Todos',atual)+_choice('me','Meus',atual)+lista.map(m=>_choice(m.id,m.name,atual)).join('')
    +(atual&&atual!=='me'&&!lista.some(m=>m.id===atual)?_choice(atual,'Responsável escolhido',atual):'')
    +(_team?'':_choiceFail);
}

/* ══════ EXIBIÇÃO ══════ */
const _tagCor=c=>TAG_COLORS[c]?c:'gray';
const tagChip=t=>`<span class="tag-chip tag-${_tagCor(t.color)}" title="${esc(t.name)}">${esc(t.name)}</span>`;

/* No quadro e na lista cabem três; o resto vira um número com os nomes na dica. */
function tagChips(tags,maximo=3){
  if(!tags?.length)return '';
  const resto=tags.slice(maximo),nomes=esc(resto.map(t=>t.name).join(', '));
  return `<div class="tag-list"><span class="sr-only">Etiquetas:</span>${tags.slice(0,maximo).map(tagChip).join('')}${
    resto.length?`<span class="tag-chip tag-gray" title="${nomes}"><span aria-hidden="true">+${resto.length}</span><span class="sr-only">e mais: ${nomes}</span></span>`:''}</div>`;
}

const ownerName=n=>`<span class="owner-name" title="${esc(n.owner.name)}">${esc(n.owner.name)}</span>`;

/* ══════ NA FICHA ══════ */
const TAG_ALVO={
  deal:{caminho:'/api/deals/',ficha:()=>_deal,recarregar:id=>loadDeal(id,true),nome:'este negócio'},
  contact:{caminho:'/api/contacts/',ficha:()=>_contact,recarregar:id=>loadContact(id,true),nome:'esta pessoa'},
};

function ownerAndTags(tipo){
  const n=TAG_ALVO[tipo].ficha(),tem=new Set(n.tags.map(t=>t.id));
  const livres=(_tags||[]).filter(t=>!tem.has(t.id));
  const troca=n.can_edit&&(!_team||_team.some(m=>m.id!==n.owner.id));
  const chips=n.tags.map(t=>`<li class="tag-chip tag-${_tagCor(t.color)}"><span title="${esc(t.name)}">${esc(t.name)}</span>${
    n.can_edit?`<button type="button" aria-label="Tirar a etiqueta ${esc(t.name)}" onclick="removeTag('${tipo}',${t.id})">×</button>`:''}</li>`).join('');
  const somar=!n.can_edit?'':livres.length
    ?`<form class="tag-add" onsubmit="event.preventDefault();addTag('${tipo}',Number(this.elements.tag.value))">
        <label><span class="sr-only">Etiqueta para adicionar</span><select name="tag">${livres.map(t=>_choice(t.id,t.name)).join('')}</select></label>
        <button type="submit" class="btn-outline">Adicionar</button></form>`
    :_tags===null?'<span class="deal-muted">Não foi possível carregar as etiquetas.</span>'
    :_tags.length?'':'<span class="deal-muted">Um administrador cria as etiquetas em Configurações.</span>';
  return `<div class="tag-owner"><span>Responsável:</span> ${ownerName(n)}
      ${troca?`<button type="button" class="btn-link" aria-label="Trocar responsável" onclick="openOwnerChange('${tipo}')">Trocar</button>`:''}</div>
    <div class="tag-box" role="group" aria-label="Etiquetas"><span>Etiquetas:</span>
      ${chips?`<ul class="tag-list">${chips}</ul>`:'<span class="deal-muted">nenhuma</span>'}${somar}</div>`;
}

async function _mudarTag(tipo,id,metodo,aviso,desfazer){
  const alvo=TAG_ALVO[tipo],ficha=alvo.ficha().id;
  try{
    await funnelApi(`${alvo.caminho}${ficha}/tags/${id}`,metodo);
    await alvo.recarregar(ficha);
    if(alvo.ficha()?.id!==ficha)return;
    dealNotice(aviso,false,desfazer);
    (document.querySelector('.view.active .tag-add select')||document.querySelector('.view.active .tag-box button'))?.focus();
  }catch(e){
    if(e.status===404){await loadChoices();await alvo.recarregar(ficha);}
    dealFail(e);
  }
}
const addTag=(tipo,id)=>_mudarTag(tipo,id,'PUT','Etiqueta adicionada.',null);
const removeTag=(tipo,id)=>_mudarTag(tipo,id,'DELETE','Etiqueta retirada.',()=>addTag(tipo,id));

function openOwnerChange(tipo){
  const alvo=TAG_ALVO[tipo],n=alvo.ficha(),souDono=!_team||_team.some(m=>m.me&&m.id===n.owner.id);
  dealDialog({
    titulo:'Trocar responsável',acao:'Trocar',
    campos:`${ownerField(n.owner.id)}${souDono?`<p>Depois da troca, só o novo responsável ou um administrador altera ${alvo.nome}.</p>`:''}
      ${tipo==='deal'?'<p>As tarefas em aberto passam para o novo responsável.</p>':''}`,
    enviar:async form=>{
      const r=await funnelApi(`${alvo.caminho}${n.id}/owner`,'PATCH',{owner_id:readOwner(form)});
      await alvo.recarregar(n.id);
      dealNotice(`Responsável agora: ${r.owner.name}.`);
    },
  });
}

/* ══════ CAMPOS DAS JANELAS ══════ */
const ownerField=(menos='')=>`<label>Novo responsável<select name="owner" autofocus><option value="">Escolha</option>${
  (_team||[]).filter(m=>m.id!==menos).map(m=>_choice(m.id,m.me?m.name+' (você)':m.name)).join('')}${_team?'':_choiceFail}</select></label>`;

function readOwner(form){
  const id=form.elements.owner.value;
  if(!id)throw _campoInvalido('owner','Escolha o responsável.');
  return id;
}

/* Para tirar, só as etiquetas que algum dos marcados tem. */
function tagPicks(action,marcados){
  const usadas=new Set(marcados.flatMap(n=>n.tags.map(t=>t.id)));
  const lista=(_tags||[]).filter(t=>action==='add_tags'||usadas.has(t.id));
  if(!lista.length)return `<p>${_tags===null?'Não foi possível carregar as etiquetas. Recarregue a tela.'
    :action==='add_tags'?'Ainda não há etiquetas. Um administrador cria em Configurações.':'Nenhum dos marcados tem etiqueta.'}</p>`;
  return `<fieldset class="tag-picks"><legend>Etiquetas</legend><div>${lista.map(t=>
    `<label class="deal-check"><input type="checkbox" name="tags" value="${t.id}">${tagChip(t)}</label>`).join('')}</div></fieldset>`;
}

function readTagPicks(form){
  const ids=[...form.querySelectorAll('[name=tags]:checked')].map(c=>Number(c.value));
  if(!ids.length)throw new Error('Escolha ao menos uma etiqueta.');
  if(ids.length>20)throw new Error('Escolha até 20 etiquetas por vez.');
  return ids;
}

/* A partir daqui o lote pede o número digitado, para ninguém mudar a lista toda sem querer. */
const BULK_CONFIRM=20;
const bulkConfirmField=(n,sempre=false)=>sempre||n>=BULK_CONFIRM
  ?`<label>${n===1?'É 1 registro':`São ${n} registros`}. Digite ${n} para confirmar<input name="sure" inputmode="numeric" autocomplete="off"></label>`:'';

function checkBulkConfirm(form,n){
  const campo=form.elements.sure;
  if(campo&&campo.value.trim()!==String(n))throw _campoInvalido('sure',`Digite ${n} para confirmar.`);
}

/* ══════ GESTÃO (CONFIGURAÇÕES) ══════ */
let _tagsAdmin=null;
let _tagsAdminCarga=0;
let _tagsPodeMudar=false;

function renderTagsAdmin(elemento){
  _tagsAdmin=elemento;
  elemento.innerHTML='<p class="deal-notice" role="status" hidden></p><div class="tag-admin"></div>';
  return loadTagsAdmin();
}

function _tagsAviso(txt){
  const el=_tagsAdmin.querySelector('.deal-notice');
  el.textContent=txt;el.hidden=!txt;
}

async function loadTagsAdmin(silencioso=false){
  const carga=++_tagsAdminCarga,corpo=_tagsAdmin.querySelector('.tag-admin');
  if(!silencioso)corpo.innerHTML='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando etiquetas…</p>';
  try{
    const dados=await funnelApi('/api/tags');
    if(carga!==_tagsAdminCarga)return;
    _tags=dados.tags;_tagsPodeMudar=dados.can_manage;
    corpo.innerHTML=_tagsAdminHtml();
    return true;
  }catch(e){
    if(carga!==_tagsAdminCarga||e.message==='not_authenticated')return;
    corpo.innerHTML=_dealErro(e.message,'loadTagsAdmin()');
  }
}

function _tagsAdminHtml(){
  const pode=_tagsPodeMudar;
  const topo=pode?'<div class="deal-bar"><button type="button" class="btn-primary" onclick="openTagForm()">Nova etiqueta</button></div>'
    :'<p class="view-note">Você pode usar as etiquetas. Só um administrador cria, edita ou exclui.</p>';
  if(!_tags.length)return `${topo}<div class="panel"><div class="muted-box">${pode
    ?'Crie etiquetas para separar negócios e pessoas, como “Urgente” ou “Indicação”.':'Ainda não há etiquetas.'}</div></div>`;
  return `${topo}<div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Lista de etiquetas"><table class="lead-tbl">
    <thead><tr><th>Etiqueta</th><th class="deal-num">Negócios</th><th class="deal-num">Empresas</th><th class="deal-num">Pessoas</th>${pode?'<th><span class="sr-only">Ações</span></th>':''}</tr></thead>
    <tbody>${_tags.map(t=>`<tr><td>${tagChip(t)}</td><td class="deal-num">${t.deals}</td><td class="deal-num">${t.companies}</td><td class="deal-num">${t.contacts}</td>
      ${pode?`<td><span class="deal-row-act"><button type="button" class="btn-link" aria-label="Editar ${esc(t.name)}" onclick="openTagForm(${t.id})">Editar</button>
        <button type="button" class="btn-link deal-danger" aria-label="Excluir ${esc(t.name)}" onclick="openTagDelete(${t.id})">Excluir</button></span></td>`:''}</tr>`).join('')}</tbody></table></div>`;
}

function openTagForm(id){
  const t=id?_tags.find(x=>x.id===id):null,cor=t?.color||'gray';
  dealDialog({
    titulo:t?'Editar etiqueta':'Nova etiqueta',acao:t?'Salvar':'Criar etiqueta',
    campos:`<label>Nome<input name="name" maxlength="40" required autofocus autocomplete="off" value="${esc(t?.name||'')}" placeholder="Ex.: Urgente"></label>
      <fieldset class="tag-colors"><legend>Cor</legend><div>${Object.entries(TAG_COLORS).map(([c,nome])=>
        `<label class="tag-chip tag-${c}"><input type="radio" name="color" value="${c}"${c===cor?' checked':''}>${nome}</label>`).join('')}</div></fieldset>`,
    enviar:async form=>{
      const name=form.elements.name.value.trim();
      if(!name)throw _campoInvalido('name','Dê um nome à etiqueta.');
      try{
        await funnelApi('/api/tags'+(t?'/'+t.id:''),t?'PATCH':'POST',{name,color:form.elements.color.value});
      }catch(e){if(e.status===409)e.campo='name';throw e;}
      await loadTagsAdmin(true);
      _tagsAviso(t?'Etiqueta salva.':'Etiqueta criada.');
    },
  });
}

async function openTagDelete(id){
  // A contagem da tela pode ser antiga; a da confirmação precisa ser a de agora.
  if(!await loadTagsAdmin(true))return;
  const t=_tags.find(x=>x.id===id);
  if(!t){_tagsAviso('Esta etiqueta já foi excluída.');return;}
  const uso=[[t.deals,'negócio','negócios'],[t.companies,'empresa','empresas'],[t.contacts,'pessoa','pessoas']].filter(([n])=>n)
    .map(([n,um,varios])=>`${n} ${n===1?um:varios}`).join(' e ');
  dealDialog({
    titulo:'Excluir esta etiqueta?',acao:'Excluir',perigo:true,
    campos:`<p>${uso?`“${esc(t.name)}” está em ${uso} e sai de todos. Os registros continuam.`:`“${esc(t.name)}” não está em uso.`} Não dá para desfazer.</p>`,
    enviar:async()=>{
      await funnelApi(`/api/tags/${id}${uso?'?confirm=true':''}`,'DELETE');
      await loadTagsAdmin(true);
      _tagsAviso('Etiqueta excluída.');
    },
  });
}
