/* Meu trabalho: primeira aba de Atividades (#followups). O dia em ordem, a fila de contato
   e a mudança do funil antigo para Negócios.
   Usa de activities.js: abas, linhas e ações; de deals.js: funnelApi, dealDialog, dealNotice,
   dealMoney e openDealForm; de app.js: os cartões da fila (agItemHtml e as ações dele),
   o lote de primeiro contato e a base de clientes. */

let _mwDia='';        // vazio = hoje, pelo relógio do servidor
let _mwPlano=null;    // lote e clientes ficam montados: guardam o que a pessoa digitou

/* ══════ CARGA ══════ */
async function loadMyWork(silencioso=false){
  let main=document.getElementById('mw-main');
  if(silencioso&&!main)return;
  const carga=++_atvCarga;
  if(!silencioso){
    dealNotice('');
    document.getElementById('followups-body').innerHTML=`${_atvAbas()}<div class="ag-cols mw"><div class="ag-main" id="mw-main">${_atvSkeleton}</div></div>`;
    main=document.getElementById('mw-main');
    main.after(_mwPlanejar());
  }
  _agCarregarDisponiveis();
  try{
    const [d]=await Promise.all([funnelApi('/api/my-work'+(_mwDia?'?day='+encodeURIComponent(_mwDia):'')),loadChoices(true)]);
    if(carga===_atvCarga)renderMyWork(d);
  }catch(e){
    if(carga!==_atvCarga||e.message==='not_authenticated')return;
    if(silencioso)dealFail(e);
    else main.innerHTML=_dealErro(e.message,'loadMyWork()');
  }
}

function mwDia(v){_mwDia=v;loadMyWork(true);}

function _mwPlanejar(){
  if(!_mwPlano){
    _mwPlano=document.createElement('aside');
    _mwPlano.className='ag-aside';
    _mwPlano.setAttribute('aria-label','Planejar contatos');
    _mwPlano.innerHTML=_agLoteCardHtml()+_agClientesCardHtml();
    _mwPlano.querySelector('#agl-dia').value=_isoDia(_proxDiaUtil());
  }
  return _mwPlano;
}

/* ══════ TELA ══════ */
function _mwSecao(id,titulo,total,conteudo,{alerta=false,extra='',mostrados=total,mais=''}={}){
  if(!total)return '';
  return `<section class="ag-sec" id="mw-${id}" tabindex="-1" aria-labelledby="mw-t-${id}">
    <div class="ag-sec-head"><h2 id="mw-t-${id}">${titulo}</h2><span class="fu-tag${alerta?' late':''}">${total}</span>${extra}</div>
    ${conteudo}
    ${mostrados<total?`<p class="deal-muted">Mostrando ${mostrados} de ${total}. ${mais}</p>`:''}</section>`;
}

const _mwLista=linhas=>`<div class="panel"><ul class="deal-events atv-lista">${linhas.join('')}</ul></div>`;

function _mwReuniao(r){
  const tel=_telHref(r.phone);
  return `<li><div class="atv-info"><strong>${esc(r.name)}</strong> <span>${esc(r.title)}</span>
      <div><time datetime="${esc(r.starts_at)}" class="${new Date(r.ends_at)<new Date()?'atraso':''}">${dealWhen(r.starts_at)}</time></div>
      ${r.note?`<p>${esc(r.note)}</p>`:''}
      <div class="atv-contato"><a class="btn-link" href="mailto:${esc(encodeURIComponent(r.email))}">E-mail</a>${tel?`<a class="btn-link" href="${esc(tel)}">Ligar</a>`:''}
        ${r.contact_id?`<a class="btn-link" href="#contato-${Number(r.contact_id)}">Abrir pessoa</a>`:''}</div></div>
    <div class="deal-row-act">${r.activity_id?`<button type="button" class="btn-outline" onclick="atvConcluir(${Number(r.activity_id)},true)">Concluir</button>
      <button type="button" class="btn-outline" onclick="downloadIcs(${Number(r.activity_id)})">Convite .ics</button>`:''}
      <a class="btn-outline" href="#agendamento">Ver ou cancelar</a></div></li>`;
}

function _mwParado(n){
  const id=Number(n.id);
  return `<li><div class="atv-info"><a class="btn-link" href="#negocio-${id}">${esc(n.title)}</a>
      <div>${n.lead?`${esc(n.lead.name||'Empresa')}, `:''}${dealMoney(n.value_cents)}</div>
      <span class="deal-flag atraso">Há ${n.days} ${n.days===1?'dia':'dias'} em ${esc(n.stage)}</span></div>
    <div class="deal-row-act"><button type="button" class="btn-outline" data-titulo="${esc(n.title)}" onclick="openNewActivity({deal:{id:${id},title:this.dataset.titulo}})">Marcar próximo passo</button></div></li>`;
}

/* Reunião de qualificação e proposta: o cartão da fila mandava abrir a ficha. */
function _mwContato(it,atrasado){
  const aid=Number(it.activity.id),cartao=agItemHtml(it,atrasado);
  if(!['reuniao_qualificacao','proposta'].includes(it.activity.step)||!it.acoes.length)return cartao;
  return `<div class="mw-cartao">${cartao}<div class="mw-acoes" role="group" aria-label="Registrar resultado de ${esc(it.lead.company_name||it.lead.domain||'')}">
    ${it.acoes.map((a,i)=>`<button type="button" class="btn-outline" onclick="mwCadencia(${aid},${i})">${esc(a.label)}</button>`).join('')}</div></div>`;
}

function renderMyWork(d){
  const r=d.summary,contatos=r.contacts_overdue+r.contacts_today,hoje=d.is_today?'Hoje':'Neste dia';
  _agDia=d.day;
  _agItens=Object.fromEntries([...d.contacts.overdue,...d.contacts.today].map(it=>[it.activity.id,it]));
  _atvItens=[...d.overdue,...d.today];

  const tiers=Object.keys(r.by_tier).sort().map(k=>{
    const m=TIER_META[k];
    return `<span class="ag-tier-n"><span class="tier-badge ${m?m.cls:'none'}">${m?m.lbl:'Sem tier'}</span><b>${Number(r.by_tier[k])}</b></span>`;
  }).join('');
  const verTodas=periodo=>`<button type="button" class="btn-link" onclick="mwVerNaLista('${periodo}')">Ver todas na Lista</button>`;
  const partes=[
    ['atrasadas','Atrasadas',r.overdue,_mwLista(d.overdue.map(_atvLinha)),{alerta:true,mostrados:d.overdue.length,mais:verTodas('late')}],
    ['hoje',hoje,r.today,_mwLista(d.today.map(_atvLinha)),{mostrados:d.today.length,mais:d.is_today?verTodas('today'):''}],
    ['reunioes','Reuniões marcadas pelo link',r.meetings,_mwLista(d.meetings.map(_mwReuniao)),{mostrados:d.meetings.length,extra:'<span class="deal-muted">próximos 7 dias</span>'}],
    ['contatos','Quem contatar',contatos,d.contacts.overdue.map(i=>_mwContato(i,true)).join('')+d.contacts.today.map(i=>_mwContato(i,false)).join(''),
      {alerta:r.contacts_overdue>0,extra:`<span class="ag-tier-row">${tiers}</span>`,mostrados:d.contacts.overdue.length+d.contacts.today.length,mais:'Registre estes para ver os próximos.'}],
    ['parados','Negócios parados',r.stalled,_mwLista(d.stalled_deals.map(_mwParado)),{mostrados:d.stalled_deals.length,mais:'<a class="btn-link" href="#negocios">Abrir Negócios</a>'}],
  ].filter(p=>p[2]);

  const foco=document.activeElement?.id;
  document.getElementById('mw-main').innerHTML=`
    <div class="deal-bar mw-barra"><label>Dia<input type="date" id="mw-dia" value="${esc(d.day)}" onchange="mwDia(this.value)"></label>
      ${d.is_today?'':'<button type="button" class="btn-outline" onclick="mwDia(\'\')">Voltar para hoje</button>'}
      ${partes.length>1?`<div class="mw-atalhos" role="group" aria-label="Ir para">${partes.map(([id,t,n])=>
        `<button type="button" class="btn-link" onclick="mwIr('${id}')">${t} (${n})</button>`).join('')}</div>`:''}</div>
    ${d.leads_to_move?`<div class="mw-aviso"><p>${d.leads_to_move===1?'1 empresa ainda está':`${d.leads_to_move} empresas ainda estão`} no funil antigo, como oportunidade, ganho ou perdido.</p>
      <button type="button" class="btn-outline" onclick="openLeadsToDeals()">Levar para Negócios</button></div>`:''}
    ${r.overdue+r.today+contatos?'':`<div class="panel"><div class="muted-box">${d.is_today?'Nada para fazer hoje.':'Nada para este dia.'}
      <div class="ag-empty-acts"><button type="button" class="empty-cta" onclick="openNewActivity()">Nova atividade</button>
      <button type="button" class="empty-cta ghost" onclick="document.getElementById('agl-total').focus()">Agendar 1º contato</button></div></div></div>`}
    ${partes.map(p=>_mwSecao(...p)).join('')}`;
  if(foco==='mw-dia')document.getElementById('mw-dia').focus();
}

function mwIr(id){
  const s=document.getElementById('mw-'+id);
  s.scrollIntoView({block:'start'});
  s.focus({preventScroll:true});
}

function mwVerNaLista(periodo){
  _atvFiltro={status:'open',type:'',period:periodo,q:'',page:1};
  setAtvVisao('lista');
}

/* ══════ CADÊNCIA ══════ */
function mwCadencia(aid,i){
  const it=_agItens[aid],a=it?.acoes[i];
  if(!a)return;
  const lead={id:it.lead.id,name:it.lead.company_name||it.lead.domain||'Empresa'};
  dealDialog({
    titulo:a.label,acao:'Registrar',perigo:a.estilo==='danger',
    campos:`<p>Empresa: <strong>${esc(lead.name)}</strong></p>
      <label>Anotação (opcional)<textarea name="notas" rows="3" maxlength="500" autofocus></textarea></label>`,
    enviar:async form=>{
      const notas=form.elements.notas.value.trim();
      const r=await funnelApi(`/api/leads/${Number(lead.id)}/cadencia`,'POST',{resultado:a.resultado,...(notas?{notas}:{})});
      loadTodayFollowupsCount();
      await loadMyWork(true);
      dealNotice(r.message);
      // A janela atual fecha primeiro; a próxima usa o mesmo <dialog>.
      setTimeout(()=>offerLeadDeal(lead,r.deal));
    },
  });
}

/* ══════ DA PROSPECÇÃO PARA NEGÓCIOS ══════ */
/* Chamar quando a empresa passa da reunião. `deal` é o que a cadência devolve;
   sem ele, oferece direto (o cadastro avisa se já houver negócio aberto). */
function offerLeadDeal(lead,deal={offer:true}){
  if(deal?.open_id){
    dealDialog({
      titulo:'Atualizar o negócio?',acao:'Abrir negócio',
      campos:`<p><strong>${esc(lead.name)}</strong> já tem um negócio aberto. A venda anda por lá.</p>`,
      enviar:async()=>nav('negocio-'+Number(deal.open_id)),
    });
  }else if(deal?.offer){
    openDealForm({lead});
    const dlg=document.getElementById('deal-dialog');
    dlg.querySelector('h2').insertAdjacentHTML('afterend','<p>A prospecção termina aqui. Crie o negócio para acompanhar a venda.</p>');
    dlg.querySelector('[data-cancelar]').textContent='Agora não';
  }
}

const MW_ESTAGIOS={oportunidade:['oportunidade','oportunidades','em andamento'],ganho:['ganho','ganhos','já fechado'],perdido:['perdido','perdidos','já encerrado']};

async function openLeadsToDeals(){
  let p,funis;
  try{
    [p,funis]=await Promise.all([funnelApi('/api/my-work/leads-to-deals','POST',{preview:true}),funnelApi('/api/pipelines')]);
  }catch(e){dealFail(e);return;}
  if(!p.total){dealNotice('Nenhuma empresa para levar.');return;}
  const grupos=Object.entries(MW_ESTAGIOS).filter(([s])=>p.counts[s]);
  const fora=[p.with_deal?`${p.with_deal} já ${p.with_deal===1?'tem':'têm'} negócio`:'',p.others?`${p.others} ${p.others===1?'é':'são'} de outra pessoa da equipe`:''].filter(Boolean);
  dealDialog({
    titulo:'Levar empresas para Negócios',acao:'Criar negócios',
    campos:`<p>Cada empresa marcada ganha um negócio. A empresa e o histórico dela não mudam.</p>
      <fieldset class="mw-grupos"><legend>Quais levar</legend>${grupos.map(([s,[um,varios,nota]])=>`<label class="deal-check"><input type="checkbox" name="include" value="${s}" checked
        ${s==='perdido'?'onchange="document.getElementById(\'mw-motivo\').hidden=!this.checked"':''}><span>${p.counts[s]} ${p.counts[s]===1?um:varios} <small>${nota}</small></span></label>`).join('')}</fieldset>
      <label>Funil e etapa<select name="stage" required><option value="">Escolha…</option>${funis.map(f=>`<optgroup label="${esc(f.name)}">${f.stages.map(s=>
        `<option value="${Number(s.id)}">${esc(s.name)}</option>`).join('')}</optgroup>`).join('')}</select></label>
      ${p.counts.perdido?`<div id="mw-motivo">${catalogField('lost_reason',{name:'reason',label:'Motivo dos perdidos',maximo:300,placeholder:'Escolha ou escreva'})}</div>`:''}
      ${p.counts.ganho||p.counts.perdido?'<p class="deal-muted">Ganhos e perdidos entram com a data da última atividade da empresa e valor zero.</p>':''}
      ${fora.length?`<p class="deal-muted">Ficam de fora: ${fora.join(' e ')}.</p>`:''}`,
    enviar:async form=>{
      const include=[...form.querySelectorAll('[name=include]:checked')].map(c=>c.value);
      const stage_id=Number(form.elements.stage.value),lost_reason=form.elements.reason?.value.trim()||null;
      if(!include.length)throw new Error('Marque ao menos um grupo.');
      if(!stage_id)throw _campoInvalido('stage','Escolha o funil e a etapa.');
      if(include.includes('perdido')&&!lost_reason)throw _campoInvalido('reason','Informe o motivo.');
      let feitos=0,r;
      do{
        r=await funnelApi('/api/my-work/leads-to-deals','POST',{preview:false,stage_id,include,lost_reason});
        feitos+=r.done;
      }while(r.done&&r.remaining);
      await loadMyWork(true);
      dealNotice(feitos===1?'1 negócio criado.':`${feitos} negócios criados.`);
    },
  });
}
