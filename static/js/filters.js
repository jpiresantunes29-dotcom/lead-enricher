/* Filtro avançado com grupos E/OU e filtros salvos, para negócios e pessoas.
   Usa de app.js: esc; de deals.js: funnelApi, dealDialog, _campoInvalido, parseMoney e dealMoney.

   openFilterBuilder({entity,definition,saved,onApply}): entity é 'deal' ou 'contact'.
     Ao aplicar chama onApply(definition,saved); ao tirar o filtro, onApply(null,null).
     saved é {id,name}, ou null quando as condições não são as de um filtro salvo.
   filterSummary(definition,entity): resumo em texto puro (use esc ao desenhar).
   filterQuery(params,definition,saved): põe o filtro nos parâmetros da listagem.
   filterBar({adv,entity,warnings,abrir,tirar}): botão que abre a janela e o filtro em
     uso; adv é {definition,saved} ou null, abrir e tirar são as chamadas dos botões. */

const FILTER_JOIN={and:'e',or:'ou'};
/* Acima disto o endereço ficaria longo demais: vai o número do filtro salvo. */
const FILTER_MAX_JSON=6000;
/* Últimos campos recebidos de cada entidade, para o resumo. */
const _filterFields={};
let _filtro=null;

const filterApi=(path='',method,body)=>funnelApi('/api/filters'+path,method,body);

async function loadFilterFields(entity){
  _filterFields[entity]=await filterApi('/fields?entity='+entity);
  return _filterFields[entity];
}

function filterQuery(params,definition,saved){
  if(!definition)return params;
  const json=JSON.stringify(definition);
  if(saved&&json.length>FILTER_MAX_JSON)params.set('filter_id',saved.id);
  else params.set('filter',json);
  return params;
}

/* ══════ RESUMO ══════ */
const _filterCount=d=>(d?.groups||[]).reduce((n,g)=>n+g.conditions.length,0);

function _filterValueText(campo,valor){
  if(campo.type==='choice'||campo.type==='tag')
    return campo.options.find(o=>o.value===valor)?.label||'opção excluída';
  if(campo.type==='boolean')return valor?'sim':'não';
  if(campo.type==='money')return dealMoney(valor);
  if(campo.type==='number')return Number(valor).toLocaleString('pt-BR',{maximumFractionDigits:20});
  if(campo.type==='date')return String(valor).split('-').reverse().join('/');
  return campo.type==='time'?String(valor):`“${valor}”`;
}

function _filterConditionText(fields,c){
  const campo=fields.find(f=>f.key===c.field),op=campo?.operators.find(o=>o.key===c.op);
  if(!op)return 'campo excluído';
  if(op.values==='none')return `${campo.label} ${op.label}`;
  if(op.values==='days')
    return `${campo.label} ${c.value===1?'hoje':op.label.replace('dias',`${c.value} dias`)}`;
  return `${campo.label} ${op.label} ${[].concat(c.value).map(v=>_filterValueText(campo,v)).join(' e ')}`;
}

function filterSummary(definition,entity){
  const n=_filterCount(definition);
  if(!n)return '';
  const conhece=e=>e&&definition.groups.every(g=>g.conditions.every(c=>
    c.field.startsWith('custom:')||e.fields.some(f=>f.key===c.field)));
  const cat=entity?_filterFields[entity]:Object.values(_filterFields).find(conhece);
  if(!cat)return `Filtro com ${n} ${n===1?'condição':'condições'}`;
  const grupos=definition.groups.map(g=>{
    const t=g.conditions.map(c=>_filterConditionText(cat.fields,c)).join(` ${FILTER_JOIN[g.match]} `);
    return definition.groups.length>1&&g.conditions.length>1?`(${t})`:t;
  });
  return grupos.join(` ${FILTER_JOIN[definition.match]} `);
}

function filterBar({adv,entity,warnings=[],abrir,tirar}){
  return `<div class="filter-bar"><button type="button" class="btn-outline" aria-haspopup="dialog" onclick="${abrir}">Filtro avançado</button>
    ${adv?`<span class="filter-use">${adv.saved?`<strong>${esc(adv.saved.name)}</strong>: `:''}${esc(filterSummary(adv.definition,entity))}</span>
      <button type="button" class="btn-link" onclick="${tirar}">Tirar filtro</button>`:''}</div>
    ${warnings.map(a=>`<p class="filter-warn" role="status">${esc(a)}</p>`).join('')}`;
}

/* ══════ ESTADO DA JANELA ══════ */
/* Na janela todo valor é o texto do campo, em v[0] e v[1]; só vira o tipo certo ao aplicar. */
const _filterField=key=>_filtro.cat.fields.find(f=>f.key===key);
const _filterOp=c=>_filterField(c.field)?.operators.find(o=>o.key===c.op);

function _filterNewCondition(){
  const f=_filtro.cat.fields[0];
  return {field:f.key,op:f.operators[0].key,v:['','']};
}
const _filterNewGroup=()=>({match:'and',conditions:[_filterNewCondition()]});

function _filterToText(tipo,valor){
  if(valor==null)return '';
  if(tipo==='money')return (valor/100).toLocaleString('pt-BR',{minimumFractionDigits:2});
  if(tipo==='number')return String(valor).replace('.',',');
  return String(valor);
}

function _filterLoad(definition){
  if(!_filterCount(definition)){
    _filtro.match='and';_filtro.groups=[_filterNewGroup()];
    return;
  }
  _filtro.match=definition.match;
  _filtro.groups=definition.groups.map(g=>({match:g.match,conditions:g.conditions.map(c=>{
    const op=_filterOp(c),tipo=op?.values==='days'?'days':_filterField(c.field)?.type;
    const v=[].concat(c.value).map(x=>_filterToText(tipo,x));
    return {field:c.field,op:c.op,v:[v[0]||'',v[1]||'']};
  })}));
}

function _filterNumber(txt){
  let s=txt.trim();
  if(s.includes(','))s=s.replace(/\./g,'').replace(',','.');
  else if(/^-?\d{1,3}(\.\d{3})+$/.test(s))s=s.replace(/\./g,'');
  return /^-?\d+(\.\d+)?$/.test(s)?Number(s):null;
}

/* Texto do campo vira valor; null quer dizer que não serve. */
function _filterRead(campo,op,txt){
  if(op.values==='days'){
    const n=/^\d+$/.test(txt.trim())?Number(txt):0;
    return n>=1&&n<=_filtro.cat.limits.days?n:null;
  }
  if(!txt.trim())return null;
  if(campo.type==='money')return parseMoney(txt);
  if(campo.type==='number')return _filterNumber(txt);
  if(campo.type==='boolean')return txt==='true';
  if(campo.type==='choice'||campo.type==='tag')
    return campo.options.find(o=>String(o.value)===txt)?.value??null;
  return txt.trim();
}

const FILTER_ASK={
  days:()=>`Informe de 1 a ${_filtro.cat.limits.days} dias.`,money:()=>'Valor inválido. Use o formato 2.500,00.',
  number:()=>'Número inválido.',date:()=>'Escolha a data.',time:()=>'Escolha o horário.',
  choice:()=>'Escolha uma opção.',tag:()=>'Escolha uma etiqueta.',boolean:()=>'Escolha sim ou não.',
  phone:()=>'Informe o telefone.',text:()=>'Escreva o que procurar.',
};

function _filterDefinition(){
  // Sem mudança, vale o que está salvo, mesmo que uma opção tenha sido excluída.
  if(!_filtro.sujo&&_filtro.original)return _filtro.original;
  return {match:_filtro.match,groups:_filtro.groups.map((g,i)=>({match:g.match,conditions:g.conditions.map((c,j)=>{
    const campo=_filterField(c.field),op=_filterOp(c),nome=k=>`g${i}c${j}${k}`;
    if(!op)throw _campoInvalido(nome('f'),'Este campo foi excluído. Troque ou remova a condição.');
    if(op.values==='none')return {field:c.field,op:c.op,value:null};
    const lidos=c.v.slice(0,op.values==='two'?2:1).map((txt,k)=>{
      const valor=_filterRead(campo,op,txt);
      if(valor===null)throw _campoInvalido(nome('v'+k),`${campo.label}: ${FILTER_ASK[op.values==='days'?'days':campo.type]()}`);
      return valor;
    });
    if(op.values==='two'&&lidos[0]>lidos[1])throw _campoInvalido(nome('v1'),`${campo.label}: o fim vem antes do começo.`);
    return {field:c.field,op:c.op,value:op.values==='two'?lidos:lidos[0]};
  })}))};
}

const _filterSaved=()=>_filtro.salvos.find(s=>s.id===_filtro.salvoId);

/* ══════ DESENHO ══════ */
function _filterOptions(lista,atual,vazio){
  const op=o=>`<option value="${esc(o.value)}"${String(o.value)===atual?' selected':''}>${esc(o.label)}</option>`;
  const grupos=[...new Set(lista.map(o=>o.group||''))];
  const excluida=atual&&!lista.some(o=>String(o.value)===atual);
  return `${vazio?`<option value=""${atual?'':' selected'}>${vazio}</option>`:''}${
    excluida?`<option value="${esc(atual)}" selected disabled>Não existe mais</option>`:''}${grupos.map(g=>{
    const itens=lista.filter(o=>(o.group||'')===g).map(op).join('');
    return g?`<optgroup label="${esc(g)}">${itens}</optgroup>`:itens;
  }).join('')}`;
}

function _filterInput(campo,op,c,i,j,k){
  const nome=`g${i}c${j}v${k}`,rotulo=op.values==='two'?['De','Até'][k]:op.values==='days'?'Dias, contando hoje':'Valor';
  const base=`name="${nome}" data-a="value" data-g="${i}" data-c="${j}" data-k="${k}"`,v=c.v[k];
  let html;
  if(op.values==='days')html=`<input ${base} inputmode="numeric" maxlength="4" autocomplete="off" value="${esc(v)}">`;
  else if(campo.type==='choice'||campo.type==='tag')html=`<select ${base}>${_filterOptions(campo.options,v,'Escolha')}</select>`;
  else if(campo.type==='boolean')html=`<select ${base}>${_filterOptions([{value:'true',label:'Sim'},{value:'false',label:'Não'}],v,'Escolha')}</select>`;
  else if(campo.type==='date'||campo.type==='time')html=`<input ${base} type="${campo.type}" value="${esc(v)}">`;
  else if(campo.type==='money'||campo.type==='number')html=`<input ${base} inputmode="decimal" maxlength="30" autocomplete="off" value="${esc(v)}"${campo.type==='money'?' placeholder="0,00"':''}>`;
  else{
    const lista=campo.suggestions.length?`fl-${i}-${j}`:'';
    html=`<input ${base} maxlength="200" autocomplete="off" value="${esc(v)}"${campo.type==='phone'?' inputmode="tel"':''}${lista?` list="${lista}"`:''}>${
      lista?`<datalist id="${lista}">${campo.suggestions.map(s=>`<option value="${esc(s)}">`).join('')}</datalist>`:''}`;
  }
  return `<label>${rotulo}${html}</label>`;
}

function _filterRow(c,i,j,total){
  const campo=_filterField(c.field),op=_filterOp(c),dados=`data-g="${i}" data-c="${j}"`;
  const campos=_filtro.cat.fields.map(f=>({value:f.key,label:f.label,group:f.custom?'Campos personalizados':''}));
  const valores=!op||op.values==='none'?'':(op.values==='two'?[0,1]:[0]).map(k=>_filterInput(campo,op,c,i,j,k)).join('');
  return `<div class="filter-row" role="group" aria-label="Condição ${j+1} do grupo ${i+1}">
    <label>Campo<select name="g${i}c${j}f" data-a="field" ${dados}>${_filterOptions(campos,c.field)}</select></label>
    ${op?`<label>Comparação<select name="g${i}c${j}o" data-a="op" ${dados}>${campo.operators.map(o=>
      `<option value="${o.key}"${o.key===c.op?' selected':''}>${esc(o.label)}</option>`).join('')}</select></label>`:''}
    ${valores?`<div class="filter-values">${valores}</div>`:''}
    ${total>1?`<button type="button" class="btn-outline deal-danger" data-a="del-cond" ${dados} aria-label="Remover condição ${j+1} do grupo ${i+1}">Remover</button>`:''}
  </div>`;
}

const _filterJoinSelect=(nome,rotulo,valor,extra)=>`<label class="filter-join">${rotulo}
  <select name="${nome}" ${extra}><option value="and"${valor==='and'?' selected':''}>E: todas precisam valer</option>
  <option value="or"${valor==='or'?' selected':''}>OU: basta uma valer</option></select></label>`;

function _filterGroup(g,i,total){
  const n=g.conditions.length,{limits}=_filtro.cat;
  return `${i?`<p class="filter-between" aria-hidden="true">${FILTER_JOIN[_filtro.match].toUpperCase()}</p>`:''}
    <fieldset class="filter-group"><legend>Grupo ${i+1}</legend>
      ${n>1?_filterJoinSelect(`g${i}m`,'Entre as condições deste grupo',g.match,`data-a="group-match" data-g="${i}"`):''}
      ${g.conditions.map((c,j)=>_filterRow(c,i,j,total)).join('')}
      <div class="deal-actions"><button type="button" class="btn-outline" name="g${i}add" data-a="add-cond" data-g="${i}" ${n<limits.conditions?'':'disabled'}>Adicionar condição</button>
        ${_filtro.groups.length>1?`<button type="button" class="btn-link deal-danger" data-a="del-group" data-g="${i}">Remover grupo ${i+1}</button>`:''}</div>
    </fieldset>`;
}

function _filterPanel(tipo){
  if(_filtro.painel!==tipo)return '';
  const s=_filterSaved();
  if(tipo==='excluir')return `<div class="filter-panel" role="group" aria-label="Excluir filtro">
    <p>Excluir “${esc(s.name)}”?${s.shared?' Ele também some para a equipe.':''} Não dá para desfazer.</p>
    <div class="deal-actions"><button type="button" class="btn-outline deal-danger" name="panelGo" data-a="delete">Excluir filtro</button>
      <button type="button" class="btn-outline" data-a="close-panel">Manter</button></div></div>`;
  const editar=tipo==='editar';
  return `<div class="filter-panel" role="group" aria-label="${editar?'Renomear ou compartilhar':'Salvar filtro'}">
    <label>Nome do filtro<input name="saveName" maxlength="80" autocomplete="off" value="${esc(editar?s.name:'')}" placeholder="Ex.: Propostas paradas"></label>
    <label class="deal-check"><input type="checkbox" name="saveShared" ${editar&&s.shared?'checked':''}>Compartilhar com a equipe</label>
    <div class="deal-actions"><button type="button" class="btn-outline" name="panelGo" data-a="${editar?'rename':'create'}">${editar?'Salvar nome':'Salvar'}</button>
      <button type="button" class="btn-outline" data-a="close-panel">Voltar</button></div></div>`;
}

function _filterSavedBar(){
  const {salvos,salvoId,sujo}=_filtro,s=_filterSaved();
  if(!salvos.length)return '<p class="deal-muted">Nenhum filtro salvo ainda. Monte as condições e salve para usar de novo.</p>';
  const lista=[...salvos.filter(x=>x.mine).map(x=>({value:x.id,label:x.name+(x.shared?' (compartilhado)':''),group:'Meus'})),
    ...salvos.filter(x=>!x.mine).map(x=>({value:x.id,label:`${x.name}, de ${x.author}`,group:'Da equipe'}))];
  return `<div class="filter-saved"><label>Filtro salvo<select name="saved" data-a="saved">${
      _filterOptions(lista,salvoId?String(salvoId):'','Nenhum, montar agora')}</select></label>
    ${s?.can_edit?`<button type="button" class="btn-outline" name="openEdit" data-a="open-panel" data-p="editar">Renomear ou compartilhar</button>
      <button type="button" class="btn-outline deal-danger" name="openDelete" data-a="open-panel" data-p="excluir">Excluir</button>`:''}</div>
    ${s&&sujo?'<p class="deal-muted">As condições mudaram depois de salvas.</p>':''}
    ${s&&!sujo?s.warnings.map(a=>`<p class="filter-warn">${esc(a)}</p>`).join(''):''}`;
}

function _filterRender(foco){
  const corpo=document.getElementById('filter-body');
  if(!corpo)return;
  const {groups,cat,painel}=_filtro,s=_filterSaved();
  const total=groups.reduce((n,g)=>n+g.conditions.length,0);
  corpo.innerHTML=`${_filterSavedBar()}${_filterPanel('editar')}${_filterPanel('excluir')}
    ${groups.length>1?_filterJoinSelect('match','Entre os grupos',_filtro.match,'data-a="match"'):''}
    ${groups.map((g,i)=>_filterGroup(g,i,total)).join('')}
    <div class="deal-actions"><button type="button" class="btn-outline" name="addGroup" data-a="add-group" ${groups.length<cat.limits.groups?'':'disabled'}>Adicionar grupo</button>
      ${s?.can_edit&&_filtro.sujo?'<button type="button" class="btn-outline" name="saveChanges" data-a="update">Salvar alterações</button>':''}
      ${painel==='novo'?'':`<button type="button" class="btn-outline" name="openNew" data-a="open-panel" data-p="novo">${s?'Salvar como novo':'Salvar filtro'}</button>`}
      ${_filtro.aplicado?'<button type="button" class="btn-link" data-a="clear">Tirar filtro</button>':''}</div>
    ${_filterPanel('novo')}`;
  if(foco)corpo.querySelector(`[name="${foco}"]`)?.focus();
}

/* ══════ AÇÕES ══════ */
function _filterSay(txt){
  const el=document.getElementById('filter-status');
  if(el)el.textContent=txt;
}

function _filterError(e){
  const dlg=document.getElementById('deal-dialog'),erro=dlg.querySelector('.deal-error');
  if(e.message==='not_authenticated'){dlg.close();return;}
  _filterSay('');
  erro.textContent=e.message;erro.hidden=false;
  const c=e.campo&&dlg.querySelector('form').elements[e.campo];
  if(c){c.setAttribute('aria-invalid','true');c.focus();}
}

function _filterClearError(){
  const dlg=document.getElementById('deal-dialog');
  dlg.querySelector('.deal-error').hidden=true;
  dlg.querySelectorAll('[aria-invalid]').forEach(c=>c.removeAttribute('aria-invalid'));
}

function _filterChange(alvo){
  const {a,g,c,k}=alvo.dataset,cond=c===undefined?null:_filtro.groups[g].conditions[c];
  if(a==='saved'){
    const s=_filtro.salvos.find(x=>String(x.id)===alvo.value);
    Object.assign(_filtro,{salvoId:s?.id||null,sujo:false,painel:null});
    // Guardado em formato antigo: não abre, mas ainda pode ser excluído.
    _filtro.original=Array.isArray(s?.definition?.groups)?s.definition:null;
    _filterLoad(_filtro.original);
    _filterRender('saved');
    _filterSay(s?`Filtro ${s.name} aberto.`:'');
    return;
  }
  if(a==='value'){
    cond.v[k]=alvo.value;
    if(_filtro.sujo)return;
    _filtro.sujo=true;
    // Só redesenha quando há um filtro salvo na tela, que passa a estar "mudado".
    if(_filtro.salvoId){
      const pos=alvo.selectionStart;
      _filterRender(alvo.name);
      if(pos!=null)document.activeElement.setSelectionRange?.(pos,pos);
    }
    return;
  }
  if(a==='match')_filtro.match=alvo.value;
  else if(a==='group-match')_filtro.groups[g].match=alvo.value;
  else if(a==='field')Object.assign(cond,{field:alvo.value,op:_filterField(alvo.value).operators[0].key,v:['','']});
  else if(a==='op'){
    const dias=_filterOp(cond)?.values==='days';
    cond.op=alvo.value;
    if(dias!==(_filterOp(cond).values==='days'))cond.v=['',''];
  }else return;
  _filtro.sujo=true;
  _filterRender(alvo.name);
}

function _filterTouch(foco){_filtro.sujo=true;_filterRender(foco);}

const FILTER_CLICK={
  'add-cond':({g})=>{
    const lista=_filtro.groups[g].conditions;
    lista.push(_filterNewCondition());
    _filterTouch(`g${g}c${lista.length-1}f`);
  },
  'del-cond':({g,c})=>{
    const grupo=_filtro.groups[g];
    grupo.conditions.splice(c,1);
    if(grupo.conditions.length){_filterTouch(`g${g}add`);return;}
    _filtro.groups.splice(g,1);
    _filterTouch('addGroup');
  },
  'add-group':()=>{
    _filtro.groups.push(_filterNewGroup());
    _filterTouch(`g${_filtro.groups.length-1}c0f`);
  },
  'del-group':({g})=>{_filtro.groups.splice(g,1);_filterTouch('addGroup');},
  'open-panel':({p})=>{_filtro.painel=p;_filterRender(p==='excluir'?'panelGo':'saveName');},
  'close-panel':()=>{
    const volta={editar:'openEdit',excluir:'openDelete',novo:'openNew'}[_filtro.painel];
    _filtro.painel=null;_filterRender(volta);
  },
  clear:async()=>{
    const {onApply}=_filtro;
    document.getElementById('deal-dialog').close();
    await onApply(null,null);
  },
  create:()=>_filterSave('',{method:'POST',nome:true,condicoes:true},'Filtro salvo.'),
  rename:()=>_filterSave('/'+_filtro.salvoId,{method:'PATCH',nome:true},'Filtro atualizado.'),
  update:()=>_filterSave('/'+_filtro.salvoId,{method:'PATCH',condicoes:true},'Alterações salvas.'),
  delete:async()=>{
    const estado=_filtro,id=estado.salvoId;
    try{await filterApi('/'+id,'DELETE');}
    catch(e){if(e.status!==404)throw e;}
    if(estado!==_filtro)return;
    Object.assign(estado,{salvos:estado.salvos.filter(s=>s.id!==id),salvoId:null,sujo:true,painel:null});
    _filterRender('openNew');
    _filterSay('Filtro excluído. As condições continuam aqui.');
  },
};

async function _filterSave(path,{method,nome,condicoes},aviso){
  const estado=_filtro,form=document.querySelector('#deal-dialog form'),corpo={};
  if(nome){
    corpo.name=form.elements.saveName.value.trim();
    if(!corpo.name)throw _campoInvalido('saveName','Dê um nome ao filtro.');
    corpo.shared=form.elements.saveShared.checked;
  }
  if(condicoes)corpo.definition=_filterDefinition();
  if(method==='POST')corpo.entity=estado.entity;
  const salvo=await filterApi(path,method,corpo);
  if(estado!==_filtro)return;
  estado.salvos=[...estado.salvos.filter(s=>s.id!==salvo.id),salvo].sort((a,b)=>a.name.localeCompare(b.name,'pt-BR'));
  estado.salvoId=salvo.id;estado.painel=null;
  if(condicoes)Object.assign(estado,{original:salvo.definition,sujo:false});
  _filterRender('saved');
  _filterSay(aviso);
}

async function _filterClick(botao){
  if(botao.disabled)return;
  _filterClearError();
  _filterSay('');
  botao.disabled=true;
  try{await FILTER_CLICK[botao.dataset.a](botao.dataset);}
  catch(e){_filterError(e);}
  finally{if(botao.isConnected)botao.disabled=false;}
}

/* ══════ JANELA ══════ */
function openFilterBuilder({entity,definition=null,saved=null,onApply}){
  const estado=_filtro={entity,onApply,cat:null,salvos:[],salvoId:null,match:'and',groups:[],
    original:_filterCount(definition)?definition:null,aplicado:!!definition,sujo:false,painel:null};
  dealDialog({
    titulo:{deal:'Filtrar negócios',company:'Filtrar empresas'}[entity]||'Filtrar pessoas',acao:'Aplicar filtro',largo:true,
    campos:'<div id="filter-body" class="filter-body"></div><p id="filter-status" class="deal-muted" role="status"></p>',
    enviar:async()=>{
      if(!estado.cat)throw new Error('Espere os campos carregarem.');
      const definicao=_filterDefinition(),s=estado.sujo?null:_filterSaved();
      if(!s&&JSON.stringify(definicao).length>FILTER_MAX_JSON)
        throw new Error('Este filtro ficou grande demais. Salve antes de aplicar.');
      await onApply(definicao,s?{id:s.id,name:s.name}:null);
    },
  });
  const corpo=document.getElementById('filter-body'),aplicar=corpo.closest('form').querySelector('[type=submit]');
  corpo.addEventListener('input',e=>{if(e.target.dataset.a==='value')_filterChange(e.target);});
  corpo.addEventListener('change',e=>{if(e.target.dataset.a&&e.target.dataset.a!=='value')_filterChange(e.target);});
  corpo.addEventListener('click',e=>{const b=e.target.closest('button[data-a]');if(b)_filterClick(b);});
  // Enter no nome salva o filtro em vez de aplicar e fechar a janela.
  corpo.addEventListener('keydown',e=>{
    if(e.key!=='Enter'||e.isComposing||!['saveName','saveShared'].includes(e.target.name))return;
    e.preventDefault();
    _filterClick(corpo.querySelector('[name=panelGo]'));
  });

  const carregar=async()=>{
    corpo.innerHTML='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div>';
    _filterSay('Carregando campos…');
    aplicar.disabled=true;
    try{
      const [cat,lista]=await Promise.all([loadFilterFields(entity),filterApi('?entity='+entity)]);
      if(estado!==_filtro||!corpo.isConnected)return;
      estado.cat=cat;estado.salvos=lista.filters;
      estado.salvoId=lista.filters.some(s=>s.id===saved?.id)?saved.id:null;
      _filterLoad(definition);
      _filterSay('');
      aplicar.disabled=false;
      _filterRender(estado.salvos.length?'saved':'g0c0f');
    }catch(e){
      if(estado!==_filtro||!corpo.isConnected)return;
      _filterSay('');
      if(e.message==='not_authenticated'){document.getElementById('deal-dialog').close();return;}
      corpo.innerHTML=`<p role="alert">${esc(e.message)}</p>${e.status===403?'':'<div><button type="button" class="btn-outline">Tentar de novo</button></div>'}`;
      const b=corpo.querySelector('button');
      if(b){b.onclick=carregar;b.focus();}
    }
  };
  carregar();
}
