/* Créditos do Lusha: saldo no alto da busca, consumo do mês, extrato e limites.
   Usa de deals.js: funnelApi, dealDialog, _campoInvalido e _dealErro; de app.js: esc e acctIr. */
const CRED_STATUS={pending:['Sem resposta da Lusha','alerta'],failed:['Não cobrado','']};
let _credEl=null;
let _credSaldoEl=null;
let _credDados=null;
let _credExtrato=null;
let _credFiltro={user_id:'',from:'',to:'',page:1};
const _credCarga={saldo:0,painel:0,extrato:0};

const credQtd=n=>`${Number(n||0).toLocaleString('pt-BR')} ${Number(n)===1?'crédito':'créditos'}`;
const credConectar=texto=>`<button type="button" class="btn-link" onclick="acctIr('integracoes')">${texto}</button>`;
const _credMes=d=>`${credQtd(d.used_month)} ${Number(d.used_month)===1?'usado':'usados'} neste mês${d.limit==null?'':` de ${Number(d.limit).toLocaleString('pt-BR')}`}`;

/* ══════ SALDO ══════ */
async function loadSaldoCreditos(el){
  if(el)_credSaldoEl=el;
  const alvo=_credSaldoEl,carga=++_credCarga.saldo;
  if(!alvo?.isConnected)return;
  try{
    const d=await funnelApi('/api/credits/summary');
    if(carga!==_credCarga.saldo)return;
    alvo.innerHTML=d.connected?`<p class="cred-saldo">${d.balance==null?'Saldo da Lusha indisponível agora':`Lusha: <strong>${credQtd(d.balance)}</strong>`}<span>${_credMes(d)}</span></p>`
      :`<p class="cred-saldo">${credConectar('Conecte seu Lusha')}</p>`;
  }catch(e){
    if(carga===_credCarga.saldo&&e.message!=='not_authenticated')
      alvo.innerHTML='<p class="cred-saldo">Saldo indisponível. <button type="button" class="btn-link" onclick="loadSaldoCreditos()">Tentar de novo</button></p>';
  }
}

/* ══════ PAINEL ══════ */
async function loadCreditos(el){
  if(el){_credEl=el;_credFiltro={user_id:'',from:'',to:'',page:1};_credExtrato=null;}
  if(!_credEl)return;
  const carga=++_credCarga.painel;
  if(el)_credEl.innerHTML='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando créditos…</p>';
  try{
    const d=await funnelApi('/api/credits/summary');
    if(carga!==_credCarga.painel)return;
    _credDados=d;
  }catch(e){
    if(carga===_credCarga.painel&&e.message!=='not_authenticated')_credEl.innerHTML=_dealErro(e.message,'loadCreditos()');
    return;
  }
  _credDesenhar();
  await _credBuscarExtrato();
}

function _credDesenhar(){
  const d=_credDados;
  _credEl.innerHTML=`<div class="cred">
    <p class="cred-aviso" role="status"></p>
    <dl class="cred-resumo"><div><dt>Saldo na Lusha</dt><dd>${d.connected?d.balance==null?'Indisponível agora':credQtd(d.balance):credConectar('Conecte seu Lusha')}</dd></div>
      <div><dt>Você usou neste mês</dt><dd>${credQtd(d.used_month)}</dd></div>
      <div><dt>Seu limite por mês</dt><dd>${d.limit==null?'Sem limite':credQtd(d.limit)}</dd></div></dl>
    ${d.limit?`<progress max="${Number(d.limit)}" value="${Math.min(d.used_month,d.limit)}" aria-label="${esc(_credMes(d))}"></progress>`:''}
    ${d.can_spend?'':'<p>Seu acesso não inclui gastar créditos. Fale com um administrador da equipe.</p>'}
    ${d.team?`<section><h3>Limite de cada pessoa</h3><p>O limite vale por mês e zera no dia 1º. Cada pessoa usa a própria conta Lusha.</p>
      <ul>${d.team.map((m,i)=>`<li><div><strong>${esc(m.name)}${m.user_id===d.me?' (você)':''}</strong><small>${m.active?'':'Desativado · '}${esc(_credMes(m))}</small></div>
        <span>${m.limit==null?'Sem limite':`Limite: ${credQtd(m.limit)}`}</span>
        <button type="button" class="btn-link" aria-label="Mudar limite: ${esc(m.name)}" onclick="credMudarLimite(${i})">Mudar limite</button></li>`).join('')}</ul></section>`:''}
    <section><h3>Extrato</h3>
      <div class="deal-bar">${d.team?`<label>Pessoa<select name="user_id" onchange="credFiltrar(this)"><option value="">Toda a equipe</option>${d.team.map(m=>
        `<option value="${esc(m.user_id)}"${m.user_id===_credFiltro.user_id?' selected':''}>${esc(m.name)}</option>`).join('')}</select></label>`:''}
        <label>De<input type="date" name="from" value="${esc(_credFiltro.from)}" onchange="credFiltrar(this)"></label>
        <label>Até<input type="date" name="to" value="${esc(_credFiltro.to)}" onchange="credFiltrar(this)"></label></div>
      <div data-cred="extrato" aria-live="polite"></div></section></div>`;
}

function credFiltrar(campo){
  _credFiltro={..._credFiltro,[campo.name]:campo.value,page:1};
  _credBuscarExtrato();
}

function credPagina(n){
  _credFiltro.page=n;
  _credBuscarExtrato();
}

async function _credBuscarExtrato(){
  const alvo=_credEl.querySelector('[data-cred="extrato"]'),carga=++_credCarga.extrato;
  if(!alvo)return;
  alvo.setAttribute('aria-busy','true');
  const p=new URLSearchParams();
  Object.entries(_credFiltro).forEach(([k,v])=>{if(v)p.set(k,v);});
  try{
    const r=await funnelApi('/api/credits/entries?'+p);
    if(carga!==_credCarga.extrato)return;
    _credExtrato=r;
    alvo.innerHTML=_credLinhas(r);
  }catch(e){
    if(carga===_credCarga.extrato&&e.message!=='not_authenticated')alvo.innerHTML=_dealErro(e.message,'_credBuscarExtrato()');
  }finally{
    if(carga===_credCarga.extrato)alvo.removeAttribute('aria-busy');
  }
}

function _credLinhas(r){
  const filtrado=_credFiltro.user_id||_credFiltro.from||_credFiltro.to;
  if(!r.entries.length)return `<p>${filtrado?'Nada neste período.':'Nenhum crédito usado ainda. O que você revelar aparece aqui.'}</p>`;
  const paginas=Math.ceil(r.total/r.per_page);
  return `<p>${credQtd(r.credits)} em ${Number(r.total).toLocaleString('pt-BR')} ${r.total===1?'lançamento':'lançamentos'}</p>
    <ul>${r.entries.map(e=>{
      const [txt,classe]=CRED_STATUS[e.status]||[];
      return `<li><div><strong>${esc(e.label)}${e.description?`: ${esc(e.description)}`:''}</strong>
        <small>${esc([_credDados.team&&e.user.name,new Date(e.created_at).toLocaleString('pt-BR',{dateStyle:'short',timeStyle:'short'})].filter(Boolean).join(' · '))}
        ${e.contact_id?`· <a href="#contato-${Number(e.contact_id)}">Abrir no CRM</a>`:''}</small></div>
        ${txt?`<span class="deal-flag ${classe}">${txt}</span>`:''}<b>${credQtd(e.credits)}</b></li>`;}).join('')}</ul>
    ${paginas>1?`<div class="deal-actions"><button type="button" class="btn-outline" onclick="credPagina(${r.page-1})"${r.page>1?'':' disabled'}>Anterior</button>
      <span>Página ${r.page} de ${paginas}</span><button type="button" class="btn-outline" onclick="credPagina(${r.page+1})"${r.page<paginas?'':' disabled'}>Próxima</button></div>`:''}`;
}

/* ══════ LIMITE ══════ */
function credMudarLimite(i){
  const m=_credDados.team[i];
  dealDialog({
    titulo:`Limite de ${m.name}`,acao:'Salvar',
    campos:`<label>Créditos por mês<input name="limit" type="number" min="0" max="1000000" step="1" inputmode="numeric" autofocus value="${m.limit??''}"></label>
      <p>Deixe vazio para não ter limite. Com zero, a pessoa não gasta nada.</p>`,
    enviar:async form=>{
      const campo=form.elements.limit,v=campo.value.trim();
      if(campo.validity?.badInput||(v&&!/^\d{1,7}$/.test(v))||Number(v)>1000000)throw _campoInvalido('limit','Use um número inteiro de 0 a 1.000.000.');
      await funnelApi('/api/credits/limits/'+encodeURIComponent(m.user_id),'PATCH',{limit:v===''?null:Number(v)});
      await loadCreditos();
      const aviso=_credEl.querySelector('.cred-aviso');
      if(aviso)aviso.textContent='Limite salvo.';
    },
  });
}
