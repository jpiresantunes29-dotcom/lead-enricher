/* Campos personalizados: formulários, ficha e gestão em Configurações.
   Usa de app.js: esc; de deals.js: funnelApi, dealDialog, dealMoney, parseMoney, _campoInvalido
   e _dealErro; de contacts.js: contactPhone. catalog.js usa daqui a lista ordenável. */

const CF_KIND={text:'Texto',longtext:'Texto longo',number:'Número',money:'Valor em reais',date:'Data',time:'Hora',phone:'Telefone',email:'E-mail',link:'Link',
  boolean:'Sim ou não',choice:'Lista: escolher uma opção',multi:'Lista: marcar várias opções'};
const _cfTemOpcoes=kind=>kind==='choice'||kind==='multi';
const CF_ENTITY={deal:['Negócios','negócio','negócios'],contact:['Pessoas','pessoa','pessoas'],company:['Empresas','empresa','empresas']};

const _cfNumero=(v,opcoes)=>Number(v).toLocaleString('pt-BR',{maximumFractionDigits:4,...opcoes});
const _cfVazio=v=>v===undefined||v===null||v===''||(Array.isArray(v)&&!v.length);
/* O campo pode trazer o próprio valor (ficha) ou vir separado, por id. */
const _cfValor=(c,valores)=>valores?valores[c.id]:c.value;

/* "1.250,5", "1250.5" e "1.250" viram número; texto inválido vira null. */
function parseCustomNumber(txt){
  let s=String(txt||'').replace(/\s/g,'');
  if(s.includes(','))s=s.replace(/\./g,'').replace(',','.');
  else if(/^-?\d{1,3}(\.\d{3})+$/.test(s))s=s.replace(/\./g,'');
  return /^-?\d+(\.\d+)?$/.test(s)?Number(s):null;
}

/* ══════ FORMULÁRIO ══════ */
function _cfControle(c,valor){
  const nome=`name="custom.${esc(c.id)}" data-cf-id="${esc(c.id)}" data-cf-kind="${esc(c.kind)}" data-cf-label="${esc(c.label)}"${c.required?' required':''}`;
  const v=_cfVazio(valor)?'':valor;
  const entrada=(extra,texto=v)=>`<input ${nome} ${extra} autocomplete="off" value="${esc(texto)}">`;
  const opcao=(o,rotulo)=>`<option value="${esc(o)}"${String(v)===String(o)?' selected':''}>${esc(rotulo)}</option>`;
  switch(c.kind){
    case 'number':return entrada('inputmode="decimal" maxlength="30"',v===''?'':_cfNumero(v,{useGrouping:false}));
    case 'money':return entrada('inputmode="decimal" maxlength="30" placeholder="0,00"',v===''?'':(v/100).toLocaleString('pt-BR',{minimumFractionDigits:2}));
    case 'date':return entrada('type="date" min="1900-01-01" max="2100-12-31"');
    case 'time':return entrada('type="time"');
    case 'phone':return entrada('type="tel" maxlength="40" placeholder="(11) 98888-7777"',contactPhone(v));
    case 'email':return entrada('type="email" maxlength="254" placeholder="nome@empresa.com.br"');
    case 'link':return entrada('type="text" inputmode="url" maxlength="1000" placeholder="https://"');
    case 'longtext':return `<textarea ${nome} rows="4" maxlength="5000">${esc(v)}</textarea>`;
    case 'boolean':return `<select ${nome}>${opcao('','Não informado')}${opcao('true','Sim')}${opcao('false','Não')}</select>`;
    case 'choice':{
      // A opção retirada da lista continua no registro que já a tinha.
      const antiga=v!==''&&!c.options.includes(v)?opcao(v,`${v} (fora da lista)`):'';
      return `<select ${nome}>${opcao('','Escolha')}${c.options.map(o=>opcao(o,o)).join('')}${antiga}</select>`;
    }
    default:return entrada('maxlength="500"');
  }
}

/* Um grupo de caixas não cabe dentro de <label>: o nome do campo vira a legenda. */
function _cfCaixas(c,valor){
  const marcadas=Array.isArray(valor)?valor:[],antigas=marcadas.filter(o=>!c.options.includes(o));
  const caixa=(o,rotulo)=>`<label class="deal-check"><input type="checkbox" value="${esc(o)}"${marcadas.includes(o)?' checked':''}><span>${esc(rotulo)}</span></label>`;
  return `<fieldset class="cf-varias" name="custom.${esc(c.id)}" tabindex="-1" data-cf-id="${esc(c.id)}" data-cf-kind="multi" data-cf-label="${esc(c.label)}">
    <legend>${esc(c.label)}${c.required?' <small>(obrigatório)</small>':''}</legend>
    <div>${c.options.map(o=>caixa(o,o)).join('')}${antigas.map(o=>caixa(o,`${o} (fora da lista)`)).join('')}</div></fieldset>`;
}

function customFieldsHtml(campos,valores=null){
  if(!campos?.length)return '';
  return `<fieldset class="cf-grupo"><legend>Campos personalizados</legend>${campos.map(c=>
    c.kind==='multi'?_cfCaixas(c,_cfValor(c,valores)):`<label><span>${esc(c.label)}${c.required?' <small>(obrigatório)</small>':''}</span>${_cfControle(c,_cfValor(c,valores))}</label>`).join('')}</fieldset>`;
}

/* Para registro novo: a janela abre na hora e os campos entram quando chegam. */
function customFieldsSlot(entity){
  setTimeout(()=>_cfPreencher(entity));
  return `<div data-cf-slot="carregando" data-cf-entity="${esc(entity)}"><p class="deal-muted" role="status">Carregando campos…</p></div>`;
}

async function _cfPreencher(entity){
  const alvo=document.querySelector(`#deal-dialog [data-cf-slot][data-cf-entity="${entity}"]`);
  if(!alvo)return;
  alvo.dataset.cfSlot='carregando';
  try{
    const {fields}=await funnelApi('/api/custom-fields?entity='+entity);
    alvo.innerHTML=customFieldsHtml(fields);
    alvo.hidden=!fields.length;
    alvo.dataset.cfSlot='pronto';
  }catch(e){
    if(e.message==='not_authenticated')return;
    alvo.dataset.cfSlot='erro';
    alvo.innerHTML=`<p class="deal-muted" role="alert">Os campos personalizados não carregaram. Você pode salvar e preencher depois. <button type="button" class="btn-link" onclick="_cfPreencher('${esc(entity)}')">Tentar de novo</button></p>`;
  }
}

/* {id: valor} pronto para `custom`, ou undefined quando o formulário não tem os campos. */
function readCustomFields(form){
  if(form.querySelector('[data-cf-slot="carregando"]'))throw new Error('Espere os campos personalizados carregarem e tente de novo.');
  const controles=[...form.querySelectorAll('[data-cf-id]')].filter(c=>!c.closest('.cf-previa'));
  if(!controles.length)return undefined;
  const custom={};
  for(const c of controles){
    const {cfId,cfKind,cfLabel}=c.dataset;
    if(cfKind==='multi'){
      const marcadas=[...c.querySelectorAll('input:checked')].map(i=>i.value);
      custom[cfId]=marcadas.length?marcadas:null;
      continue;
    }
    const txt=c.value.trim();
    const recusa=msg=>_campoInvalido(c.name,`${cfLabel}: ${msg}`);
    if(c.validity.badInput)throw recusa(cfKind==='time'?'hora incompleta.':'data incompleta.');
    let v=txt||null;
    if(txt&&cfKind==='number'&&(v=parseCustomNumber(txt))===null)throw recusa('informe um número.');
    if(txt&&cfKind==='money'&&(v=parseMoney(txt))===null)throw recusa('use o formato 2.500,00.');
    if(txt&&cfKind==='boolean')v=txt==='true';
    custom[cfId]=v;
  }
  return custom;
}

/* ══════ FICHA ══════ */
function customFieldText(c,v){
  if(c.kind==='money')return dealMoney(v);
  if(c.kind==='number')return _cfNumero(v);
  if(c.kind==='boolean')return v?'Sim':'Não';
  if(c.kind==='phone')return contactPhone(v);
  /* Data pura: passar por Date mudaria o dia conforme o fuso. */
  if(c.kind==='date')return String(v).split('-').reverse().join('/');
  if(Array.isArray(v))return v.join(', ');
  return String(v);
}

function _cfValorHtml(c,v){
  const txt=esc(customFieldText(c,v));
  if(c.kind==='email')return `<a class="btn-link" href="mailto:${encodeURIComponent(v)}">${txt}</a>`;
  if(c.kind==='link'&&/^https?:\/\//i.test(v))return `<a class="btn-link" href="${esc(v)}" target="_blank" rel="noopener noreferrer">${txt}</a>`;
  return c.kind==='longtext'?`<span class="cf-longo">${txt}</span>`:txt;
}

/* Campo vazio não aparece, a não ser que seja obrigatório: aí a ficha cobra. */
function customFieldsView(campos,valores=null){
  const linhas=(campos||[]).map(c=>{
    const v=_cfValor(c,valores);
    if(_cfVazio(v)&&!c.required)return '';
    return `<div><dt>${esc(c.label)}</dt><dd>${_cfVazio(v)?'<span class="deal-flag alerta">Falta preencher</span>':_cfValorHtml(c,v)}</dd></div>`;
  }).join('');
  return linhas?`<section class="cf-ficha"><h3>Campos personalizados</h3><dl class="contact-data">${linhas}</dl></section>`:'';
}

/* ══════ LISTA ORDENÁVEL (também usada por catalog.js) ══════ */
/* `fn` é o prefixo das funções globais: fnMove, fnForm, fnToggle e fnDelete. */
function cfRows(itens,fn){
  return `<ol class="cf-lista">${itens.map((i,n)=>{
    const nome=esc(i.nome),mover=(passo,texto,seta,para)=>`<button type="button" class="btn-outline" data-cf-foco="${para}-${i.id}" aria-label="${texto} ${nome}"${
      itens[n+passo]?'':' disabled'} onclick="${fn}Move(${i.id},${passo})"><span aria-hidden="true">${seta}</span></button>`;
    return `<li><div class="cf-info"><strong>${nome}</strong>${i.ativo?'':' <span class="deal-flag">Desativado</span>'}<br><small>${i.detalhe}</small></div>
      <div class="deal-row-act">${mover(-1,'Subir','↑','subir')}${mover(1,'Descer','↓','descer')}
        <button type="button" class="btn-link" aria-label="Editar ${nome}" onclick="${fn}Form(${i.id})">Editar</button>
        <button type="button" class="btn-link" data-cf-foco="ativo-${i.id}" aria-label="${i.ativo?'Desativar':'Ativar'} ${nome}" onclick="${fn}Toggle(${i.id})">${i.ativo?'Desativar':'Ativar'}</button>
        <button type="button" class="btn-link deal-danger" aria-label="Excluir ${nome}" onclick="${fn}Delete(${i.id})">Excluir</button></div></li>`;
  }).join('')}</ol>`;
}

/* A lista é redesenhada a cada mudança: o foco volta ao botão que foi usado. */
function cfFocus(raiz,...chaves){
  for(const k of chaves){
    const b=raiz.querySelector(`[data-cf-foco="${k}"]:not(:disabled)`);
    if(b){b.focus();return;}
  }
}

function cfMoved(itens,id,passo){
  const ids=itens.map(i=>i.id),de=ids.indexOf(id);
  if(de<0||!(de+passo in ids))return null;
  [ids[de],ids[de+passo]]=[ids[de+passo],ids[de]];
  return ids;
}

function cfNotice(raiz,txt,erro=false){
  const el=raiz.querySelector('.deal-notice');
  el.textContent=txt;el.hidden=!txt;el.classList.toggle('erro',erro);
}

const cfUso=(n,um,varios)=>n?`em ${n} ${n===1?um:varios}`:'sem uso';
const cfSkeleton=txt=>`<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">${txt}</p>`;
const cfTabs=(abas,atual,fn)=>`<div class="deal-tabs" role="group">${Object.entries(abas).map(([k,t])=>
  `<button type="button" data-cf-foco="aba-${k}" aria-pressed="${k===atual}" onclick="${fn}('${k}')">${t}</button>`).join('')}</div>`;
/* Quem não administra vê o motivo, não um erro com "tentar de novo". */
const cfLoadError=(e,acao)=>e.status===403?`<div class="panel"><div class="muted-box">${esc(e.message)}</div></div>`:_dealErro(e.message,acao);

/* ══════ GESTÃO (CONFIGURAÇÕES) ══════ */
let _cfRaiz=null;
let _cfTipo='deal';
let _cfCampos=[];
let _cfLimite=50;
let _cfCarga=0;
let _cfOcupado=false;

const _cfApi=(path='',method,body)=>funnelApi('/api/custom-fields'+path,method,body);

function renderCustomFieldsAdmin(elemento){
  _cfRaiz=elemento;
  elemento.innerHTML='<div class="cf-admin"><p class="deal-notice" role="status" hidden></p><div data-cf-corpo></div></div>';
  return loadCustomFieldsAdmin();
}

function customFieldEntity(tipo){
  _cfTipo=tipo;
  cfNotice(_cfRaiz,'');
  loadCustomFieldsAdmin().then(()=>cfFocus(_cfRaiz,'aba-'+tipo));
}

async function loadCustomFieldsAdmin(silencioso=false){
  const carga=++_cfCarga,corpo=_cfRaiz.querySelector('[data-cf-corpo]');
  if(!silencioso)corpo.innerHTML=cfSkeleton('Carregando campos…');
  try{
    const dados=await _cfApi(`?entity=${_cfTipo}&all=true`);
    if(carga!==_cfCarga)return false;
    _cfCampos=dados.fields;_cfLimite=dados.limit;
    corpo.innerHTML=_cfAdminHtml();
    return true;
  }catch(e){
    if(carga!==_cfCarga||e.message==='not_authenticated')return false;
    corpo.innerHTML=cfLoadError(e,'loadCustomFieldsAdmin()');
    return false;
  }
}

function _cfAdminHtml(){
  const [,um,varios]=CF_ENTITY[_cfTipo],cheio=_cfCampos.length>=_cfLimite;
  const detalhe=c=>[CF_KIND[c.kind],_cfTemOpcoes(c.kind)?`${c.options.length} ${c.options.length===1?'opção':'opções'}`:'',c.required?'obrigatório':'',cfUso(c.used_by,um,varios)].filter(Boolean).join(', ');
  const abas=Object.fromEntries(Object.entries(CF_ENTITY).map(([k,[t]])=>[k,t]));
  return `${cfTabs(abas,_cfTipo,'customFieldEntity')}
    <div class="deal-bar cf-topo"><button type="button" class="btn-primary" data-cf-foco="novo" onclick="customFieldForm()"${cheio?' disabled':''}>Novo campo</button>
      <span>${_cfCampos.length} de ${_cfLimite} campos</span></div>
    ${_cfCampos.length?`<div class="panel">${cfRows(_cfCampos.map(c=>({id:c.id,nome:c.label,ativo:c.active,detalhe:detalhe(c)})),'customField')}</div>`
      :`<div class="panel"><div class="muted-box">Guarde aqui o que o cadastro de ${um} ainda não pergunta, como “Segmento” ou “Data de renovação”.</div></div>`}`;
}

/* Uma mudança por vez: dois cliques rápidos não disputam a mesma ordem. */
async function _cfMudar(acao,aviso,...foco){
  if(_cfOcupado)return;
  _cfOcupado=true;
  try{
    await acao();
    if(await loadCustomFieldsAdmin(true)){cfNotice(_cfRaiz,aviso);cfFocus(_cfRaiz,...foco);}
  }catch(e){
    if(e.message==='not_authenticated')return;
    await loadCustomFieldsAdmin(true);
    cfNotice(_cfRaiz,e.message,true);
  }finally{_cfOcupado=false;}
}

function customFieldMove(id,passo){
  const ids=cfMoved(_cfCampos,id,passo);
  if(!ids)return;
  const [a,b]=passo<0?['subir','descer']:['descer','subir'];
  _cfMudar(()=>_cfApi('/order','PUT',{entity:_cfTipo,ids}),'Ordem salva.',`${a}-${id}`,`${b}-${id}`);
}

function customFieldToggle(id){
  const c=_cfCampos.find(x=>x.id===id);
  _cfMudar(()=>_cfApi('/'+id,'PATCH',{active:!c.active}),
    c.active?'Campo desativado. Os valores continuam guardados.':'Campo ativado.',`ativo-${id}`);
}

const _cfLinhas=txt=>txt.split('\n').map(l=>l.trim()).filter(Boolean);

function customFieldForm(id){
  const c=id?_cfCampos.find(x=>x.id===id):null,entity=_cfTipo,preso=!!c?.used_by;
  dealDialog({
    titulo:c?'Editar campo':`Novo campo de ${CF_ENTITY[entity][1]}`,acao:c?'Salvar':'Criar campo',
    campos:`<div class="cf-form" oninput="previewCustomField(this)" onchange="previewCustomField(this)">
        <label>Nome<input name="label" maxlength="80" required autofocus autocomplete="off" value="${esc(c?.label||'')}" placeholder="Ex.: Segmento"></label>
        <label>Tipo<select name="kind"${preso?' disabled aria-describedby="cf-preso"':''}>${Object.entries(CF_KIND).map(([k,t])=>
          `<option value="${k}"${c?.kind===k?' selected':''}>${t}</option>`).join('')}</select></label>
        ${preso?'<p id="cf-preso" class="deal-muted">O tipo não muda porque já há registros com este campo preenchido.</p>':''}
        <label data-cf-opcoes${_cfTemOpcoes(c?.kind)?'':' hidden'}>Opções, uma por linha<textarea name="options" rows="5">${esc((c?.options||[]).join('\n'))}</textarea>
          ${preso?'<small>Quem já tem uma opção retirada continua com ela.</small>':''}</label>
        <label class="deal-check"><input type="checkbox" name="required"${c?.required?' checked':''}>Obrigatório ao cadastrar</label>
      </div>
      <div class="cf-previa" role="group" aria-label="Prévia do campo"><p class="deal-muted">Prévia</p><div data-cf-previa></div></div>`,
    enviar:async form=>{
      const e=form.elements,label=e.label.value.trim(),kind=e.kind.value,options=_cfLinhas(e.options.value);
      if(!label)throw _campoInvalido('label','Dê um nome ao campo.');
      if(_cfTemOpcoes(kind)){
        if(!options.length)throw _campoInvalido('options','Escreva ao menos uma opção.');
        if(options.length>100)throw _campoInvalido('options','Use até 100 opções.');
        if(options.some(o=>o.length>80))throw _campoInvalido('options','Cada opção pode ter até 80 letras.');
        if(kind==='multi'&&options.some(o=>o.includes(';')))throw _campoInvalido('options','Não use ponto e vírgula no nome de uma opção.');
      }
      const corpo={label,kind,options:_cfTemOpcoes(kind)?options:[],required:e.required.checked};
      try{await _cfApi(c?'/'+c.id:'',c?'PATCH':'POST',c?corpo:{...corpo,entity});}
      catch(ex){if(ex.status===409&&!preso)ex.campo='label';throw ex;}
      await loadCustomFieldsAdmin(true);
      cfNotice(_cfRaiz,c?'Campo salvo.':'Campo criado.');
    },
  });
  previewCustomField(document.querySelector('#deal-dialog .cf-form'));
}

/* Desenha o campo como ele vai aparecer no cadastro. */
function previewCustomField(caixa){
  const e=caixa.closest('form').elements,kind=e.kind.value;
  caixa.querySelector('[data-cf-opcoes]').hidden=!_cfTemOpcoes(kind);
  document.querySelector('#deal-dialog [data-cf-previa]').innerHTML=customFieldsHtml([{
    id:'previa',label:e.label.value.trim()||'Nome do campo',kind,options:_cfLinhas(e.options.value),required:e.required.checked}]);
}

function customFieldDelete(id){
  const c=_cfCampos.find(x=>x.id===id),[,um,varios]=CF_ENTITY[_cfTipo];
  dealDialog({
    titulo:c.used_by?'Desativar este campo?':'Excluir este campo?',acao:c.used_by?'Desativar':'Excluir',perigo:true,
    campos:c.used_by
      ?`<p>“${esc(c.label)}” está preenchido ${cfUso(c.used_by,um,varios)}, por isso não pode ser excluído. Ele sai dos formulários e os valores continuam guardados.</p>`
      :`<p>“${esc(c.label)}” não está em uso. Não dá para desfazer.</p>`,
    enviar:async()=>{
      const {deleted}=await _cfApi('/'+id,'DELETE');
      await loadCustomFieldsAdmin(true);
      cfNotice(_cfRaiz,deleted?'Campo excluído.':'Campo desativado. Os valores continuam guardados.');
    },
  });
}
