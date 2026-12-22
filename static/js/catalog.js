/* Motivos de perda e origens: campo dos formulários e gestão em Configurações.
   Usa de app.js: esc; de deals.js: funnelApi, dealDialog e _campoInvalido;
   de custom-fields.js: cfRows, cfTabs, cfMoved, cfFocus, cfNotice, cfUso, cfSkeleton e cfLoadError. */

const CATALOG_KIND={
  lost_reason:{nome:'Motivos de perda',novo:'Novo motivo',usos:['negócio','negócios'],exemplo:'Ex.: Prazo de entrega'},
  source:{nome:'Origens',novo:'Nova origem',usos:['registro','registros'],exemplo:'Ex.: Evento parceiro'},
};

const catalogApi=(path='',method,body)=>funnelApi('/api/catalog/'+path,method,body);

/* ══════ CAMPO DO FORMULÁRIO ══════ */
/* Abre como texto com sugestões. Se a organização tem lista própria, vira
   seleção; se a lista não carregar, continua texto e o servidor confere. */
function catalogField(kind,{name,label,value='',maximo=60,placeholder='',vazio='Escolha',foco=false}){
  setTimeout(()=>_catalogPreencher(kind,name,vazio));
  return `<label>${esc(label)}<input name="${esc(name)}" data-catalog="${esc(kind)}" list="catalog-${esc(kind)}" maxlength="${Number(maximo)}" autocomplete="off"${foco?' required autofocus':''} value="${esc(value)}" placeholder="${esc(placeholder)}"></label><datalist id="catalog-${esc(kind)}"></datalist>`;
}

async function _catalogPreencher(kind,name,vazio){
  const campo=document.querySelector(`#deal-dialog input[data-catalog="${kind}"][name="${name}"]`);
  if(!campo)return;
  let dados;
  try{dados=await catalogApi(kind);}catch(_){return;}
  if(!campo.isConnected)return;
  const sugestoes=document.getElementById('catalog-'+kind);
  if(dados.free_text){
    sugestoes.innerHTML=dados.options.map(o=>`<option value="${esc(o)}">`).join('');
    return;
  }
  const digitado=campo.value.trim(),igual=dados.options.find(o=>o.toLowerCase()===digitado.toLowerCase());
  // O valor que o registro já tinha continua escolhido, mesmo fora da lista.
  const atual=igual||(digitado===campo.defaultValue?digitado:'');
  const lista=atual&&!igual?[atual,...dados.options]:dados.options;
  const sel=document.createElement('select'),focado=document.activeElement===campo;
  sel.name=name;sel.required=campo.required;sel.dataset.catalog=kind;
  sel.innerHTML=`<option value="">${esc(vazio)}</option>${lista.map(o=>`<option value="${esc(o)}"${o===atual?' selected':''}>${esc(o)}</option>`).join('')}`;
  campo.replaceWith(sel);
  sugestoes.remove();
  if(focado)sel.focus();
}

/* ══════ GESTÃO (CONFIGURAÇÕES) ══════ */
let _catRaiz=null;
let _catTipo='lost_reason';
let _catDados=null;
let _catCarga=0;
let _catOcupado=false;

function renderCatalogAdmin(elemento){
  _catRaiz=elemento;
  elemento.innerHTML='<div class="cf-admin"><p class="deal-notice" role="status" hidden></p><div data-cf-corpo></div></div>';
  return loadCatalogAdmin();
}

function catalogKind(tipo){
  _catTipo=tipo;
  cfNotice(_catRaiz,'');
  loadCatalogAdmin().then(()=>cfFocus(_catRaiz,'aba-'+tipo));
}

async function loadCatalogAdmin(silencioso=false){
  const carga=++_catCarga,corpo=_catRaiz.querySelector('[data-cf-corpo]');
  if(!silencioso)corpo.innerHTML=cfSkeleton('Carregando opções…');
  try{
    const dados=await catalogApi(_catTipo+'/items');
    if(carga!==_catCarga)return false;
    _catDados=dados;
    corpo.innerHTML=_catAdminHtml();
    return true;
  }catch(e){
    if(carga!==_catCarga||e.message==='not_authenticated')return false;
    corpo.innerHTML=cfLoadError(e,'loadCatalogAdmin()');
    return false;
  }
}

function _catAdminHtml(){
  const {items,customized,limit}=_catDados,k=CATALOG_KIND[_catTipo];
  const abas=cfTabs(Object.fromEntries(Object.entries(CATALOG_KIND).map(([t,c])=>[t,c.nome])),_catTipo,'catalogKind');
  if(!customized)return `${abas}
    <p class="view-note">Hoje estas opções são sugestões e a equipe pode escrever qualquer outra. Ao personalizar, só valem as opções da lista. As que a equipe já repete entram junto.</p>
    <div class="deal-bar"><button type="button" class="btn-primary" onclick="customizeCatalog()">Personalizar lista</button></div>
    <div class="panel"><ul class="cf-lista">${items.map(i=>`<li><div class="cf-info"><strong>${esc(i.name)}</strong><br><small>${cfUso(i.used_by,...k.usos)}</small></div></li>`).join('')}</ul></div>`;
  return `${abas}
    <div class="deal-bar cf-topo"><button type="button" class="btn-primary" data-cf-foco="novo" onclick="catalogItemForm()"${items.length>=limit?' disabled':''}>${k.novo}</button>
      <span>${items.length} de ${limit} opções</span></div>
    <div class="panel">${cfRows(items.map(i=>({id:i.id,nome:i.name,ativo:i.active,detalhe:cfUso(i.used_by,...k.usos)})),'catalogItem')}</div>`;
}

async function _catMudar(acao,aviso,...foco){
  if(_catOcupado)return;
  _catOcupado=true;
  try{
    await acao();
    if(await loadCatalogAdmin(true)){cfNotice(_catRaiz,aviso);cfFocus(_catRaiz,...foco);}
  }catch(e){
    if(e.message==='not_authenticated')return;
    await loadCatalogAdmin(true);
    cfNotice(_catRaiz,e.message,true);
  }finally{_catOcupado=false;}
}

function customizeCatalog(){
  _catMudar(()=>catalogApi(_catTipo+'/customize','POST'),'Lista pronta para mudar.','novo');
}

function catalogItemMove(id,passo){
  const ids=cfMoved(_catDados.items,id,passo);
  if(!ids)return;
  const [a,b]=passo<0?['subir','descer']:['descer','subir'];
  _catMudar(()=>catalogApi(_catTipo+'/order','PUT',{ids}),'Ordem salva.',`${a}-${id}`,`${b}-${id}`);
}

function catalogItemToggle(id){
  const i=_catDados.items.find(x=>x.id===id);
  _catMudar(()=>catalogApi(`${_catTipo}/${id}`,'PATCH',{active:!i.active}),
    i.active?'Opção desativada. Os registros continuam com ela.':'Opção ativada.',`ativo-${id}`);
}

function catalogItemForm(id){
  const i=id?_catDados.items.find(x=>x.id===id):null,tipo=_catTipo,k=CATALOG_KIND[tipo];
  dealDialog({
    titulo:i?'Renomear opção':k.novo,acao:i?'Salvar':'Adicionar',
    campos:`<label>Nome<input name="name" maxlength="60" required autofocus autocomplete="off" value="${esc(i?.name||'')}" placeholder="${esc(k.exemplo)}"></label>
      ${i?.used_by?`<p class="deal-muted">O nome também muda ${cfUso(i.used_by,...k.usos)} e nos relatórios. O histórico já registrado não muda.</p>`:''}`,
    enviar:async form=>{
      const name=form.elements.name.value.trim();
      if(!name)throw _campoInvalido('name','Informe o nome.');
      try{await catalogApi(tipo+(i?'/'+i.id:''),i?'PATCH':'POST',{name});}
      catch(e){if(e.status===409)e.campo='name';throw e;}
      await loadCatalogAdmin(true);
      cfNotice(_catRaiz,i?'Opção salva.':'Opção adicionada.');
    },
  });
}

function catalogItemDelete(id){
  const i=_catDados.items.find(x=>x.id===id),tipo=_catTipo,usos=CATALOG_KIND[tipo].usos;
  dealDialog({
    titulo:i.used_by?'Desativar esta opção?':'Excluir esta opção?',acao:i.used_by?'Desativar':'Excluir',perigo:true,
    campos:i.used_by
      ?`<p>“${esc(i.name)}” está ${cfUso(i.used_by,...usos)}, por isso não pode ser excluída. Ela sai das listas e os registros continuam como estão.</p>`
      :`<p>“${esc(i.name)}” não está em uso. Não dá para desfazer.</p>`,
    enviar:async()=>{
      const {deleted}=await catalogApi(`${tipo}/${id}`,'DELETE');
      await loadCatalogAdmin(true);
      cfNotice(_catRaiz,deleted?'Opção excluída.':'Opção desativada. Os registros continuam com ela.');
    },
  });
}
