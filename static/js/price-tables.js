/* Tabelas de preço (aba em Produtos).
   Usa de products.js: funnelApi, _prodSkeleton, _paginas, _dinheiroCampo, _proximoPasso, _categorias e productApi;
   de deals.js: dealDialog, dealNotice, dealFail, _campoInvalido, _dealErro, parseMoney e dealMoney. */

let _tabelas=null;
let _tabelaAberta=null;           /* id da tabela aberta, ou null na lista */
let _tabelaDados=null;
let _tabelaFiltro={q:'',category:'',page:1};
let _tabelaCarga=0;
let _tabelaEl=null;

const tableApi=(path='',method,body)=>funnelApi('/api/price-tables'+path,method,body);
const _tabelaNaTela=()=>_tabelaEl&&_tabelaEl.isConnected&&_prodAba==='tabelas';

function renderPriceTables(el){
  if(!el)return;
  _tabelaEl=el;
  if(!el.querySelector('.ptab'))el.innerHTML=_prodSkeleton('Carregando tabelas de preço…');
  loadPriceTables();
}

async function loadPriceTables(){
  const carga=++_tabelaCarga,id=_tabelaAberta,f=_tabelaFiltro;
  try{
    let dados;
    if(id){
      const p=new URLSearchParams({page:f.page});
      if(f.q)p.set('q',f.q);
      if(f.category)p.set('category',f.category);
      const [precos,{categories}]=await Promise.all([tableApi(`/${id}/products?${p}`),productApi('/categories')]);
      _categorias=categories;
      dados=precos;
    }else dados=await tableApi();
    if(carga!==_tabelaCarga||!_tabelaNaTela())return;
    if(id){
      if(!dados.products.length&&f.page>1){f.page=1;loadPriceTables();return;}
      _tabelaDados=dados;
      _desenharPrecos();
    }else{
      _tabelas=dados;
      _desenharTabelas();
    }
  }catch(e){
    if(carga!==_tabelaCarga||!_tabelaNaTela()||e.message==='not_authenticated')return;
    // Tabela excluída em outra aba: volta para a lista.
    if(id&&e.status===404){_tabelaAberta=null;dealNotice(e.message,true);loadPriceTables();return;}
    _tabelaEl.innerHTML=_dealErro(e.message,'loadPriceTables()');
  }
}

/* ══════ LISTA ══════ */
function _desenharTabelas(){
  const {tables,can_manage}=_tabelas;
  const botao=(t,classe,acao,texto)=>`<button type="button" class="${classe}" aria-label="${texto} ${esc(t.name)}" onclick="${acao}">${texto}</button>`;
  _tabelaEl.innerHTML=`<div class="ptab">
    <p class="deal-muted">Listas com preços diferentes, como Atacado. Produto sem preço próprio usa o preço normal.</p>
    ${can_manage?'<div class="deal-bar"><button type="button" class="btn-primary" onclick="openPriceTableForm()">Nova tabela</button></div>':''}
    ${tables.length?`<div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Tabelas de preço"><table class="lead-tbl ptab-tbl">
      <thead><tr><th>Nome</th><th class="deal-num">Preços próprios</th><th><span class="sr-only">Ações</span></th></tr></thead>
      <tbody>${tables.map(t=>`<tr><td><strong>${esc(t.name)}</strong>${t.active?'':' <span class="deal-flag">Desligada</span>'}</td>
        <td class="deal-num">${t.own_prices}</td>
        <td><span class="deal-row-act">${botao(t,'btn-link',`openPriceTable(${t.id})`,'Ver preços')}
          ${can_manage?botao(t,'btn-link',`openPriceTableForm(${t.id})`,'Renomear')
            +botao(t,'btn-link',`togglePriceTable(${t.id},this)`,t.active?'Desligar':'Ligar')
            +botao(t,'btn-link deal-danger',`openPriceTableDelete(${t.id})`,'Excluir'):''}</span></td></tr>`).join('')}</tbody></table></div>`
      :`<div class="panel"><div class="muted-box">${can_manage?'Nenhuma tabela ainda. Crie a primeira.':'Não há tabelas de preço. Peça a um administrador para criar.'}</div></div>`}
  </div>`;
}

function openPriceTableForm(id){
  const t=id?_tabelas.tables.find(x=>x.id===id):null;
  dealDialog({
    titulo:t?'Renomear tabela':'Nova tabela de preço',acao:t?'Salvar':'Criar',
    campos:`<label>Nome<input name="name" maxlength="80" required autofocus autocomplete="off" value="${esc(t?.name||'')}" placeholder="Atacado"></label>`,
    enviar:async form=>{
      const name=form.elements.name.value.trim();
      if(!name)throw _campoInvalido('name','Informe o nome.');
      await tableApi(t?'/'+t.id:'',t?'PATCH':'POST',{name});
      await loadPriceTables();
      dealNotice(t?'Tabela salva.':'Tabela criada.');
    },
  });
}

async function togglePriceTable(id,botao){
  const t=_tabelas.tables.find(x=>x.id===id);
  botao.disabled=true;
  try{
    await tableApi('/'+id,'PATCH',{active:!t.active});
    await loadPriceTables();
    dealNotice(t.active?'Tabela desligada. Ela não aparece mais nos orçamentos.':'Tabela ligada.');
  }catch(e){botao.disabled=false;dealFail(e);}
}

function openPriceTableDelete(id){
  const t=_tabelas.tables.find(x=>x.id===id);
  dealDialog({
    titulo:'Excluir esta tabela?',acao:'Excluir',perigo:true,
    campos:`<p class="ptab-nome">“${esc(t.name)}” e os preços dela somem. Os orçamentos já feitos não mudam. Não dá para desfazer.</p>`,
    enviar:async()=>{await tableApi('/'+id,'DELETE');await loadPriceTables();dealNotice('Tabela excluída.');},
  });
}

/* ══════ PREÇOS DA TABELA ══════ */
function openPriceTable(id){
  _tabelaAberta=id;
  _tabelaFiltro={q:'',category:'',page:1};
  dealNotice('');
  _tabelaEl.innerHTML=_prodSkeleton('Carregando preços…');
  loadPriceTables();
}

function closePriceTable(){
  _tabelaAberta=null;
  dealNotice('');
  _tabelaEl.innerHTML=_prodSkeleton('Carregando tabelas de preço…');
  loadPriceTables();
}

function _desenharPrecos(){
  const {table,products,total,page,per_page,can_manage}=_tabelaDados,f=_tabelaFiltro;
  const filtrado=f.q||f.category;
  _tabelaEl.innerHTML=`<div class="ptab">
    <button type="button" class="btn-link" onclick="closePriceTable()">Voltar às tabelas</button>
    <h2 class="ptab-nome">${esc(table.name)}${table.active?'':' <span class="deal-flag">Desligada</span>'}</h2>
    <form class="deal-bar" role="search" onsubmit="event.preventDefault();filterPriceTable(this)">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Nome ou código"></label>
      <label>Categoria<select name="category" class="prod-cat" onchange="this.form.requestSubmit()"><option value="">Todas</option>${_categorias.map(c=>
        `<option value="${esc(c)}"${f.category===c?' selected':''}>${esc(c)}</option>`).join('')}</select></label>
      <button type="submit" class="btn-outline">Buscar</button>
      ${can_manage?'<button type="button" class="btn-primary" onclick="openPriceAdjust()">Ajustar em massa</button>':''}
    </form>
    ${can_manage&&products.length?'<p class="deal-muted">Escreva o preço desta tabela e saia do campo para salvar. Deixe vazio para usar o preço normal.</p>':''}
    ${products.length?`<div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Preços da tabela"><table class="lead-tbl ptab-tbl">
      <thead><tr><th>Produto</th><th class="deal-num">Preço normal</th><th class="deal-num">Preço nesta tabela</th></tr></thead>
      <tbody>${products.map(p=>`<tr><td><strong>${esc(p.name)}</strong>${p.code?` <small>${esc(p.code)}</small>`:''}</td>
        <td class="deal-num">${dealMoney(p.price_cents)} / ${esc(p.unit)}</td>
        <td class="deal-num">${can_manage
          ?`<input class="ptab-preco" inputmode="decimal" aria-label="Preço de ${esc(p.name)} nesta tabela, em reais" placeholder="${_dinheiroCampo(p.price_cents)}" value="${p.table_cents===null?'':_dinheiroCampo(p.table_cents)}" onchange="savePrice(${p.id},this)">`
          :dealMoney(p.table_cents??p.price_cents)}</td></tr>`).join('')}</tbody></table></div>
      ${_paginas(total,page,per_page,'priceTablePage','item','itens')}`
      :`<div class="panel"><div class="muted-box">${filtrado?'Nenhum produto com esses filtros.':'Cadastre produtos ativos para dar preço a eles.'}</div></div>`}
  </div>`;
}

function filterPriceTable(form){
  _tabelaFiltro={q:form.elements.q.value.trim(),category:form.elements.category.value,page:1};
  loadPriceTables();
}
function priceTablePage(n){_tabelaFiltro.page=n;loadPriceTables();window.scrollTo({top:0});}

async function savePrice(productId,campo){
  const texto=campo.value.trim(),cents=texto?parseMoney(texto):null,id=_tabelaAberta;
  campo.removeAttribute('aria-invalid');
  if(texto&&cents===null){
    campo.setAttribute('aria-invalid','true');
    dealNotice('Valor inválido. Use o formato 2.500,00.',true);
    return;
  }
  try{
    await tableApi(`/${id}/products/${productId}`,'PUT',{price_cents:cents});
    if(cents!==null)campo.value=_dinheiroCampo(cents);
    const p=_tabelaDados?.products.find(x=>x.id===productId);
    if(p)p.table_cents=cents;
    dealNotice(cents===null?'Voltou a usar o preço normal.':'Preço salvo.');
  }catch(e){campo.setAttribute('aria-invalid','true');dealFail(e);}
}

/* ══════ AJUSTE EM MASSA ══════ */
function openPriceAdjust(){
  const id=_tabelaAberta;
  dealDialog({
    titulo:'Ajustar preços em massa',acao:'Ver prévia',
    campos:`<label>Porcentagem<input name="percent" inputmode="decimal" autofocus autocomplete="off" placeholder="10 ou -5,5"></label>
      <label>Calcular sobre<select name="base"><option value="normal">Preço normal</option><option value="table">Preço atual desta tabela</option></select></label>
      <label>Categoria<select name="category"><option value="">Todos os produtos ativos</option>${_categorias.map(c=>`<option value="${esc(c)}">${esc(c)}</option>`).join('')}</select></label>
      <p class="deal-muted">Use número negativo para dar desconto. Nada é gravado antes de você conferir.</p>`,
    enviar:async form=>{
      const e=form.elements,txt=e.percent.value.trim().replace('%','').replace(',','.');
      if(!/^[+-]?\d{1,4}(\.\d{1,2})?$/.test(txt)||Number(txt)<-100||Number(txt)>1000)
        throw _campoInvalido('percent','Use um número de -100 a 1000, com até 2 casas.');
      const corpo={percent:String(Number(txt)),base:e.base.value,category:e.category.value};
      const previa=await tableApi(`/${id}/adjust`,'POST',corpo);
      _proximoPasso(()=>openPricePreview(id,corpo,previa));
    },
  });
}

function openPricePreview(id,corpo,{count,changes,version}){
  dealDialog({
    titulo:'Conferir o ajuste',acao:count?'Aplicar':'Fechar',largo:true,
    campos:count?`<p><strong>${count}</strong> preço(s) vão mudar.${count>changes.length?` Mostrando os primeiros ${changes.length}.`:''}</p>
      <div class="contact-preview" tabindex="0" role="region" aria-label="Prévia dos preços"><table class="lead-tbl">
        <thead><tr><th>Produto</th><th class="deal-num">Hoje</th><th class="deal-num">Vai ficar</th></tr></thead>
        <tbody>${changes.map(c=>`<tr><td>${esc(c.name)}</td><td class="deal-num">${dealMoney(c.from_cents)}</td><td class="deal-num">${dealMoney(c.to_cents)}</td></tr>`).join('')}</tbody></table></div>`
      :'<p>Nenhum preço muda com esse ajuste.</p>',
    enviar:async()=>{
      if(!count)return;
      await tableApi(`/${id}/adjust`,'POST',{...corpo,version});
      await loadPriceTables();
      dealNotice(`${count} preço(s) atualizado(s).`);
    },
  });
}
