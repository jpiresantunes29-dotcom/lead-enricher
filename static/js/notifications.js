/* Sino de avisos e preferências.
   Usa de app.js: _sb, getToken, authFetch, esc e nav; de deals.js: funnelApi e _dealErro. */

const _AVISO_DONO='le_avisos_dono';   // quem ligou os avisos neste navegador
let _avisoUser=null;
let _avisoFiltro='todas';
let _avisoDados=null;
let _avisoRelogio=null;
let _avisoUltima=0;
let _avisoCarga=0;   // resposta atrasada, ou de outra conta, é descartada

/* Sem token não há requisição; e nunca abre a janela de entrar sozinho. */
async function _avisoApi(caminho='',method='GET',body){
  const token=await getToken();
  if(!token)return null;
  const r=await fetch('/api/notifications'+caminho,{method,
    headers:{'Content-Type':'application/json',Authorization:`Bearer ${token}`},
    ...(body?{body:JSON.stringify(body)}:{})});
  if(!r.ok)throw new Error('Não foi possível carregar os avisos.');
  return r.status===204?{}:r.json();
}

/* ══════ SINO ══════ */
function _sinoMontar(){
  const slot=document.getElementById('notif-slot');
  if(!slot||slot.firstChild)return;
  slot.innerHTML=`
    <button type="button" class="sys-ic notif-sino" id="notif-btn" popovertarget="notif-painel" aria-label="Avisos" title="Avisos">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 17h14l-1.5-2.5V10a5.5 5.5 0 0 0-11 0v4.5zM10 20.5h4"/></svg>
      <span class="notif-num" hidden></span>
    </button>
    <div id="notif-painel" class="notif-painel" popover role="dialog" aria-labelledby="notif-titulo">
      <div class="notif-topo">
        <h2 id="notif-titulo">Avisos</h2>
        <button type="button" class="btn-link" data-aviso="preferencias">Preferências</button>
        <button type="button" class="notif-x" popovertarget="notif-painel" popovertargetaction="hide" aria-label="Fechar avisos">×</button>
      </div>
      <div class="notif-filtros">
        <button type="button" data-filtro="todas" aria-pressed="true" autofocus>Todas</button>
        <button type="button" data-filtro="naolidas" aria-pressed="false">Não lidas</button>
        <button type="button" class="btn-link" data-aviso="ler-todas" hidden>Marcar todas como lidas</button>
      </div>
      <p class="notif-erro" role="alert" hidden></p>
      <div class="notif-corpo"></div>
    </div>`;
  const painel=slot.querySelector('#notif-painel');
  painel.addEventListener('toggle',e=>{if(e.newState==='open')_avisoCarregar();});
  painel.addEventListener('click',_avisoClique);
}

async function _avisoCarregar(mais=false){
  const carga=++_avisoCarga,painel=document.getElementById('notif-painel');
  if(!painel)return;
  _avisoUltima=Date.now();
  if(!_avisoDados)painel.querySelector('.notif-corpo').innerHTML=
    '<p class="notif-vazio" role="status">Carregando avisos…</p>';
  const p=new URLSearchParams();
  if(_avisoFiltro==='naolidas')p.set('unread','true');
  if(mais&&_avisoDados?.items.length)p.set('before',_avisoDados.items.at(-1).id);
  try{
    const dados=await _avisoApi('?'+p);
    if(carga!==_avisoCarga||!dados)return;
    if(mais&&_avisoDados)dados.items=_avisoDados.items.concat(dados.items);
    // A atualização de cada minuto não desfaz o "Ver mais".
    else if(_avisoDados&&painel.matches(':popover-open')&&_avisoDados.items.length>dados.items.length){
      const novos=new Set(dados.items.map(a=>a.id)),fim=dados.items.at(-1)?.id??0;
      dados.items=dados.items.concat(_avisoDados.items.filter(a=>!novos.has(a.id)&&a.id<fim));
      dados.more=_avisoDados.more;
    }
    _avisoDados=dados;
    _avisoPintar();
  }catch(e){
    if(carga!==_avisoCarga||!painel.matches(':popover-open'))return;
    painel.querySelector('.notif-corpo').innerHTML=
      '<p class="notif-vazio" role="alert">Não foi possível carregar os avisos. <button type="button" class="btn-link" data-aviso="tentar">Tentar de novo</button></p>';
    _avisoDados=null;
  }
}

function _avisoQuando(iso){
  const d=new Date(iso);
  return d.toLocaleDateString('pt-BR',{day:'2-digit',month:'2-digit'})+' às '+
    d.toLocaleTimeString('pt-BR',{hour:'2-digit',minute:'2-digit'});
}

function _avisoContador(n){
  const btn=document.getElementById('notif-btn');if(!btn)return;
  const num=btn.querySelector('.notif-num');
  num.textContent=n>99?'99+':n;num.hidden=!n;
  btn.setAttribute('aria-label',n?`Avisos, ${n} não ${n===1?'lido':'lidos'}`:'Avisos');
}

function _avisoPintar(){
  const painel=document.getElementById('notif-painel');
  if(!painel||!_avisoDados)return;
  const {items,unread,more}=_avisoDados,corpo=painel.querySelector('.notif-corpo');
  _avisoContador(unread);
  painel.querySelector('[data-aviso="ler-todas"]').hidden=!unread;
  // Redesenhar não pode tirar o foco de quem está no teclado.
  const foco=corpo.contains(document.activeElement)?document.activeElement.dataset:null;
  const onde=foco&&(foco.aviso==='mais'?'[data-aviso="mais"]':foco.id&&`[data-aviso="${foco.aviso}"][data-id="${Number(foco.id)}"]`);
  const rolagem=corpo.scrollTop;
  corpo.innerHTML=items.length?`<ul class="notif-lista">${items.map(a=>`
      <li${a.read?'':' class="nova"'}>
        <button type="button" class="notif-item" data-aviso="abrir" data-id="${a.id}">
          <span>${a.read?'':'<span class="sr-only">Não lido: </span>'}${esc(a.title)}</span>
          <small>${_avisoQuando(a.created_at)}</small>
        </button>
        ${a.read?'':`<button type="button" class="notif-ler" data-aviso="ler" data-id="${a.id}" aria-label="Marcar como lido: ${esc(a.title)}" title="Marcar como lido">✓</button>`}
      </li>`).join('')}</ul>${more?'<button type="button" class="btn-link notif-mais" data-aviso="mais">Ver mais</button>':''}`
    :`<p class="notif-vazio" role="status">${_avisoFiltro==='naolidas'?'Nenhum aviso por ler.':'Nenhum aviso por enquanto.'}</p>`;
  corpo.scrollTop=rolagem;
  if(foco)(corpo.querySelector(onde||'none')||painel.querySelector('[data-filtro][aria-pressed="true"]')).focus();
}

async function _avisoClique(e){
  const b=e.target.closest('button');if(!b)return;
  const painel=e.currentTarget;
  if(b.dataset.filtro){
    _avisoFiltro=b.dataset.filtro;_avisoDados=null;
    painel.querySelectorAll('[data-filtro]').forEach(x=>x.setAttribute('aria-pressed',x===b));
    return _avisoCarregar();
  }
  const acao=b.dataset.aviso;if(!acao)return;
  if(acao==='tentar')return _avisoCarregar();
  if(acao==='mais')return _avisoCarregar(true);
  if(acao==='preferencias'){
    painel.hidePopover();
    if(typeof _setTab!=='undefined')_setTab='avisos';
    return nav('settings');
  }
  const erro=painel.querySelector('.notif-erro');erro.hidden=true;
  const item=_avisoDados?.items.find(a=>a.id===Number(b.dataset.id));
  if(acao==='abrir'&&item?.link){painel.hidePopover();nav(item.link);}
  if(acao!=='ler-todas'&&(!item||item.read))return;
  try{
    const r=await _avisoApi(acao==='ler-todas'?'/read-all':`/${item.id}/read`,'POST');
    if(!r||!_avisoDados)return;
    _avisoCarga++;
    (acao==='ler-todas'?_avisoDados.items:[item]).forEach(a=>a.read=true);
    _avisoDados.unread=r.unread;
    _avisoPintar();
    if(acao==='ler-todas')painel.querySelector('[data-filtro][aria-pressed="true"]').focus();
  }catch(_){
    erro.textContent='Não foi possível marcar como lido. Tente de novo.';erro.hidden=false;
  }
}

/* ══════ ATUALIZAÇÃO ══════ */
function _avisoRodada(){
  if(_avisoUser&&document.visibilityState==='visible')_avisoCarregar();
}
function _avisoLigar(userId){
  if(_avisoUser===userId)return;
  _avisoDesligar();
  _avisoUser=userId;
  _sinoMontar();
  _avisoRelogio=setInterval(_avisoRodada,60000);
  _avisoRodada();
  _computadorConferir(userId);
}
function _avisoDesligar(){
  _avisoUser=null;_avisoDados=null;_avisoCarga++;_avisoFiltro='todas';
  clearInterval(_avisoRelogio);
  const slot=document.getElementById('notif-slot');
  if(slot)slot.textContent='';
}

/* ══════ NO COMPUTADOR ══════ */
const _temPush=()=>'serviceWorker' in navigator&&'PushManager' in window&&'Notification' in window;
const _iphoneSemApp=()=>(/iPad|iPhone|iPod/.test(navigator.userAgent)||
    (navigator.userAgent.includes('Macintosh')&&navigator.maxTouchPoints>1))&&
  !(navigator.standalone||matchMedia('(display-mode: standalone)').matches);

async function _inscricaoLocal(){
  if(!_temPush())return null;
  const reg=await navigator.serviceWorker.getRegistration('/app');
  return reg?await reg.pushManager.getSubscription():null;
}

function _bytes(base64){
  const s=atob((base64+'='.repeat((4-base64.length%4)%4)).replace(/-/g,'+').replace(/_/g,'/'));
  return Uint8Array.from(s,c=>c.charCodeAt(0));
}

/* Ao entrar: se outra pessoa ligou os avisos aqui, desliga; se foi esta, avisa o servidor de novo. */
async function _computadorConferir(userId){
  try{
    const sub=await _inscricaoLocal();
    if(!sub)return;
    if(localStorage.getItem(_AVISO_DONO)!==userId)return void await sub.unsubscribe();
    if(Notification.permission==='granted')await _avisoApi('/push/subscribe','POST',sub.toJSON());
  }catch(_){}
}

async function _computadorSoltar(){
  const sub=await _inscricaoLocal();
  localStorage.removeItem(_AVISO_DONO);
  if(!sub)return;
  // Primeiro no navegador: mesmo sem servidor, nada mais chega aqui.
  await sub.unsubscribe();
  await _avisoApi('/push/unsubscribe','POST',{endpoint:sub.endpoint});
}

/* Chamada por signOut, antes de encerrar a sessão. Nunca segura a saída. */
async function notifSair(){
  _avisoDesligar();
  await Promise.race([_computadorSoltar().catch(()=>{}),new Promise(r=>setTimeout(r,3000))]);
}

async function _computadorAtivar(chave){
  // O pedido do navegador só pode sair daqui, do clique.
  const permissao=await Notification.requestPermission();
  if(permissao!=='granted')return permissao;
  await navigator.serviceWorker.register('/sw.js',{scope:'/app'});
  let reg=await navigator.serviceWorker.getRegistration('/app');
  const novo=reg.installing||reg.waiting;
  if(!reg.active&&novo)await new Promise((ok,falhou)=>{
    const ver=()=>{
      if(novo.state==='activated')ok();
      else if(novo.state==='redundant')falhou(new Error('sw'));
    };
    novo.addEventListener('statechange',ver);ver();
    setTimeout(()=>falhou(new Error('sw')),10000);
  });
  const velha=await reg.pushManager.getSubscription();
  if(velha)await velha.unsubscribe();   // pode ser de outra chave ou de outra conta
  const sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:_bytes(chave)});
  try{await funnelApi('/api/notifications/push/subscribe','POST',sub.toJSON());}
  catch(e){await sub.unsubscribe();throw e;}
  localStorage.setItem(_AVISO_DONO,_avisoUser);
  return permissao;
}

async function _computadorPintar(el,push,aviso=''){
  const caixa=el.querySelector('.notif-pc');if(!caixa)return;
  let texto,acao='',rotulo='';
  const negado='O navegador está bloqueando os avisos deste site. Libere em "permissões do site", no cadeado ao lado do endereço, e volte aqui.';
  if(_iphoneSemApp())texto='No iPhone e no iPad, os avisos só funcionam com o sistema na tela de início: toque em Compartilhar, depois em "Adicionar à Tela de Início", e abra por lá.';
  else if(!_temPush())texto='Este navegador não recebe avisos no computador.';
  else if(!push.available)texto='Os avisos no computador ainda não foram configurados no servidor.';
  else if(Notification.permission==='denied')texto=negado;
  else{
    let ligado=false;
    try{
      ligado=Notification.permission==='granted'&&!!await _inscricaoLocal()&&
        localStorage.getItem(_AVISO_DONO)===_avisoUser;
    }catch(_){}
    texto=ligado?'Os avisos estão ligados neste navegador.':'Receba os avisos mesmo com o sistema fechado. O navegador vai pedir sua permissão.';
    acao=ligado?'desligar':'ativar';
    rotulo=ligado?'Desligar neste computador':'Ativar avisos neste computador';
  }
  caixa.innerHTML=`<p>${texto}</p>${aviso?`<p class="deal-notice erro" role="alert">${esc(aviso)}</p>`:''}
    ${acao?`<button type="button" class="${acao==='ativar'?'btn-primary':'btn-outline'}">${rotulo}</button>`:''}`;
  const b=caixa.querySelector('button');
  if(b)b.onclick=async()=>{
    b.disabled=true;b.textContent='Aguarde…';
    let falha='';
    try{
      if(acao==='desligar')await _computadorSoltar();
      else if(await _computadorAtivar(push.public_key)==='default')
        falha='Você fechou o pedido sem permitir. Clique em ativar para tentar de novo.';
    }catch(_){
      falha=acao==='ativar'?'Não foi possível ativar neste navegador. Tente de novo.':
        'Desligado neste navegador, mas o servidor não respondeu.';
    }
    await _computadorPintar(el,push,falha);
    caixa.querySelector('button')?.focus();
  };
}

/* ══════ PREFERÊNCIAS (Configurações > Avisos) ══════ */
async function renderNotificationPrefs(el){
  if(!el)return;
  el.innerHTML='<p class="notif-vazio" role="status">Carregando suas preferências…</p>';
  let dados;
  try{dados=await funnelApi('/api/notifications/prefs');}
  catch(e){
    if(e.message!=='not_authenticated')el.innerHTML=_dealErro(e.message,'abrirTelaDaSecao(\'avisos\')');
    return;
  }
  const marca=(t,canal,nome)=>`<label class="notif-marca"><input type="checkbox" data-kind="${esc(t.kind)}" data-canal="${canal}"${t[canal]?' checked':''}>
    <span>${nome}<span class="sr-only">: ${esc(t.label)}</span></span></label>`;
  el.innerHTML=`
    <div class="panel panel-pad notif-prefs">
      <h3>Neste computador</h3>
      <div class="notif-pc"></div>
    </div>
    <div class="panel panel-pad notif-prefs">
      <h3>O que você quer receber</h3>
      <p>"No sistema" aparece no sino. "No computador" vale para os navegadores onde você ativou os avisos.</p>
      <ul class="notif-tipos">${dados.types.map(t=>`<li><span>${esc(t.label)}</span>
        ${marca(t,'system','No sistema')}${marca(t,'computer','No computador')}</li>`).join('')}</ul>
      <p class="notif-salvo" role="status"></p>
    </div>`;
  _computadorPintar(el,dados.push);
  let fila=Promise.resolve();
  const status=el.querySelector('.notif-salvo');
  el.querySelector('.notif-tipos').onchange=e=>{
    const c=e.target,marcado=c.checked;
    status.textContent='Salvando…';
    // Em fila: duas marcações seguidas chegam na ordem.
    fila=fila.then(async()=>{
      try{
        await funnelApi('/api/notifications/prefs','PUT',{types:{[c.dataset.kind]:{[c.dataset.canal]:marcado}}});
        status.textContent='Salvo.';
        _avisoRodada();
      }catch(_){
        c.checked=!marcado;
        status.textContent='Não foi possível salvar. Tente de novo.';
      }
    });
  };
}

/* ══════ INÍCIO ══════ */
if(typeof document!=='undefined'&&typeof _sb!=='undefined'){
  _sb.auth.onAuthStateChange((evento,sessao)=>{
    // Fora do retorno do Supabase: chamar a biblioteca aqui dentro trava o login.
    setTimeout(()=>{
      if(sessao)_avisoLigar(sessao.user.id);
      else if(evento==='SIGNED_OUT'||evento==='INITIAL_SESSION'){
        _avisoDesligar();
        _computadorSoltar().catch(()=>{});
      }
    },0);
  });
  document.addEventListener('visibilitychange',()=>{
    if(Date.now()-_avisoUltima>=60000)_avisoRodada();
  });
  // Clique no aviso do computador com o sistema já aberto.
  navigator.serviceWorker?.addEventListener('message',e=>{
    if(e.data?.tipo==='aviso-abrir'&&e.data.link)nav(e.data.link);
  });
}
