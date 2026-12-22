/* Relatórios de vendas (#relatorios).
   Usa de app.js: authFetch, esc e nav; de deals.js: funnelApi, dealMoney, _dealErro e dealNotice. */

const _relFiltro={periodo:'90',inicio:'',fim:'',funil:''};
let _relCarga=0;

const REL_TIPOS={call:'Ligações',email:'E-mails',meeting:'Reuniões',task:'Tarefas',note:'Notas'};

/* ══════ FORMATOS ══════ */
const _relNum=(n,casas=0)=>n.toLocaleString('pt-BR',{maximumFractionDigits:casas});
const _relPct=v=>v==null?'sem dados':_relNum(v*100,1)+'%';
const _relDias=v=>v==null?'sem dados':`${_relNum(v,1)} ${v===1?'dia':'dias'}`;
const _relQtd=(n,um,varios)=>`${_relNum(n)} ${n===1?um:varios}`;
const _relMes=m=>{
  const [a,n]=m.split('-');
  return `${['jan','fev','mar','abr','mai','jun','jul','ago','set','out','nov','dez'][n-1]}/${a}`;
};

/* "Hoje" é o dia de Brasília, o mesmo fuso em que o servidor agrupa. */
function _relDatas(){
  const hoje=new Intl.DateTimeFormat('en-CA',{timeZone:'America/Sao_Paulo'}).format(new Date());
  const f=_relFiltro;
  if(f.periodo==='custom')return{start:f.inicio,end:f.fim};
  if(f.periodo==='ano')return{start:hoje.slice(0,4)+'-01-01',end:hoje};
  const d=new Date(hoje+'T12:00:00Z');
  d.setUTCDate(d.getUTCDate()-(Number(f.periodo)-1));
  return{start:d.toISOString().slice(0,10),end:hoje};
}

function _relQuery(){
  const p=new URLSearchParams(_relDatas());
  if(_relFiltro.funil)p.set('pipeline_id',_relFiltro.funil);
  return p;
}

/* ══════ TELA ══════ */
function _relMontar(body){
  const f=_relFiltro,custom=f.periodo==='custom';
  body.innerHTML=`<form class="deal-bar rel-filtros" onsubmit="relAplicar(event)">
      <label>Período<select name="periodo" onchange="relPeriodo(this.form)">
        ${[['30','Últimos 30 dias'],['90','Últimos 90 dias'],['ano','Este ano'],['custom','Personalizado']]
          .map(([v,n])=>`<option value="${v}"${f.periodo===v?' selected':''}>${n}</option>`).join('')}
      </select></label>
      <label class="rel-datas"${custom?'':' hidden'}>De<input type="date" name="inicio" min="2000-01-01" max="2100-12-31" value="${esc(f.inicio)}"></label>
      <label class="rel-datas"${custom?'':' hidden'}>Até<input type="date" name="fim" min="2000-01-01" max="2100-12-31" value="${esc(f.fim)}"></label>
      <button type="submit" class="btn-outline rel-datas"${custom?'':' hidden'}>Aplicar</button>
      <label>Funil<select name="funil" onchange="relFunil(this.value)"><option value="">Todos os funis</option></select></label>
      <button type="button" class="btn-outline rel-exportar" onclick="relExportar(this)">Exportar CSV</button>
    </form>
    <div class="rel-conteudo"></div>`;
}

function relPeriodo(form){
  const escolha=form.elements.periodo.value;
  /* Ao passar para personalizado, as datas começam no período que estava na tela. */
  if(escolha==='custom'){
    const d=_relDatas();
    form.elements.inicio.value=d.start;
    form.elements.fim.value=d.end;
    Object.assign(_relFiltro,{inicio:d.start,fim:d.end});
  }
  _relFiltro.periodo=escolha;
  form.querySelectorAll('.rel-datas').forEach(el=>el.hidden=escolha!=='custom');
  loadReports();
}

function relAplicar(ev){
  ev.preventDefault();
  const f=ev.target.elements,inicio=f.inicio.value,fim=f.fim.value;
  if(!inicio||!fim){dealNotice('Preencha as duas datas.',true);(inicio?f.fim:f.inicio).focus();return;}
  if(inicio>fim){dealNotice('O início precisa vir antes do fim.',true);f.inicio.focus();return;}
  Object.assign(_relFiltro,{inicio,fim});
  loadReports();
}

function relFunil(id){_relFiltro.funil=id;loadReports();}

async function loadReports(){
  const body=document.getElementById('relatorios-body');
  if(!body.querySelector('.rel-conteudo'))_relMontar(body);
  const alvo=body.querySelector('.rel-conteudo');
  const carga=++_relCarga;
  dealNotice('');
  alvo.setAttribute('aria-busy','true');
  alvo.innerHTML='<div class="panel"><div class="muted-box" role="status">Carregando relatórios…</div></div>';
  try{
    const dados=await funnelApi('/api/reports/sales?'+_relQuery());
    if(carga!==_relCarga)return;
    body.querySelector('[name=funil]').innerHTML='<option value="">Todos os funis</option>'+dados.pipelines
      .map(p=>`<option value="${p.id}"${String(p.id)===_relFiltro.funil?' selected':''}>${esc(p.name)}</option>`).join('');
    alvo.innerHTML=_relDesenho(dados);
  }catch(e){
    if(carga!==_relCarga||e.message==='not_authenticated')return;
    // Funil apagado em outra aba: volta para todos em vez de travar no erro.
    if(e.status===404&&_relFiltro.funil){_relFiltro.funil='';loadReports();return;}
    alvo.innerHTML=_dealErro(e.message,'loadReports()');
  }
  alvo.removeAttribute('aria-busy');
}

/* ══════ DESENHO ══════ */
function _relTabela(titulo,colunas,linhas){
  return `<details class="rel-tabela"><summary>Ver como tabela</summary>
    <div class="tbl-scroll" tabindex="0"><table class="lead-tbl">
      <caption class="sr-only">${esc(titulo)}</caption>
      <thead><tr>${colunas.map((c,i)=>`<th scope="col"${i?' class="deal-num"':''}>${c}</th>`).join('')}</tr></thead>
      <tbody>${linhas.map(l=>`<tr>${l.map((c,i)=>i
        ?`<td class="deal-num">${esc(c)}</td>`:`<th scope="row">${esc(c)}</th>`).join('')}</tr>`).join('')}</tbody>
    </table></div></details>`;
}

/* A barra é enfeite para o leitor de tela: o mesmo valor está escrito ao lado. */
const _relBarra=(valor,maximo,classe='')=>`<svg class="rel-barra${classe}" aria-hidden="true" focusable="false">
  <rect class="rel-trilho" width="100%" height="100%" rx="4"/>
  ${valor?`<rect class="rel-valor"${classe?' style="fill:url(#rel-listras)"':''} width="${Math.max(valor/maximo*100,1).toFixed(2)}%" height="100%" rx="4"/>`:''}</svg>`;

const _relLinha=(nome,valor,maximo,texto)=>`<li><span class="rel-nome">${esc(nome)}</span>
  <span class="rel-texto">${esc(texto)}</span>${_relBarra(valor,maximo)}</li>`;

const _relCartao=(titulo,nota,conteudo)=>`<section class="panel panel-pad rel-cartao">
  <h3>${esc(titulo)}</h3>${nota?`<p class="rel-nota">${esc(nota)}</p>`:''}${conteudo}</section>`;

const _relNada=txt=>`<p class="rel-nota">${txt}</p>`;

function _relNumeros(s){
  const cartoes=[
    ['Negócios criados',_relNum(s.created.count),dealMoney(s.created.value_cents)],
    ['Ganhos',_relNum(s.won.count),dealMoney(s.won.value_cents)],
    ['Perdidos',_relNum(s.lost.count),dealMoney(s.lost.value_cents)],
    ['Taxa de ganho',_relPct(s.win_rate),'ganhos sobre encerrados'],
    ['Ticket médio',s.avg_ticket_cents==null?'sem dados':dealMoney(s.avg_ticket_cents),'por negócio ganho'],
    ['Ciclo médio',_relDias(s.avg_cycle_days),'da criação ao ganho'],
  ];
  return `<dl class="rel-numeros">${cartoes.map(([n,v,sub])=>
    `<div class="panel"><dt>${n}</dt><dd>${v}</dd><dd class="rel-sub">${sub}</dd></div>`).join('')}</dl>`;
}

function _relMeses(meses){
  const titulo='Ganhos e perdidos por mês';
  const maximo=Math.max(...meses.flatMap(m=>[m.won.count,m.lost.count]));
  if(!maximo)return _relCartao(titulo,'',_relNada('Nenhum negócio foi encerrado neste período.'));
  const texto=x=>`${_relNum(x.count)} · ${dealMoney(x.value_cents)}`;
  const serie=(nome,x,classe)=>`<div class="rel-serie"><span>${nome}</span>${_relBarra(x.count,maximo,classe)}<span class="rel-texto">${texto(x)}</span></div>`;
  return _relCartao(titulo,'Barra cheia: ganhos. Barra listrada: perdidos.',
    _relHachura+`<ul class="rel-meses">${meses.map(m=>`<li><span class="rel-nome">${_relMes(m.month)}</span>
      <div>${serie('Ganhos',m.won,'')}${serie('Perdidos',m.lost,' perdida')}</div></li>`).join('')}</ul>`
    +_relTabela(titulo,['Mês','Ganhos','Valor ganho','Perdidos','Valor perdido'],meses.map(m=>
      [_relMes(m.month),m.won.count,dealMoney(m.won.value_cents),m.lost.count,dealMoney(m.lost.value_cents)])));
}

const _relHachura=`<svg class="rel-defs" aria-hidden="true" focusable="false"><defs>
  <pattern id="rel-listras" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
  <rect class="rel-listra" width="3" height="6"/></pattern></defs></svg>`;

function _relEtapas(funil,varios){
  const sufixo=varios?`: ${funil.name}`:'';
  const titulo='Funil hoje, por etapa'+sufixo,etapas=funil.stages;
  const abertos=etapas.reduce((t,e)=>t+e.open,0);
  const maiorValor=Math.max(1,...etapas.map(e=>e.value_cents));
  const parado=e=>e.avg_days==null?'sem negócios':_relDias(e.avg_days);
  const agora=_relCartao(titulo,'Negócios abertos agora, em qualquer data. A barra mostra o valor.',
    abertos?`<ul class="rel-lista">${etapas.map(e=>_relLinha(e.name,e.value_cents,maiorValor,
        `${_relQtd(e.open,'aberto','abertos')} · ${dealMoney(e.value_cents)} · previsão ${dealMoney(e.forecast_cents)}`
        +(e.open?` · parado há ${parado(e)} em média`:''))).join('')}</ul>`
      +_relTabela(titulo,['Etapa','Abertos','Valor','Previsão','Tempo médio parado'],etapas.map(e=>
        [e.name,e.open,dealMoney(e.value_cents),dealMoney(e.forecast_cents),parado(e)]))
    :_relNada('Não há negócios abertos neste funil.'));

  const titulo2='Conversão entre etapas'+sufixo;
  const base=etapas.length?etapas[0].reached:0;
  const nota='Dos negócios criados no período, quantos chegaram a cada etapa ou passaram dela.'
    +(funil.unmatched_events?' O histórico guarda o nome da etapa: '
      +_relQtd(funil.unmatched_events,'movimento antigo usa','movimentos antigos usam')
      +' um nome que não existe mais e ficou de fora, então os números podem estar abaixo do real.':'');
  const passagem=(e,i)=>i?(e.conversion==null?'sem dados':_relPct(e.conversion)+' da etapa anterior'):'entrada';
  return agora+_relCartao(titulo2,nota,base
    ?`<ul class="rel-lista">${etapas.map((e,i)=>_relLinha(e.name,e.reached,base,
        `${_relQtd(e.reached,'negócio','negócios')} · ${passagem(e,i)}`)).join('')}</ul>`
      +_relTabela(titulo2,['Etapa','Chegaram','Passagem'],etapas.map((e,i)=>[e.name,e.reached,passagem(e,i)]))
    :_relNada('Nenhum negócio foi criado neste período.'));
}

function _relMotivos(motivos){
  const titulo='Motivos de perda';
  if(!motivos.length)return _relCartao(titulo,'',_relNada('Nenhuma perda neste período.'));
  const maximo=Math.max(...motivos.map(m=>m.count));
  return _relCartao(titulo,'A barra mostra a quantidade.',
    `<ul class="rel-lista">${motivos.map(m=>_relLinha(m.reason,m.count,maximo,
      `${_relQtd(m.count,'negócio','negócios')} · ${dealMoney(m.value_cents)}`)).join('')}</ul>`
    +_relTabela(titulo,['Motivo','Negócios','Valor'],motivos.map(m=>[m.reason,m.count,dealMoney(m.value_cents)])));
}

function _relAtividades(itens){
  const titulo='Atividades concluídas por tipo';
  if(!itens.length)return _relCartao(titulo,'',_relNada('Nenhuma atividade concluída neste período.'));
  const maximo=Math.max(...itens.map(a=>a.count));
  const nome=a=>REL_TIPOS[a.type]||a.type;
  return _relCartao(titulo,'',
    `<ul class="rel-lista">${itens.map(a=>_relLinha(nome(a),a.count,maximo,_relNum(a.count))).join('')}</ul>`
    +_relTabela(titulo,['Tipo','Concluídas'],itens.map(a=>[nome(a),a.count])));
}

function _relDesenho(d){
  const s=d.summary;
  const vazio=!s.created.count&&!s.won.count&&!s.lost.count&&!d.activities.length
    &&!d.funnels.some(f=>f.stages.some(e=>e.open));
  if(vazio)return `<div class="panel"><div class="muted-box">
    Ainda não há o que mostrar. Crie um negócio ou escolha um período maior.<br>
    <button type="button" class="empty-cta" onclick="nav('negocios')">Ir para Negócios</button></div></div>`;
  return _relNumeros(s)+`<div class="rel-grade">${_relMeses(d.months)}
    ${d.funnels.map(f=>_relEtapas(f,d.funnels.length>1)).join('')}
    ${_relMotivos(d.loss_reasons)}${_relAtividades(d.activities)}</div>`;
}

/* ══════ EXPORTAR ══════ */
async function relExportar(botao){
  botao.disabled=true;
  dealNotice('');
  try{
    const resp=await authFetch('/api/reports/sales.csv?'+_relQuery());
    if(!resp.ok){
      const j=await resp.json().catch(()=>null);
      throw new Error(typeof j?.detail==='string'?j.detail:'Não foi possível exportar. Tente de novo.');
    }
    const url=URL.createObjectURL(await resp.blob());
    const a=document.createElement('a');
    const d=_relDatas();
    a.href=url;
    a.download=`vendas_${d.start}_${d.end}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    const corte=resp.headers.get('X-Truncated');
    if(corte)dealNotice(`O arquivo traz os ${corte} encerramentos mais recentes. Reduza o período para ver o resto.`);
  }catch(e){
    if(e.message!=='not_authenticated')dealNotice(e.message,true);
  }finally{
    botao.disabled=false;
  }
}
