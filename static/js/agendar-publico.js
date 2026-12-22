/* Página pública de agendamento e de cancelamento. Sem app.js: nada de innerHTML. */
(()=>{
const FUSO='America/Sao_Paulo';
const $=id=>document.getElementById(id);
const fmt=(opcoes,fuso)=>new Intl.DateTimeFormat('pt-BR',{...opcoes,...(fuso?{timeZone:fuso}:{})});
const HORA={hour:'2-digit',minute:'2-digit'};
const CHEIA={day:'2-digit',month:'2-digit',year:'numeric',...HORA};
const hora=d=>fmt(HORA,FUSO).format(d);
const diaDe=d=>fmt({weekday:'long',day:'2-digit',month:'long'},FUSO).format(d);
const chave=d=>fmt({year:'numeric',month:'2-digit',day:'2-digit'},FUSO).format(d);
const outroFuso=d=>fmt(CHEIA).format(d)!==fmt(CHEIA,FUSO).format(d);
/* Só quando o relógio de quem visita marca outra hora. */
const local=d=>outroFuso(d)?` (${fmt(chave(d)===fmt({year:'numeric',month:'2-digit',day:'2-digit'}).format(d)?HORA:CHEIA).format(d)} no seu horário)`:'';

async function chamar(url,corpo){
  let resp;
  try{
    resp=await fetch(url,corpo?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(corpo)}:{});
  }catch(_){throw new Error('Sem conexão. Tente de novo.');}
  const j=await resp.json().catch(()=>null);
  if(resp.ok&&j)return j;
  const campo=Array.isArray(j?.detail)?j.detail[0]?.loc?.[1]:null;
  const erro=new Error(resp.status===429?'Muitas tentativas. Espere um pouco.'
    :campo?({name:'Informe o seu nome.',email:'Confira o e-mail.',phone:'Confira o telefone, com DDD.',note:'A observação está longa demais.'}[campo]||'Confira os dados.')
    :typeof j?.detail==='string'?j.detail:'Não foi possível concluir. Tente de novo.');
  erro.status=resp.status;erro.campo=campo;
  throw erro;
}

/* ══════ RESERVA ══════ */
function reserva(cartao){
  const slug=encodeURIComponent(cartao.dataset.slug),form=$('ag-form'),estado=$('ag-estado');
  const tentar=$('ag-tentar'),erro=$('ag-erro'),botao=form.querySelector('[type=submit]');
  let dias=new Map();
  const falha=(txt,campo)=>{
    erro.textContent=txt;erro.hidden=!txt;
    form.querySelectorAll('[aria-invalid]').forEach(c=>c.removeAttribute('aria-invalid'));
    const alvo=campo&&form.elements[campo];
    if(alvo){alvo.setAttribute('aria-invalid','true');alvo.focus();}
  };

  function horas(){
    const caixa=$('ag-horas');
    caixa.replaceChildren(...(dias.get(form.elements.dia.value)||[]).map(d=>{
      const rotulo=document.createElement('label'),radio=document.createElement('input');
      radio.type='radio';radio.name='inicio';radio.value=d.toISOString();
      rotulo.className='ag-hora';
      rotulo.append(radio,hora(d)+local(d));
      return rotulo;
    }));
  }

  async function carregar(){
    estado.textContent='Carregando horários…';estado.hidden=false;estado.className='';
    tentar.hidden=true;
    try{
      const {slots}=await chamar(`/api/public/agendar/${slug}/horarios`);
      dias=new Map();
      for(const d of slots.map(s=>new Date(s))){
        const k=chave(d);
        if(!dias.has(k))dias.set(k,[]);
        dias.get(k).push(d);
      }
      if(!dias.size){form.hidden=true;estado.textContent='Não há horários livres no momento.';return;}
      const sel=form.elements.dia,antes=sel.value;
      sel.replaceChildren(...[...dias].map(([k,l])=>new Option(diaDe(l[0]),k)));
      if(dias.has(antes))sel.value=antes;
      horas();
      estado.hidden=true;form.hidden=false;
    }catch(e){
      form.hidden=true;estado.textContent=e.message;estado.className='pub-erro';tentar.hidden=e.status===404;
    }
  }

  form.elements.dia.onchange=horas;
  tentar.onclick=carregar;
  form.onsubmit=async ev=>{
    ev.preventDefault();
    if(botao.disabled)return;
    falha('');
    const e=form.elements,inicio=form.querySelector('[name=inicio]:checked');
    if(!inicio){falha('Escolha um horário.');form.querySelector('[name=inicio]')?.focus();return;}
    if(!e.name.value.trim())return falha('Informe o seu nome.','name');
    if(!e.email.value.trim()||!e.email.validity.valid)return falha('Confira o e-mail.','email');
    botao.disabled=true;botao.textContent='Marcando…';
    try{
      const r=await chamar(`/api/public/agendar/${slug}`,{starts_at:inicio.value,name:e.name.value,
        email:e.email.value,phone:e.phone.value,note:e.note.value,website:e.website.value});
      const d=new Date(r.starts_at);
      $('ag-quando').textContent=`${diaDe(d)}, ${hora(d)} (horário de Brasília)${local(d)}.`;
      $('ag-email').hidden=!r.email_sent;
      $('ag-links').hidden=!r.cancel_url;
      if(r.cancel_url){$('ag-cancelar').href=r.cancel_url;$('ag-ics').href=r.cancel_url+'/convite.ics';}
      form.hidden=true;$('ag-fuso').hidden=true;
      $('ag-feito').hidden=false;$('ag-feito').focus();
    }catch(x){
      if(x.status===409){await carregar();}
      falha(x.message,x.campo);
    }finally{botao.disabled=false;botao.textContent='Marcar reunião';}
  };

  if(outroFuso(new Date()))$('ag-fuso').textContent='Horários de Brasília. Entre parênteses, o seu horário.';
  carregar();
}

/* ══════ CANCELAMENTO ══════ */
function cancelamento(cartao){
  const marca=$('ag-local'),botao=$('ag-cancelar'),erro=$('ag-erro');
  marca.textContent=local(new Date(marca.dataset.inicio));
  if(!botao)return;
  botao.onclick=async()=>{
    botao.disabled=true;botao.textContent='Cancelando…';erro.hidden=true;
    try{
      await chamar(`/api/public/agendamentos/${encodeURIComponent(cartao.dataset.token)}/cancelar`,{});
      $('ag-acoes').hidden=true;
      $('ag-cancelada').hidden=false;$('ag-cancelada').focus();
    }catch(e){
      erro.textContent=e.message;erro.hidden=false;
      botao.disabled=false;botao.textContent='Cancelar reunião';
    }
  };
}

if($('ag'))reserva($('ag'));
if($('ag-cancela'))cancelamento($('ag-cancela'));
})();
