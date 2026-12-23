/* Modelos de mensagem (Configurações) e a janela de escolher um modelo.
   Usa de app.js: esc; de deals.js: funnelApi, dealDialog, _campoInvalido e _dealErro. */

const MT_CANAL={email:'E-mail',whatsapp:'WhatsApp'};
const MT_VAR={nome:'Nome',primeiro_nome:'Primeiro nome',empresa:'Empresa',cargo:'Cargo',negocio:'Negócio',valor:'Valor',meu_nome:'Seu nome'};
const MT_MAX={email:10000,whatsapp:4096};
let _mtRaiz=null,_mtFiltro={q:'',channel:''},_mtDados=null,_mtCarga=0;

const mtApi=(path='',method,body)=>funnelApi('/api/message-templates'+path,method,body);
const _mtEspera=texto=>`<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">${texto}</p>`;
/* Variáveis viram o rótulo destacado; o que o sistema não conhece fica como foi escrito. */
const _mtPrevia=texto=>esc(texto).replace(/\{\{\s*([a-z_]+)\s*\}\}/g,(tudo,v)=>MT_VAR[v]?`<mark>[${MT_VAR[v]}]</mark>`:tudo);

/* ══════ LISTA ══════ */
function renderMessageTemplates(el){
  if(!el)return;
  _mtRaiz=el;_mtFiltro={q:'',channel:''};
  el.innerHTML=`<div class="mt-admin">
    <p class="deal-notice" role="status" hidden></p>
    <form class="deal-bar" role="search" onsubmit="event.preventDefault();mtFiltrar(this)">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" placeholder="Nome ou texto"></label>
      <label>Canal<select name="channel" onchange="this.form.requestSubmit()"><option value="">Todos</option>${Object.entries(MT_CANAL).map(([v,t])=>`<option value="${v}">${t}</option>`).join('')}</select></label>
      <button type="submit" class="btn-outline">Buscar</button>
      <button type="button" class="btn-primary" data-mt-novo onclick="mtFormulario()">Novo modelo</button>
    </form>
    <div data-mt-corpo></div></div>`;
  return mtCarregar();
}

function mtAviso(texto,erro=false){
  const el=_mtRaiz?.querySelector('.deal-notice');
  if(!el)return;
  el.textContent=texto;el.classList.toggle('erro',erro);el.hidden=!texto;
}

function mtFiltrar(form){
  _mtFiltro={q:form.elements.q.value.trim(),channel:form.elements.channel.value};
  mtAviso('');
  mtCarregar();
}

function mtLimpar(){
  _mtRaiz.querySelector('form[role=search]').reset();
  _mtFiltro={q:'',channel:''};
  mtCarregar();
}

async function mtCarregar(silencioso=false){
  const carga=++_mtCarga,corpo=_mtRaiz.querySelector('[data-mt-corpo]');
  if(!silencioso)corpo.innerHTML=_mtEspera('Carregando modelos…');
  const p=new URLSearchParams();
  if(_mtFiltro.q)p.set('q',_mtFiltro.q);
  if(_mtFiltro.channel)p.set('channel',_mtFiltro.channel);
  try{
    const dados=await mtApi('?'+p);
    if(carga!==_mtCarga)return;
    _mtDados=dados;
    corpo.innerHTML=_mtListaHtml();
  }catch(e){
    if(carga!==_mtCarga||e.message==='not_authenticated')return;
    corpo.innerHTML=e.status===403
      ?`<div class="panel"><div class="muted-box" role="alert">${esc(e.message)}</div></div>`
      :_dealErro(e.message,'mtCarregar()');
  }
}

function _mtListaHtml(){
  const {templates}=_mtDados;
  if(!templates.length)return _mtFiltro.q||_mtFiltro.channel
    ?'<div class="panel"><div class="muted-box">Nenhum modelo com esses filtros. <button type="button" class="empty-cta" onclick="mtLimpar()">Limpar filtros</button></div></div>'
    :'<div class="panel"><div class="muted-box">Nenhum modelo ainda. Escreva o primeiro para a equipe usar.</div></div>';
  const acao=(rotulo,m,funcao,classe='')=>`<button type="button" class="btn-link ${classe}" aria-label="${rotulo} ${esc(m.name)}" onclick="${funcao}(${Number(m.id)})">${rotulo}</button>`;
  return `<ul class="mt-lista">${templates.map(m=>`<li class="panel mt-item">
    <div class="mt-topo"><strong>${esc(m.name)}</strong><span class="deal-flag">${MT_CANAL[m.channel]}</span></div>
    ${m.subject?`<p class="mt-assunto">${_mtPrevia(m.subject)}</p>`:''}
    <p class="mt-trecho">${_mtPrevia(m.body)}</p>
    <div class="mt-rodape"><small>${m.created_by_name?'Criado por '+esc(m.created_by_name):''}</small>
      <span class="deal-row-act">${acao('Ver',m,'mtVer')}${m.can_edit?acao('Editar',m,'mtFormulario'):''}${acao('Duplicar',m,'mtDuplicar')}${m.can_edit?acao('Excluir',m,'mtExcluir','deal-danger'):''}</span></div>
  </li>`).join('')}</ul>`;
}

const _mtAchar=id=>_mtDados?.templates.find(m=>m.id===id);

function mtVer(id){
  const m=_mtAchar(id);
  if(!m)return;
  _mtJanela(m.name,`${m.subject?`<p class="mt-assunto">${_mtPrevia(m.subject)}</p>`:''}<p class="mt-texto">${_mtPrevia(m.body)}</p>`);
}

/* ══════ FORMULÁRIO ══════ */
function mtFormulario(id){
  const m=id?_mtAchar(id):null;
  const canal=m?.channel||_mtFiltro.channel||'email';
  dealDialog({
    titulo:m?'Editar modelo':'Novo modelo',acao:m?'Salvar':'Criar modelo',largo:true,
    campos:`<label>Canal<select name="channel" onchange="mtCanalDoForm(this.form)">${Object.entries(MT_CANAL).map(([v,t])=>
        `<option value="${v}"${canal===v?' selected':''}>${t}</option>`).join('')}</select></label>
      <label>Nome do modelo<input name="name" maxlength="80" required autofocus autocomplete="off" value="${esc(m?.name||'')}"></label>
      <label data-mt-assunto>Assunto<input name="subject" maxlength="200" autocomplete="off" value="${esc(m?.subject||'')}" oninput="mtPrever(this.form)" onfocus="this.form.dataset.alvo='subject'"></label>
      <label>Mensagem<textarea name="body" rows="8" required oninput="mtPrever(this.form)" onfocus="this.form.dataset.alvo='body'">${esc(m?.body||'')}</textarea></label>
      <div class="mt-vars" role="group" aria-label="Inserir um dado onde está o cursor">${Object.entries(MT_VAR).map(([v,t])=>
        `<button type="button" class="btn-outline" onclick="mtInserir(this.form,'${v}')">${t}</button>`).join('')}</div>
      <section class="mt-previa" aria-label="Prévia"><h3>Prévia</h3><p class="mt-assunto" data-mt-previa-assunto></p><p class="mt-texto" data-mt-previa-corpo></p></section>`,
    enviar:async form=>{
      const e=form.elements,channel=e.channel.value;
      if(!e.name.value.trim())throw _campoInvalido('name','Dê um nome ao modelo.');
      if(channel==='email'&&!e.subject.value.trim())throw _campoInvalido('subject','Escreva o assunto do e-mail.');
      if(!e.body.value.trim())throw _campoInvalido('body','Escreva a mensagem.');
      await mtApi(m?'/'+m.id:'',m?'PATCH':'POST',{channel,name:e.name.value,
        subject:channel==='email'?e.subject.value:null,body:e.body.value});
      await mtCarregar(true);
      mtAviso(m?'Modelo salvo.':'Modelo criado.');
    },
  });
  mtCanalDoForm(document.querySelector('#deal-dialog form'));
}

function mtCanalDoForm(form){
  const email=form.elements.channel.value==='email';
  form.querySelector('[data-mt-assunto]').hidden=!email;
  form.elements.body.maxLength=MT_MAX[form.elements.channel.value];
  if(!email)form.dataset.alvo='body';
  mtPrever(form);
}

function mtInserir(form,variavel){
  const campo=form.elements[form.dataset.alvo||'body'],trecho=`{{${variavel}}}`;
  const de=campo.selectionStart,ate=campo.selectionEnd;
  if(campo.maxLength>0&&campo.value.length-(ate-de)+trecho.length>campo.maxLength)return;
  campo.setRangeText(trecho,de,ate,'end');
  campo.focus();
  mtPrever(form);
}

function mtPrever(form){
  const email=form.elements.channel.value==='email',corpo=form.elements.body.value;
  form.querySelector('[data-mt-previa-assunto]').innerHTML=email?_mtPrevia(form.elements.subject.value):'';
  form.querySelector('[data-mt-previa-corpo]').innerHTML=corpo?_mtPrevia(corpo):'O texto aparece aqui enquanto você escreve.';
}

/* ══════ DUPLICAR E EXCLUIR ══════ */
async function mtDuplicar(id){
  try{
    const copia=await mtApi(`/${Number(id)}/duplicate`,'POST');
    await mtCarregar(true);
    mtAviso(`Cópia criada: ${copia.name}.`);
  }catch(e){if(e.message!=='not_authenticated')mtAviso(e.message,true);}
}

function mtExcluir(id){
  const m=_mtAchar(id);
  if(!m)return;
  dealDialog({
    titulo:'Excluir este modelo?',acao:'Excluir',perigo:true,
    campos:`<p class="mt-quebra">“${esc(m.name)}” some para toda a equipe. Não dá para desfazer.</p>`,
    enviar:async()=>{
      await mtApi('/'+m.id,'DELETE');
      await mtCarregar(true);
      mtAviso('Modelo excluído.');
      _mtRaiz.querySelector('[data-mt-novo]').focus();
    },
  });
}

/* ══════ JANELA ══════ */
/* Janela própria: pode abrir por cima de outra que já esteja na tela. */
function _mtJanela(titulo,corpo){
  const dlg=document.createElement('dialog');
  dlg.className='deal-dialog largo mt-janela';
  dlg.setAttribute('aria-label',titulo);
  dlg.innerHTML=`<h2 class="mt-quebra">${esc(titulo)}</h2><div data-mt-janela>${corpo}</div>
    <div class="deal-actions"><button type="button" class="btn-outline" data-fechar>Fechar</button></div>`;
  const sair=()=>dlg.close();
  window.addEventListener('hashchange',sair);
  dlg.addEventListener('close',()=>{window.removeEventListener('hashchange',sair);dlg.remove();});
  dlg.querySelector('[data-fechar]').onclick=sair;
  document.body.append(dlg);
  dlg.showModal();
  return dlg;
}

/* ══════ ESCOLHER UM MODELO ══════ */
/* aoEscolher recebe {templateId, channel, subject, body, missing}. */
function messageTemplatePicker({canal,contactId,dealId,aoEscolher}={}){
  const titulo=canal?`Modelos de ${MT_CANAL[canal]}`:'Modelos de mensagem';
  const dlg=_mtJanela(titulo,`<form role="search" class="deal-bar">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" autofocus autocomplete="off"></label>
      <button type="submit" class="btn-outline">Buscar</button></form>
    <p class="mt-bloqueado" role="alert" data-mt-bloqueio hidden>Este contato pediu para não receber mensagens. Os modelos estão bloqueados.</p>
    <div data-mt-escolha></div>`);
  const area=dlg.querySelector('[data-mt-escolha]'),busca=dlg.querySelector('form');
  const aviso=dlg.querySelector('[data-mt-bloqueio]');
  let carga=0,lista=[];

  const falha=(e,refazer)=>{
    if(e.message==='not_authenticated'){dlg.close();return;}
    area.innerHTML=`<p role="alert">${esc(e.message)} <button type="button" class="btn-link" data-refazer>Tentar de novo</button></p>`;
    area.querySelector('[data-refazer]').onclick=refazer;
  };

  async function listar(){
    const n=++carga,p=new URLSearchParams();
    if(canal)p.set('channel',canal);
    if(contactId)p.set('contact_id',contactId);
    if(dealId)p.set('deal_id',dealId);
    if(busca.elements.q.value.trim())p.set('q',busca.elements.q.value.trim());
    busca.hidden=false;
    area.innerHTML=_mtEspera('Carregando modelos…');
    try{
      const dados=await mtApi('?'+p);
      if(n!==carga||!dlg.isConnected)return;
      lista=dados.templates;
      aviso.hidden=!dados.blocked;
      if(!lista.length){
        area.innerHTML=`<p class="deal-muted">${busca.elements.q.value.trim()?'Nenhum modelo encontrado.':'Nenhum modelo ainda. Crie um em Configurações, na parte Modelos.'}</p>`;
        return;
      }
      area.innerHTML=`<ul class="mt-escolhas">${lista.map(m=>`<li><button type="button" data-id="${Number(m.id)}"${dados.blocked?' disabled':''}>
        <strong>${esc(m.name)}</strong><span>${canal?'':MT_CANAL[m.channel]+' · '}${esc(m.subject||m.body.slice(0,120))}</span></button></li>`).join('')}</ul>`;
      area.querySelectorAll('[data-id]').forEach(b=>{b.onclick=()=>abrir(Number(b.dataset.id));});
    }catch(e){if(n===carga&&dlg.isConnected)falha(e,listar);}
  }

  async function abrir(id){
    const n=++carga;
    busca.hidden=true;
    area.innerHTML=_mtEspera('Preenchendo o modelo…');
    try{
      const r=await mtApi(`/${id}/render`,'POST',{contact_id:contactId||null,deal_id:dealId||null});
      if(n!==carga||!dlg.isConnected)return;
      if(r.blocked){
        area.innerHTML=`<p role="status">${esc(r.message)}</p><div class="deal-actions"><button type="button" class="btn-outline" data-voltar>Escolher outro</button></div>`;
        area.querySelector('[data-voltar]').onclick=listar;
        return;
      }
      const vazios=r.missing.map(v=>MT_VAR[v]||v).join(', ');
      area.innerHTML=`${r.subject===null?'':`<p class="mt-assunto">${esc(r.subject)}</p>`}<p class="mt-texto">${esc(r.body)}</p>
        ${vazios?`<p class="mt-vazios" role="status">Ficou em branco: ${esc(vazios)}. Confira antes de enviar.</p>`:''}
        <div class="deal-actions"><button type="button" class="btn-primary" data-usar>Usar este texto</button>
          <button type="button" class="btn-outline" data-voltar>Escolher outro</button></div>`;
      area.querySelector('[data-voltar]').onclick=listar;
      area.querySelector('[data-usar]').onclick=()=>{
        dlg.close();
        aoEscolher?.({templateId:id,channel:r.channel,subject:r.subject,body:r.body,missing:r.missing});
      };
      area.querySelector('[data-usar]').focus();
    }catch(e){if(n===carga&&dlg.isConnected)falha(e,()=>abrir(id));}
  }

  busca.onsubmit=e=>{e.preventDefault();listar();};
  listar();
  return dlg;
}
