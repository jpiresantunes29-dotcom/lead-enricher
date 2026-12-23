/* Encontrar clientes (#encontrar): busca na base de empresas da Receita, ficha e listas.
   Usa de app.js: authFetch e esc; de deals.js: funnelApi, dealDialog, dealNotice, dealFail, dealMoney,
   parseMoney, _dealErro, _campoInvalido e openDealForm; de filters.js: filterApi (buscas salvas).
   A aba Pessoas é de window.loadEncontrarPessoas(el) e o saldo, de window.loadSaldoCreditos(el). */

/* ══════ ESTADO ══════ */
const ENC_VAZIO={uf:'',city:'',district:'',activity:[],secondary:'',size:'',opened_from:'',opened_to:'',capital_min:'',capital_max:'',
  mei:'',simples:'',only_headquarters:'',with_phone:'',with_email:'',q:''};
const ENC_CAIXAS={secondary:'Contar atividades secundárias',only_headquarters:'Só matriz',with_phone:'Com telefone',with_email:'Com e-mail'};
const ENC_TAMANHOS=[['01','Microempresa'],['03','Pequena empresa'],['05','Média ou grande']];
const ENC_ORDEM=[['opened','Abertas há menos tempo'],['capital','Maior capital']];
/* O servidor corta a planilha neste tamanho. */
const ENC_NA_PLANILHA=5000;
/* Quantas empresas vão em cada chamada de salvar ou de pôr em lista. */
const ENC_LOTE=100;
let _encEl=null;
let _encAba='empresas';
let _encStatus=null;
let _encFiltro={...ENC_VAZIO};
/* Vazio: por nome dentro de uma cidade; no estado inteiro, na ordem do arquivo, que não precisa ler tudo. */
let _encOrdem='';
let _encPagina=1;
let _encPor=50;
let _encMais=false;
/* cities e districts ficam em null enquanto carregam. */
let _encOpcoes={states:[],cities:null,districts:null};
let _encSalvas=null;
let _encDados=null;
/* null na busca; {id,name} dentro de uma lista. */
let _encLista=null;
/* Guarda a linha, para o lote valer também para o que foi marcado em outra página. */
const _encSel=new Map();
let _encEspera=null;
let _encEsperaAtividade=null;
/* Cada tipo de carga tem seu número: resposta mais velha que a última pedida é descartada. */
const _encCarga={tela:0,busca:0,opcoes:0,atividade:0,ficha:0};

const encApi=(path='',method,body)=>funnelApi('/api/prospect'+path,method,body);
const encQtd=n=>`${Number(n||0).toLocaleString('pt-BR')} ${n===1?'empresa':'empresas'}`;
const encConta=v=>Array.isArray(v)?v.length:Number(v)||0;
const _encParte=nome=>_encEl?.querySelector(`[data-c="${nome}"]`);
const encOrdem=()=>_encOrdem||(_encFiltro.city?'name':'');
const encAtivos=()=>Object.keys(ENC_VAZIO).filter(k=>k==='activity'?_encFiltro.activity.length:_encFiltro[k]);

/* ══════ TEXTO ══════ */
const encChave=s=>String(s||'').normalize('NFD').replace(/\p{M}/gu,'').trim().toUpperCase();
const encTitulo=s=>String(s||'').toLocaleLowerCase('pt-BR')
  .replace(/(^|[\s\-(/'])(\p{L})/gu,(m,a,b)=>a+b.toLocaleUpperCase('pt-BR'))
  .replace(/ (De|Da|Do|Das|Dos|E)(?= )/g,m=>m.toLowerCase());
const encData=d=>d?String(d).slice(0,10).split('-').reverse().join('/'):'';
const encCnpj=c=>{const s=String(c||'');return s.length===14?`${s.slice(0,2)}.${s.slice(2,5)}.${s.slice(5,8)}/${s.slice(8,12)}-${s.slice(12)}`:s;};
const encTamanho=v=>v?ENC_TAMANHOS.find(([c])=>c===String(v))?.[1]||String(v):'';
const encAtividade=a=>a&&typeof a==='object'?[a.code,a.name].filter(Boolean).join(' · '):String(a||'');
const encReais=v=>v==null||v===''?'':dealMoney(Math.round(Number(v)*100));
function encFone(v){
  const d=String(v||'').replace(/\D/g,'');
  return d.length===11?`(${d.slice(0,2)}) ${d.slice(2,7)}-${d.slice(7)}`:d.length===10?`(${d.slice(0,2)}) ${d.slice(2,6)}-${d.slice(6)}`:String(v||'');
}

/* ══════ CARGA ══════ */
async function loadEncontrar(el){
  if(el)_encEl=el;
  if(!_encEl)return;
  _encSel.clear();
  _encLista=null;
  const aba=(id,nome)=>`<button type="button" class="seg-btn" data-enc="aba" data-v="${id}">${nome}</button>`;
  _encEl.innerHTML=`<div class="enc"><p class="deal-notice" role="status" hidden></p>
    <div class="enc-topo"><div class="seg" role="group" aria-label="O que procurar">${aba('empresas','Empresas')}${aba('pessoas','Pessoas')}</div>
      <div id="enc-saldo"></div></div>
    <div data-c="corpo"></div>
    <dialog class="enc-painel" aria-label="Ficha da empresa"></dialog></div>`;
  const raiz=_encEl.firstElementChild,painel=raiz.querySelector('.enc-painel');
  raiz.addEventListener('click',encClique);
  raiz.addEventListener('change',encMudou);
  raiz.addEventListener('input',encDigitou);
  raiz.addEventListener('keydown',encTecla);
  painel.addEventListener('close',()=>{_encCarga.ficha++;painel.innerHTML='';});
  painel.addEventListener('click',e=>{if(e.target===painel)painel.close();});
  window.loadSaldoCreditos?.(raiz.querySelector('#enc-saldo'));
  await encAbrirAba(_encAba);
}
window.addEventListener('hashchange',()=>_encEl?.querySelector('.enc-painel[open]')?.close());

async function encAbrirAba(aba){
  _encAba=aba;
  const carga=++_encCarga.tela,corpo=_encParte('corpo');
  _encCarga.busca++;
  _encEl.querySelectorAll('[data-enc="aba"]').forEach(b=>{
    const on=b.dataset.v===aba;
    b.classList.toggle('active',on);b.setAttribute('aria-pressed',on);
  });
  dealNotice('');
  if(aba==='pessoas'){
    corpo.innerHTML='<div></div>';
    if(typeof window.loadEncontrarPessoas==='function')window.loadEncontrarPessoas(corpo.firstElementChild);
    else corpo.innerHTML='<div class="panel"><div class="muted-box">A busca de pessoas ainda não está pronta. Use a aba Empresas: a ficha já mostra os sócios.</div></div>';
    return;
  }
  corpo.innerHTML=ENC_ESPERA;
  try{
    const status=await encApi('/status');
    if(carga!==_encCarga.tela)return;
    _encStatus=status;
  }catch(e){
    if(carga!==_encCarga.tela||e.message==='not_authenticated')return;
    corpo.innerHTML=_dealErro(e.message,"encAbrirAba('empresas')");
    return;
  }
  if(!_encStatus.available){
    // O motivo só vem para administrador.
    corpo.innerHTML=_dealErro(_encStatus.reason?`A base de empresas não está disponível. ${_encStatus.reason}`
      :'A base de empresas não está disponível agora. Se continuar assim, fale com um administrador da equipe.',"encAbrirAba('empresas')");
    return;
  }
  await encAbrirBusca();
}

const ENC_ESPERA='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando empresas…</p>';

async function encAbrirBusca(){
  _encLista=null;_encSel.clear();
  const {reference,total}=_encStatus;
  _encParte('corpo').innerHTML=`<div class="enc-barra">
      <button type="button" class="btn-outline" data-enc="listas">Minhas listas</button>
      <div data-c="salvas"></div>
      <small>${esc(['Dados da Receita Federal',reference&&`de ${String(reference).replace(/^(\d{4})-(\d\d)$/,'$2/$1')}`].filter(Boolean).join(' '))}${total?` · ${encQtd(total)}`:''}</small></div>
    <div data-c="filtros"></div><div data-c="lista"></div>`;
  encDesenharFiltros();
  await Promise.all([encCarregarOpcoes(),encCarregarSalvas(),encBuscar()]);
}

/* ══════ FILTROS ══════ */
const _encOps=(lista,atual)=>lista.map(([v,t])=>`<option value="${esc(v)}"${String(v)===String(atual)?' selected':''}>${esc(t)}</option>`).join('');

async function encCarregarOpcoes(){
  const carga=++_encCarga.opcoes,{uf,city}=_encFiltro,p=new URLSearchParams();
  if(uf)p.set('uf',uf);
  if(uf&&city)p.set('city',city);
  try{
    const o=await encApi('/options?'+p);
    if(carga!==_encCarga.opcoes)return;
    _encOpcoes={states:o.states?.length?o.states:_encOpcoes.states,cities:o.cities||[],districts:o.districts||[]};
    encErroFiltro('');
  }catch(e){
    if(carga!==_encCarga.opcoes||e.message==='not_authenticated')return;
    encErroFiltro('Não deu para carregar estados e cidades.',true);
    return;
  }
  encPorOpcoes();
}

/* Atualiza só as listas do lugar: o que a pessoa está digitando nos outros campos não se perde. */
function encPorOpcoes(){
  const form=_encEl?.querySelector('.enc-filtros');
  if(!form)return;
  const {uf,city,district}=_encFiltro,{states,cities,districts}=_encOpcoes,c=form.elements;
  c.uf.innerHTML=_encOps([['','Escolha'],...states.map(s=>[s.uf,s.name||s.uf])],uf);
  if(uf&&c.uf.value!==uf){c.uf.insertAdjacentHTML('beforeend',_encOps([[uf,uf]],uf));}
  const lista=(id,itens)=>{form.querySelector('#'+id).innerHTML=itens.map(v=>`<option value="${esc(encTitulo(v))}">`).join('');};
  lista('enc-cidades',cities||[]);lista('enc-bairros',districts||[]);
  c.city.disabled=!uf||!cities;c.city.placeholder=!uf?'Escolha o estado':cities?'Todas':'Carregando…';
  c.district.disabled=!city||!districts;c.district.placeholder=!city?'Escolha a cidade':districts?'Todos':'Carregando…';
  if(document.activeElement!==c.city)c.city.value=encTitulo(city);
  if(document.activeElement!==c.district)c.district.value=encTitulo(district);
}

function encErroFiltro(msg,repetir){
  const alvo=_encEl?.querySelector('.enc-erro');
  if(alvo)alvo.innerHTML=msg?`${esc(msg)}${repetir?' <button type="button" class="btn-link" data-enc="opcoes">Tentar de novo</button>':''}`:'';
}

function encDesenharFiltros(){
  const f=_encFiltro,alvo=_encParte('filtros');
  if(!alvo)return;
  const sel=(nome,rotulo,ops)=>`<label>${rotulo}<select name="${nome}">${_encOps(ops,f[nome])}</select></label>`;
  const data=(nome,rotulo)=>`<label>${rotulo}<input name="${nome}" type="date" min="1900-01-01" max="2200-12-31" value="${esc(f[nome])}"></label>`;
  const valor=(nome,rotulo,dica)=>`<label>${rotulo}<input name="${nome}" inputmode="decimal" maxlength="24" autocomplete="off" value="${esc(f[nome])}" placeholder="${dica}"></label>`;
  const caixa=nome=>`<label class="enc-check"><input type="checkbox" name="${nome}"${f[nome]?' checked':''}>${ENC_CAIXAS[nome]}</label>`;
  const sim=(so,sem)=>[['','Tanto faz'],['yes',so],['no',sem]];
  alvo.innerHTML=`<form class="company-filters enc-filtros" role="search" autocomplete="off">
    <div class="deal-bar">
      <label>Estado<select name="uf"></select></label>
      <label>Cidade<input name="city" list="enc-cidades" maxlength="80" autocomplete="off"></label><datalist id="enc-cidades"></datalist>
      <label>Bairro<input name="district" list="enc-bairros" maxlength="80" autocomplete="off"></label><datalist id="enc-bairros"></datalist>
      <div class="enc-ativ"><label for="enc-ativ-q">Atividade</label>
        <input id="enc-ativ-q" type="search" maxlength="80" autocomplete="off" placeholder="Ex.: padaria, contabilidade" role="combobox" aria-expanded="false" aria-autocomplete="list" aria-controls="enc-ativ-lista">
        <ul id="enc-ativ-lista" role="listbox" aria-label="Atividades" aria-multiselectable="true" hidden></ul></div>
      <label class="deal-q">Nome ou CNPJ<input name="q" type="search" maxlength="120" autocomplete="off" value="${esc(f.q)}" placeholder="Parte do nome"></label>
    </div>
    <div class="enc-checks">${caixa('with_phone')}${caixa('with_email')}${caixa('only_headquarters')}</div>
    <details class="company-more"${_encMais?' open':''}><summary>Mais filtros</summary>
      <div class="deal-bar">
        ${sel('size','Tamanho',[['','Todos'],...ENC_TAMANHOS])}
        ${data('opened_from','Aberta de')}${data('opened_to','Até')}
        ${valor('capital_min','Capital de (R$)','0,00')}${valor('capital_max','Até (R$)','sem limite')}
        ${sel('mei','MEI',sim('Só MEI','Sem MEI'))}
        ${sel('simples','Simples Nacional',sim('Só do Simples','Fora do Simples'))}
      </div>
      <div class="enc-checks">${caixa('secondary')}</div>
    </details>
    <p class="enc-erro" role="alert"></p></form>`;
  alvo.querySelector('form').onsubmit=e=>{e.preventDefault();encAplicar();};
  alvo.querySelector('details').ontoggle=e=>{_encMais=e.target.open;};
  encPorOpcoes();
}

/* Lê a tela. Mudar o lugar de cima limpa os de baixo. */
function encLerFiltros(form){
  const c=form.elements,novo={activity:_encFiltro.activity};
  for(const k of Object.keys(ENC_VAZIO))
    if(k!=='activity')novo[k]=c[k].type==='checkbox'?(c[k].checked?'true':''):c[k].value.trim();
  const daLista=(lista,txt)=>(lista||[]).find(x=>encChave(x)===encChave(txt));
  if(novo.uf!==_encFiltro.uf)novo.city=novo.district='';
  if(novo.city){
    const achada=encChave(novo.city)===encChave(_encFiltro.city)?_encFiltro.city:daLista(_encOpcoes.cities,novo.city);
    if(!achada)throw _campoInvalido('city','Escolha uma cidade da lista.');
    novo.city=achada;
  }
  if(novo.city!==_encFiltro.city)novo.district='';
  if(novo.district)novo.district=daLista(_encOpcoes.districts,novo.district)||novo.district;
  for(const k of ['opened_from','opened_to'])if(!c[k].validity.valid)throw _campoInvalido(k,'Data inválida.');
  if(novo.opened_from&&novo.opened_to&&novo.opened_from>novo.opened_to)throw _campoInvalido('opened_to','A data final vem antes da inicial.');
  for(const k of ['capital_min','capital_max'])if(parseMoney(novo[k])===null)throw _campoInvalido(k,'Valor inválido. Use o formato 2.500,00.');
  if(novo.capital_min&&novo.capital_max&&parseMoney(novo.capital_min)>parseMoney(novo.capital_max))
    throw _campoInvalido('capital_max','O capital final é menor que o inicial.');
  return novo;
}

function encAplicar(){
  clearTimeout(_encEspera);
  const form=_encEl?.querySelector('.enc-filtros');
  if(!form)return;
  form.querySelectorAll('[aria-invalid]').forEach(c=>c.removeAttribute('aria-invalid'));
  let novo;
  try{novo=encLerFiltros(form);}
  catch(e){
    form.elements[e.campo]?.setAttribute('aria-invalid','true');
    encErroFiltro(e.message);
    return;
  }
  encErroFiltro('');
  encTrocarFiltro(novo);
}

function encTrocarFiltro(novo){
  const antes=_encFiltro,mudou=Object.keys(ENC_VAZIO).some(k=>k==='activity'
    ?novo.activity.map(a=>a.code).join()!==antes.activity.map(a=>a.code).join():novo[k]!==antes[k]);
  if(!mudou)return;
  _encFiltro=novo;
  _encPagina=1;_encSel.clear();
  dealNotice('');
  if(novo.uf!==antes.uf||novo.city!==antes.city){
    if(novo.uf!==antes.uf)_encOpcoes.cities=null;
    _encOpcoes.districts=null;
    const c=_encEl.querySelector('.enc-filtros').elements;
    c.city.value=encTitulo(novo.city);c.district.value=encTitulo(novo.district);
    encPorOpcoes();
    encCarregarOpcoes();
  }
  encBuscar(true);
}

function encTirarFiltro(campo,codigo){
  const novo={..._encFiltro};
  if(!campo)Object.assign(novo,ENC_VAZIO,{activity:[]});
  else if(campo==='activity')novo.activity=novo.activity.filter(a=>a.code!==codigo);
  else novo[campo]='';
  if(!novo.uf)novo.city='';
  if(!novo.city)novo.district='';
  encUsarFiltro(novo);
  _encEl.querySelector('.enc-filtros [name=uf]').focus();
}

/* Troca o filtro inteiro e redesenha os campos. */
function encUsarFiltro(novo){
  clearTimeout(_encEspera);
  _encFiltro=novo;_encPagina=1;_encSel.clear();
  _encOpcoes={states:_encOpcoes.states,cities:null,districts:null};
  encDesenharFiltros();
  encCarregarOpcoes();
  return encBuscar(true);
}

function encChips(){
  const f=_encFiltro,estado=_encOpcoes.states.find(s=>s.uf===f.uf)?.name||f.uf;
  const nome={
    uf:()=>`Estado: ${estado}`,city:v=>`Cidade: ${encTitulo(v)}`,district:v=>`Bairro: ${encTitulo(v)}`,size:v=>`Tamanho: ${encTamanho(v)}`,
    opened_from:v=>`Aberta desde ${encData(v)}`,opened_to:v=>`Aberta até ${encData(v)}`,
    capital_min:v=>`Capital a partir de ${dealMoney(parseMoney(v))}`,capital_max:v=>`Capital até ${dealMoney(parseMoney(v))}`,
    mei:v=>v==='yes'?'Só MEI':'Sem MEI',simples:v=>v==='yes'?'Só do Simples':'Fora do Simples',q:v=>`Nome: ${v}`,
  };
  const chip=(texto,campo,codigo='')=>`<button type="button" class="company-chip" data-enc="tirar" data-v="${campo}" data-codigo="${esc(codigo)}"
    aria-label="Tirar o filtro ${esc(texto)}" title="${esc(texto)}"><span>${esc(texto)}</span><span aria-hidden="true">×</span></button>`;
  return encAtivos().map(k=>k==='activity'?f.activity.map(a=>chip(a.name||a.code,'activity',a.code)).join('')
    :chip(ENC_CAIXAS[k]||nome[k](f[k]),k)).join('');
}

/* ══════ ATIVIDADE ══════ */
let _encAchadas=[];

function encProcurarAtividade(){
  clearTimeout(_encEsperaAtividade);
  const carga=++_encCarga.atividade,q=_encEl.querySelector('#enc-ativ-q').value.trim();
  if(q.length<2){encFecharAtividades();return;}
  _encEsperaAtividade=setTimeout(async()=>{
    try{
      const r=await encApi('/activities?q='+encodeURIComponent(q));
      if(carga!==_encCarga.atividade)return;
      _encAchadas=Array.isArray(r)?r:r.activities||[];
      encDesenharAtividades();
    }catch(e){
      if(carga!==_encCarga.atividade||e.message==='not_authenticated')return;
      _encAchadas=[];
      encDesenharAtividades(e.message);
    }
  },250);
}

function encDesenharAtividades(erro){
  const lista=_encEl?.querySelector('#enc-ativ-lista');
  if(!lista)return;
  const tem=c=>_encFiltro.activity.some(a=>a.code===c);
  lista.innerHTML=_encAchadas.map((a,i)=>`<li role="option" id="enc-ativ-${i}" data-enc="atividade" data-i="${i}" aria-selected="${tem(a.code)}">
    <span aria-hidden="true">${tem(a.code)?'✓':''}</span>${esc(a.name)} <small>${esc(a.code)}</small></li>`).join('')
    ||`<li class="enc-nada" role="option" aria-disabled="true">${esc(erro||'Nenhuma atividade com esse nome.')}</li>`;
  lista.hidden=false;
  const campo=_encEl.querySelector('#enc-ativ-q');
  campo.setAttribute('aria-expanded','true');campo.removeAttribute('aria-activedescendant');
}

function encFecharAtividades(){
  const lista=_encEl?.querySelector('#enc-ativ-lista');
  if(!lista)return;
  _encCarga.atividade++;
  lista.hidden=true;
  const campo=_encEl.querySelector('#enc-ativ-q');
  campo.setAttribute('aria-expanded','false');campo.removeAttribute('aria-activedescendant');
}

function encMarcarAtividade(i){
  const a=_encAchadas[i];
  if(!a)return;
  const tem=_encFiltro.activity.some(x=>x.code===a.code);
  const activity=tem?_encFiltro.activity.filter(x=>x.code!==a.code):[..._encFiltro.activity,{code:a.code,name:a.name}];
  encTrocarFiltro({..._encFiltro,activity});
  encDesenharAtividades();
  encFocarAtividade(i);
}

function encFocarAtividade(i){
  const campo=_encEl.querySelector('#enc-ativ-q');
  _encEl.querySelectorAll('#enc-ativ-lista [role=option]').forEach((li,n)=>li.classList.toggle('foco',n===i));
  campo.setAttribute('aria-activedescendant','enc-ativ-'+i);
  _encEl.querySelector('#enc-ativ-'+i)?.scrollIntoView({block:'nearest'});
}
document.addEventListener('click',e=>{
  // A lista se redesenha ao marcar, e o item clicado já saiu da página: composedPath ainda o conhece.
  if(_encEl?.querySelector('#enc-ativ-lista:not([hidden])')&&!e.composedPath().some(n=>n.classList?.contains('enc-ativ')))encFecharAtividades();
});

/* ══════ BUSCA ══════ */
function encParametros(){
  const f=_encFiltro,p=new URLSearchParams();
  for(const k of encAtivos()){
    if(k==='activity')p.set(k,f.activity.map(a=>a.code).join(','));
    else if(k==='secondary'){if(f.activity.length)p.set(k,'true');}
    else if(k==='capital_min'||k==='capital_max')p.set(k,parseMoney(f[k])/100);
    else p.set(k,f[k]);
  }
  if(encOrdem())p.set('sort',encOrdem());
  return p;
}

async function encBuscar(silencioso=false){
  const lista=_encParte('lista');
  if(!lista||_encLista)return;
  const carga=++_encCarga.busca;
  if(!_encFiltro.uf){
    _encDados=null;
    lista.removeAttribute('aria-busy');
    lista.innerHTML=`<div class="company-tools">${encChips()}</div><div class="panel"><div class="muted-box">Escolha um estado para ver as empresas. Depois, afine por cidade, bairro e atividade.</div></div>`;
    return;
  }
  if(!silencioso||!_encDados)lista.innerHTML=ENC_ESPERA;
  lista.setAttribute('aria-busy','true');
  const p=encParametros();
  p.set('page',_encPagina);p.set('per_page',_encPor);
  try{
    const dados=await encApi('/companies?'+p);
    if(carga!==_encCarga.busca)return;
    _encDados=dados;
    encDesenharLista();
  }catch(e){
    if(carga!==_encCarga.busca||e.message==='not_authenticated')return;
    _encDados=null;
    lista.innerHTML=`<div class="company-tools">${encChips()}</div>${_dealErro(e.message,'encBuscar()')}`;
  }finally{
    if(carga===_encCarga.busca)lista.removeAttribute('aria-busy');
  }
}

/* ══════ COLUNAS ══════ */
const _encTxt=t=>t?`<span title="${esc(t)}">${esc(t)}</span>`:'';
const _encMenor=t=>t?`<small title="${esc(t)}">${esc(t)}</small>`:'';
const ENC_COLUNAS={
  activity:['Atividade',c=>_encTxt(c.activity?.name||encAtividade(c.activity))],
  place:['Cidade e bairro',c=>_encTxt([encTitulo(c.city),c.uf].filter(Boolean).join('/'))+_encMenor(encTitulo(c.district))],
  size:['Tamanho',c=>_encTxt(encTamanho(c.size))],
  opened:['Abertura',c=>_encTxt(encData(c.opened))],
  capital:['Capital',c=>_encTxt(encReais(c.capital))],
  regime:['MEI e Simples',c=>_encTxt([c.mei&&'MEI',c.simples&&'Simples'].filter(Boolean).join(' e '))],
  phone:['Telefone',c=>_encTxt(encFone(c.phone))+_encMenor(encFone(c.phone2))],
  email:['E-mail',c=>_encTxt(c.email)],
};
const ENC_COLUNAS_PADRAO=['activity','place','size','opened','phone','email'];
let _encColunas=(()=>{
  try{
    const l=JSON.parse(localStorage.getItem('le_enc_colunas'));
    if(Array.isArray(l))return Object.keys(ENC_COLUNAS).filter(k=>l.includes(k));
  }catch(_){/* guardado em formato antigo ou navegador sem armazenamento */}
  return ENC_COLUNAS_PADRAO;
})();

function encMudarColuna(chave,ligar){
  _encColunas=Object.keys(ENC_COLUNAS).filter(k=>k===chave?ligar:_encColunas.includes(k));
  try{localStorage.setItem('le_enc_colunas',JSON.stringify(_encColunas));}catch(_){/* vale só até fechar a página */}
  const tabela=_encEl.querySelector('.enc-tbl');
  if(tabela)tabela.outerHTML=encTabela(_encDados.items);
}

const encMenuColunas=()=>`<details class="menu-sys menu-sys--dir"><summary class="btn-outline">Colunas</summary><div class="menu-sys-corpo enc-colunas">${
  Object.entries(ENC_COLUNAS).map(([k,[t]])=>`<label class="enc-check"><input type="checkbox" data-enc-col="${k}"${_encColunas.includes(k)?' checked':''}>${t}</label>`).join('')}</div></details>`;

/* ══════ LISTA ══════ */
function encSelo(c){
  if(!c.in_crm)return '';
  const d=c.in_crm.deal;
  return `<a class="enc-selo" href="#lead-${Number(c.in_crm.lead_id)}">Já está no CRM</a>${
    d?.id?` <a class="enc-selo" href="#negocio-${Number(d.id)}">Tem negócio</a>`:d?' <span class="enc-selo">Tem negócio</span>':''}`;
}

const encNome=c=>c.trade_name||c.name||encCnpj(c.cnpj);

function encLinha(c){
  const nome=esc(encNome(c)),id=esc(c.cnpj),on=_encSel.has(c.cnpj);
  return `<tr class="${on?'marcada':''}">
    <td class="contact-pick"><label><input type="checkbox" data-enc-sel="${id}" aria-label="Selecionar ${nome}"${on?' checked':''}></label></td>
    <td class="company-name"><div><span><button type="button" class="enc-nome" data-enc="ficha" data-v="${id}" title="${nome}">${nome}</button>${
      _encMenor([encCnpj(c.cnpj),c.trade_name&&c.name].filter(Boolean).join(' · '))}${encSelo(c)}</span></div></td>
    ${_encColunas.map(k=>{
      const [rotulo,fn]=ENC_COLUNAS[k],html=fn(c);
      return `<td data-l="${rotulo}" class="${html?'':'vazio'}">${html?`<div>${html}</div>`:'<span aria-hidden="true">–</span>'}</td>`;
    }).join('')}
    <td class="company-act"><div>${c.in_crm?'':`<button type="button" class="hist-btn" data-enc="salvar" data-v="${id}" aria-label="Salvar ${nome} no CRM">Salvar</button>`}${
      _encLista?`<button type="button" class="hist-btn danger" data-enc="tirar-da-lista" data-v="${id}" aria-label="Tirar ${nome} da lista">Tirar</button>`:''}</div></td></tr>`;
}

function encTabela(itens){
  const todas=itens.every(c=>_encSel.has(c.cnpj))?' checked':'';
  return `<table class="lead-tbl company-tbl enc-tbl"><thead><tr>
    <th scope="col" class="contact-pick"><label><input type="checkbox" data-enc-sel="*" aria-label="Selecionar página"${todas}></label></th>
    <th scope="col">Empresa</th>${_encColunas.map(k=>`<th scope="col">${ENC_COLUNAS[k][0]}</th>`).join('')}
    <th scope="col"><span class="sr-only">Ações</span></th></tr></thead><tbody>${itens.map(encLinha).join('')}</tbody></table>`;
}

function encBarraDeSelecao(){
  const n=_encSel.size;
  if(!n)return '';
  return `<div class="deal-bar deal-bulk" role="group" aria-label="Ações nas empresas marcadas"><strong>${n} selecionada${n>1?'s':''}</strong>
    <button type="button" class="btn-outline" data-enc="salvar-marcadas">Salvar no CRM</button>
    <button type="button" class="btn-outline" data-enc="por-em-lista">Adicionar a uma lista</button>
    <button type="button" class="btn-outline" data-enc="exportar-marcadas"${n>ENC_NA_PLANILHA?` disabled title="Marque até 5.000 empresas"`:''}>Exportar planilha</button>
    <button type="button" class="btn-outline" data-enc="negocio-marcada"${n>1?' disabled title="Marque só uma empresa"':''}>Criar negócio</button>
    <button type="button" class="btn-link" data-enc="limpar-selecao">Limpar seleção</button></div>`;
}

function encDesenharLista(){
  const alvo=_encParte('lista');
  if(!alvo||!_encDados)return;
  const {items,total,pages}=_encDados,todas=items.length&&items.every(c=>_encSel.has(c.cnpj));
  const colunasAbertas=alvo.querySelector('.menu-sys')?.open;
  const topo=_encLista?`<div class="company-tools"><button type="button" class="btn-link" data-enc="listas">Voltar às listas</button>
      <strong role="status">${esc(_encLista.name)}: ${encQtd(total)}</strong>
      <div class="enc-direita"><button type="button" class="btn-outline" data-enc="exportar-lista"${total?'':' disabled'}>Exportar lista</button>${encMenuColunas()}</div></div>`
    :`<div class="company-tools"><strong role="status">${encQtd(total)}</strong>${encChips()}
      <button type="button" class="btn-link" data-enc="limpar">Limpar filtros</button>
      <div class="enc-direita">
        ${_encSalvas?'<button type="button" class="btn-outline" data-enc="salvar-busca">Salvar busca</button>':''}
        <button type="button" class="btn-outline" data-enc="exportar"${total?'':' disabled'}>Exportar planilha</button>${encMenuColunas()}</div></div>`;
  const vazio=_encLista?'Esta lista está vazia. Faça uma busca, marque as empresas e escolha “Adicionar a uma lista”.'
    :'Nenhuma empresa com esses filtros. Tire um deles e tente de novo.';
  alvo.innerHTML=`${topo}${encBarraDeSelecao()}${items.length?`
    <label class="company-all"><input type="checkbox" data-enc-sel="*"${todas?' checked':''}>Selecionar página</label>
    <div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Empresas encontradas">${encTabela(items)}</div>`
    :`<div class="panel"><div class="muted-box">${vazio}</div></div>`}
    ${_encLista||!items.length?'':`<div class="deal-bar contact-pages">
      <label class="company-per">Ordenar por<select data-enc-ordem>${_encOps([['',_encFiltro.city?'Nome':'Cidade'],...ENC_ORDEM],_encOrdem)}</select></label>
      <label class="company-per">Por página<select data-enc-por>${_encOps([25,50,100].map(q=>[q,q]),_encPor)}</select></label>
      ${pages>1?`<button type="button" class="btn-outline" data-enc="pagina" data-v="${_encPagina-1}"${_encPagina>1?'':' disabled'}>Anterior</button>
      <span>Página ${_encPagina} de ${Number(pages).toLocaleString('pt-BR')}</span>
      <button type="button" class="btn-outline" data-enc="pagina" data-v="${_encPagina+1}"${_encPagina<pages?'':' disabled'}>Próxima</button>`:''}</div>`}`;
  if(colunasAbertas)alvo.querySelector('.menu-sys').open=true;
}

function encSelecionar(cnpj,marcar){
  _encDados.items.filter(c=>cnpj==='*'||c.cnpj===cnpj).forEach(c=>marcar?_encSel.set(c.cnpj,c):_encSel.delete(c.cnpj));
  encDesenharLista();
  [..._encEl.querySelectorAll('[data-enc-sel]')].find(x=>x.dataset.encSel===cnpj&&x.offsetParent)?.focus();
}

/* ══════ AÇÕES ══════ */
const encPainel=()=>_encEl?.querySelector('.enc-painel[open]');
const encEmpresa=cnpj=>_encDados?.items.find(c=>c.cnpj===cnpj)||_encSel.get(cnpj);
const encChaves=lista=>lista.map(c=>({uf:c.uf,cnpj:c.cnpj}));

/* Com a ficha aberta, o recado aparece nela: o aviso da tela ficaria escondido atrás. */
function encAvisar(txt,erro=false){
  const alvo=encPainel()?.querySelector('.enc-painel-aviso');
  if(!alvo){dealNotice(txt,erro);return;}
  alvo.textContent=txt;alvo.classList.toggle('erro',erro);alvo.hidden=!txt;
}
/* Falha do servidor ou da internet pode passar: oferece repetir a mesma ação. */
function encFalhou(e,repetir){
  if(e.message==='not_authenticated')return;
  encAvisar(e.message,true);
  if(!repetir||(e.status&&e.status<500))return;
  const alvo=encPainel()?.querySelector('.enc-painel-aviso')||document.querySelector('.view.active .deal-notice');
  if(!alvo)return;
  const b=document.createElement('button');
  b.type='button';b.className='btn-link';b.textContent='Tentar de novo';b.onclick=repetir;
  alvo.append(' ',b);
}

async function encEmLotes(lista,enviar){
  const r=[];
  for(let i=0;i<lista.length;i+=ENC_LOTE)r.push(await enviar(encChaves(lista.slice(i,i+ENC_LOTE))));
  return r;
}

async function encRecarregar(){
  if(_encLista)await encAbrirLista(_encLista.id,true);
  else await encBuscar(true);
}

async function encSalvar(lista){
  let criadas=0,existentes=0,sumidas=0;
  try{
    await encEmLotes(lista,async companies=>{
      const r=await encApi('/save','POST',{companies});
      criadas+=encConta(r.created);existentes+=encConta(r.existing);sumidas+=encConta(r.missing);
    });
  }catch(e){
    if(criadas)e.message=`${encQtd(criadas)} no CRM antes de parar. ${e.message}`;
    throw e;
  }finally{
    if(criadas)await encRecarregar();
  }
  return [criadas?`${encQtd(criadas)} ${criadas===1?'salva':'salvas'} no CRM.`:'',
    existentes?`${encQtd(existentes)} já ${existentes===1?'estava':'estavam'} lá.`:'',
    sumidas?`${encQtd(sumidas)} não ${sumidas===1?'está':'estão'} mais na base da Receita.`:''].filter(Boolean).join(' ');
}

/* Só dá para criar o negócio com a empresa já no CRM. */
async function encCriarNegocio(c){
  let id=c.in_crm?.lead_id;
  if(!id){
    const r=await encApi('/save','POST',{companies:encChaves([c])});
    if(encConta(r.missing))throw new Error('Esta empresa não está mais na base da Receita.');
    id=(r.created[0]||r.existing[0])?.lead_id;
    encRecarregar();
    if(!id)throw new Error('Esta empresa já está com um colega da equipe. Peça a ele para criar o negócio.');
  }
  encPainel()?.close();
  openDealForm({lead:{id,name:encNome(c)}});
}

/* Com `empresas`, leva só elas; sem, as que passam nos filtros. */
async function encExportar(empresas){
  let resp;
  try{resp=await authFetch('/api/prospect/export'+(empresas?'':'?'+encParametros()),
    {method:'POST',...(empresas?{body:JSON.stringify({companies:encChaves(empresas)})}:{})});}
  catch(e){throw e.message==='not_authenticated'?e:new Error('Sem conexão. Tente de novo.');}
  if(!resp.ok){
    const j=await resp.json().catch(()=>null);
    throw Object.assign(new Error(typeof j?.detail==='string'?j.detail:resp.status===429?'Muitas ações seguidas. Espere um minuto.'
      :'Não foi possível exportar. Tente de novo.'),{status:resp.status});
  }
  const nome=/filename="([^"]+)"/.exec(resp.headers.get('content-disposition')||'')?.[1]||'empresas-encontradas.xlsx';
  const url=URL.createObjectURL(await resp.blob()),a=document.createElement('a');
  a.href=url;a.download=nome;
  document.body.append(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
  const total=Number(resp.headers.get('x-total-count'))||0;
  encAvisar(total>ENC_NA_PLANILHA?`A planilha leva as primeiras 5.000 de ${encQtd(total)}. Use mais filtros para baixar as outras.`
    :empresas&&total<empresas.length?`Planilha com ${encQtd(total)}. As outras não estão mais na base da Receita.`:'Planilha baixada.');
}

/* ══════ FICHA ══════ */
function encEndereco(d){
  const e=d.address;
  if(typeof e==='string')return e;
  const x=e||d;
  return [[x.street,x.number].filter(Boolean).join(', '),x.complement,encTitulo(d.district),[encTitulo(d.city),d.uf].filter(Boolean).join('/'),
    x.zip&&`CEP ${x.zip}`].filter(Boolean).join(' · ');
}

async function encAbrirFicha(cnpj){
  const c=encEmpresa(cnpj),painel=_encEl.querySelector('.enc-painel');
  if(!c)return;
  const carga=++_encCarga.ficha;
  if(!painel.open){
    painel.innerHTML=`<header><h2 tabindex="-1">${esc(encNome(c))}</h2><button type="button" class="hist-btn" data-enc="fechar" aria-label="Fechar">✕</button></header>${ENC_ESPERA}`;
    painel.showModal();
    painel.querySelector('h2').focus();
  }
  try{
    const d=await encApi(`/companies/${encodeURIComponent(c.uf)}/${encodeURIComponent(c.cnpj)}${c.city?'?city='+encodeURIComponent(c.city):''}`);
    if(carga===_encCarga.ficha)encDesenharFicha(painel,{...c,...d});
  }catch(e){
    if(carga!==_encCarga.ficha)return;
    if(e.message==='not_authenticated'){painel.close();return;}
    painel.innerHTML=`<header><h2>${esc(encNome(c))}</h2><button type="button" class="hist-btn" data-enc="fechar" aria-label="Fechar">✕</button></header>
      <div class="muted-box" role="alert">${esc(e.message)} <button type="button" class="empty-cta" data-enc="ficha" data-v="${esc(c.cnpj)}">Tentar de novo</button></div>`;
  }
}

function encDesenharFicha(painel,d){
  const id=esc(d.cnpj),socios=d.partners||[];
  const secundarias=(d.secondary_activities||[]).map(encAtividade).filter(Boolean);
  const campos=pares=>`<dl>${pares.filter(p=>p[1]).map(([r,v])=>`<div><dt>${r}</dt><dd>${v}</dd></div>`).join('')}</dl>`;
  const fone=v=>v?`<a href="tel:${esc(String(v).replace(/\D/g,''))}">${esc(encFone(v))}</a>`:'';
  const fones=[fone(d.phone),fone(d.phone2)].filter(Boolean).join('<br>');
  painel.innerHTML=`<header><h2 tabindex="-1">${esc(encNome(d))}</h2><button type="button" class="hist-btn" data-enc="fechar" aria-label="Fechar">✕</button></header>
    <p class="deal-notice enc-painel-aviso" role="status" hidden></p>
    <p>${esc(d.trade_name&&d.name?d.name+' · ':'')}${esc(encCnpj(d.cnpj))} ${encSelo(d)}</p>
    <div class="deal-actions">${d.in_crm?`<a class="btn-primary" href="#lead-${Number(d.in_crm.lead_id)}">Abrir no CRM</a>`
        :`<button type="button" class="btn-primary" data-enc="salvar" data-v="${id}">Salvar no CRM</button>`}
      <button type="button" class="btn-outline" data-enc="negocio" data-v="${id}">Criar negócio</button>
      <button type="button" class="btn-outline" data-enc="uma-em-lista" data-v="${id}">Adicionar a uma lista</button></div>
    <section><h3>Contato</h3>${fones||d.email?campos([['Telefone',fones],['E-mail',d.email?`<a href="mailto:${esc(d.email)}">${esc(d.email)}</a>`:'']])
        +'<p class="enc-honesto">Telefone e e-mail informados à Receita. Podem ser do contador.</p>'
      :'<p>A empresa não informou telefone nem e-mail à Receita.</p>'}</section>
    <section><h3>Sócios${socios.length?` (${socios.length})`:''}</h3>${socios.length?`<ul>${socios.map(s=>`<li><strong>${esc(encTitulo(s.name))}</strong>
        <span>${esc([s.role,s.since&&'desde '+encData(s.since)].filter(Boolean).join(' · '))}</span></li>`).join('')}</ul>`
      :`<p>A Receita não lista sócios para esta empresa.${d.mei?' Em MEI, quem decide é o próprio dono.':''}</p>`}</section>
    <section><h3>Empresa</h3>${campos([['Atividade principal',esc(encAtividade(d.activity))],['Tamanho',esc(encTamanho(d.size))],['Abertura',encData(d.opened)],
      ['Capital social',esc(encReais(d.capital))],['Natureza jurídica',esc(encAtividade(d.legal_nature))],
      ['Regime',esc([d.mei&&'MEI',d.simples&&'Simples Nacional'].filter(Boolean).join(' e '))],['Endereço',esc(encEndereco(d))]])}
      ${secundarias.length?`<details><summary>Atividades secundárias (${secundarias.length})</summary><ul>${secundarias.map(a=>`<li>${esc(a)}</li>`).join('')}</ul></details>`:''}</section>`;
  painel.querySelector('h2').focus();
}

/* ══════ LISTAS ══════ */
const encListasDe=r=>Array.isArray(r)?r:r.lists||r.items||[];

async function encPorEmLista(empresas){
  const listas=encListasDe(await encApi('/lists'));
  let id=listas[0]?.id||'';
  dealDialog({
    titulo:`Adicionar ${encQtd(empresas.length)} a uma lista`,acao:'Adicionar',
    campos:`${listas.length?`<label>Lista<select name="list" autofocus>${_encOps([...listas.map(l=>[l.id,l.name]),['','Criar lista nova']],id)}</select></label>`:''}
      <label${listas.length?' hidden':''}>Nome da lista nova<input name="name" maxlength="80" autocomplete="off"${listas.length?'':' autofocus'} placeholder="Ex.: Padarias de Campinas"></label>`,
    enviar:async form=>{
      if(!id){
        const name=form.elements.name.value.trim();
        if(!name)throw _campoInvalido('name','Dê um nome à lista.');
        // Guarda o número: se a próxima chamada falhar, tentar de novo não cria outra lista.
        id=(await encApi('/lists','POST',{name})).id;
      }
      await encEmLotes(empresas,companies=>encApi(`/lists/${Number(id)}/items`,'POST',{companies}));
      encAvisar(`${encQtd(empresas.length)} na lista.`);
      if(_encLista)await encRecarregar();
    },
  });
  const form=document.querySelector('#deal-dialog form'),escolha=form.elements.list;
  if(escolha)escolha.onchange=()=>{
    id=escolha.value;
    form.elements.name.closest('label').hidden=!!id;
    if(!id)form.elements.name.focus();
  };
}

async function encAbrirListas(){
  const carga=++_encCarga.busca,corpo=_encParte('corpo');
  _encCarga.opcoes++;
  _encLista=null;_encDados=null;_encSel.clear();
  corpo.innerHTML=ENC_ESPERA;
  try{
    const listas=encListasDe(await encApi('/lists'));
    if(carga!==_encCarga.busca)return;
    const conta=l=>l.count??l.total??l.items;
    corpo.innerHTML=`<div class="enc-barra"><button type="button" class="btn-outline" data-enc="busca">Voltar à busca</button>
        <button type="button" class="btn-outline" data-enc="nova-lista">Nova lista</button></div>
      <h2 class="enc-titulo" tabindex="-1">Minhas listas</h2>
      ${listas.length?`<ul class="panel enc-listas">${listas.map(l=>`<li><button type="button" class="enc-nome" data-enc="abrir-lista" data-v="${Number(l.id)}">${esc(l.name)}</button>
        <small>${esc([typeof conta(l)==='number'?encQtd(conta(l)):'',l.created_at&&`criada em ${new Date(l.created_at).toLocaleDateString('pt-BR')}`].filter(Boolean).join(' · '))}</small>
        <button type="button" class="hist-btn danger" data-enc="excluir-lista" data-v="${Number(l.id)}" data-nome="${esc(l.name)}" aria-label="Excluir a lista ${esc(l.name)}">Excluir</button></li>`).join('')}</ul>`
      :'<div class="panel"><div class="muted-box">Nenhuma lista ainda. Faça uma busca, marque as empresas e escolha “Adicionar a uma lista”.</div></div>'}`;
    corpo.querySelector('h2').focus();
  }catch(e){
    if(carga===_encCarga.busca&&e.message!=='not_authenticated')corpo.innerHTML=_dealErro(e.message,'encAbrirListas()');
  }
}

async function encAbrirLista(id,silencioso=false){
  const carga=++_encCarga.busca,corpo=_encParte('corpo');
  if(!silencioso){_encSel.clear();corpo.innerHTML=ENC_ESPERA;}
  try{
    const l=await encApi('/lists/'+Number(id));
    if(carga!==_encCarga.busca)return;
    const items=l.items||l.companies||[];
    _encLista={id:Number(id),name:l.name||l.list?.name||'Lista'};
    _encDados={items,total:l.total??items.length,pages:1};
    for(const c of [..._encSel.keys()])if(!items.some(x=>x.cnpj===c))_encSel.delete(c);
    if(!_encParte('lista'))corpo.innerHTML='<div data-c="lista"></div>';
    encDesenharLista();
  }catch(e){
    if(carga!==_encCarga.busca||e.message==='not_authenticated')return;
    if(silencioso)encAvisar(e.message,true);
    else corpo.innerHTML=_dealErro(e.message,`encAbrirLista(${Number(id)})`);
  }
}

const encNovaLista=()=>dealDialog({
  titulo:'Nova lista',acao:'Criar lista',
  campos:'<label>Nome da lista<input name="name" maxlength="80" autocomplete="off" autofocus placeholder="Ex.: Padarias de Campinas"></label>',
  enviar:async form=>{
    const name=form.elements.name.value.trim();
    if(!name)throw _campoInvalido('name','Dê um nome à lista.');
    await encApi('/lists','POST',{name});
    await encAbrirListas();
    dealNotice('Lista criada.');
  },
});

const encExcluirLista=(id,nome)=>dealDialog({
  titulo:'Excluir esta lista?',acao:'Excluir',perigo:true,
  campos:`<p>“${esc(nome)}” será apagada. As empresas que você já salvou no CRM continuam lá.</p>`,
  enviar:async()=>{await encApi('/lists/'+Number(id),'DELETE');await encAbrirListas();dealNotice('Lista excluída.');},
});

/* ══════ BUSCAS SALVAS ══════ */
async function encCarregarSalvas(){
  const carga=_encCarga.tela;
  try{
    const r=await filterApi('?entity=search');
    if(carga!==_encCarga.tela)return;
    _encSalvas=r.filters;
  }catch(_){_encSalvas=null;/* sem buscas salvas, a busca continua funcionando */}
  encDesenharSalvas();
  if(_encDados&&!_encLista)encDesenharLista();
}

function encDesenharSalvas(){
  const alvo=_encParte('salvas');
  if(!alvo)return;
  alvo.innerHTML=_encSalvas?.length?`<details class="menu-sys"><summary class="btn-outline">Buscas salvas <span class="nav-badge">${_encSalvas.length}</span></summary>
    <ul class="menu-sys-corpo enc-salvas">${_encSalvas.map(s=>`<li><button type="button" class="sb-menu-item" data-enc="usar-busca" data-v="${Number(s.id)}"><span>${esc(s.name)}${s.mine?'':` <small>de ${esc(s.author)}</small>`}</span></button>
      ${s.can_edit?`<button type="button" class="hist-btn danger" data-enc="excluir-busca" data-v="${Number(s.id)}" aria-label="Excluir a busca ${esc(s.name)}">✕</button>`:''}</li>`).join('')}</ul></details>`:'';
}

const encSalvarBusca=()=>dealDialog({
  titulo:'Salvar busca',acao:'Salvar busca',
  campos:`<label>Nome da busca<input name="name" maxlength="80" autocomplete="off" autofocus placeholder="Ex.: Padarias de Campinas"></label>
    <label class="deal-check"><input type="checkbox" name="shared">Compartilhar com a equipe</label>`,
  enviar:async form=>{
    const name=form.elements.name.value.trim();
    if(!name)throw _campoInvalido('name','Dê um nome à busca.');
    // A rota só guarda valores simples: cada atividade vai como "código|nome".
    const definition=Object.fromEntries(encAtivos().map(k=>[k,k==='activity'?_encFiltro.activity.map(a=>`${a.code}|${a.name}`):_encFiltro[k]]));
    await filterApi('','POST',{entity:'search',name,definition,shared:form.elements.shared.checked});
    await encCarregarSalvas();
    dealNotice('Busca salva.');
  },
});

function encUsarBusca(id){
  const s=_encSalvas.find(x=>x.id===id);
  if(!s)return;
  const novo={...ENC_VAZIO,activity:[]};
  for(const k of Object.keys(ENC_VAZIO))if(k!=='activity'&&s.definition?.[k])novo[k]=String(s.definition[k]);
  novo.activity=[].concat(s.definition?.activity||[]).map(t=>{const [code,...nome]=String(t).split('|');return {code,name:nome.join('|')};});
  _encEl.querySelector('.enc-barra .menu-sys').open=false;
  return encUsarFiltro(novo);
}

function encExcluirBusca(id){
  const s=_encSalvas.find(x=>x.id===id);
  dealDialog({
    titulo:'Excluir esta busca?',acao:'Excluir',perigo:true,
    campos:`<p>“${esc(s.name)}” será apagada.${s.shared?' Ela também some para a equipe.':''}</p>`,
    enviar:async()=>{await filterApi('/'+id,'DELETE');await encCarregarSalvas();dealNotice('Busca excluída.');},
  });
}

/* ══════ CLIQUES E TECLAS ══════ */
const ENC_ACAO={
  aba:({v})=>encAbrirAba(v),
  opcoes:()=>encCarregarOpcoes(),
  busca:()=>encAbrirBusca(),
  listas:()=>encAbrirListas(),
  limpar:()=>encTirarFiltro(),
  tirar:({v,codigo})=>encTirarFiltro(v,codigo),
  atividade:({i})=>encMarcarAtividade(Number(i)),
  pagina:({v})=>{_encPagina=Number(v);window.scrollTo({top:0});return encBuscar(true);},
  ficha:({v})=>encAbrirFicha(v),
  fechar:()=>encPainel()?.close(),
  salvar:async({v})=>{
    const texto=await encSalvar([encEmpresa(v)]);
    if(encPainel())await encAbrirFicha(v);
    encAvisar(texto);
  },
  'salvar-marcadas':async()=>{
    const texto=await encSalvar([..._encSel.values()]);
    _encSel.clear();
    encDesenharLista();
    encAvisar(texto);
  },
  negocio:({v})=>encCriarNegocio(encEmpresa(v)),
  'negocio-marcada':()=>encCriarNegocio([..._encSel.values()][0]),
  'por-em-lista':()=>encPorEmLista([..._encSel.values()]),
  'uma-em-lista':({v})=>encPorEmLista([encEmpresa(v)]),
  'limpar-selecao':()=>{_encSel.clear();encDesenharLista();},
  exportar:()=>encExportar(),
  'exportar-marcadas':()=>encExportar([..._encSel.values()]),
  'exportar-lista':()=>encExportar(_encDados.items),
  'nova-lista':()=>encNovaLista(),
  'abrir-lista':({v})=>encAbrirLista(v),
  'excluir-lista':({v,nome})=>encExcluirLista(v,nome),
  'tirar-da-lista':async({v})=>{
    await encApi(`/lists/${_encLista.id}/items/${encodeURIComponent(v)}`,'DELETE');
    _encSel.delete(v);
    await encRecarregar();
    encAvisar('Empresa tirada da lista.');
  },
  'salvar-busca':()=>encSalvarBusca(),
  'usar-busca':({v})=>encUsarBusca(Number(v)),
  'excluir-busca':({v})=>encExcluirBusca(Number(v)),
};

async function encClique(e){
  if(e.target.closest('.enc-painel a[href^="#"]')){encPainel()?.close();return;}
  const b=e.target.closest('[data-enc]');
  if(!b||b.disabled||b.getAttribute('aria-busy'))return;
  await encExecutar(b,{...b.dataset});
}

async function encExecutar(b,dados){
  // Marca como ocupado em vez de desligar: desligado, o botão perderia o foco ao abrir a ficha.
  b.setAttribute('aria-busy','true');
  try{await ENC_ACAO[dados.enc](dados);}
  catch(erro){encFalhou(erro,()=>{encAvisar('');encExecutar(b,dados);});}
  finally{b.removeAttribute('aria-busy');}
}

function encMudou(e){
  const t=e.target,d=t.dataset;
  if(d.encSel)encSelecionar(d.encSel,t.checked);
  else if(d.encCol)encMudarColuna(d.encCol,t.checked);
  else if('encOrdem' in d){_encOrdem=t.value;_encPagina=1;encBuscar(true);}
  else if('encPor' in d){_encPor=Number(t.value);_encPagina=1;encBuscar(true);}
  else if(t.name&&t.closest('.enc-filtros'))encAplicar();
}

function encDigitou(e){
  if(e.target.id==='enc-ativ-q')encProcurarAtividade();
  else if(!e.target.closest('.enc-filtros'))return;
  else if(e.target.name==='q'){
    clearTimeout(_encEspera);
    _encEspera=setTimeout(encAplicar,450);
  }
  // Escolher na lista do navegador só avisa "input"; o "change" viria ao sair do campo.
  else if(e.target.list&&(!e.inputType||e.inputType==='insertReplacementText'))encAplicar();
}

function encTecla(e){
  if(e.target.id!=='enc-ativ-q')return;
  const itens=[..._encEl.querySelectorAll('#enc-ativ-lista:not([hidden]) [data-i]')],atual=itens.findIndex(i=>i.classList.contains('foco'));
  if(e.key==='Escape'&&e.target.getAttribute('aria-expanded')==='true'){e.preventDefault();e.stopPropagation();encFecharAtividades();}
  else if(e.key==='Tab')encFecharAtividades();
  else if((e.key==='ArrowDown'||e.key==='ArrowUp')&&itens.length){
    e.preventDefault();
    encFocarAtividade((atual+(e.key==='ArrowDown'?1:atual<0?0:-1)+itens.length)%itens.length);
  }else if(e.key==='Enter'){e.preventDefault();if(atual>=0)encMarcarAtividade(atual);}
}
