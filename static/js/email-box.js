/* Caixa de e-mail: contas (Configurações), escrever, histórico e descadastrados.
   Usa de app.js: esc e nav; de deals.js: funnelApi, dealDialog, dealWhen, _campoInvalido e
   _dealErro; de message-templates.js: messageTemplatePicker. */

const ebApi=(path,method,body)=>funnelApi('/api/email-box'+path,method,body);
const _ebEspera=texto=>`<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">${texto}</p>`;
const _ebChave=()=>Array.from(crypto.getRandomValues(new Uint8Array(20)),b=>b.toString(16).padStart(2,'0')).join('');

function _ebFalha(el,e,refazer){
  if(e.message==='not_authenticated')return;
  if(e.status===403){el.innerHTML=`<div class="panel"><div class="muted-box" role="alert">${esc(e.message)}</div></div>`;return;}
  el.innerHTML=_dealErro(e.message,'');
  const botao=el.querySelector('.empty-cta');
  botao.removeAttribute('onclick');
  botao.onclick=refazer;
}

function _ebAviso(raiz,texto,erro=false){
  const el=raiz.querySelector('.deal-notice');
  if(!el)return;
  el.textContent=texto;el.classList.toggle('erro',erro);el.hidden=!texto;
}

/* ══════ CONTAS ══════ */
function loadEmailAccounts(el){
  if(!el)return;
  el.innerHTML='<div class="eb"><p class="deal-notice" role="status" hidden></p><div data-eb-corpo></div></div>';
  return _ebContas(el);
}

async function _ebContas(el,silencioso=false){
  const corpo=el.querySelector('[data-eb-corpo]');
  if(!silencioso)corpo.innerHTML=_ebEspera('Carregando suas caixas…');
  let dados;
  try{dados=await ebApi('/accounts');}
  catch(e){if(corpo.isConnected)_ebFalha(corpo,e,()=>_ebContas(el));return;}
  if(!corpo.isConnected)return;
  const {accounts,ready,limits}=dados;
  corpo.innerHTML=`<div class="eb-topo"><p class="deal-muted">Só você usa a sua caixa. O sistema guarda apenas as conversas com pessoas já cadastradas. Limite de ${Number(limits.hour)} e-mails por hora e ${Number(limits.day)} por dia.</p>
      <button type="button" class="btn-primary" data-eb-nova${ready?'':' disabled'}>Conectar caixa</button></div>
    ${ready?'':'<p class="eb-alerta" role="alert">Falta uma configuração do sistema para guardar senhas com segurança. Avise o administrador.</p>'}
    ${accounts.length?`<ul class="eb-lista">${accounts.map(_ebContaHtml).join('')}</ul>`
      :'<div class="panel"><div class="muted-box">Nenhuma caixa conectada. Conecte a sua para escrever aos clientes e ver as respostas aqui.</div></div>'}`;
  corpo.querySelector('[data-eb-nova]').onclick=()=>_ebConectar(el,dados);
  corpo.querySelectorAll('[data-eb-acao]').forEach(b=>{
    const conta=accounts.find(c=>c.id===Number(b.dataset.id));
    b.onclick=()=>_ebAcao(el,dados,conta,b);
  });
}

function _ebContaHtml(c){
  const estado=c.active?'<span class="deal-flag ok">Conectada</span>':'<span class="deal-flag atraso">Precisa conectar de novo</span>';
  const acao=(nome,rotulo,classe='')=>`<button type="button" class="btn-link ${classe}" data-eb-acao="${nome}" data-id="${Number(c.id)}" aria-label="${rotulo}: ${esc(c.address)}">${rotulo}</button>`;
  return `<li class="panel eb-conta">
    <div class="eb-linha"><strong>${esc(c.address)}</strong>${estado}</div>
    <p class="deal-muted">${c.sender_name?`Assina como ${esc(c.sender_name)}. `:''}${c.imap_host?(c.last_sync_at?`Última leitura em ${dealWhen(c.last_sync_at)}.`:'As respostas ainda não foram lidas.'):'Esta caixa só envia: não busca respostas.'}</p>
    ${c.last_error?`<p class="eb-alerta">${esc(c.last_error)}</p>`:''}
    <div class="deal-row-act">${c.active?acao('ajustar','Nome e assinatura'):''}${c.active&&c.imap_host?acao('ler','Buscar respostas'):''}${acao('testar','Testar')}${acao('reconectar','Trocar senha ou servidor')}${acao('sair','Desconectar','deal-danger')}</div></li>`;
}

async function _ebAcao(el,dados,conta,botao){
  const acao=botao.dataset.ebAcao;
  if(acao==='reconectar')return _ebConectar(el,dados,conta);
  if(acao==='ajustar')return _ebAjustar(el,conta);
  if(acao==='sair')return _ebDesconectar(el,conta);
  const rotulo=botao.textContent;
  botao.disabled=true;botao.textContent=acao==='ler'?'Buscando…':'Testando…';
  _ebAviso(el,'');
  let texto,erro=false;
  try{
    const r=await ebApi(`/accounts/${conta.id}/${acao==='ler'?'sync':'test'}`,'POST');
    texto=acao==='ler'?_ebLidas(r):'A caixa está funcionando.';
  }catch(e){
    if(e.message==='not_authenticated')return;
    texto=e.message;erro=true;
  }
  if(!el.isConnected||!botao.isConnected)return;
  botao.disabled=false;botao.textContent=rotulo;
  await _ebContas(el,true);
  _ebAviso(el,texto,erro);
}

const _ebLidas=r=>r.skipped?'Esta caixa acabou de ser lida. Tente de novo em um minuto.'
  :(r.new?`${r.new} ${r.new===1?'mensagem nova':'mensagens novas'}.`:'Nenhuma mensagem nova.')+(r.more?' Ainda há e-mails para ler: busque de novo em um minuto.':'');

function _ebConectar(el,{providers},conta){
  const atual=conta?providers.find(p=>p.smtp_host===conta.smtp_host)||providers.find(p=>p.id==='custom'):providers[0];
  dealDialog({
    titulo:conta?'Conectar de novo':'Conectar caixa de e-mail',acao:'Testar e salvar',largo:true,
    campos:`<label>Serviço de e-mail<select name="provedor">${providers.map(p=>`<option value="${esc(p.id)}"${p===atual?' selected':''}>${esc(p.name)}</option>`).join('')}</select></label>
      <p class="eb-ajuda" data-eb-ajuda></p>
      <label>Seu e-mail<input name="address" type="email" maxlength="254" required autocomplete="off" ${conta?'readonly':'autofocus'} value="${esc(conta?.address||'')}"></label>
      <label>Senha de aplicativo<input name="password" type="password" maxlength="200" required autocomplete="new-password"></label>
      <p class="deal-muted">Fica guardada com criptografia e não aparece mais para ninguém, nem para você.</p>
      <label>Nome que aparece para quem recebe<input name="sender_name" maxlength="120" autocomplete="off" value="${esc(conta?.sender_name||'')}"></label>
      <label>Assinatura (opcional)<textarea name="signature" rows="3" maxlength="2000">${esc(conta?.signature||'')}</textarea></label>
      <details class="eb-servidor"><summary>Servidores</summary>
        <div class="eb-grade"><label>Servidor de envio (SMTP)<input name="smtp_host" maxlength="253" autocomplete="off" spellcheck="false"></label>
          <label>Porta de envio<select name="smtp_port"><option>465</option><option>587</option></select></label>
          <label>Servidor de leitura (IMAP)<input name="imap_host" maxlength="253" autocomplete="off" spellcheck="false" placeholder="Vazio: só enviar"></label>
          <label>Porta de leitura<select name="imap_port"><option>993</option></select></label></div>
        <label>Usuário, se for diferente do e-mail<input name="username" maxlength="254" autocomplete="off" spellcheck="false" value="${esc(conta&&conta.username!==conta.address?conta.username:'')}"></label>
      </details>`,
    enviar:async form=>{
      const e=form.elements,v=n=>e[n].value.trim();
      if(!v('address')||!e.address.validity.valid)throw _campoInvalido('address','Escreva um e-mail válido.');
      if(!v('password'))throw _campoInvalido('password','Escreva a senha de aplicativo.');
      if(!v('smtp_host'))throw _campoInvalido('smtp_host','Diga qual é o servidor de envio.');
      await ebApi('/accounts','POST',{address:v('address'),password:e.password.value,username:v('username')||null,
        sender_name:v('sender_name'),signature:e.signature.value,smtp_host:v('smtp_host'),smtp_port:Number(v('smtp_port')),
        imap_host:v('imap_host')||null});
      e.password.value='';
      await _ebContas(el,true);
      _ebAviso(el,'Caixa conectada. As próximas respostas dos clientes aparecem no histórico deles.');
    },
  });
  const form=document.querySelector('#deal-dialog form'),e=form.elements;
  const preencher=origem=>{
    const p=providers.find(x=>x.id===e.provedor.value),dados=origem||p;
    form.querySelector('[data-eb-ajuda]').textContent=p.help;
    e.smtp_host.value=dados.smtp_host||'';e.smtp_port.value=String(dados.smtp_port||465);e.imap_host.value=dados.imap_host||'';
    form.querySelector('.eb-servidor').open=p.id==='custom';
  };
  e.provedor.onchange=()=>preencher();
  preencher(conta);
}

function _ebAjustar(el,conta){
  dealDialog({
    titulo:'Nome e assinatura',acao:'Salvar',
    campos:`<label>Nome que aparece para quem recebe<input name="sender_name" maxlength="120" autofocus autocomplete="off" value="${esc(conta.sender_name||'')}"></label>
      <label>Assinatura<textarea name="signature" rows="5" maxlength="2000">${esc(conta.signature||'')}</textarea></label>
      <p class="deal-muted">A assinatura entra no fim de cada e-mail.</p>`,
    enviar:async form=>{
      await ebApi('/accounts/'+conta.id,'PATCH',{sender_name:form.elements.sender_name.value,signature:form.elements.signature.value});
      await _ebContas(el,true);
      _ebAviso(el,'Alterações salvas.');
    },
  });
}

function _ebDesconectar(el,conta){
  dealDialog({
    titulo:'Desconectar esta caixa?',acao:'Desconectar',perigo:true,
    campos:`<p class="eb-quebra">A senha de ${esc(conta.address)} é apagada e nada mais é enviado nem lido por ela. As conversas já guardadas ficam no histórico.</p>`,
    enviar:async()=>{
      await ebApi('/accounts/'+conta.id,'DELETE');
      await _ebContas(el,true);
      _ebAviso(el,'Caixa desconectada.');
    },
  });
}

/* ══════ ESCREVER ══════ */
/* Janela própria: a de escolher modelo abre por cima dela. */
function openEmailComposer({contactId=null,leadId=null,dealId=null,to='',replyTo=null}={}){
  const dlg=document.createElement('dialog');
  dlg.className='deal-dialog largo eb-janela';
  dlg.setAttribute('aria-label',replyTo?'Responder e-mail':'Escrever e-mail');
  dlg.innerHTML=`<h2>${replyTo?'Responder e-mail':'Escrever e-mail'}</h2><div data-eb-janela>${_ebEspera('Preparando o e-mail…')}</div>`;
  const area=dlg.querySelector('[data-eb-janela]');
  let chave=_ebChave(),usadaPara=null,dados=null,enviando=false,confirmar=false;

  const escrito=()=>{const f=area.querySelector('form');return !!f&&!!f.elements.body.value.trim();};
  const fechar=()=>dlg.close();
  const tentarFechar=()=>{
    if(enviando)return;
    if(!escrito()||confirmar){fechar();return;}
    confirmar=true;
    const aviso=area.querySelector('[data-eb-descartar]');
    aviso.hidden=false;
    aviso.querySelector('button').focus();
  };
  dlg.addEventListener('cancel',e=>{e.preventDefault();tentarFechar();});
  window.addEventListener('hashchange',fechar);
  dlg.addEventListener('close',()=>{window.removeEventListener('hashchange',fechar);dlg.remove();});
  document.body.append(dlg);
  dlg.showModal();

  const parametros=pessoa=>{
    const p=new URLSearchParams();
    if(replyTo)p.set('reply_to',replyTo);
    else if(pessoa)p.set('contact_id',pessoa);
    if(leadId)p.set('lead_id',leadId);
    if(dealId)p.set('deal_id',dealId);
    return p;
  };

  async function carregar(){
    area.innerHTML=_ebEspera('Preparando o e-mail…');
    try{
      dados=await ebApi('/compose?'+parametros(contactId));
      if(!dados.contact_id&&!to&&!replyTo){
        const primeira=dados.recipients.find(r=>r.email);
        if(primeira)dados=await ebApi('/compose?'+parametros(primeira.id));
      }
    }catch(e){
      if(e.message==='not_authenticated'){fechar();return;}
      if(!dlg.isConnected)return;
      area.innerHTML=`<p role="alert">${esc(e.message)}</p><div class="deal-actions"><button type="button" class="btn-primary" data-refazer>Tentar de novo</button><button type="button" class="btn-outline" data-fechar>Fechar</button></div>`;
      area.querySelector('[data-refazer]').onclick=carregar;
      area.querySelector('[data-fechar]').onclick=fechar;
      return;
    }
    if(dlg.isConnected)desenhar();
  }

  function desenhar(){
    const semEndereco=contactId&&!replyTo&&!dados.to;
    if(!dados.accounts.length||semEndereco){
      area.innerHTML=`<p>${semEndereco?'Esta pessoa ainda não tem e-mail. Preencha o e-mail na ficha dela antes de escrever.':'Você ainda não tem uma caixa de e-mail funcionando. Conecte a sua em Configurações.'}</p>
        <div class="deal-actions"><button type="button" class="btn-outline" data-fechar>Fechar</button></div>`;
      area.querySelector('[data-fechar]').onclick=fechar;
      return;
    }
    const outro=!replyTo&&!!to&&!contactId;
    area.innerHTML=`<form novalidate>
      ${dados.accounts.length>1?`<label>De<select name="account">${dados.accounts.map(c=>`<option value="${Number(c.id)}">${esc(c.address)}</option>`).join('')}</select></label>`
        :`<p class="deal-muted eb-quebra">De ${esc(dados.accounts[0].address)}</p>`}
      ${replyTo?`<p class="eb-quebra">Para <strong>${esc(dados.to||'')}</strong></p>`
        :`<label>Para<select name="pessoa">${dados.recipients.map(r=>`<option value="${Number(r.id)}"${r.email?'':' disabled'}${!outro&&r.id===dados.contact_id?' selected':''}>${esc(r.name)} (${esc(r.email||'sem e-mail')})</option>`).join('')}<option value=""${outro||!dados.recipients.some(r=>r.email)?' selected':''}>Outro e-mail…</option></select></label>
        <label data-eb-outro>E-mail de quem recebe<input name="to" type="email" maxlength="254" autocomplete="off" value="${esc(to)}"></label>`}
      <p class="eb-alerta" role="alert" data-eb-bloqueio hidden></p>
      ${dados.deal?`<p class="deal-muted eb-quebra">Fica no histórico do negócio ${esc(dados.deal)}.</p>`:dados.company?`<p class="deal-muted eb-quebra">Fica no histórico da empresa ${esc(dados.company)}.</p>`:''}
      <label>Assunto<input name="subject" maxlength="300" required autocomplete="off" value="${esc(dados.subject)}"></label>
      <div class="eb-linha"><span id="eb-rotulo">Mensagem</span><button type="button" class="btn-link" data-eb-modelo>Usar um modelo</button></div>
      <textarea name="body" rows="10" maxlength="10000" required aria-labelledby="eb-rotulo"></textarea>
      <details class="eb-previa"><summary>Ver como vai ficar</summary><p class="eb-assunto" data-eb-previa-assunto></p><p class="eb-texto" data-eb-previa></p></details>
      <label class="deal-check" data-eb-retorno><input type="checkbox" name="lembrar">Me lembrar de retornar em <input name="dias" type="number" min="1" max="180" value="3" aria-label="Dias até o retorno"> dias</label>
      <div class="deal-error" role="alert" hidden></div>
      <div class="eb-alerta" role="alert" data-eb-descartar hidden>O texto ainda não foi enviado. <button type="button" class="btn-link deal-danger" data-eb-sim>Descartar</button> <button type="button" class="btn-link" data-eb-nao>Continuar escrevendo</button></div>
      <div class="deal-actions"><button type="submit" class="btn-primary">Enviar</button><button type="button" class="btn-outline" data-fechar>Cancelar</button></div>
      <p class="deal-muted">Você ainda pode enviar ${Math.min(Number(dados.left.hour),Number(dados.left.day))} e-mails nesta hora.</p></form>`;
    const form=area.querySelector('form'),e=form.elements,erro=form.querySelector('.deal-error'),botao=form.querySelector('[type=submit]');
    const conta=()=>dados.accounts.find(c=>c.id===Number(e.account?.value))||dados.accounts[0];
    const pessoa=()=>replyTo?dados.contact_id:Number(e.pessoa.value)||null;

    const prever=()=>{
      form.querySelector('[data-eb-previa-assunto]').textContent=e.subject.value||'(sem assunto)';
      form.querySelector('[data-eb-previa]').textContent=[e.body.value.trim()||'(sem texto)',conta().signature,'--\nNão quer mais receber e-mails? Descadastre-se: (link)'].filter(Boolean).join('\n\n');
    };
    const situacao=()=>{
      const livre=!replyTo&&!pessoa(),aviso=form.querySelector('[data-eb-bloqueio]');
      const campo=form.querySelector('[data-eb-outro]');
      if(campo)campo.hidden=!livre;
      const motivo=livre?'':dados.blocked||'';
      aviso.textContent=motivo;aviso.hidden=!motivo;
      botao.disabled=!!motivo;
      form.querySelector('[data-eb-retorno]').hidden=!dados.can_follow_up;
    };
    let consulta=0;
    if(e.pessoa)e.pessoa.onchange=async()=>{
      const n=++consulta,id=pessoa();
      if(!id){situacao();e.to.focus();return;}
      botao.disabled=true;
      try{
        const novos=await ebApi('/compose?'+parametros(id));
        if(n!==consulta||!form.isConnected)return;
        dados={...novos,recipients:dados.recipients};
        situacao();
      }catch(ex){
        if(n!==consulta||!form.isConnected)return;
        botao.disabled=false;erro.textContent=ex.message;erro.hidden=false;
      }
    };
    form.oninput=()=>{confirmar=false;form.querySelector('[data-eb-descartar]').hidden=true;prever();};
    if(e.account)e.account.onchange=prever;
    form.querySelector('[data-fechar]').onclick=tentarFechar;
    form.querySelector('[data-eb-sim]').onclick=fechar;
    form.querySelector('[data-eb-nao]').onclick=()=>{confirmar=false;form.querySelector('[data-eb-descartar]').hidden=true;e.body.focus();};
    form.querySelector('[data-eb-modelo]').onclick=()=>messageTemplatePicker({canal:'email',contactId:pessoa(),dealId,
      aoEscolher:m=>{
        if(m.subject&&!replyTo)e.subject.value=m.subject;
        e.body.value=e.body.value.trim()?`${e.body.value.trimEnd()}\n\n${m.body}`.slice(0,10000):m.body;
        prever();e.body.focus();
      }});

    form.onsubmit=async ev=>{
      ev.preventDefault();
      if(enviando||botao.disabled)return;
      erro.hidden=true;
      form.querySelectorAll('[aria-invalid]').forEach(c=>c.removeAttribute('aria-invalid'));
      const falta=(campo,texto)=>{erro.textContent=texto;erro.hidden=false;if(campo){campo.setAttribute('aria-invalid','true');campo.focus();}};
      const livre=!replyTo&&!pessoa();
      if(livre&&(!e.to.value.trim()||!e.to.validity.valid))return falta(e.to,'Escreva um e-mail válido.');
      if(!e.subject.value.trim())return falta(e.subject,'Escreva o assunto.');
      if(!e.body.value.trim())return falta(e.body,'Escreva a mensagem.');
      const lembrar=dados.can_follow_up&&e.lembrar.checked;
      if(lembrar&&(!e.dias.value||!e.dias.validity.valid))return falta(e.dias,'Escolha de 1 a 180 dias.');
      // A chave evita mandar duas vezes à mesma pessoa. Outra pessoa é outro envio.
      const para=livre?e.to.value.trim().toLowerCase():pessoa();
      if(usadaPara!==null&&usadaPara!==para)chave=_ebChave();
      usadaPara=para;
      enviando=true;botao.disabled=true;botao.textContent='Enviando…';
      try{
        const enviada=await ebApi('/send','POST',{account_id:conta().id,key:chave,subject:e.subject.value,body:e.body.value,
          contact_id:replyTo||livre?null:pessoa(),to:livre?e.to.value.trim():null,reply_to:replyTo,
          lead_id:leadId,deal_id:dealId,follow_up_days:lembrar?Number(e.dias.value):null});
        fechar();
        document.dispatchEvent(new CustomEvent('email-enviado',{detail:enviada}));
      }catch(ex){
        if(ex.message==='not_authenticated'){fechar();return;}
        // 502: o servidor disse que não saiu, então a próxima tentativa é um envio novo.
        // Nos outros casos a chave continua, para não mandar duas vezes.
        if(ex.status===502)chave=_ebChave();
        botao.disabled=ex.status===504;
        falta(ex.campo?e[ex.campo]:null,ex.message);
      }finally{enviando=false;botao.textContent='Enviar';}
    };
    situacao();prever();
    (replyTo||pessoa()?(dados.subject?e.body:e.subject):e.to).focus();
  }

  carregar();
  return dlg;
}

/* ══════ HISTÓRICO ══════ */
const EB_ESTADO={sending:['Enviando',''],failed:['Não saiu','atraso'],uncertain:['Sem confirmação','alerta']};

function renderEmails(el,{contactId=null,leadId=null,dealId=null}={}){
  if(!el)return;
  const alvo={contactId,leadId,dealId};
  let pagina=1,carga=0,mensagens=[],dados=null;
  const vez=el._ebVez=(el._ebVez||0)+1;
  const valendo=()=>el.isConnected&&el._ebVez===vez;
  el.innerHTML='<div class="eb"><p class="deal-notice" role="status" hidden></p><div data-eb-corpo></div></div>';
  const raiz=el.firstElementChild,corpo=raiz.querySelector('[data-eb-corpo]');

  const enviado=()=>{
    if(!valendo()){document.removeEventListener('email-enviado',enviado);return;}
    pagina=1;
    carregar(true).then(()=>_ebAviso(raiz,'E-mail enviado.'));
  };
  document.addEventListener('email-enviado',enviado);

  async function carregar(silencioso=false){
    const n=++carga,p=new URLSearchParams({page:pagina});
    if(contactId)p.set('contact_id',contactId);
    if(leadId)p.set('lead_id',leadId);
    if(dealId)p.set('deal_id',dealId);
    if(!silencioso&&pagina===1)corpo.innerHTML=_ebEspera('Carregando e-mails…');
    let novos;
    try{novos=await ebApi('/messages?'+p);}
    catch(e){
      if(n===carga&&valendo())_ebFalha(corpo,e,()=>{pagina=1;carregar();});
      return;
    }
    if(n!==carga||!valendo())return;
    dados=novos;
    mensagens=pagina===1?novos.messages:[...mensagens,...novos.messages.filter(m=>!mensagens.some(x=>x.id===m.id))];
    desenhar();
  }

  function desenhar(){
    const abertas=new Set([...corpo.querySelectorAll('details[open]')].map(d=>Number(d.dataset.id)));
    corpo.innerHTML=`${dados.can_send?`<div class="eb-topo"><button type="button" class="btn-primary" data-eb-escrever>Escrever e-mail</button></div>`:''}
      ${mensagens.length?`<ul class="eb-lista">${mensagens.map(m=>_ebMensagemHtml(m,abertas.has(m.id),dados.can_send)).join('')}</ul>`
        :'<div class="muted-box">Nenhum e-mail por aqui ainda.</div>'}
      ${mensagens.length<dados.total?'<button type="button" class="btn-outline" data-eb-mais>Mostrar mais antigos</button>':''}`;
    corpo.querySelector('[data-eb-escrever]')?.addEventListener('click',()=>openEmailComposer(alvo));
    corpo.querySelector('[data-eb-mais]')?.addEventListener('click',()=>{pagina++;carregar(true);});
    corpo.querySelectorAll('[data-eb-responder]').forEach(b=>{b.onclick=()=>openEmailComposer({leadId,dealId,replyTo:Number(b.dataset.ebResponder)});});
    corpo.querySelectorAll('details[data-id]').forEach(d=>{d.ontoggle=()=>{
      const m=mensagens.find(x=>x.id===Number(d.dataset.id));
      if(!d.open||!m?.unread)return;
      m.unread=false;d.querySelector('[data-eb-nova]')?.remove();
      ebApi(`/messages/${m.id}/read`,'POST').catch(()=>{});
    };});
  }

  /* Ao abrir a tela, busca o que chegou sem segurar o que já está guardado. */
  async function buscarNovas(){
    let novas=0;
    for(const id of dados?.stale_accounts||[]){
      try{novas+=(await ebApi(`/accounts/${Number(id)}/sync`,'POST')).new;}catch(e){/* o problema aparece em Configurações */}
      if(!valendo())return;
    }
    if(novas){pagina=1;await carregar(true);}
  }

  return carregar().then(buscarNovas);
}

function _ebMensagemHtml(m,aberta,podeEnviar){
  const chegou=m.direction==='in',[rotulo,classe]=EB_ESTADO[m.status]||[];
  const quem=chegou?`De ${esc(m.contact?.name||m.from)}`:`Para ${esc(m.contact?.name||m.to)}`;
  return `<li class="panel eb-msg${chegou?' chegou':''}"><details data-id="${Number(m.id)}"${aberta?' open':''}>
    <summary><span class="eb-linha"><strong>${esc(m.subject||'(sem assunto)')}</strong><time datetime="${esc(m.sent_at)}">${dealWhen(m.sent_at)}</time></span>
      <span class="eb-sub">${quem}${m.mine?'':` · ${chegou?'recebido por':'enviado por'} ${esc(m.owner_name||'colega')}`}${m.unread?' <span class="deal-flag alerta" data-eb-nova>Nova</span>':''}${rotulo?` <span class="deal-flag ${classe}">${rotulo}</span>`:''}</span></summary>
    <p class="deal-muted eb-quebra">${esc(m.from)} para ${esc(m.to)}</p>
    ${m.error?`<p class="eb-alerta">${esc(m.error)}</p>`:''}
    <p class="eb-texto">${esc(m.body||'(sem texto)')}</p>
    ${podeEnviar&&m.status!=='failed'?`<button type="button" class="btn-outline" data-eb-responder="${Number(m.id)}">${chegou?'Responder':'Escrever de novo'}</button>`:''}</details></li>`;
}

/* ══════ DESCADASTRADOS ══════ */
const EB_CANAL={email:'E-mail',whatsapp:'WhatsApp',phone:'Ligação',sms:'SMS',all:'Todos os contatos'};
const EB_ORIGEM={email_link:'Link do e-mail',manual:'Registrado pela equipe'};

function loadOptOuts(el){
  if(!el)return;
  let q='',pagina=1,carga=0;
  el.innerHTML=`<div class="eb"><p class="deal-muted">Quem está aqui não recebe mais mensagens no canal indicado.</p>
    <form class="deal-bar" role="search"><label class="deal-q">Buscar<input name="q" type="search" maxlength="200" placeholder="Nome ou e-mail"></label><button type="submit" class="btn-outline">Buscar</button></form>
    <div data-eb-corpo></div></div>`;
  const corpo=el.querySelector('[data-eb-corpo]'),form=el.querySelector('form');
  form.onsubmit=e=>{e.preventDefault();q=form.elements.q.value.trim();pagina=1;carregar();};

  async function carregar(){
    const n=++carga;
    corpo.innerHTML=_ebEspera('Carregando descadastrados…');
    let d;
    try{d=await ebApi('/opt-outs?'+new URLSearchParams({q,page:pagina}));}
    catch(e){if(n===carga&&corpo.isConnected)_ebFalha(corpo,e,carregar);return;}
    if(n!==carga||!corpo.isConnected)return;
    if(!d.items.length&&pagina>1){pagina=1;return carregar();}
    const ultima=Math.max(1,Math.ceil(d.total/d.per_page));
    corpo.innerHTML=d.items.length?`<ul class="eb-lista">${d.items.map(i=>`<li class="panel eb-conta">
        <div class="eb-linha"><a class="btn-link" href="#contato-${Number(i.contact_id)}">${esc(i.name)}</a><span class="deal-flag">${esc(EB_CANAL[i.channel]||i.channel)}</span></div>
        <p class="deal-muted eb-quebra">${i.email?esc(i.email)+' · ':''}${esc(EB_ORIGEM[i.source]||i.source)} · ${dealWhen(i.date)}</p>
        ${i.note?`<p class="eb-quebra">${esc(i.note)}</p>`:''}</li>`).join('')}</ul>
      <div class="eb-linha"><span class="deal-muted">${Number(d.total)} no total</span>${ultima>1?`<span class="deal-row-act"><button type="button" class="btn-outline" data-eb-pag="-1"${pagina<=1?' disabled':''}>Anterior</button><span>${pagina} de ${ultima}</span><button type="button" class="btn-outline" data-eb-pag="1"${pagina>=ultima?' disabled':''}>Próxima</button></span>`:''}</div>`
      :`<div class="panel"><div class="muted-box">${q?'Ninguém encontrado com essa busca.':'Ninguém se descadastrou até agora.'}</div></div>`;
    corpo.querySelectorAll('[data-eb-pag]').forEach(b=>{b.onclick=()=>{pagina+=Number(b.dataset.ebPag);carregar();};});
  }
  return carregar();
}
