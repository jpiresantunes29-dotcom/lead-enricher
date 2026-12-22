/* Link de agendamento (#agendamento).
   Usa de app.js: esc; de deals.js: funnelApi, dealDialog, dealNotice, dealFail,
   _campoInvalido e _dealErro. */

const AG_DIAS=['Segunda','Terça','Quarta','Quinta','Sexta','Sábado','Domingo'];
let _agPaginas=[];
let _agMax=10;
let _agReservas=[];
/* Cada carga recebe um número: resposta atrasada é descartada. */
let _agCarga=0;

const agendaApi=(path,method,body)=>funnelApi('/api/booking'+path,method,body);
const _agLink=slug=>`${location.origin}/agendar/${slug}`;
const _agQuando=s=>new Intl.DateTimeFormat('pt-BR',{weekday:'short',day:'2-digit',month:'2-digit',
  year:'numeric',hour:'2-digit',minute:'2-digit',timeZone:'America/Sao_Paulo'}).format(new Date(s));
const _agSlug=t=>t.normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase()
  .replace(/[^a-z0-9]+/g,'-').replace(/^-+|-+$/g,'').slice(0,60);

/* ══════ LISTA ══════ */
async function loadBooking(el,silencioso=false){
  const body=el||document.getElementById('agendamento-body');
  if(!body)return;
  const carga=++_agCarga;
  if(!silencioso){
    dealNotice('');
    body.innerHTML='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando agendamento…</p>';
  }
  try{
    const [paginas,reservas]=await Promise.all([agendaApi('/pages'),agendaApi('/reservations')]);
    if(carga!==_agCarga)return;
    _agPaginas=paginas.pages;_agMax=paginas.max;_agReservas=reservas.reservations;
    renderBooking(body);
  }catch(e){
    if(carga!==_agCarga||e.message==='not_authenticated')return;
    body.innerHTML=_dealErro(e.message,'loadBooking()');
  }
}

function _agPagina(p){
  const sem=!Object.keys(p.availability).length;
  return `<li class="panel ag-item">
    <div class="ag-info">
      <h3>${esc(p.title)} <span class="deal-flag ${p.active?'ok':''}">${p.active?'Ligada':'Desligada'}</span></h3>
      <p class="deal-muted">${Number(p.duration_min)} minutos · /agendar/${esc(p.slug)}</p>
      ${sem?'<p class="deal-muted">Sem horários: ninguém consegue marcar. Edite e escolha os dias.</p>':''}
    </div>
    <div class="deal-row-act">
      <button type="button" class="btn-outline" aria-label="Copiar o link de ${esc(p.title)}" onclick="agCopiar(${Number(p.id)})">Copiar link</button>
      <button type="button" class="btn-outline" aria-label="${p.active?'Desligar':'Ligar'} ${esc(p.title)}" onclick="agLigar(${Number(p.id)},this)">${p.active?'Desligar':'Ligar'}</button>
      <button type="button" class="btn-link" aria-label="Editar ${esc(p.title)}" onclick="agFormulario(${Number(p.id)})">Editar</button>
      <button type="button" class="btn-link deal-danger" aria-label="Excluir ${esc(p.title)}" onclick="agExcluir(${Number(p.id)})">Excluir</button>
    </div></li>`;
}

function _agReserva(r){
  return `<li class="panel ag-item">
    <div class="ag-info">
      <h3><time datetime="${esc(r.starts_at)}">${esc(_agQuando(r.starts_at))}</time></h3>
      <p>${r.contact_id?`<a class="btn-link" href="#contato-${Number(r.contact_id)}">${esc(r.name)}</a>`:esc(r.name)} · ${esc(r.email)}${r.phone?` · ${esc(r.phone)}`:''}</p>
      <p class="deal-muted">${esc(r.page)}</p>
      ${r.note?`<p>${esc(r.note)}</p>`:''}
    </div>
    <div class="deal-row-act"><button type="button" class="btn-link deal-danger" aria-label="Cancelar a reunião com ${esc(r.name)}" onclick="agCancelar(${Number(r.id)})">Cancelar</button></div></li>`;
}

function renderBooking(body){
  const nova=_agPaginas.length<_agMax?'<button type="button" class="btn-primary" onclick="agFormulario()">Nova página</button>':'';
  body.innerHTML=`<div class="ag-tela">
    <section aria-labelledby="ag-t1"><div class="ag-topo"><h2 id="ag-t1">Minhas páginas</h2>${nova}</div>
      ${_agPaginas.length?`<ul class="ag-lista">${_agPaginas.map(_agPagina).join('')}</ul>`
        :'<div class="panel"><div class="muted-box">Crie uma página, escolha os seus horários e envie o link ao cliente.</div></div>'}</section>
    <section aria-labelledby="ag-t2"><div class="ag-topo"><h2 id="ag-t2">Próximas reuniões marcadas</h2></div>
      ${_agReservas.length?`<ul class="ag-lista">${_agReservas.map(_agReserva).join('')}</ul>`
        :'<div class="panel"><div class="muted-box">Nenhuma reunião marcada pelo link.</div></div>'}
      <p class="deal-muted">Horário de Brasília.</p></section></div>`;
}

/* ══════ AÇÕES ══════ */
async function agCopiar(id){
  const p=_agPaginas.find(x=>x.id===id),link=_agLink(p.slug);
  try{await navigator.clipboard.writeText(link);dealNotice(p.active?'Link copiado.':'Link copiado. A página está desligada.');}
  catch(_){dealNotice('Copie o link: '+link);}
}

async function agLigar(id,botao){
  const p=_agPaginas.find(x=>x.id===id);
  botao.disabled=true;
  try{
    await agendaApi('/pages/'+id,'PATCH',{active:!p.active});
    await loadBooking(null,true);
    dealNotice(p.active?'Página desligada.':'Página ligada.');
  }catch(e){botao.disabled=false;dealFail(e);}
}

function agExcluir(id){
  const p=_agPaginas.find(x=>x.id===id);
  dealDialog({
    titulo:'Excluir esta página?',acao:'Excluir',perigo:true,
    campos:`<p>O link de “${esc(p.title)}” para de funcionar. Não dá para desfazer.</p>`,
    enviar:async()=>{await agendaApi('/pages/'+id,'DELETE');await loadBooking(null,true);dealNotice('Página excluída.');},
  });
}

function agCancelar(id){
  const r=_agReservas.find(x=>x.id===id);
  dealDialog({
    titulo:'Cancelar esta reunião?',acao:'Cancelar reunião',perigo:true,
    campos:`<p>${esc(r.name)}, ${esc(_agQuando(r.starts_at))}. O horário volta a ficar livre.</p>`,
    enviar:async()=>{
      const resposta=await agendaApi(`/reservations/${id}/cancel`,'POST');
      await loadBooking(null,true);
      dealNotice(resposta.email_sent?'Reunião cancelada. A pessoa recebeu um e-mail.':'Reunião cancelada. Avise a pessoa.');
    },
  });
}

/* ══════ FORMULÁRIO ══════ */
function _agPeriodo(dia,inicio='09:00',fim='18:00'){
  return `<div class="ag-periodo" data-periodo>
    <label>Das<input type="time" data-inicio value="${esc(inicio)}" aria-label="${AG_DIAS[dia]}: início"></label>
    <label>Às<input type="time" data-fim value="${esc(fim==='24:00'?'00:00':fim)}" aria-label="${AG_DIAS[dia]}: fim"></label>
    <button type="button" class="btn-link" aria-label="Remover período de ${AG_DIAS[dia]}" onclick="agRemover(this)">Remover</button></div>`;
}
function agAdicionar(botao,dia){
  const caixa=botao.parentElement;
  if(caixa.querySelectorAll('[data-periodo]').length>=6)return;
  botao.insertAdjacentHTML('beforebegin',_agPeriodo(dia));
  botao.previousElementSibling.querySelector('input').focus();
}
function agRemover(botao){
  const caixa=botao.closest('fieldset');
  botao.closest('[data-periodo]').remove();
  caixa.querySelector('[data-adicionar]').focus();
}

function _agDisponibilidade(form){
  const semana={};
  form.querySelectorAll('[data-dia]').forEach(caixa=>{
    const periodos=[...caixa.querySelectorAll('[data-periodo]')].map(l=>{
      const inicio=l.querySelector('[data-inicio]').value,fim=l.querySelector('[data-fim]').value;
      const nome=AG_DIAS[caixa.dataset.dia];
      if(!inicio||!fim)throw _campoInvalido('availability',`${nome}: preencha o início e o fim.`);
      const ate=fim==='00:00'?'24:00':fim;
      if(ate<=inicio)throw _campoInvalido('availability',`${nome}: o fim precisa ser depois do início.`);
      return [inicio,ate];
    });
    if(periodos.length)semana[caixa.dataset.dia]=periodos;
  });
  return semana;
}

function agFormulario(id){
  const p=id?_agPaginas.find(x=>x.id===id):null;
  const semana=p?p.availability:Object.fromEntries([0,1,2,3,4].map(d=>[d,[['09:00','12:00'],['14:00','18:00']]]));
  const numero=(nome,texto,valor,min,max)=>`<label>${texto}<input type="number" name="${nome}" min="${min}" max="${max}" step="1" required value="${Number(valor)}"></label>`;
  dealDialog({
    titulo:p?'Editar página':'Nova página',acao:p?'Salvar':'Criar',largo:true,
    campos:`<label>Título<input name="title" maxlength="120" required autofocus autocomplete="off" value="${esc(p?.title||'')}" placeholder="Ex.: Conversa de 30 minutos"></label>
      <label>Endereço do link (depois de /agendar/)<input name="slug" maxlength="60" required autocomplete="off" value="${esc(p?.slug||'')}" placeholder="seu-nome-30min"></label>
      <label>Descrição (opcional)<textarea name="description" rows="2" maxlength="500">${esc(p?.description||'')}</textarea></label>
      <div class="ag-numeros">
        ${numero('duration_min','Duração (minutos)',p?.duration_min??30,10,480)}
        ${numero('buffer_min','Intervalo entre reuniões (minutos)',p?.buffer_min??0,0,240)}
        ${numero('notice_hours','Antecedência mínima (horas)',p?.notice_hours??4,0,720)}
        ${numero('max_days','Até quantos dias à frente',p?.max_days??30,1,180)}
      </div>
      <p class="deal-muted">Horários de Brasília. Dia sem período fica indisponível.</p>
      ${AG_DIAS.map((nome,d)=>`<fieldset class="ag-dia" data-dia="${d}"><legend>${nome}</legend>
        ${(semana[d]||[]).map(([i,f])=>_agPeriodo(d,i,f)).join('')}
        <button type="button" class="btn-link" data-adicionar aria-label="Adicionar período em ${nome}" onclick="agAdicionar(this,${d})">Adicionar período</button></fieldset>`).join('')}
      <label class="deal-check"><input type="checkbox" name="active"${!p||p.active?' checked':''}>Página ligada (o link aceita marcações)</label>`,
    enviar:async form=>{
      const e=form.elements;
      if(!e.title.value.trim())throw _campoInvalido('title','Informe o título.');
      const slug=e.slug.value.trim().toLowerCase();
      if(!/^[a-z0-9]+(-[a-z0-9]+)*$/.test(slug)||slug.length<3)throw _campoInvalido('slug','No endereço, use ao menos 3 letras sem acento, números e hífens.');
      const corpo={title:e.title.value,slug,description:e.description.value,active:e.active.checked,
        availability:_agDisponibilidade(form)};
      for(const [nome,texto] of [['duration_min','A duração'],['buffer_min','O intervalo'],['notice_hours','A antecedência'],['max_days','O número de dias']]){
        const campo=e[nome];
        if(!campo.value||!campo.validity.valid)throw _campoInvalido(nome,`${texto} deve ficar entre ${campo.min} e ${campo.max}.`);
        corpo[nome]=Number(campo.value);
      }
      await agendaApi(p?'/pages/'+p.id:'/pages',p?'PATCH':'POST',corpo);
      await loadBooking(null,true);
      dealNotice(p?'Página salva.':'Página criada.');
    },
  });
  if(!p){
    const e=document.querySelector('#deal-dialog form').elements;
    let mexido=false;
    e.slug.addEventListener('input',()=>{mexido=true;});
    e.title.addEventListener('input',()=>{if(!mexido)e.slug.value=_agSlug(e.title.value);});
  }
}
