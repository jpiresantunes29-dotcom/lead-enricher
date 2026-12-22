/* Produtos (#produtos) e orçamentos (#orcamentos, #orcamento-ID, ficha do negócio).
   Usa de app.js: authFetch, esc e nav; de deals.js: funnelApi, dealDialog, dealNotice,
   dealFail, _campoInvalido, _dealErro, parseMoney e dealMoney. */

const PROD_KIND={product:'Produto',service:'Serviço'};
const QUOTE_STATUS={draft:'Rascunho',sent:'Enviado',approved:'Aprovado',rejected:'Recusado'};
const QUOTE_FLAG={draft:'',sent:'alerta',approved:'ok',rejected:'atraso'};
let _prodFilter={q:'',active:'true',page:1};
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
async function loadProducts(silencioso=false){
  const carga=++_prodCarga,body=document.getElementById('produtos-body');
  if(!silencioso){dealNotice('');body.innerHTML=_prodSkeleton('Carregando produtos…');}
  const f=_prodFilter,p=new URLSearchParams({page:f.page});
  if(f.q)p.set('q',f.q);
  if(f.active)p.set('active',f.active);
  try{
    const dados=await productApi('?'+p);
    if(carga!==_prodCarga)return;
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
  const filtrado=f.q||f.active!=='true';
  const opcao=(v,t)=>`<option value="${v}"${f.active===v?' selected':''}>${t}</option>`;
  const novo=can_manage?'<button type="button" class="btn-primary" onclick="openProductForm()">Novo produto</button>':'';
  const vazio=filtrado
    ?'<div class="panel"><div class="muted-box">Nenhum produto com esses filtros. <button type="button" class="empty-cta" onclick="clearProductFilter()">Limpar filtros</button></div></div>'
    :`<div class="panel"><div class="muted-box">${can_manage?'Cadastre o que você vende para montar orçamentos mais rápido.':'Ainda não há produtos ativos. Peça a um administrador para cadastrar.'}</div></div>`;
  document.getElementById('produtos-body').innerHTML=`
    <form class="deal-bar" role="search" onsubmit="event.preventDefault();applyProductFilter(this)">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Nome ou código"></label>
      <label>Situação<select name="active" onchange="this.form.requestSubmit()">${opcao('true','Ativos')}${opcao('false','Inativos')}${opcao('','Todos')}</select></label>
      <button type="submit" class="btn-outline">Buscar</button>${novo}
    </form>
    ${products.length?`<div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Lista de produtos"><table class="lead-tbl prod-tbl">
      <thead><tr><th>Nome</th><th>Código</th><th>Tipo</th><th class="deal-num">Preço</th>${can_manage?'<th><span class="sr-only">Ações</span></th>':''}</tr></thead>
      <tbody>${products.map(p=>`<tr><td><strong>${esc(p.name)}</strong>${p.active?'':' <span class="deal-flag">Inativo</span>'}</td>
        <td>${esc(p.code||'')}</td><td>${PROD_KIND[p.kind]}</td><td class="deal-num">${dealMoney(p.price_cents)} / ${esc(p.unit)}</td>
        ${can_manage?`<td><span class="deal-row-act"><button type="button" class="btn-link" aria-label="Editar ${esc(p.name)}" onclick="openProductForm(${p.id})">Editar</button>
          <button type="button" class="btn-link deal-danger" aria-label="Excluir ${esc(p.name)}" onclick="openProductDelete(${p.id})">Excluir</button></span></td>`:''}</tr>`).join('')}</tbody></table></div>
      ${_paginas(total,page,per_page,'productPage','item','itens')}`:vazio}`;
}

function applyProductFilter(form){
  _prodFilter={q:form.elements.q.value.trim(),active:form.elements.active.value,page:1};
  loadProducts();
}
function clearProductFilter(){_prodFilter={q:'',active:'true',page:1};loadProducts();}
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
      <label>Descrição (opcional)<textarea name="description" rows="3" maxlength="2000">${v('description')}</textarea></label>
      <label class="deal-check"><input type="checkbox" name="active"${!p||p.active?' checked':''}>Ativo (aparece nos orçamentos)</label>`,
    enviar:async form=>{
      const e=form.elements,price_cents=parseMoney(e.price.value);
      if(!e.name.value.trim())throw _campoInvalido('name','Informe o nome.');
      if(price_cents===null)throw _campoInvalido('price','Valor inválido. Use o formato 2.500,00.');
      const corpo={name:e.name.value,kind:e.kind.value,price_cents,unit:e.unit.value.trim()||'un',
        code:e.code.value,description:e.description.value,active:e.active.checked};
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
      <form novalidate oninput="quoteChanged()" onsubmit="event.preventDefault();saveQuote()">
        <h3>Itens</h3>
        <ol class="quote-lines">${o.items.map(quoteLine).join('')}</ol>
        ${editavel?'<div><button type="button" class="btn-outline" onclick="addQuoteLine()">Adicionar item</button></div>':''}
        <p class="quote-total" role="status">Total: <strong id="quote-total"></strong></p>
        <label>Válido até (opcional)<input name="valid_until" type="date" min="2000-01-01" max="2100-12-31" value="${esc(o.valid_until||'')}"${editavel?'':' disabled'}></label>
        <label>Observações<textarea name="notes" rows="4" maxlength="5000"${editavel?'':' disabled'}>${esc(o.notes||'')}</textarea></label>
      </form>
      <div class="deal-actions">${acoes.join('')}</div>
    </article>`;
  quoteTotals();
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
const _produtoRotulo=p=>`${p.name}${p.code?` · ${p.code}`:''} · ${dealMoney(p.price_cents)}`;
const _buscaDaLinha=new WeakMap();
let _produtoEspera;
function quoteSearchProduct(campo){
  const li=campo.closest('li'),txt=campo.value.trim(),p=_catalogo.get(txt);
  if(p){
    li.dataset.product=p.id;li.dataset.unit=p.unit;
    li.querySelector('[data-c="description"]').value=p.name;
    li.querySelector('[data-c="price"]').value=_dinheiroCampo(p.price_cents);
    quoteChanged();
    return;
  }
  clearTimeout(_produtoEspera);
  const carga=(_buscaDaLinha.get(campo)||0)+1;
  _buscaDaLinha.set(campo,carga);
  _produtoEspera=setTimeout(async()=>{
    try{
      const {products}=await productApi('?active=true&per_page=20&q='+encodeURIComponent(txt));
      if(_buscaDaLinha.get(campo)!==carga||!campo.isConnected)return;
      products.forEach(x=>_catalogo.set(_produtoRotulo(x),x));
      campo.list.innerHTML=products.map(x=>`<option value="${esc(_produtoRotulo(x))}">`).join('');
    }catch(_){/* a busca é ajuda: a linha aceita descrição e preço digitados */}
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
