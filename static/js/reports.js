/* Relatórios (#relatorios): vendas, atividades, equipe e orçamentos.
   Usa de app.js: authFetch, esc e nav; de deals.js: funnelApi, dealMoney, _dealErro e dealNotice. */

const REL_ABAS={sales:['Vendas','vendas'],activities:['Atividades','atividades'],
  team:['Equipe','equipe'],quotes:['Orçamentos','orcamentos']};
const REL_SITUACOES={draft:'Rascunho',sent:'Enviado',approved:'Aprovado',rejected:'Recusado'};
const _relFiltro={aba:'sales',periodo:'90',inicio:'',fim:'',funil:''};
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
  if(_relFiltro.funil&&_relFiltro.aba==='sales')p.set('pipeline_id',_relFiltro.funil);
  return p;
}

/* ══════ TELA ══════ */
function _relMontar(body){
  const f=_relFiltro,custom=f.periodo==='custom';
  body.innerHTML=`<div class="rel-abas" role="tablist" aria-label="Relatórios" onkeydown="relTeclas(event)">
      ${Object.entries(REL_ABAS).map(([k,[n]])=>`<button type="button" role="tab" id="rel-aba-${k}" data-aba="${k}"
        aria-controls="rel-painel" aria-selected="${k===f.aba}" tabindex="${k===f.aba?0:-1}" onclick="relAba('${k}')">${n}</button>`).join('')}
    </div>
    <form class="deal-bar rel-filtros" onsubmit="relAplicar(event)">
      <label>Período<select name="periodo" onchange="relPeriodo(this.form)">
        ${[['30','Últimos 30 dias'],['90','Últimos 90 dias'],['ano','Este ano'],['custom','Personalizado']]
          .map(([v,n])=>`<option value="${v}"${f.periodo===v?' selected':''}>${n}</option>`).join('')}
      </select></label>
      <label class="rel-datas"${custom?'':' hidden'}>De<input type="date" name="inicio" min="2000-01-01" max="2100-12-31" value="${esc(f.inicio)}"></label>
      <label class="rel-datas"${custom?'':' hidden'}>Até<input type="date" name="fim" min="2000-01-01" max="2100-12-31" value="${esc(f.fim)}"></label>
      <button type="submit" class="btn-outline rel-datas"${custom?'':' hidden'}>Aplicar</button>
      <label class="rel-funil"${f.aba==='sales'?'':' hidden'}>Funil<select name="funil" onchange="relFunil(this.value)"><option value="">Todos os funis</option></select></label>
      <button type="button" class="btn-outline rel-exportar" onclick="relExportar(this)">Exportar CSV</button>
    </form>
    <div class="rel-conteudo" id="rel-painel" role="tabpanel" tabindex="0" aria-labelledby="rel-aba-${f.aba}"></div>`;
}

function relAba(aba){
  _relFiltro.aba=aba;
  const body=document.getElementById('relatorios-body');
  body.querySelectorAll('[role=tab]').forEach(t=>{
    const sim=t.dataset.aba===aba;
    t.setAttribute('aria-selected',sim);
    t.tabIndex=sim?0:-1;
  });
  body.querySelector('.rel-funil').hidden=aba!=='sales';
  body.querySelector('.rel-conteudo').setAttribute('aria-labelledby','rel-aba-'+aba);
  loadReports();
}

function relTeclas(ev){
  const abas=Object.keys(REL_ABAS),i=abas.indexOf(ev.target.dataset.aba);
  const n={ArrowRight:(i+1)%abas.length,ArrowLeft:(i+abas.length-1)%abas.length,Home:0,End:abas.length-1}[ev.key];
  if(i<0||n===undefined)return;
  ev.preventDefault();
  relAba(abas[n]);
  document.getElementById('rel-aba-'+abas[n]).focus();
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
  const carga=++_relCarga,aba=_relFiltro.aba;
  dealNotice('');
  alvo.setAttribute('aria-busy','true');
  alvo.innerHTML='<div class="panel"><div class="muted-box" role="status">Carregando relatórios…</div></div>';
  try{
    const dados=await funnelApi(`/api/reports/${aba}?`+_relQuery());
    if(carga!==_relCarga)return;
    if(dados.pipelines)body.querySelector('[name=funil]').innerHTML='<option value="">Todos os funis</option>'+dados.pipelines
      .map(p=>`<option value="${p.id}"${String(p.id)===_relFiltro.funil?' selected':''}>${esc(p.name)}</option>`).join('');
    alvo.innerHTML={sales:_relDesenho,activities:_relDesenhoAtividades,team:_relDesenhoEquipe,
      quotes:_relDesenhoOrcamentos}[aba](dados);
  }catch(e){
    if(carga!==_relCarga||e.message==='not_authenticated')return;
    // Funil apagado em outra aba: volta para todos em vez de travar no erro.
    if(e.status===404&&aba==='sales'&&_relFiltro.funil){_relFiltro.funil='';loadReports();return;}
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

/* ══════ ATIVIDADES, EQUIPE E ORÇAMENTOS ══════ */
const _relVazio=txt=>`<div class="panel"><div class="muted-box">${txt}</div></div>`;
const _relQuem=p=>p.active?p.name:p.name+' (desativado)';
const _relTopo=cartoes=>`<dl class="rel-numeros">${cartoes.map(([n,v,sub])=>
  `<div class="panel"><dt>${n}</dt><dd>${v}</dd><dd class="rel-sub">${sub}</dd></div>`).join('')}</dl>`;

/* Barras de um número só, com a mesma informação repetida na tabela. */
function _relGrupo(titulo,nota,itens,nome,medida,texto,colunas,celulas,vazio){
  if(!itens.length)return _relCartao(titulo,'',_relNada(vazio));
  const maximo=Math.max(1,...itens.map(medida));
  return _relCartao(titulo,nota,
    `<ul class="rel-lista">${itens.map(x=>_relLinha(nome(x),medida(x),maximo,texto(x))).join('')}</ul>`
    +_relTabela(titulo,colunas,itens.map(x=>[nome(x),...celulas(x)])));
}

function _relDesenhoAtividades(d){
  if(!d.types.length)return _relVazio('Nenhuma atividade neste período. Escolha um período maior.');
  const t=d.totals;
  const grupo=(titulo,coluna,itens,nome,vazio)=>_relGrupo(titulo,'A barra mostra as concluídas.',itens,nome,
    x=>x.completed,
    x=>`${_relQtd(x.created,'criada','criadas')} · ${_relQtd(x.completed,'concluída','concluídas')} · ${_relQtd(x.overdue,'atrasada','atrasadas')}`,
    [coluna,'Criadas','Concluídas','Atrasadas'],x=>[x.created,x.completed,x.overdue],vazio);
  return _relTopo([['Criadas',_relNum(t.created),'no período'],['Concluídas',_relNum(t.completed),'no período'],
      ['Atrasadas',_relNum(t.overdue),'venceram no período e seguem abertas']])
    +`<div class="rel-grade">${grupo('Atividades por tipo','Tipo',d.types,x=>REL_TIPOS[x.type]||x.type,'')}
    ${grupo('Atividades por pessoa','Pessoa',d.people,_relQuem,'Nenhuma atividade sua neste período.')}</div>`;
}

function _relDesenhoEquipe(d){
  if(!d.people.some(p=>p.open.count||p.won.count||p.lost.count||p.completed))
    return _relVazio('Ainda não há números da equipe neste período.');
  const n=x=>`${_relNum(x.count)} · ${dealMoney(x.value_cents)}`;
  return _relGrupo('Resultado por responsável',
    'A barra mostra o valor ganho no período. Abertos valem hoje, em qualquer data.',
    d.people,_relQuem,p=>p.won.value_cents,
    p=>`ganhos ${n(p.won)} · perdidos ${n(p.lost)} · abertos ${n(p.open)} · taxa de ganho ${_relPct(p.win_rate)} · ${_relQtd(p.completed,'atividade concluída','atividades concluídas')}`,
    ['Responsável','Abertos','Valor aberto','Ganhos','Valor ganho','Perdidos','Taxa de ganho','Atividades'],
    p=>[p.open.count,dealMoney(p.open.value_cents),p.won.count,dealMoney(p.won.value_cents),p.lost.count,_relPct(p.win_rate),p.completed],'');
}

function _relDesenhoOrcamentos(d){
  if(!d.total.count)return _relVazio('Nenhum orçamento criado neste período.');
  const nome=s=>REL_SITUACOES[s.status]||s.status;
  return _relTopo([['Orçamentos',_relNum(d.total.count),dealMoney(d.total.value_cents)],
      ['Taxa de aprovação',_relPct(d.approval_rate),'aprovados sobre respondidos']])
    +`<div class="rel-grade">${_relGrupo('Orçamentos por situação','Criados no período. A barra mostra a quantidade.',
      d.statuses,nome,s=>s.count,s=>`${_relNum(s.count)} · ${dealMoney(s.value_cents)}`,
      ['Situação','Quantidade','Valor'],s=>[s.count,dealMoney(s.value_cents)],'')}
    ${_relGrupo('Produtos mais vendidos','Só orçamentos aprovados. A barra mostra o valor.',d.products,p=>p.name,
      p=>p.value_cents,p=>`${_relNum(p.quantity,3)} · ${dealMoney(p.value_cents)}`,
      ['Produto','Quantidade','Valor'],p=>[_relNum(p.quantity,3),dealMoney(p.value_cents)],
      'Nenhum orçamento aprovado neste período.')}</div>`;
}

/* ══════ EXPORTAR ══════ */
async function relExportar(botao){
  botao.disabled=true;
  dealNotice('');
  try{
    const aba=_relFiltro.aba;
    const resp=await authFetch(`/api/reports/${aba}.csv?`+_relQuery());
    if(!resp.ok){
      const j=await resp.json().catch(()=>null);
      throw new Error(typeof j?.detail==='string'?j.detail:'Não foi possível exportar. Tente de novo.');
    }
    const url=URL.createObjectURL(await resp.blob());
    const a=document.createElement('a');
    const d=_relDatas();
    a.href=url;
    a.download=`${REL_ABAS[aba][1]}_${d.start}_${d.end}.csv`;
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
