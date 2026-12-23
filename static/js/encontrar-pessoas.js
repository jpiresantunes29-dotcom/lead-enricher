/* Aba Pessoas de Encontrar clientes: busca do Lusha (paga) e sócios da Receita (grátis).
   Usa de app.js: esc e _linkedinHref; de deals.js: funnelApi, dealDialog, dealNotice, dealFail e _dealErro;
   de contacts.js: contactPhone; de creditos.js: credQtd, credConectar e loadSaldoCreditos. */

/* ══════ ESTADO ══════ */
const ENP_VAZIO={titles:'',seniority:'',departments:'',uf:'',city:'',company:'',industries:'',sizes:''};
let _enpEl=null;
let _enpOpcoes=null;
let _enpFonte='';
let _enpFiltro={...ENP_VAZIO};
/* A busca que está na tela. As páginas ficam guardadas: voltar não gasta crédito. */
let _enpBusca=null;
let _enpOcupado=false;
let _enpCarga=0;
const _enpSel=new Set();

const enpApi=(path='',method,body)=>funnelApi('/api/people-search'+path,method,body);
const _enpParte=nome=>_enpEl?.querySelector(`[data-p="${nome}"]`);
const _enpLista=()=>_enpBusca?.paginas[_enpBusca.pagina]?.people||[];
const _enpFalta=p=>Object.keys(p.costs||{}).filter(c=>!p.paid?.fields.includes(c));
const _enpCusto=(p,campos=_enpFalta(p))=>campos.reduce((s,c)=>s+p.costs[c],0);

/* ══════ CARGA ══════ */
async function loadEncontrarPessoas(el){
  if(el)_enpEl=el;
  if(!_enpEl)return;
  const carga=++_enpCarga;
  _enpEl.innerHTML='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando a busca de pessoas…</p>';
  try{
    const o=await enpApi('/options');
    if(carga!==_enpCarga)return;
    _enpOpcoes=o;
  }catch(e){
    if(carga===_enpCarga&&e.message!=='not_authenticated')_enpEl.innerHTML=_dealErro(e.message,'loadEncontrarPessoas()');
    return;
  }
  if(!_enpFonte||(_enpFonte==='lusha'&&!_enpOpcoes.connected))_enpFonte=_enpOpcoes.connected?'lusha':'receita';
  if(_enpBusca&&_enpBusca.fonte!==_enpFonte)_enpBusca=null;
  enpDesenhar();
}

function enpFonte(fonte){
  if(fonte===_enpFonte)return;
  _enpFonte=fonte;_enpBusca=null;_enpSel.clear();
  enpDesenhar();
  _enpEl.querySelector(`[data-fonte="${fonte}"]`)?.focus();
}

/* ══════ FILTROS ══════ */
function enpDesenhar(){
  const o=_enpOpcoes,pago=_enpFonte==='lusha';
  const campo=(nome,rotulo,dica)=>`<label>${rotulo}<input name="${nome}" maxlength="120" autocomplete="off" value="${esc(_enpFiltro[nome])}" placeholder="${dica}"></label>`;
  const escolha=(nome,rotulo,lista,todos)=>`<label>${rotulo}<select name="${nome}"><option value="">${todos}</option>${lista.map(i=>
    `<option value="${esc(i.value)}"${String(i.value)===_enpFiltro[nome]?' selected':''}>${esc(i.label)}</option>`).join('')}</select></label>`;
  const fonte=(id,nome)=>`<button type="button" class="seg-btn${_enpFonte===id?' active':''}" data-fonte="${id}" aria-pressed="${_enpFonte===id}" onclick="enpFonte('${id}')">${nome}</button>`;
  _enpEl.innerHTML=`<div class="enp">
    ${o.connected?`<div class="seg" role="group" aria-label="Onde procurar">${fonte('lusha','Lusha')}${fonte('receita','Sócios da Receita (grátis)')}</div>`
      :`<p class="enp-convite">${credConectar('Conecte seu Lusha')} para buscar por cargo e ver e-mail e telefone. Por enquanto, procure os sócios pela Receita, sem gastar nada.</p>`}
    <form class="deal-bar" onsubmit="enpBuscar(event)" oninput="enpMudou(event)">
      ${campo('titles','Cargo',pago?'Ex.: Diretor de TI':'Ex.: Administrador')}
      ${pago?escolha('seniority','Nível',o.seniority,'Todos')+escolha('departments','Área',o.departments,'Todas'):''}
      ${escolha('uf','Estado',o.states,'Todos')}${campo('city','Cidade','Ex.: Curitiba')}
      ${campo('company','Empresa','Nome ou site')}
      ${pago?(o.industries.length?escolha('industries','Setor',o.industries,'Todos'):'')+escolha('sizes','Funcionários',o.sizes,'Qualquer número'):''}
      <button type="submit" class="btn-primary"${pago&&!o.can_spend?' disabled':''}>${pago?`Buscar · ${credQtd(o.search_cost)}`:'Buscar'}</button></form>
    <p class="enp-nota">${pago?o.can_spend?`Cada página traz até ${o.page_size} pessoas e usa ${credQtd(o.search_cost)} da sua conta Lusha. Sem resultado, não cobra.`
        :'Seu acesso não inclui gastar créditos. Fale com um administrador da equipe.'
      :o.free_scope==='brasil'?'Escolha o estado para procurar em todas as empresas ativas dele: cada página traz os sócios de 50 empresas. Sem estado, procura só nas empresas do CRM. Não gasta crédito.'
      :'Sócios das empresas que já estão no CRM, pelos dados da Receita. Não gasta crédito.'}</p>
    <div data-p="lista" aria-live="polite"></div></div>`;
  enpDesenharLista();
}

function enpMudou(e){
  if(e.target.name in _enpFiltro)_enpFiltro[e.target.name]=e.target.value;
}

function _enpPedido(){
  const f=_enpFiltro,lista=v=>v.trim()?[v.trim()]:[];
  const corpo={source:_enpFonte,titles:f.titles.split(',').map(t=>t.trim()).filter(Boolean).slice(0,10),uf:f.uf||null,city:f.city.trim()||null,company:f.company.trim()||null};
  return _enpFonte==='lusha'?{...corpo,seniority:lista(f.seniority).map(Number),departments:lista(f.departments),industries:lista(f.industries),sizes:lista(f.sizes)}:corpo;
}

/* ══════ BUSCA ══════ */
function enpBuscar(e){
  e?.preventDefault();
  if(_enpOcupado)return;
  const pedido=_enpPedido();
  if(_enpFonte==='lusha'&&!Object.entries(pedido).some(([k,v])=>k!=='source'&&(Array.isArray(v)?v.length:v))){
    _enpParte('lista').innerHTML='<p class="enp-erro" role="alert">Preencha pelo menos um filtro. A busca gasta crédito.</p>';
    return;
  }
  _enpSel.clear();
  _enpBusca={fonte:_enpFonte,pedido,pagina:1,paginas:{}};
  _enpCarregar(1);
}

function enpPagina(n){
  if(_enpOcupado)return;
  if(_enpBusca.paginas[n]){_enpBusca.pagina=n;_enpSel.clear();enpDesenharLista();return;}
  _enpCarregar(n);
}

async function _enpCarregar(pagina){
  const busca=_enpBusca,alvo=_enpParte('lista'),botoes=_enpEl.querySelectorAll('button');
  _enpOcupado=true;
  botoes.forEach(b=>{b.dataset.antes=b.disabled?'1':'';b.disabled=true;});
  alvo.setAttribute('aria-busy','true');
  if(!busca.paginas[busca.pagina])alvo.innerHTML='<div aria-hidden="true"><div class="deal-skel"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Buscando pessoas…</p>';
  let erro=null;
  try{
    const r=await enpApi('','POST',{...busca.pedido,page:pagina});
    if(busca===_enpBusca){busca.paginas[pagina]=r;busca.pagina=pagina;_enpSel.clear();}
    if(r.credits)loadSaldoCreditos();
  }catch(e){erro=e;}
  _enpOcupado=false;
  botoes.forEach(b=>{b.disabled=!!b.dataset.antes;});
  if(busca!==_enpBusca||!_enpParte('lista'))return;
  _enpParte('lista').removeAttribute('aria-busy');
  if(!erro){enpDesenharLista();return;}
  if(erro.message==='not_authenticated')return;
  if(busca.paginas[busca.pagina]){enpDesenharLista();dealFail(erro);}
  else _enpParte('lista').innerHTML=`<div class="panel"><div class="muted-box" role="alert">${esc(erro.message)}
    <button type="button" class="empty-cta" onclick="enpBuscar()">Tentar de novo${busca.fonte==='lusha'?` · ${credQtd(_enpOpcoes.search_cost)}`:''}</button></div></div>`;
}

/* ══════ RESULTADO ══════ */
function _enpPago(p){
  const d=p.paid;
  if(!d)return '';
  const linhas=[...d.emails.map(e=>`<a href="mailto:${esc(e)}">${esc(e)}</a>`),
    ...d.phones.map(t=>`<a href="tel:${esc(t.number)}">${esc(contactPhone(t.number))}</a>${t.do_not_call?' <span class="deal-flag alerta">Pediu para não receber ligação</span>':''}`)];
  return linhas.length?`<ul class="enp-dados">${linhas.map(l=>`<li>${l}</li>`).join('')}</ul>`:'<p>A Lusha não tinha o dado pedido.</p>';
}

function _enpBotoes(p,i){
  if(_enpBusca.fonte==='receita')return `${p.contact_id?`<a class="btn-outline" href="#contato-${Number(p.contact_id)}">Abrir no CRM</a>`
    :_enpOpcoes.can_save?`<button type="button" class="btn-outline" onclick="enpSalvar(${i})">Salvar no CRM</button>`:''}`;
  const falta=_enpOpcoes.can_spend?_enpFalta(p):[],nome=esc(p.name);
  const botao=(txt,campos,classe)=>`<button type="button" class="${classe}" aria-label="${txt} de ${nome}, ${credQtd(_enpCusto(p,campos))}" onclick="enpRevelar(${i},'${campos.join(',')}',this)">${txt} · ${credQtd(_enpCusto(p,campos))}</button>`;
  return [
    falta.length===2?botao('Ver e-mail e telefone',falta,'btn-primary'):'',
    falta.includes('emails')?botao('Ver e-mail',['emails'],'btn-outline'):'',
    falta.includes('phones')?botao('Ver telefone',['phones'],'btn-outline'):'',
    p.contact_id?`<a class="btn-outline" href="#contato-${Number(p.contact_id)}">Abrir no CRM</a>`
      :p.paid&&_enpOpcoes.can_save?`<button type="button" class="btn-primary" onclick="enpSalvar(${i})">Salvar no CRM</button>`:'',
  ].join('');
}

function enpDesenharLista(){
  const alvo=_enpParte('lista'),b=_enpBusca,r=b?.paginas[b.pagina];
  if(!alvo)return;
  if(!r){alvo.innerHTML=`<div class="panel"><div class="muted-box">${_enpFonte==='lusha'?'Escolha os filtros e clique em Buscar. Nada é cobrado antes do clique.':'Escolha os filtros e clique em Buscar.'}</div></div>`;return;}
  if(!r.people.length){
    alvo.innerHTML=`<div class="panel"><div class="muted-box">${b.fonte==='receita'&&r.scope==='equipe'?'Nenhum sócio encontrado nas empresas do CRM. Analise ou cadastre empresas com CNPJ para vê-los aqui.'
      :r.has_more?'Ninguém com estes filtros nesta página.':'Ninguém encontrado. Tente tirar um filtro ou mudar o cargo.'}
      ${r.has_more?`<button type="button" class="empty-cta" onclick="enpPagina(${b.pagina+1})">Ver a próxima página${b.fonte==='lusha'?` · ${credQtd(_enpOpcoes.search_cost)}`:''}</button>`:''}</div></div>`;
    return;
  }
  const pago=b.fonte==='lusha',podeLote=pago&&_enpOpcoes.can_spend,livres=r.people.filter(p=>_enpFalta(p).length);
  const custoProxima=pago&&!b.paginas[b.pagina+1]?` · ${credQtd(_enpOpcoes.search_cost)}`:'';
  alvo.innerHTML=`<div class="enp-barra">${podeLote&&livres.length?`<label><input type="checkbox" onchange="enpMarcar('*',this.checked)"${livres.every(p=>_enpSel.has(p.id))?' checked':''}> Marcar a página</label>`:''}
      ${_enpSel.size?`<button type="button" class="btn-primary" onclick="enpLote()">Revelar ${_enpSel.size===1?'1 pessoa':`${_enpSel.size} pessoas`}</button>`:''}
      ${r.total==null?'':`<small>${Number(r.total).toLocaleString('pt-BR')} ${r.total===1?'pessoa encontrada':'pessoas encontradas'}</small>`}</div>
    <ul class="panel enp-lista">${r.people.map((p,i)=>{
      const li=_linkedinHref(p.linkedin_url);
      return `<li>${podeLote?`<input type="checkbox" aria-label="Marcar ${esc(p.name)}" onchange="enpMarcar(${i},this.checked)"${_enpSel.has(p.id)?' checked':''}${_enpFalta(p).length?'':' disabled'}>`:''}
        <div class="enp-quem"><strong>${esc(p.name)}</strong>${li?` <a href="${esc(li)}" target="_blank" rel="noopener" aria-label="LinkedIn de ${esc(p.name)}">LinkedIn</a>`:''}
          <p>${esc([p.title,p.department].filter(Boolean).join(' · '))}</p>
          <p>${p.lead_id?`<a href="#lead-${Number(p.lead_id)}">${esc(p.company_name)}</a>`:esc(p.company_name||'')}${p.location?`${p.company_name?' · ':''}${esc(p.location)}`:''}</p>${_enpPago(p)}</div>
        <div class="deal-actions">${_enpBotoes(p,i)}</div></li>`;}).join('')}</ul>
    ${b.pagina>1||r.has_more?`<div class="enp-barra"><button type="button" class="btn-outline" onclick="enpPagina(${b.pagina-1})"${b.pagina>1?'':' disabled'}>Anterior</button>
      <span>Página ${b.pagina}</span><button type="button" class="btn-outline" onclick="enpPagina(${b.pagina+1})"${r.has_more?'':' disabled'}>Próxima${r.has_more?custoProxima:''}</button></div>`:''}`;
}

function enpMarcar(i,marcar){
  _enpLista().filter((p,n)=>(i==='*'||n===i)&&_enpFalta(p).length).forEach(p=>marcar?_enpSel.add(p.id):_enpSel.delete(p.id));
  enpDesenharLista();
  (i==='*'?_enpEl.querySelector('.enp-barra input'):_enpEl.querySelectorAll('.enp-lista input[type=checkbox]')[i])?.focus();
}

/* ══════ REVELAR ══════ */
function _enpAplicar(r){
  Object.values(_enpBusca?.paginas||{}).forEach(pag=>pag.people.forEach(p=>{if(r.people[p.id])p.paid=r.people[p.id];}));
  enpDesenharLista();
  loadSaldoCreditos();
  const n=r.not_found.length;
  dealNotice([r.credits?`${credQtd(r.credits)} ${r.credits===1?'usado':'usados'}.`:'Nada foi cobrado.',
    n?`${n===1?'1 pessoa não foi encontrada':`${n} pessoas não foram encontradas`} pela Lusha.`:'',r.warning||''].filter(Boolean).join(' '),!!r.warning);
}

const _enpComprar=(pessoas,fields,total)=>enpApi('/reveal','POST',{ids:pessoas.map(p=>p.id),fields,confirm_credits:total,
  seals:Object.fromEntries(pessoas.filter(p=>p.seal).map(p=>[p.id,p.seal]))});

async function enpRevelar(i,campos,btn){
  const p=_enpLista()[i],fields=campos.split(',');
  if(!p||btn.disabled)return;
  btn.disabled=true;
  try{_enpAplicar(await _enpComprar([p],fields,_enpCusto(p,fields)));}
  catch(e){
    btn.disabled=false;
    if(!e.credits)return dealFail(e);
    let total=e.credits;
    dealDialog({
      titulo:'O preço mudou',acao:'Confirmar e usar créditos',
      campos:`<p>Revelar ${esc(p.name)} agora custa ${credQtd(total)}. Nada foi cobrado ainda.</p>`,
      enviar:async()=>{
        try{_enpAplicar(await _enpComprar([p],fields,total));}
        catch(erro){total=erro.credits||total;throw erro;}
      },
    });
  }
}

function enpLote(){
  const pessoas=_enpLista().filter(p=>_enpSel.has(p.id));
  const total=campos=>pessoas.reduce((s,p)=>s+_enpCusto(p,_enpFalta(p).filter(c=>campos.includes(c))),0);
  const novoTotal={};   // quando o servidor recalcula, vale o total dele
  const opcoes=[['emails,phones','E-mail e telefone'],['emails','Só e-mail'],['phones','Só telefone']];
  dealDialog({
    titulo:`Revelar ${pessoas.length===1?'1 pessoa':`${pessoas.length} pessoas`}`,acao:'Confirmar e usar créditos',
    campos:`<label>O que ver<select name="fields" autofocus>${opcoes.map(([v,t])=>`<option value="${v}">${t} · ${credQtd(total(v.split(',')))}</option>`).join('')}</select></label>
      <p>O valor é o total. O que você já revelou não é cobrado de novo.</p>`,
    enviar:async form=>{
      const fields=form.elements.fields.value.split(',');
      const escolha=form.elements.fields;
      let r;
      try{r=await _enpComprar(pessoas,fields,novoTotal[escolha.value]??total(fields));}
      catch(e){
        if(e.credits){
          novoTotal[escolha.value]=e.credits;
          const o=escolha.selectedOptions[0];
          o.textContent=`${o.textContent.split(' · ')[0]} · ${credQtd(e.credits)}`;
        }
        throw e;
      }
      _enpSel.clear();
      _enpAplicar(r);
    },
  });
}

/* ══════ SALVAR ══════ */
/* Vale também para a ficha: `corpo` diz de onde vem a pessoa. */
async function salvarPessoaNoCrm(corpo,feito){
  try{feito(await enpApi('/save','POST',corpo));}
  catch(e){
    const igual=e.duplicates?.[0];
    if(!igual)throw e;
    dealDialog({
      titulo:'Já existe um cadastro parecido',acao:'Salvar mesmo assim',
      campos:`<p>O nome ou o telefone é igual. Pode ser a mesma pessoa${igual.id?`: <a class="btn-link" href="#contato-${Number(igual.id)}">abrir ${esc(igual.name)}</a>`:', com outro responsável'}. Se for outra, salve mesmo assim.</p>`,
      enviar:async()=>feito(await enpApi('/save','POST',{...corpo,allow_duplicate:true})),
    });
  }
}

async function enpSalvar(i){
  const p=_enpLista()[i];
  if(!p||_enpOcupado)return;
  _enpOcupado=true;
  try{
    await salvarPessoaNoCrm(p.id?{id:p.id,seal:p.seal||null}:{person:{name:p.name,title:p.title,company_name:p.company_name,cnpj:p.cnpj||null},lead_id:p.lead_id||null},r=>{
      p.contact_id=r.contact_id;
      enpDesenharLista();
      dealNotice(r.created?'Pessoa salva no CRM. A equipe já pode ver.':'Esta pessoa já estava no CRM. Completamos o cadastro.');
    });
  }catch(e){dealFail(e);}
  finally{_enpOcupado=false;}
}
