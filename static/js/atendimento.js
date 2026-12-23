/* Atendimento por WhatsApp: modelos oficiais, envio com a janela fechada, filas,
   transferência e filtros.
   Usa de app.js: esc, loadConversas, voltarParaLista e renderPainelConversa; de
   deals.js: funnelApi, dealDialog, _campoInvalido e _dealErro; de
   conversation-team.js: _ctAcao e _ctDesenhar. */

const _atModeloApi=(parte='',method,body)=>funnelApi('/api/wa/templates'+parte,method,body);
const _atFilaApi=(parte='',method,body)=>funnelApi('/api/service-queues'+parte,method,body);
const _atEspera=t=>`<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">${t}</p>`;

function _atAviso(raiz,texto,erro=false){
  const p=raiz?.querySelector('.deal-notice');
  if(!p)return;
  p.textContent=texto;p.classList.toggle('erro',erro);p.hidden=!texto;
}

/* Janela própria: pode abrir por cima de outra. */
function _atJanela(titulo,corpo){
  const dlg=document.createElement('dialog');
  dlg.className='deal-dialog largo at-janela';
  dlg.setAttribute('aria-label',titulo);
  dlg.innerHTML=`<h2>${esc(titulo)}</h2>${corpo}`;
  const sair=()=>dlg.close();
  window.addEventListener('hashchange',sair);
  dlg.addEventListener('close',()=>{window.removeEventListener('hashchange',sair);dlg.remove();});
  document.body.append(dlg);
  dlg.showModal();
  return dlg;
}

/* ══════ PRÉVIA ══════ */
const _atVars=t=>[...new Set([...String(t||'').matchAll(/\{\{(\d+)\}\}/g)].map(m=>Number(m[1])))].sort((a,b)=>a-b);
const _atTroca=(texto,valores)=>esc(texto).replace(/\{\{(\d+)\}\}/g,(_,n)=>
  `<mark>${valores[n-1]?esc(valores[n-1]):`variável ${n}`}</mark>`);

function _atPrevia(m,cabecalho=[],corpo=[]){
  return `<div class="at-bolha">
    ${m.header?`<strong>${_atTroca(m.header,cabecalho)}</strong>`:''}
    <p>${m.body?_atTroca(m.body,corpo):'O texto aparece aqui enquanto você escreve.'}</p>
    ${m.footer?`<small>${esc(m.footer)}</small>`:''}
    ${m.buttons.length?`<ul>${m.buttons.map(b=>`<li>${esc(b.text||'Botão')}</li>`).join('')}</ul>`:''}</div>`;
}

/* ══════ MODELOS: LISTA ══════ */
const AT_SITUACAO={draft:['Rascunho',''],sending:['Enviando','alerta'],pending:['Em análise','alerta'],
  in_appeal:['Em recurso','alerta'],approved:['Aprovado','bom'],rejected:['Recusado','ruim'],
  paused:['Pausado pela Meta','ruim'],disabled:['Desativado pela Meta','ruim'],
  pending_deletion:['Sendo excluído','ruim'],deleted:['Excluído na Meta','ruim'],
  limit_exceeded:['Limite atingido','ruim'],archived:['Arquivado pela Meta','ruim']};
let _atModelosRaiz=null,_atModelos=null,_atModelosCarga=0,_atModelosFiltro='';

function loadWaTemplates(el){
  if(!el)return;
  _atModelosRaiz=el;_atModelosFiltro='';
  el.innerHTML=`<div class="at-area">
    <p class="at-ajuda">Modelos são mensagens que a Meta aprova antes. Só com eles dá para falar com alguém depois de 24 horas sem resposta. A Meta cobra por envio.</p>
    <p class="deal-notice" role="status" hidden></p>
    <div class="deal-bar">
      <label>Situação<select onchange="_atModelosFiltro=this.value;_atModelosDesenhar()">
        <option value="">Todas</option>${['draft','pending','approved','rejected'].map(s=>`<option value="${s}">${AT_SITUACAO[s][0]}</option>`).join('')}</select></label>
      <button type="button" class="btn-outline" data-at-sync onclick="atSincronizar(this)">Atualizar situação</button>
      <button type="button" class="btn-primary" data-at-novo onclick="atModeloForm()">Novo modelo</button>
    </div><div data-at-corpo></div></div>`;
  return atModelosCarregar();
}

async function atModelosCarregar(silencioso=false){
  const carga=++_atModelosCarga,corpo=_atModelosRaiz.querySelector('[data-at-corpo]');
  if(!silencioso)corpo.innerHTML=_atEspera('Carregando modelos…');
  try{
    const d=await _atModeloApi();
    if(carga!==_atModelosCarga)return;
    _atModelos=d;
    _atModelosDesenhar();
  }catch(e){
    if(carga!==_atModelosCarga||e.message==='not_authenticated')return;
    if(silencioso)_atAviso(_atModelosRaiz,e.message,true);
    else corpo.innerHTML=_dealErro(e.message,'atModelosCarregar()');
  }
}

function _atModelosDesenhar(){
  const d=_atModelos,corpo=_atModelosRaiz?.querySelector('[data-at-corpo]');
  if(!d||!corpo)return;
  _atModelosRaiz.querySelector('[data-at-sync]').disabled=!d.connected;
  const lista=d.templates.filter(m=>!_atModelosFiltro||m.status===_atModelosFiltro);
  const acao=(rotulo,m,f,classe='')=>`<button type="button" class="btn-link ${classe}" aria-label="${rotulo} ${esc(m.name)}" onclick="${f}(${Number(m.id)})">${rotulo}</button>`;
  corpo.innerHTML=`${d.connected?'':`<p class="at-faixa">${esc(d.problem||'Nenhum WhatsApp Business oficial conectado. Dá para escrever rascunhos, mas a aprovação e o envio só funcionam depois de conectar.')}</p>`}
  ${lista.length?`<ul class="at-lista">${lista.map(m=>{
    const [nome,tom]=AT_SITUACAO[m.status]||[m.status,''];
    return `<li class="panel at-item"><div class="at-topo"><strong>${esc(m.name)}</strong><span class="at-selo ${tom}">${esc(nome)}</span></div>
      <small>${esc(d.categories[m.category]||m.category)} · ${esc(d.languages[m.language]||m.language)}</small>
      <p class="at-trecho">${esc(m.body)}</p>
      ${m.rejected_reason?`<p class="at-motivo">Motivo da recusa: ${esc(m.rejected_reason)}</p>`:''}
      ${m.unsupported?`<p class="at-ajuda">${esc(m.unsupported)}</p>`:''}
      <span class="deal-row-act">${acao('Ver',m,'atModeloVer')}${m.can_edit?acao('Editar',m,'atModeloForm')+acao('Enviar para aprovação',m,'atModeloEnviar'):''}${m.unsupported?'':acao('Duplicar',m,'atModeloDuplicar')}${m.status==='sending'||m.status==='disabled'?'':acao('Excluir',m,'atModeloExcluir','deal-danger')}</span></li>`;
  }).join('')}</ul>`
  :`<div class="panel"><div class="muted-box">${d.templates.length?'Nenhum modelo nesta situação.':'Nenhum modelo ainda. Crie o primeiro ou use “Atualizar situação” para trazer os que já existem na Meta.'}</div></div>`}`;
}

const _atModelo=id=>_atModelos?.templates.find(m=>m.id===id);

function atModeloVer(id){
  const m=_atModelo(id);
  if(!m)return;
  const dlg=_atJanela(m.name,`${_atPrevia(m,[m.header_example],m.body_examples)}
    <div class="deal-actions"><button type="button" class="btn-outline" data-fechar>Fechar</button></div>`);
  dlg.querySelector('[data-fechar]').onclick=()=>dlg.close();
}

async function atSincronizar(botao){
  botao.disabled=true;
  _atAviso(_atModelosRaiz,'Consultando a Meta…');
  try{
    const r=await _atModeloApi('/sync','POST');
    await atModelosCarregar(true);
    _atAviso(_atModelosRaiz,r.new?`Lista atualizada. ${r.new} ${r.new===1?'modelo novo veio':'modelos novos vieram'} da Meta.`:'Lista atualizada.');
  }catch(e){if(e.message!=='not_authenticated')_atAviso(_atModelosRaiz,e.message,true);}
  finally{botao.disabled=!_atModelos?.connected;}
}

function atModeloEnviar(id){
  const m=_atModelo(id);
  if(!m)return;
  dealDialog({titulo:'Enviar para aprovação?',acao:'Enviar para a Meta',
    campos:`<p>A Meta analisa “${esc(m.name)}” e responde aqui, em geral em até 24 horas. Nada é enviado a clientes.</p>`,
    enviar:async()=>{await _atModeloApi(`/${m.id}/submit`,'POST');await _atModeloPronto('Modelo enviado para análise.');}});
}

function atModeloExcluir(id){
  const m=_atModelo(id);
  if(!m)return;
  dealDialog({titulo:'Excluir este modelo?',acao:'Excluir',perigo:true,
    campos:`<p>“${esc(m.name)}” sai daqui${m.sent_before&&m.status!=='deleted'?' e da sua conta na Meta':''}. Não dá para desfazer.${m.status==='approved'?' A Meta não deixa usar este nome de novo por 30 dias.':''}</p>`,
    enviar:async()=>{await _atModeloApi('/'+m.id,'DELETE');await _atModeloPronto('Modelo excluído.');}});
}

async function _atModeloPronto(texto){
  await atModelosCarregar(true);
  _atAviso(_atModelosRaiz,texto);
}

/* ══════ MODELOS: CRIAR EM PASSOS ══════ */
const AT_PASSOS=['Identificação','Mensagem','Botões','Conferir'];
const AT_PASSO_DO_CAMPO={name:0,category:0,language:0,header:1,header_example:1,body:1,body_examples:1,footer:1,buttons:2};
const AT_BOTAO={QUICK_REPLY:'Resposta rápida',URL:'Abrir um link',PHONE_NUMBER:'Ligar'};

function atModeloDuplicar(id){
  const m=_atModelo(id);
  if(m)atModeloForm(null,{...m,name:(m.name.slice(0,112)+'_copia'),sent_before:false});
}

function _atNomeAceito(v){
  return v.normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().trim().replace(/[^a-z0-9]+/g,'_').replace(/^_+|_+$/g,'').slice(0,120);
}

function atModeloForm(id,base){
  const origem=base||(id?_atModelo(id):null),lim=_atModelos.limits;
  const m={name:'',category:'UTILITY',language:'pt_BR',header:'',header_example:'',body:'',footer:'',
    ...(origem||{}),body_examples:[...(origem?.body_examples||[])],buttons:(origem?.buttons||[]).map(b=>({...b}))};
  let salvo=id||null,passo=0,ocupado=false;
  if(!_atModelos.categories[m.category])m.category='UTILITY';
  const travado=!!m.sent_before;
  const dlg=_atJanela(id?'Editar modelo':'Novo modelo',`<ol class="at-passos">${AT_PASSOS.map(p=>`<li>${p}</li>`).join('')}</ol>
    <form novalidate><div data-at-passo class="at-passo"></div><p class="deal-error" role="alert" hidden></p>
    <div class="deal-actions"><button type="submit" class="btn-primary"></button>
      <button type="button" class="btn-outline" data-rascunho>Salvar rascunho</button>
      <button type="button" class="btn-outline" data-voltar>Voltar</button>
      <button type="button" class="btn-outline" data-fechar>Cancelar</button></div></form>`);
  const q=s=>dlg.querySelector(s),area=q('[data-at-passo]'),form=q('form'),erro=q('.deal-error');
  const falhar=(texto,campo)=>{
    if(campo in AT_PASSO_DO_CAMPO&&AT_PASSO_DO_CAMPO[campo]!==passo){passo=AT_PASSO_DO_CAMPO[campo];desenhar();}
    erro.textContent=texto;erro.hidden=!texto;
    const alvo=campo&&area.querySelector(`[name="${campo}"]`);
    if(alvo){alvo.setAttribute('aria-invalid','true');alvo.focus();}
  };
  const op=(lista,atual)=>Object.entries(lista).map(([v,t])=>`<option value="${v}"${v===atual?' selected':''}>${esc(t)}</option>`).join('');

  const telas=[
    ()=>`<label>Nome do modelo<input name="name" maxlength="${lim.name}" autocomplete="off" value="${esc(m.name)}"${travado?' disabled':''}>
        <small>Só você vê. Vira letras minúsculas, números e _ , como a Meta exige.</small></label>
      <label>Para que serve<select name="category">${op(_atModelos.categories,m.category)}</select>
        <small>Utilidade: acompanha algo que o cliente já pediu, sem oferta. Marketing: convite, novidade ou promoção.</small></label>
      <label>Idioma<select name="language"${travado?' disabled':''}>${op(_atModelos.languages,m.language)}</select></label>
      ${travado?'<p class="at-ajuda">A Meta não deixa trocar o nome nem o idioma de um modelo já enviado.</p>':''}`,
    ()=>`<label>Cabeçalho (opcional)<input name="header" maxlength="${lim.header}" autocomplete="off" value="${esc(m.header)}"></label>
      <div data-at-ex-topo></div>
      <label>Mensagem<textarea name="body" rows="6" maxlength="${lim.body}">${esc(m.body)}</textarea>
        <small>Não pode começar nem terminar com uma variável.</small></label>
      <button type="button" class="btn-outline at-inserir" data-variavel>Inserir variável</button>
      <div data-at-ex-corpo></div>
      <label>Rodapé (opcional)<input name="footer" maxlength="${lim.footer}" autocomplete="off" value="${esc(m.footer)}"></label>
      <section aria-label="Prévia" data-at-previa></section>`,
    ()=>`<p class="at-ajuda">Opcional. Até ${lim.buttons} botões, sendo no máximo ${lim.url_buttons} de link e ${lim.phone_buttons} de ligação. As respostas rápidas ficam primeiro.</p>
      <ul class="at-botoes">${m.buttons.map((b,i)=>`<li data-i="${i}">
        <label>Tipo<select data-c="type">${op(AT_BOTAO,b.type)}</select></label>
        <label>Texto<input data-c="text" maxlength="${lim.button}" value="${esc(b.text)}"></label>
        ${b.type==='URL'?`<label>Link<input data-c="url" type="url" maxlength="${lim.url}" placeholder="https://" value="${esc(b.url)}"></label>
          <label>Exemplo do final do link<input data-c="url_example" maxlength="${lim.example}" value="${esc(b.url_example)}"><small>Só se o link terminar com {{1}}.</small></label>`:''}
        ${b.type==='PHONE_NUMBER'?`<label>Telefone com país e DDD<input data-c="phone" type="tel" maxlength="20" placeholder="+55" value="${esc(b.phone)}"></label>`:''}
        <button type="button" class="btn-link deal-danger" data-tirar aria-label="Tirar o botão ${i+1}">Tirar</button></li>`).join('')}</ul>
      <button type="button" class="btn-outline at-inserir" name="buttons" data-botao${m.buttons.length>=lim.buttons?' disabled':''}>Adicionar botão</button>`,
    ()=>`<p><strong>${esc(m.name)}</strong> · ${esc(_atModelos.categories[m.category])} · ${esc(_atModelos.languages[m.language]||m.language)}</p>
      ${_atPrevia(m,[m.header_example],m.body_examples)}
      <p class="at-ajuda">${_atModelos.connected?'A Meta analisa o texto antes de liberar. Nada é enviado a clientes agora.':'Conecte um WhatsApp Business oficial para pedir a aprovação. Por enquanto, salve como rascunho.'}</p>`,
  ];

  function exemplos(){
    const linha=(nome,i,rotulo,valor)=>`<label>${rotulo}<input data-ex="${nome}" data-i="${i}"${i?'':` name="${nome}"`} maxlength="${lim.example}" value="${esc(valor||'')}"></label>`;
    const por=(el,html)=>{if(el._html!==html){el._html=html;el.innerHTML=html;}};
    const topo=_atVars(m.header).length,corpo=_atVars(m.body).length;
    // Só redesenha quando muda a quantidade: refazer a cada letra tiraria o foco do campo.
    const elTopo=area.querySelector('[data-at-ex-topo]'),el=area.querySelector('[data-at-ex-corpo]');
    if(elTopo._n!==topo){elTopo._n=topo;por(elTopo,topo?linha('header_example',0,'Exemplo da variável do cabeçalho',m.header_example):'');}
    if(el._n!==corpo){el._n=corpo;por(el,corpo?`<fieldset class="at-exemplos"><legend>Exemplos para a Meta avaliar</legend>${Array.from({length:corpo},(_,i)=>linha('body_examples',i,`Variável {{${i+1}}}`,m.body_examples[i])).join('')}</fieldset>`:'');}
    area.querySelector('[data-at-previa]').innerHTML=_atPrevia(m,[m.header_example],m.body_examples);
  }

  function desenhar(){
    erro.hidden=true;
    area.innerHTML=telas[passo]();
    dlg.querySelectorAll('.at-passos li').forEach((li,i)=>i===passo?li.setAttribute('aria-current','step'):li.removeAttribute('aria-current'));
    const ultimo=passo===AT_PASSOS.length-1;
    form.querySelector('[type=submit]').textContent=ultimo?'Enviar para aprovação':'Continuar';
    form.querySelector('[type=submit]').disabled=ultimo&&!_atModelos.connected;
    q('[data-voltar]').hidden=!passo;
    q('[data-rascunho]').hidden=!ultimo;
    if(passo===1)exemplos();
    (area.querySelector('input:not([disabled]),select,textarea,button')||form.querySelector('[type=submit]')).focus();
  }

  const corpoDoPedido=()=>({name:m.name,category:m.category,language:m.language,header:m.header,
    header_example:_atVars(m.header).length?m.header_example:'',body:m.body,
    body_examples:_atVars(m.body).map((_,i)=>m.body_examples[i]||''),footer:m.footer,buttons:m.buttons});

  async function guardar(aprovar){
    if(ocupado)return;
    ocupado=true;erro.hidden=true;
    form.querySelectorAll('button').forEach(b=>{b.disabled=true;});
    let falha=null;
    try{
      const r=await _atModeloApi(salvo?'/'+salvo:'',salvo?'PUT':'POST',corpoDoPedido());
      salvo=r.id;
      if(aprovar)await _atModeloApi(`/${salvo}/submit`,'POST');
      dlg.close();
      await _atModeloPronto(aprovar?'Modelo enviado para análise.':'Rascunho salvo.');
    }catch(e){falha=e;}
    ocupado=false;
    if(!falha)return;
    if(falha.message==='not_authenticated'){dlg.close();return;}
    form.querySelectorAll('button').forEach(b=>{b.disabled=false;});
    if(salvo)atModelosCarregar(true);
    falhar(falha.message,falha.campo?.split('.')[0]);
  }

  area.oninput=e=>{
    const c=e.target;
    c.removeAttribute('aria-invalid');
    if(c.dataset.ex==='header_example')m.header_example=c.value;
    else if(c.dataset.ex==='body_examples')m.body_examples[Number(c.dataset.i)]=c.value;
    else if(c.dataset.c)m.buttons[Number(c.closest('li').dataset.i)][c.dataset.c]=c.value;
    else if(c.name in m)m[c.name]=c.value;
    if(passo===1)exemplos();
  };
  area.onchange=e=>{
    const c=e.target;
    if(c.name==='name'){m.name=c.value=_atNomeAceito(c.value);}
    if(c.dataset.c==='type'){const i=c.closest('li').dataset.i;desenhar();area.querySelector(`[data-i="${i}"] [data-c=text]`).focus();}
  };
  area.onclick=e=>{
    const b=e.target.closest('button');
    if(!b)return;
    if('variavel' in b.dataset){
      const campo=area.querySelector('[name=body]'),n=Math.max(0,..._atVars(m.body))+1,trecho=`{{${n}}}`;
      if(campo.value.length+trecho.length>lim.body)return;
      campo.setRangeText(trecho,campo.selectionStart,campo.selectionEnd,'end');
      m.body=campo.value;exemplos();campo.focus();
    }else if('botao' in b.dataset){
      m.buttons.push({type:'QUICK_REPLY',text:'',url:'',url_example:'',phone:''});
      desenhar();area.querySelector('li:last-child [data-c=text]').focus();
    }else if('tirar' in b.dataset){
      m.buttons.splice(Number(b.closest('li').dataset.i),1);desenhar();
    }
  };
  form.onsubmit=e=>{
    e.preventDefault();
    if(passo===0){m.name=_atNomeAceito(m.name);if(!m.name){falhar('Dê um nome ao modelo.','name');return;}}
    if(passo===1&&!m.body.trim()){falhar('Escreva a mensagem.','body');return;}
    if(passo===2&&m.buttons.some(b=>!b.text.trim())){falhar('Escreva o texto de cada botão.','buttons');return;}
    if(passo===AT_PASSOS.length-1){guardar(true);return;}
    passo++;desenhar();
  };
  q('[data-voltar]').onclick=()=>{passo--;desenhar();};
  q('[data-rascunho]').onclick=()=>guardar(false);
  q('[data-fechar]').onclick=()=>dlg.close();
  desenhar();
}

/* ══════ ENVIAR UM MODELO NA CONVERSA ══════ */
/* O que aparece no lugar da caixa de resposta quando ela está fechada. */
function closedWindowBox(c,det){
  if(c.janela_aberta)return c.do_meu_numero?'Nenhum WhatsApp conectado nesta conta.':'O WhatsApp do dono desta conversa não está conectado.';
  const tel=(c.phone_e164||'').replace(/\D/g,'');
  return `<div class="at-fechada"><span>${c.last_inbound_at?'Passaram 24 horas desde a última mensagem do cliente.':'O cliente ainda não respondeu.'} ${det.numero_conectado?'Agora só um modelo aprovado pela Meta chega até ele, e o envio é pago.':c.do_meu_numero?'Responda pelo WhatsApp do seu aparelho.':'O WhatsApp do dono desta conversa não está conectado.'}</span>
    ${det.numero_conectado?`<button type="button" class="cv-btn destaque" onclick="openTemplatePicker(${Number(c.id)})">Escolher modelo</button>`
      :tel&&c.do_meu_numero?`<a class="cv-btn" href="https://wa.me/${tel}" target="_blank" rel="noopener">Abrir WhatsApp</a>`:''}</div>`;
}

function openTemplatePicker(conversationId){
  const id=Number(conversationId);
  const dlg=_atJanela('Enviar um modelo aprovado',`<div data-at-escolha class="at-passo"></div>
    <div class="deal-actions"><button type="button" class="btn-outline" data-fechar>Fechar</button></div>`);
  const area=dlg.querySelector('[data-at-escolha]');
  dlg.querySelector('[data-fechar]').onclick=()=>dlg.close();
  let dados=null;

  async function carregar(){
    area.innerHTML=_atEspera('Carregando modelos…');
    try{
      dados=await funnelApi(`/api/wa/conversations/${id}/templates`);
      if(dlg.isConnected)listar();
    }catch(e){
      if(e.message==='not_authenticated'){dlg.close();return;}
      area.innerHTML=`<p role="alert">${esc(e.message)} <button type="button" class="btn-link" data-refazer>Tentar de novo</button></p>`;
      area.querySelector('[data-refazer]').onclick=carregar;
    }
  }

  function listar(){
    if(dados.blocked){area.innerHTML=`<p class="at-faixa" role="alert">${esc(dados.blocked)}</p>`;return;}
    if(!dados.templates.length){
      area.innerHTML=`<p class="at-ajuda">${dados.is_owner?'Nenhum modelo aprovado ainda. Crie um em Configurações, na parte de modelos do WhatsApp, e espere a aprovação da Meta.':'O dono deste número ainda não tem modelos aprovados.'}</p>`;
      return;
    }
    area.innerHTML=`<ul class="at-escolhas">${dados.templates.map(m=>`<li><button type="button" data-id="${Number(m.id)}"><strong>${esc(m.name)}</strong><span>${esc(m.body.slice(0,140))}</span></button></li>`).join('')}</ul>`;
    area.querySelectorAll('[data-id]').forEach(b=>{b.onclick=()=>preencher(dados.templates.find(m=>m.id===Number(b.dataset.id)));});
    area.querySelector('button').focus();
  }

  function preencher(m){
    const links=m.buttons.filter(b=>_atVars(b.url).length);
    const campo=(parte,rotulo,dica)=>`<label>${rotulo}<input data-parte="${parte}" list="at-sugestoes" maxlength="500" autocomplete="off" placeholder="${esc(dica?'Ex.: '+dica:'')}"></label>`;
    area.innerHTML=`<form novalidate class="at-passo">
      <datalist id="at-sugestoes">${Object.entries(dados.suggestions).filter(([,v])=>v).map(([k,v])=>`<option value="${esc(v)}">${esc(k)}</option>`).join('')}</datalist>
      ${_atVars(m.header).map(()=>campo('header','Variável do cabeçalho',m.header_example)).join('')}
      ${_atVars(m.body).map((n,i)=>campo('body',`Variável ${n} da mensagem`,m.body_examples[i])).join('')}
      ${links.map(b=>campo('buttons',`Final do link do botão “${esc(b.text)}”`,b.url_example)).join('')}
      <section aria-label="Prévia" data-at-previa></section>
      <p class="at-ajuda">A Meta cobra por este envio. Ao enviar, você assume a conversa.</p>
      <p class="deal-error" role="alert" hidden></p>
      <div class="deal-actions"><button type="submit" class="btn-primary">Enviar modelo</button>
        <button type="button" class="btn-outline" data-voltar>Escolher outro</button></div></form>`;
    const form=area.querySelector('form'),erro=form.querySelector('.deal-error'),botao=form.querySelector('[type=submit]');
    const valores=p=>[...form.querySelectorAll(`[data-parte="${p}"]`)].map(i=>i.value.trim());
    const prever=()=>{form.querySelector('[data-at-previa]').innerHTML=_atPrevia(m,valores('header'),valores('body'));};
    form.oninput=e=>{e.target.removeAttribute('aria-invalid');prever();};
    form.querySelector('[data-voltar]').onclick=listar;
    form.onsubmit=async e=>{
      e.preventDefault();
      if(botao.disabled)return;
      const vazio=[...form.querySelectorAll('[data-parte]')].find(i=>!i.value.trim());
      if(vazio){erro.textContent='Preencha todas as variáveis.';erro.hidden=false;vazio.setAttribute('aria-invalid','true');vazio.focus();return;}
      botao.disabled=true;botao.textContent='Enviando…';erro.hidden=true;
      try{
        const det=await funnelApi(`/api/wa/conversations/${id}/template`,'POST',
          {template_id:m.id,header:valores('header'),body:valores('body'),buttons:valores('buttons')});
        dlg.close();
        if(_conversaAberta===id)renderPainelConversa(det);
        loadConversas();
      }catch(ex){
        if(ex.message==='not_authenticated'){dlg.close();return;}
        erro.textContent=ex.message;erro.hidden=false;
        botao.disabled=false;botao.textContent='Enviar modelo';
      }
    };
    prever();
    (form.querySelector('input')||botao).focus();
  }

  carregar();
}

/* ══════ FILAS ══════ */
let _atFilasRaiz=null,_atFilas=null,_atFilasCarga=0;

function loadQueues(el){
  if(!el)return;
  _atFilasRaiz=el;
  el.innerHTML=`<div class="at-area"><p class="at-ajuda">Uma fila reúne quem pode atender. No modo manual, a primeira pessoa que assumir fica com a conversa. No rodízio, o sistema passa uma para cada pessoa, em ordem.</p>
    <p class="deal-notice" role="status" hidden></p><div data-at-corpo></div></div>`;
  return atFilasCarregar();
}

async function atFilasCarregar(){
  const carga=++_atFilasCarga,corpo=_atFilasRaiz.querySelector('[data-at-corpo]');
  corpo.innerHTML=_atEspera('Carregando filas…');
  try{
    const d=await _atFilaApi();
    if(carga===_atFilasCarga)_atFilasDesenhar(d);
  }catch(e){
    if(carga!==_atFilasCarga||e.message==='not_authenticated')return;
    corpo.innerHTML=_dealErro(e.message,'atFilasCarregar()');
  }
}

function _atFilasDesenhar(d){
  _atFilas=d;
  const corpo=_atFilasRaiz?.querySelector('[data-at-corpo]');
  if(!corpo)return;
  const padrao=d.queues.find(f=>f.is_default);
  corpo.innerHTML=`<div class="panel at-item"><label class="at-check"><input type="checkbox"${d.my_number.enabled?' checked':''} onchange="atMeuNumero(this)">
      <span>Mandar as conversas novas do meu número para a fila padrão${padrao?` (${esc(padrao.name)})`:''}</span></label>
    <p class="at-ajuda">Vale para quem escrever pela primeira vez. As pessoas da fila passam a ver essas conversas, mesmo que seja um contato pessoal seu. ${d.my_number.connected?'':'Seu número ainda não está conectado. '}${padrao?'':'Ainda não há fila padrão. '}</p></div>
    ${d.can_manage?'<div class="deal-bar"><button type="button" class="btn-primary" data-at-nova onclick="atFilaForm()">Nova fila</button></div>':''}
    ${d.queues.length?`<ul class="at-lista">${d.queues.map(f=>`<li class="panel at-item"><div class="at-topo"><strong>${esc(f.name)}</strong>
        <span class="deal-flags">${f.is_default?'<span class="at-selo bom">Padrão</span>':''}<span class="at-selo">${f.mode==='rotation'?'Rodízio':'Manual'}</span></span></div>
      <p>${f.members.length?esc(f.members.map(p=>p.name).join(', ')):'Ninguém nesta fila ainda.'}</p>
      <small>${f.waiting===1?'1 conversa esperando':`${Number(f.waiting)} conversas esperando`}</small>
      ${d.can_manage?`<span class="deal-row-act"><button type="button" class="btn-link" aria-label="Editar ${esc(f.name)}" onclick="atFilaForm(${Number(f.id)})">Editar</button>
        <button type="button" class="btn-link deal-danger" aria-label="Excluir ${esc(f.name)}" onclick="atFilaExcluir(${Number(f.id)})">Excluir</button></span>`:''}</li>`).join('')}</ul>`
    :`<div class="panel"><div class="muted-box">${d.can_manage?'Nenhuma fila ainda. Crie a primeira para dividir o atendimento.':'Nenhuma fila ainda. Um administrador pode criar.'}</div></div>`}`;
}

async function atMeuNumero(caixa){
  caixa.disabled=true;
  try{
    _atFilasDesenhar(await _atFilaApi('/my-number','PUT',{enabled:caixa.checked}));
    _atAviso(_atFilasRaiz,'Escolha salva.');
  }catch(e){
    caixa.disabled=false;caixa.checked=!caixa.checked;
    if(e.message!=='not_authenticated')_atAviso(_atFilasRaiz,e.message,true);
  }
}

function atFilaForm(id){
  const f=id?_atFilas.queues.find(x=>x.id===id):null,dentro=new Set((f?.members||[]).map(p=>p.id));
  dealDialog({titulo:f?'Editar fila':'Nova fila',acao:f?'Salvar':'Criar fila',
    campos:`<label>Nome da fila<input name="name" maxlength="80" required autofocus autocomplete="off" value="${esc(f?.name||'')}"></label>
      <label>Como distribuir<select name="mode"><option value="manual">Manual: quem assumir primeiro atende</option>
        <option value="rotation"${f?.mode==='rotation'?' selected':''}>Rodízio: uma para cada pessoa</option></select></label>
      <fieldset class="at-exemplos"><legend>Quem atende</legend>${_atFilas.people.map(p=>`<label class="at-check"><input type="checkbox" name="pessoa" value="${esc(p.id)}"${dentro.has(p.id)?' checked':''}><span>${esc(p.name)}</span></label>`).join('')}</fieldset>
      <label class="at-check"><input type="checkbox" name="is_default"${f?.is_default?' checked':''}><span>Fila padrão, para conversas novas</span></label>`,
    enviar:async form=>{
      const e=form.elements;
      if(!e.name.value.trim())throw _campoInvalido('name','Dê um nome à fila.');
      _atFilasDesenhar(await _atFilaApi(f?'/'+f.id:'',f?'PUT':'POST',{name:e.name.value,mode:e.mode.value,
        is_default:e.is_default.checked,member_ids:[...form.querySelectorAll('[name=pessoa]:checked')].map(c=>c.value)}));
      _atAviso(_atFilasRaiz,f?'Fila salva.':'Fila criada.');
    }});
}

function atFilaExcluir(id){
  const f=_atFilas.queues.find(x=>x.id===id);
  if(!f)return;
  dealDialog({titulo:'Excluir esta fila?',acao:'Excluir',perigo:true,
    campos:`<p>“${esc(f.name)}” deixa de existir. As conversas continuam: as que esperam nela${f.waiting?` (${Number(f.waiting)})`:''} voltam ao dono do número.</p>`,
    enviar:async()=>{
      _atFilasDesenhar(await _atFilaApi(`/${f.id}?confirm=true`,'DELETE'));
      _atAviso(_atFilasRaiz,'Fila excluída.');
    }});
}

/* ══════ TRANSFERIR ══════ */
let _atRota=null;

/* Bloco "quem atende" do painel da equipe (conversation-team.js). */
function conversationRouting(d){
  _atRota=d;
  const botao=(acao,rotulo)=>`<button type="button" class="cv-btn" data-rota="${acao}">${rotulo}</button>`;
  const temDestino=d.members.length||d.queues.length;
  const quem=d.waiting?`Esperando na fila <strong>${esc(d.queue.name)}</strong>.`
    :d.assignee?`Com <strong>${esc(d.assignee.name)}</strong>${d.queue?`, pela fila ${esc(d.queue.name)}`:''}.`
    :`Com você${d.queue?`, pela fila ${esc(d.queue.name)}`:''}.`;
  return `${d.is_owner?`<p>${quem}</p>`:`<p>Conversa do número de <strong>${esc(d.owner.name)}</strong>. ${d.waiting?quem:'Está com você.'}</p>`}
    <div class="ct-botoes">${d.can_take?botao('assumir','Assumir'):''}${temDestino&&(d.is_owner||!d.waiting)?botao('transferir','Transferir'):''}
      ${d.is_owner&&(d.assignee||d.queue)?botao('devolver',d.assignee?'Trazer de volta':'Tirar da fila'):''}${!d.is_owner&&!d.waiting?botao('devolver','Devolver ao dono'):''}</div>`;
}

function conversationRoute(acao,el){
  const d=_atRota;
  if(acao==='assumir'){_ctAcao(el,'/take','POST');return;}
  if(acao==='devolver'){_ctAcao(el,'/assignee','PUT',{user_id:null});return;}
  if(!d)return;
  const grupo=(nome,tipo,lista)=>lista.length?`<optgroup label="${nome}">${lista.map(x=>`<option value="${tipo}:${esc(x.id)}">${esc(x.name)}</option>`).join('')}</optgroup>`:'';
  dealDialog({titulo:'Transferir conversa',acao:'Transferir',
    campos:`<label>Para quem<select name="destino" required autofocus><option value="">Escolha</option>${grupo('Pessoas','p',d.members)}${grupo('Filas','f',d.queues)}</select></label>
      <label>Recado para quem recebe (opcional)<textarea name="note" rows="3" maxlength="2000"></textarea><small>Fica como nota interna. O cliente não vê.</small></label>
      <p>Quem recebe é avisado e passa a ver toda a conversa.</p>`,
    enviar:async form=>{
      const v=form.elements.destino.value,note=form.elements.note.value.trim()||null;
      if(!v)throw _campoInvalido('destino','Escolha uma pessoa ou uma fila.');
      const alvo=v.slice(2);
      const r=await funnelApi(`/api/conversation-team/${el.dataset.id}/assignee`,'PUT',
        v[0]==='p'?{user_id:alvo,note}:{queue_id:Number(alvo),note});
      if(r.returned)voltarParaLista();else _ctDesenhar(el,r);
      loadConversas();
    }});
}

/* ══════ FILTROS DA LISTA ══════ */
let _atFiltro={fila:'',janela:'',negocio:''},_atEscolhas=[];

async function loadAttendanceChoices(){
  try{_atEscolhas=(await _atFilaApi()).queues;}catch(_){}
}

function attendanceFilterFields(){
  const op=(lista,atual)=>lista.map(([v,t])=>`<option value="${esc(v)}"${String(v)===atual?' selected':''}>${esc(t)}</option>`).join('');
  const campo=(nome,rotulo,lista)=>`<label>${rotulo}<select onchange="attendanceFilter('${nome}',this.value)">${op(lista,_atFiltro[nome])}</select></label>`;
  return `${_atEscolhas.length?campo('fila','Fila',[['','Todas'],['sem','Sem responsável'],..._atEscolhas.map(f=>[f.id,f.name])]):''}
    ${campo('janela','Janela de 24 horas',[['','Todas'],['aberta','Aberta'],['2','Fecha em 2 horas'],['5','Fecha em 5 horas'],['fechada','Fechada']])}
    ${campo('negocio','Negócio aberto',[['','Todas'],['com','Com negócio'],['sem','Sem negócio']])}`;
}

function attendanceFilter(campo,valor){
  _atFiltro[campo]=valor;
  loadConversas();
}

/* Acrescenta os filtros à consulta da lista. */
function attendanceQuery(p){
  const {fila,janela,negocio}=_atFiltro;
  if(fila==='sem')p.set('sem_responsavel','true');
  else if(fila)p.set('fila',fila);
  if(janela)p.set(/^\d+$/.test(janela)?'fecha_em':'janela',janela);
  if(negocio)p.set('negocio',negocio);
}

function attendanceHasFilter(){return Object.values(_atFiltro).some(Boolean);}

function attendanceMark(c){
  return c.fila?`<span class="ct-marca">${c.na_fila?'Na fila':'Fila'} ${esc(c.fila)}</span>`:'';
}
