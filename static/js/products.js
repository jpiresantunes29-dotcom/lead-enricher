/* Produtos (#produtos) e orçamentos (#orcamentos, #orcamento-ID, ficha do negócio).
   Usa de app.js: authFetch, esc e nav; de deals.js: funnelApi, dealDialog, dealNotice,
   dealFail, _campoInvalido, _dealErro, parseMoney e dealMoney. */

const PROD_KIND={product:'Produto',service:'Serviço'};
const QUOTE_STATUS={draft:'Rascunho',sent:'Enviado',approved:'Aprovado',rejected:'Recusado'};
const QUOTE_FLAG={draft:'',sent:'alerta',approved:'ok',rejected:'atraso'};
let _prodFilter={q:'',active:'true',category:'',page:1};
let _prodAba='produtos';
let _categorias=[];
/* Tabela de preço escolhida no editor: vale só para o que for incluído no orçamento aberto. */
let _quoteTabela={orcamento:0,tabela:''};
let _quoteFilter={q:'',status:'',page:1};
let _products=null;
let _quote=null;
let _quoteSujo=false;
/* Cada carga recebe um número: resposta atrasada é descartada. */
let _prodCarga=0;
let _quoteCarga=0;

const productApi=(path='',method,body)=>funnelApi('/api/products'+path,method,body);
const quoteApi=(path='',method,body)=>funnelApi('/api/quotes'+path,method,body);

const _prodSkeleton=texto=>`<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">${texto}</p>`;
/* Data pura (AAAA-MM-DD): passar por Date mudaria o dia conforme o fuso. */
const quoteDate=d=>d?d.split('-').reverse().join('/'):'';
const quoteFlag=s=>`<span class="deal-flag ${QUOTE_FLAG[s]}">${QUOTE_STATUS[s]}</span>`;
const _dinheiroCampo=c=>(c/100).toLocaleString('pt-BR',{minimumFractionDigits:2});

function _paginas(total,page,perPage,funcao,um,varios){
  const n=Math.ceil(total/perPage);
  return `<div class="deal-bar contact-pages"><span>${total} ${total===1?um:varios}</span>${n>1?`
    <button type="button" class="btn-outline" ${page>1?'':'disabled'} onclick="${funcao}(${page-1})">Anterior</button>
    <span>Página ${page} de ${n}</span>
    <button type="button" class="btn-outline" ${page<n?'':'disabled'} onclick="${funcao}(${page+1})">Próxima</button>`:''}</div>`;
}

/* ══════ PRODUTOS ══════ */
const PROD_ABAS={produtos:'Produtos',tabelas:'Tabelas de preço'};

/* Monta as abas uma vez e devolve o painel onde a aba escreve. */
function _prodPainel(){
  const body=document.getElementById('produtos-body');
  if(!body.querySelector('#prod-painel')){
    body.innerHTML=`<div class="prod-abas" role="tablist" aria-label="Catálogo" onkeydown="prodTeclas(event)">
      ${Object.entries(PROD_ABAS).map(([k,n])=>`<button type="button" role="tab" id="prod-aba-${k}" data-aba="${k}" aria-controls="prod-painel" onclick="prodAba('${k}')">${n}</button>`).join('')}
    </div><div id="prod-painel" role="tabpanel"></div>`;
  }
  body.querySelectorAll('[role=tab]').forEach(t=>{
    const sim=t.dataset.aba===_prodAba;
    t.setAttribute('aria-selected',sim);
    t.tabIndex=sim?0:-1;
  });
  const painel=body.querySelector('#prod-painel');
  painel.setAttribute('aria-labelledby','prod-aba-'+_prodAba);
  return painel;
}

function prodAba(aba){
  if(aba===_prodAba)return;
  _prodAba=aba;
  _prodPainel().innerHTML='';
  loadProducts();
}

function prodTeclas(ev){
  const abas=Object.keys(PROD_ABAS),i=abas.indexOf(ev.target.dataset.aba);
  const n={ArrowRight:(i+1)%abas.length,ArrowLeft:(i+abas.length-1)%abas.length,Home:0,End:abas.length-1}[ev.key];
  if(n===undefined||i<0)return;
  ev.preventDefault();
  prodAba(abas[n]);
  document.getElementById('prod-aba-'+abas[n]).focus();
}

function _prodParams(){
  const f=_prodFilter,p=new URLSearchParams();
  if(f.q)p.set('q',f.q);
  if(f.active)p.set('active',f.active);
  if(f.category)p.set('category',f.category);
  return p;
}

async function loadProducts(silencioso=false){
  const carga=++_prodCarga,body=_prodPainel();
  if(_prodAba==='tabelas'){if(!silencioso)dealNotice('');renderPriceTables(body);return;}
  if(!silencioso){dealNotice('');body.innerHTML=_prodSkeleton('Carregando produtos…');}
  const f=_prodFilter,p=_prodParams();
  p.set('page',f.page);
  try{
    const [dados,{categories}]=await Promise.all([productApi('?'+p),productApi('/categories')]);
    if(carga!==_prodCarga)return;
    _categorias=categories;
    if(f.category&&!categories.includes(f.category)){f.category='';loadProducts(silencioso);return;}
    if(!dados.products.length&&f.page>1){f.page=1;loadProducts(silencioso);return;}
    _products=dados;
    renderProducts();
  }catch(e){
    if(carga!==_prodCarga||e.message==='not_authenticated')return;
    body.innerHTML=_dealErro(e.message,'loadProducts()');
  }
}

function renderProducts(){
  const {products,total,page,per_page,can_manage}=_products,f=_prodFilter;
  const filtrado=f.q||f.active!=='true'||f.category;
  const opcao=(v,t)=>`<option value="${v}"${f.active===v?' selected':''}>${t}</option>`;
  const novo=can_manage?`<button type="button" class="btn-primary" onclick="openProductForm()">Novo produto</button>
    <button type="button" class="btn-outline" onclick="openProductImport()">Importar</button>`:'';
  const vazio=filtrado
    ?'<div class="panel"><div class="muted-box">Nenhum produto com esses filtros. <button type="button" class="empty-cta" onclick="clearProductFilter()">Limpar filtros</button></div></div>'
    :`<div class="panel"><div class="muted-box">${can_manage?'Cadastre o que você vende para montar orçamentos mais rápido.':'Ainda não há produtos ativos. Peça a um administrador para cadastrar.'}</div></div>`;
  _prodPainel().innerHTML=`
    <form class="deal-bar" role="search" onsubmit="event.preventDefault();applyProductFilter(this)">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Nome ou código"></label>
      <label>Categoria<select name="category" class="prod-cat" onchange="this.form.requestSubmit()"><option value="">Todas</option>${_categorias.map(c=>
        `<option value="${esc(c)}"${f.category===c?' selected':''}>${esc(c)}</option>`).join('')}</select></label>
      <label>Situação<select name="active" onchange="this.form.requestSubmit()">${opcao('true','Ativos')}${opcao('false','Inativos')}${opcao('','Todos')}</select></label>
      <button type="submit" class="btn-outline">Buscar</button>${novo}
      <button type="button" class="btn-outline" ${total?'':'disabled'} onclick="exportProducts(this)">Exportar CSV</button>
    </form>
    ${products.length?`<div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Lista de produtos"><table class="lead-tbl prod-tbl">
      <thead><tr><th>Nome</th><th>Código</th><th>Categoria</th><th>Tipo</th><th class="deal-num">Preço</th>${can_manage?'<th><span class="sr-only">Ações</span></th>':''}</tr></thead>
      <tbody>${products.map(p=>`<tr><td><strong>${esc(p.name)}</strong>${p.active?'':' <span class="deal-flag">Inativo</span>'}</td>
        <td>${esc(p.code||'')}</td><td class="prod-cat-cell">${esc(p.category||'')}</td><td>${PROD_KIND[p.kind]}</td><td class="deal-num">${dealMoney(p.price_cents)} / ${esc(p.unit)}</td>
        ${can_manage?`<td><span class="deal-row-act"><button type="button" class="btn-link" aria-label="Editar ${esc(p.name)}" onclick="openProductForm(${p.id})">Editar</button>
          <button type="button" class="btn-link deal-danger" aria-label="Excluir ${esc(p.name)}" onclick="openProductDelete(${p.id})">Excluir</button></span></td>`:''}</tr>`).join('')}</tbody></table></div>
      ${_paginas(total,page,per_page,'productPage','item','itens')}`:vazio}`;
}

function applyProductFilter(form){
  _prodFilter={q:form.elements.q.value.trim(),active:form.elements.active.value,category:form.elements.category.value,page:1};
  loadProducts();
}
function clearProductFilter(){_prodFilter={q:'',active:'true',category:'',page:1};loadProducts();}
function productPage(n){_prodFilter.page=n;loadProducts();window.scrollTo({top:0});}

function openProductForm(id){
  const p=id?_products.products.find(x=>x.id===id):null;
  const v=c=>esc(p?.[c]||'');
  dealDialog({
    titulo:p?'Editar produto':'Novo produto',acao:p?'Salvar':'Cadastrar',
    campos:`<label>Nome<input name="name" maxlength="200" required autofocus autocomplete="off" value="${v('name')}"></label>
      <label>Tipo<select name="kind">${Object.entries(PROD_KIND).map(([k,t])=>
        `<option value="${k}"${p?.kind===k?' selected':''}>${t}</option>`).join('')}</select></label>
      <label>Preço (R$)<input name="price" inputmode="decimal" placeholder="0,00" value="${p?_dinheiroCampo(p.price_cents):''}"></label>
      <label>Unidade<input name="unit" maxlength="20" value="${p?v('unit'):'un'}" placeholder="un, hora, mês"></label>
      <label>Código (opcional)<input name="code" maxlength="60" autocomplete="off" value="${v('code')}"></label>
      <label>Categoria (opcional)<input name="category" maxlength="60" list="prod-categorias" autocomplete="off" value="${v('category')}" placeholder="Escolha ou escreva"></label>
      <datalist id="prod-categorias">${_categorias.map(c=>`<option value="${esc(c)}">`).join('')}</datalist>
      <label>Descrição (opcional)<textarea name="description" rows="3" maxlength="2000">${v('description')}</textarea></label>
      <label class="deal-check"><input type="checkbox" name="active"${!p||p.active?' checked':''}>Ativo (aparece nos orçamentos)</label>`,
    enviar:async form=>{
      const e=form.elements,price_cents=parseMoney(e.price.value);
      if(!e.name.value.trim())throw _campoInvalido('name','Informe o nome.');
      if(price_cents===null)throw _campoInvalido('price','Valor inválido. Use o formato 2.500,00.');
      const corpo={name:e.name.value,kind:e.kind.value,price_cents,unit:e.unit.value.trim()||'un',
        code:e.code.value,category:e.category.value,description:e.description.value,active:e.active.checked};
      await productApi(p?'/'+p.id:'',p?'PATCH':'POST',corpo);
      await loadProducts(true);
      dealNotice(p?'Produto salvo.':'Produto cadastrado.');
    },
  });
}

function openProductDelete(id){
  const p=_products.products.find(x=>x.id===id);
  dealDialog({
    titulo:'Excluir este produto?',acao:'Excluir',perigo:true,
    campos:`<p>“${esc(p.name)}” sai do catálogo. Não dá para desfazer.</p>`,
    enviar:async()=>{await productApi('/'+id,'DELETE');await loadProducts(true);dealNotice('Produto excluído.');},
  });
}

/* ══════ EXPORTAR E IMPORTAR ══════ */
async function exportProducts(botao){
  botao.disabled=true;
  try{
    const resp=await authFetch('/api/products/export.csv?'+_prodParams());
    if(!resp.ok)throw new Error(resp.status===429?'Muitas ações seguidas. Espere um minuto.':'Não foi possível exportar. Tente de novo.');
    const url=URL.createObjectURL(await resp.blob()),a=document.createElement('a');
    a.href=url;a.download='produtos.csv';
    document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }catch(e){dealFail(e);}
  finally{botao.disabled=false;}
}

/* FormData define o próprio Content-Type, e o authFetch impõe o de JSON. */
async function productUpload(passo,corpo){
  const token=await getToken();
  if(!token){openAuthModal();throw new Error('not_authenticated');}
  let resp;
  try{
    resp=await fetch('/api/products/import/'+passo,{method:'POST',headers:{Authorization:`Bearer ${token}`},body:corpo});
  }catch(_){throw new Error('Sem conexão. Tente de novo.');}
  const j=await resp.json().catch(()=>null);
  if(resp.ok&&j)return j;
  throw new Error(typeof j?.detail==='string'?j.detail
    :resp.status===429?'Muitas ações seguidas. Espere um minuto.'
    :resp.status===413?'Arquivo grande demais. Divida em partes menores.'
    :'Não foi possível importar. Tente de novo.');
}

/* O dialog fecha depois de cada envio, então o passo seguinte abre no próximo ciclo. */
const _proximoPasso=passo=>{if(document.getElementById('deal-dialog').open)setTimeout(passo);};

function openProductImport(){
  dealDialog({
    titulo:'Importar produtos: arquivo',acao:'Ler arquivo',largo:true,
    campos:`<p>Envie um CSV ou XLSX com uma linha por produto e os títulos das colunas na primeira linha.</p>
      <label>Arquivo<input type="file" name="arquivo" accept=".csv,.xlsx,.xlsm" autofocus></label>`,
    enviar:async form=>{
      const arquivo=form.elements.arquivo.files[0];
      if(!arquivo)throw _campoInvalido('arquivo','Escolha um arquivo.');
      const corpo=new FormData();
      corpo.append('file',arquivo,arquivo.name);
      const previa=await productUpload('preview',corpo);
      _proximoPasso(()=>openProductMapping(arquivo,previa));
    },
  });
}

const PROD_IMPORT={name:'Nome',code:'Código',price:'Preço',category:'Categoria',kind:'Tipo',unit:'Unidade',description:'Descrição',active:'Ativo'};

function openProductMapping(arquivo,{columns,mapping,total,rows}){
  const campo=([chave,rotulo])=>`<label>${rotulo}<select name="${chave}"><option value="">Não importar</option>${
    columns.map((c,i)=>`<option value="${i}"${mapping[chave]===i?' selected':''}>${esc(c)}</option>`).join('')}</select></label>`;
  dealDialog({
    titulo:'Importar produtos: conferir colunas',acao:'Importar',largo:true,
    campos:`<p>${total} linha(s) no arquivo. Primeiras linhas:</p>
      <div class="contact-preview" tabindex="0" role="region" aria-label="Amostra do arquivo"><table class="lead-tbl"><thead><tr>${columns.map(c=>`<th>${esc(c)}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(r=>`<tr>${r.map(v=>`<td>${esc(v.length>60?v.slice(0,60)+'…':v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
      <div class="contact-map">${Object.entries(PROD_IMPORT).map(campo).join('')}</div>
      <label>Quando o código já existe no catálogo<select name="duplicates"><option value="">Escolha</option>
        <option value="skip">Pular a linha</option><option value="update">Atualizar o produto</option></select></label>
      <p class="deal-muted">Ao atualizar, célula vazia não apaga nada. Linha sem código sempre cria um produto novo.</p>`,
    enviar:async form=>{
      const escolhas={};
      Object.keys(PROD_IMPORT).forEach(k=>{const v=form.elements[k].value;if(v!=='')escolhas[k]=Number(v);});
      if(!('name' in escolhas)&&!('code' in escolhas))throw _campoInvalido('name','Escolha a coluna do nome.');
      if(!form.elements.duplicates.value)throw _campoInvalido('duplicates','Escolha o que fazer com código repetido.');
      const corpo=new FormData();
      corpo.append('file',arquivo,arquivo.name);
      corpo.append('mapping',JSON.stringify(escolhas));
      corpo.append('duplicates',form.elements.duplicates.value);
      const r=await productUpload('commit',corpo);
      loadProducts(true);
      _proximoPasso(()=>openProductResult(r));
    },
  });
}

function openProductResult({created,updated,skipped,errors}){
  dealDialog({
    titulo:'Importar produtos: resultado',acao:'Concluir',largo:true,
    campos:`<p><strong>${created}</strong> cadastrado(s), <strong>${updated}</strong> atualizado(s), <strong>${skipped}</strong> pulado(s), <strong>${errors.length}</strong> com erro.</p>
      ${errors.length?`<p>Corrija estas linhas e importe de novo.</p>
      <ul class="contact-errors" tabindex="0" aria-label="Linhas com erro">${errors.map(e=>`<li><strong>Linha ${Number(e.row)}</strong> ${esc(e.message)}</li>`).join('')}</ul>`:''}`,
    enviar:async()=>{},
  });
}

/* ══════ LISTA DE ORÇAMENTOS ══════ */
async function loadQuotes(silencioso=false){
  const carga=++_quoteCarga,body=document.getElementById('orcamentos-body');
  _quote=null;_quoteSujo=false;
  if(!silencioso){dealNotice('');body.innerHTML=_prodSkeleton('Carregando orçamentos…');}
  const f=_quoteFilter,p=new URLSearchParams({page:f.page});
  if(f.q)p.set('q',f.q);
  if(f.status)p.set('status',f.status);
  try{
    const dados=await quoteApi('?'+p);
    if(carga!==_quoteCarga)return;
    if(!dados.quotes.length&&f.page>1){f.page=1;loadQuotes(silencioso);return;}
    renderQuotes(dados);
  }catch(e){
    if(carga!==_quoteCarga||e.message==='not_authenticated')return;
    body.innerHTML=_dealErro(e.message,'loadQuotes()');
  }
}

function renderQuotes({quotes,total,page,per_page}){
  const f=_quoteFilter,filtrado=f.q||f.status;
  const vazio=filtrado
    ?'<div class="panel"><div class="muted-box">Nenhum orçamento com esses filtros. <button type="button" class="empty-cta" onclick="clearQuoteFilter()">Limpar filtros</button></div></div>'
    :'<div class="panel"><div class="muted-box">Nenhum orçamento ainda. <button type="button" class="empty-cta" onclick="openQuoteNew()">Criar o primeiro</button></div></div>';
  document.getElementById('orcamentos-body').innerHTML=`
    <form class="deal-bar" role="search" onsubmit="event.preventDefault();applyQuoteFilter(this)">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Número, negócio ou empresa"></label>
      <label>Situação<select name="status" onchange="this.form.requestSubmit()"><option value="">Todas</option>${Object.entries(QUOTE_STATUS).map(([v,t])=>
        `<option value="${v}"${f.status===v?' selected':''}>${t}</option>`).join('')}</select></label>
      <button type="submit" class="btn-outline">Buscar</button>
      <button type="button" class="btn-primary" onclick="openQuoteNew()">Novo orçamento</button>
    </form>
    ${quotes.length?`<div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Lista de orçamentos"><table class="lead-tbl quote-tbl">
      <thead><tr><th>Número</th><th>Negócio</th><th>Situação</th><th>Validade</th><th class="deal-num">Total</th></tr></thead>
      <tbody>${quotes.map(o=>`<tr><td><a class="btn-link" href="#orcamento-${o.id}">Nº ${o.number}</a></td>
        <td>${esc(o.deal.title)}${o.deal.company?`<br><small>${esc(o.deal.company)}</small>`:''}</td>
        <td>${quoteFlag(o.status)}</td><td>${quoteDate(o.valid_until)}</td>
        <td class="deal-num">${dealMoney(o.total_cents)}</td></tr>`).join('')}</tbody></table></div>
      ${_paginas(total,page,per_page,'quotePage','orçamento','orçamentos')}`:vazio}`;
}

function applyQuoteFilter(form){
  _quoteFilter={q:form.elements.q.value.trim(),status:form.elements.status.value,page:1};
  loadQuotes();
}
function clearQuoteFilter(){_quoteFilter={q:'',status:'',page:1};loadQuotes();}
function quotePage(n){_quoteFilter.page=n;loadQuotes();window.scrollTo({top:0});}

async function newQuote(dealId){
  const nova=await quoteApi('','POST',{deal_id:dealId,items:[]});
  nav('orcamento-'+nova.id);
}
function newQuoteFromDeal(dealId,botao){
  botao.disabled=true;
  newQuote(dealId).catch(dealFail).finally(()=>{botao.disabled=false;});
}

let _negocioBusca=0;
async function searchQuoteDeals(q){
  const carga=++_negocioBusca;
  try{
    const lista=await quoteApi('/deals?q='+encodeURIComponent(q));
    const sel=document.querySelector('#deal-dialog select[name=deal]');
    if(carga!==_negocioBusca||!sel)return;
    sel.innerHTML=lista.length?lista.map(n=>`<option value="${n.id}">${esc(n.title)}${n.company?` · ${esc(n.company)}`:''}</option>`).join('')
      :'<option value="">Nenhum negócio aberto encontrado</option>';
  }catch(_){/* sem a lista, o envio avisa que falta escolher */}
}

function openQuoteNew(){
  dealDialog({
    titulo:'Novo orçamento',acao:'Criar',
    campos:`<label>Buscar negócio<input type="search" name="busca" maxlength="200" autofocus autocomplete="off" oninput="searchQuoteDeals(this.value.trim())"></label>
      <label>Negócio<select name="deal"><option value="">Carregando…</option></select></label>`,
    enviar:async form=>{
      const id=Number(form.elements.deal.value);
      if(!id)throw _campoInvalido('deal','Escolha um negócio.');
      await newQuote(id);
    },
  });
  searchQuoteDeals('');
}

/* ══════ FICHA DO NEGÓCIO ══════ */
/* Devolve o bloco já e carrega depois que a ficha estiver na página. */
function dealQuotesHtml(deal){
  setTimeout(()=>loadDealQuotes(deal.id,deal.can_edit));
  return `<section class="deal-quotes" data-deal-quotes="${Number(deal.id)}"><h3>Orçamentos</h3>
    <p class="deal-muted" role="status">Carregando orçamentos…</p></section>`;
}

async function loadDealQuotes(dealId,podeEditar){
  const acha=()=>document.querySelector(`[data-deal-quotes="${Number(dealId)}"]`);
  const alvo=acha();
  if(!alvo)return;
  let corpo;
  try{
    const {quotes,total}=await quoteApi(`?deal_id=${Number(dealId)}&per_page=100`);
    corpo=(quotes.length?`<ul class="deal-events">${quotes.map(o=>`<li><span><a class="btn-link" href="#orcamento-${o.id}">Nº ${o.number}</a> ${quoteFlag(o.status)}</span>
        <span>${dealMoney(o.total_cents)}</span></li>`).join('')}</ul>`:'<p class="deal-muted">Nenhum orçamento ainda.</p>')
      +(total>quotes.length?`<p class="deal-muted">Mostrando ${quotes.length} de ${total}.</p>`:'')
      +(podeEditar?`<div class="deal-actions"><button type="button" class="btn-outline" onclick="newQuoteFromDeal(${Number(dealId)},this)">Novo orçamento</button></div>`:'');
  }catch(e){
    if(e.message==='not_authenticated')return;
    corpo=`<p class="deal-muted" role="alert">${esc(e.message)} <button type="button" class="btn-link" onclick="loadDealQuotes(${Number(dealId)},${!!podeEditar})">Tentar de novo</button></p>`;
  }
  // A ficha pode ter sido redesenhada enquanto a resposta vinha.
  if(acha()===alvo)alvo.innerHTML='<h3>Orçamentos</h3>'+corpo;
}

/* ══════ CÁLCULO NA TELA (mesma regra do servidor, só para prévia) ══════ */
function _decimal(txt,casas){
  const s=String(txt).trim().replace(',','.');
  if(!new RegExp(`^\\d{1,7}(\\.\\d{1,${casas}})?$`).test(s))return null;
  return Math.round(Number(s)*10**casas);
}
/* BigInt: quantidade em milésimos vezes preço estoura a precisão do Number. */
function quoteLineCents(qtd,preco,desconto){
  const q=_decimal(qtd,3),p=parseMoney(preco),d=_decimal(desconto||'0',2);
  if(!q||p===null||d===null||d>10000)return null;
  return Number((BigInt(q)*BigInt(p)*BigInt(10000-d)+5000000n)/10000000n);
}

/* ══════ EDITOR ══════ */
async function loadQuote(id,silencioso=false){
  const carga=++_quoteCarga,body=document.getElementById('orcamentos-body');
  if(!silencioso){dealNotice('');_quote=null;body.innerHTML=_prodSkeleton('Carregando orçamento…');}
  try{
    const dados=await quoteApi('/'+id);
    if(carga!==_quoteCarga)return;
    _quote=dados;
    renderQuote();
  }catch(e){
    if(carga!==_quoteCarga||e.message==='not_authenticated')return;
    body.innerHTML=e.status===404
      ?'<div class="panel"><div class="muted-box">Este orçamento não existe mais. <a class="empty-cta" href="#orcamentos">Ver orçamentos</a></div></div>'
      :_dealErro(e.message,`loadQuote(${Number(id)})`);
  }
}

let _linhaSeq=0;
function quoteLine(item={}){
  const n=++_linhaSeq,ro=_quoteEditavel()?'':' disabled';
  const numero=v=>String(v??'').replace('.',',');
  return `<li class="quote-line" data-product="${item.product_id||''}" data-unit="${esc(item.unit||'')}">
    ${ro?'':`<label class="quote-f-prod">Produto (opcional)<input data-c="product" list="quote-prod-${n}" autocomplete="off" placeholder="Buscar no catálogo" oninput="quoteSearchProduct(this)"></label><datalist id="quote-prod-${n}"></datalist>`}
    <label class="quote-f-desc">Descrição<input data-c="description" maxlength="500" value="${esc(item.description||'')}"${ro}></label>
    <label>Quantidade${item.unit?` (${esc(item.unit)})`:''}<input data-c="quantity" inputmode="decimal" value="${esc(numero(item.quantity??1))}"${ro}></label>
    <label>Preço (R$)<input data-c="price" inputmode="decimal" value="${item.unit_cents===undefined?'':_dinheiroCampo(item.unit_cents)}" placeholder="0,00"${ro}></label>
    <label>Desconto (%)<input data-c="discount" inputmode="decimal" value="${esc(numero(item.discount_pct??0))}"${ro}></label>
    <div class="quote-f-total"><span>Total da linha</span><output></output></div>
    ${ro?'':'<button type="button" class="btn-link deal-danger" onclick="removeQuoteLine(this)">Remover</button>'}
  </li>`;
}

const _quoteEditavel=()=>_quote.can_edit&&_quote.status==='draft';

function renderQuote(){
  const o=_quote,editavel=_quoteEditavel();
  const botao=(classe,acao,texto)=>`<button type="button" class="${classe}" onclick="${acao}">${texto}</button>`;
  const acoes=[];
  if(o.can_edit){
    if(editavel)acoes.push(botao('btn-primary','saveQuote()','Salvar'),botao('btn-outline',"quoteSetStatus('sent')",'Marcar como enviado'));
    if(o.status==='draft'||o.status==='sent')acoes.push(botao('btn-outline','openQuoteApprove()','Aprovar'),botao('btn-outline',"quoteSetStatus('rejected')",'Recusar'));
    if(o.status!=='draft')acoes.push(botao('btn-outline',"quoteSetStatus('draft')",'Voltar para rascunho'));
    acoes.push(botao('btn-outline','duplicateQuote()','Duplicar'));
  }
  acoes.push(botao('btn-outline','printQuote()','Imprimir ou salvar PDF'));
  if(editavel)acoes.push(botao('btn-outline deal-danger','openQuoteDelete()','Excluir'));
  _quoteSujo=false;
  document.getElementById('orcamentos-body').innerHTML=`
    <a class="btn-link" href="#orcamentos">Voltar aos orçamentos</a>
    <article class="panel deal-detail quote-editor">
      <header><h2>Orçamento nº ${o.number}</h2>${quoteFlag(o.status)}</header>
      <p>Negócio: <a class="btn-link" href="#negocio-${o.deal.id}">${esc(o.deal.title)}</a>${o.deal.company?`, ${esc(o.deal.company)}`:''}</p>
      ${o.can_edit?'':'<p class="deal-muted">Só o responsável pelo negócio ou um administrador pode alterar este orçamento.</p>'}
      <form novalidate oninput="if(event.target.name!=='tabela')quoteChanged()" onsubmit="event.preventDefault();saveQuote()">
        <h3>Itens</h3>
        ${editavel?`<div class="quote-tabela" hidden><label>Tabela de preço<select name="tabela" onchange="quoteSetTable(this.value)"></select></label>
          <p class="deal-muted">Vale para os itens que você incluir agora. Os que já estão na lista não mudam.</p></div>`:''}
        <ol class="quote-lines">${o.items.map(quoteLine).join('')}</ol>
        ${editavel?'<div><button type="button" class="btn-outline" onclick="addQuoteLine()">Adicionar item</button></div>':''}
        <p class="quote-total" role="status">Total: <strong id="quote-total"></strong></p>
        <label>Válido até (opcional)<input name="valid_until" type="date" min="2000-01-01" max="2100-12-31" value="${esc(o.valid_until||'')}"${editavel?'':' disabled'}></label>
        <label>Observações<textarea name="notes" rows="4" maxlength="5000"${editavel?'':' disabled'}>${esc(o.notes||'')}</textarea></label>
      </form>
      <div class="deal-actions">${acoes.join('')}</div>
    </article>
    <div id="quote-link"></div>`;
  quoteTotals();
  if(editavel)loadQuoteTables();
  quoteLinkPanel(document.getElementById('quote-link'),o);
}

/* ══════ TABELA DE PREÇO NO EDITOR ══════ */
async function loadQuoteTables(){
  const id=_quote.id;
  if(_quoteTabela.orcamento!==id){_quoteTabela={orcamento:id,tabela:''};_catalogo.clear();}
  try{
    const {tables}=await funnelApi('/api/price-tables');
    const campo=document.querySelector('#orcamentos-body .quote-tabela select');
    if(!campo||_quote?.id!==id)return;
    const ativas=tables.filter(t=>t.active);
    if(!ativas.some(t=>String(t.id)===_quoteTabela.tabela))quoteSetTable('');
    campo.innerHTML='<option value="">Preço normal</option>'+ativas.map(t=>
      `<option value="${t.id}"${String(t.id)===_quoteTabela.tabela?' selected':''}>${esc(t.name)}</option>`).join('');
    campo.closest('.quote-tabela').hidden=!ativas.length;
  }catch(e){
    if(e.message!=='not_authenticated')dealNotice('Não deu para carregar as tabelas de preço. Os itens usam o preço normal.',true);
  }
}

function quoteSetTable(valor){
  _quoteTabela.tabela=valor;
  _catalogo.clear();
  document.querySelectorAll('#orcamentos-body .quote-line datalist').forEach(d=>{d.innerHTML='';});
}

function quoteTotals(){
  let total=0,completo=true;
  document.querySelectorAll('#orcamentos-body .quote-line').forEach(li=>{
    const c=k=>li.querySelector(`[data-c="${k}"]`).value;
    const v=quoteLineCents(c('quantity'),c('price'),c('discount'));
    // Preço vazio em item do catálogo: o servidor preenche com o preço do produto.
    li.querySelector('output').textContent=v===null?'?':dealMoney(v);
    if(v===null)completo=false;else total+=v;
  });
  document.getElementById('quote-total').textContent=dealMoney(total)+(completo?'':' (há linhas incompletas)');
}

function quoteChanged(){_quoteSujo=true;quoteTotals();}

function addQuoteLine(){
  const lista=document.querySelector('#orcamentos-body .quote-lines');
  if(lista.children.length>=100){dealNotice('Cada orçamento aceita até 100 itens.',true);return;}
  lista.insertAdjacentHTML('beforeend',quoteLine());
  lista.lastElementChild.querySelector('input').focus();
  quoteChanged();
}

function removeQuoteLine(botao){
  const li=botao.closest('li'),lista=li.parentElement;
  li.remove();
  (lista.querySelector('input')||document.querySelector('.quote-editor [onclick="addQuoteLine()"]'))?.focus();
  quoteChanged();
}

const _catalogo=new Map();
const _precoDe=p=>p.table_cents??p.price_cents;
const _produtoRotulo=p=>`${p.name}${p.code?` · ${p.code}`:''} · ${dealMoney(_precoDe(p))}`;
const _buscaDaLinha=new WeakMap();
let _produtoEspera;
function quoteSearchProduct(campo){
  const li=campo.closest('li'),txt=campo.value.trim(),p=_catalogo.get(txt);
  if(p){
    li.dataset.product=p.id;li.dataset.unit=p.unit;
    li.querySelector('[data-c="description"]').value=p.name;
    li.querySelector('[data-c="price"]').value=_dinheiroCampo(_precoDe(p));
    quoteChanged();
    return;
  }
  clearTimeout(_produtoEspera);
  const carga=(_buscaDaLinha.get(campo)||0)+1;
  _buscaDaLinha.set(campo,carga);
  _produtoEspera=setTimeout(async()=>{
    const tabela=_quoteTabela.tabela;
    try{
      const {products}=await productApi('?active=true&per_page=20&q='+encodeURIComponent(txt)+(tabela?'&price_table='+Number(tabela):''));
      if(_buscaDaLinha.get(campo)!==carga||!campo.isConnected||tabela!==_quoteTabela.tabela)return;
      products.forEach(x=>_catalogo.set(_produtoRotulo(x),x));
      campo.list.innerHTML=products.map(x=>`<option value="${esc(_produtoRotulo(x))}">`).join('');
    }catch(e){
      // Tabela desligada ou excluída com o editor aberto. Fora isso a busca é só ajuda.
      if(tabela&&e.status===404){loadQuoteTables();dealNotice('Essa tabela de preço não está mais disponível.',true);}
    }
  },250);
}

/* Lê a tela; no primeiro campo errado marca, foca e devolve null. */
function quotePayload(){
  const form=document.querySelector('#orcamentos-body .quote-editor form');
  form.querySelectorAll('[aria-invalid]').forEach(c=>c.removeAttribute('aria-invalid'));
  const erro=(campo,msg)=>{campo.setAttribute('aria-invalid','true');campo.focus();dealNotice(msg,true);return null;};
  const items=[];
  for(const [i,li] of [...form.querySelectorAll('.quote-line')].entries()){
    const c=k=>li.querySelector(`[data-c="${k}"]`),linha=`Item ${i+1}: `;
    const product_id=Number(li.dataset.product)||null;
    const qtd=_decimal(c('quantity').value,3),desc=_decimal(c('discount').value||'0',2);
    const preco=c('price').value.trim()?parseMoney(c('price').value):null;
    if(!c('description').value.trim()&&!product_id)return erro(c('description'),linha+'escreva a descrição.');
    if(!qtd||qtd>1e9)return erro(c('quantity'),linha+'quantidade vai de 0,001 a 1.000.000.');
    if(preco===null&&(c('price').value.trim()||!product_id))return erro(c('price'),linha+'informe um preço válido.');
    if(desc===null||desc>10000)return erro(c('discount'),linha+'desconto vai de 0 a 100.');
    items.push({product_id,description:c('description').value,unit:li.dataset.unit||null,
      quantity:String(qtd/1000),unit_cents:preco,discount_pct:String(desc/100)});
  }
  const data=form.elements.valid_until;
  if(!data.validity.valid)return erro(data,'Use uma data entre 2000 e 2100.');
  return {valid_until:data.value||null,notes:form.elements.notes.value,items};
}

/* Falso quando não salvou: quem chama não segue para a próxima ação. */
async function saveQuote(avisar=true){
  const corpo=quotePayload(),id=_quote.id,carga=_quoteCarga;
  if(!corpo)return false;
  try{
    const dados=await quoteApi('/'+id,'PUT',corpo);
    if(carga!==_quoteCarga)return false;
    _quote=dados;
    renderQuote();
    if(avisar)dealNotice('Orçamento salvo.');
    return true;
  }catch(e){dealFail(e);return false;}
}

let _quoteOcupado=false;
async function _quoteAcao(fazer){
  if(_quoteOcupado)return;
  _quoteOcupado=true;
  try{
    if(_quoteEditavel()&&_quoteSujo&&!await saveQuote(false))return;
    await fazer(_quote.id);
  }catch(e){dealFail(e);}
  finally{_quoteOcupado=false;}
}

function quoteSetStatus(status){
  _quoteAcao(async id=>{
    await quoteApi(`/${id}/status`,'POST',{status});
    await loadQuote(id,true);
    dealNotice(`Situação: ${QUOTE_STATUS[status]}.`);
  });
}

function openQuoteApprove(){
  _quoteAcao(async id=>{
    const o=_quote;
    dealDialog({
      titulo:'Aprovar orçamento?',acao:'Aprovar',
      campos:`<p>Total de ${dealMoney(o.total_cents)}.</p>${o.deal.status==='open'?`<label class="deal-check"><input type="checkbox" name="valor" checked>Usar este total como valor do negócio (hoje ${dealMoney(o.deal.value_cents)})</label>`:''}`,
      enviar:async form=>{
        await quoteApi(`/${id}/status`,'POST',{status:'approved',update_deal_value:!!form.elements.valor?.checked});
        await loadQuote(id,true);
        dealNotice('Orçamento aprovado.');
      },
    });
  });
}

function duplicateQuote(){
  _quoteAcao(async id=>{
    const copia=await quoteApi(`/${id}/duplicate`,'POST');
    nav('orcamento-'+copia.id);
  });
}

function openQuoteDelete(){
  const {id,number}=_quote;
  dealDialog({
    titulo:`Excluir o orçamento nº ${number}?`,acao:'Excluir',perigo:true,
    campos:'<p>Os itens serão apagados. Não dá para desfazer.</p>',
    enviar:async()=>{await quoteApi('/'+id,'DELETE');nav('orcamentos');},
  });
}

/* ══════ IMPRESSÃO ══════ */
function quoteSheet(o){
  const c=o.contact;
  return `<header><h1>Orçamento nº ${o.number}</h1><p>${esc(o.seller||'')}</p></header>
    <p><strong>Para:</strong> ${esc([o.deal.company,c?.name,c?.email,c?.phone].filter(Boolean).join(', ')||o.deal.title)}</p>
    <p><strong>Referente a:</strong> ${esc(o.deal.title)}</p>
    <p><strong>Data:</strong> ${new Date(o.created_at).toLocaleDateString('pt-BR')}${o.valid_until?`. <strong>Válido até:</strong> ${quoteDate(o.valid_until)}`:''}</p>
    <table><thead><tr><th>Descrição</th><th>Qtd.</th><th>Preço</th><th>Desc.</th><th>Total</th></tr></thead>
      <tbody>${o.items.map(i=>`<tr><td>${esc(i.description)}</td><td>${esc(i.quantity.replace('.',','))} ${esc(i.unit)}</td>
        <td>${dealMoney(i.unit_cents)}</td><td>${esc(i.discount_pct.replace('.',','))}%</td><td>${dealMoney(i.total_cents)}</td></tr>`).join('')}</tbody>
      <tfoot><tr><th colspan="4">Total</th><th>${dealMoney(o.total_cents)}</th></tr></tfoot></table>
    ${o.notes?`<h2>Observações</h2><p class="deal-note">${esc(o.notes)}</p>`:''}`;
}

/* A folha vai direto no body para o resto da página sair da impressão sem sobrar espaço. */
window.addEventListener('beforeprint',()=>{
  if(!_quote||!document.querySelector('.view.active .quote-editor'))return;
  const folha=document.createElement('div');
  folha.id='quote-print';
  folha.innerHTML=quoteSheet(_quote);
  document.body.append(folha);
  document.body.classList.add('printing-quote');
});
window.addEventListener('afterprint',()=>{
  document.getElementById('quote-print')?.remove();
  document.body.classList.remove('printing-quote');
});

function printQuote(){_quoteAcao(async()=>window.print());}

/* ══════ SAÍDA DO EDITOR ══════ */
/* Chamada antes de trocar de tela: salva o que mudou. Com campo inválido, volta e devolve falso. */
function quoteLeave(daUrl){
  if(!_quoteSujo||!_quote||!document.querySelector('#orcamentos-body .quote-editor'))return true;
  const {id,number}=_quote,corpo=quotePayload();
  if(!corpo){
    history.replaceState(null,'',daUrl);
    return false;
  }
  _quoteSujo=false;
  quoteApi('/'+id,'PUT',corpo).then(()=>{
    if(location.hash==='#orcamentos')loadQuotes(true);
    dealNotice(`Orçamento nº ${number} salvo.`);
  },dealFail);
  return true;
}
window.addEventListener('beforeunload',e=>{if(_quoteSujo)e.preventDefault();});
