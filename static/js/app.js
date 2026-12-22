/* ════════════════════════════════════════════════════════════════
   LeadEnricher — app (/app)
   Views roteadas por hash: '' (buscar) · #dashboard · #pipeline ·
   #followups · #history · #settings · #lead-<id>
   ════════════════════════════════════════════════════════════════ */

/* ══════ LOADING MESSAGES ══════ */
const LOAD_MSGS=['Acessando o site...','Consultando LinkedIn...','Verificando DNS/MX...','Mapeando emails...','Identificando decisores...','Consolidando ficha...'];
let loadInt=null;
function startLoad(){
  const s=document.getElementById('loading-status'),m=document.getElementById('loading-msg');
  s.classList.add('visible');let i=0;m.textContent=LOAD_MSGS[0];
  loadInt=setInterval(()=>{i=(i+1)%LOAD_MSGS.length;m.style.opacity='0';setTimeout(()=>{m.textContent=LOAD_MSGS[i];m.style.opacity='1';},150);},1800);
}
function stopLoad(){clearInterval(loadInt);document.getElementById('loading-status').classList.remove('visible');}

/* ══════ IMPORT CONSTANTS ══════ */
const IMP_FIELDS={'domain':'Domínio','company_name':'Empresa','linkedin_url':'LinkedIn','corporate_email':'Email','phone':'Telefone','sector':'Setor','location':'Localização','employee_count':'Funcionários','mx_provider':'Servidor MX','description':'Descrição'};
const IMP_STATUS={'ok':{label:'✓',cls:'imp-ok'},'invalid':{label:'✗ Inválida',cls:'imp-invalid'},'duplicate_file':{label:'⟳ Duplicata',cls:'imp-dup'},'duplicate_db':{label:'← No histórico',cls:'imp-dup'}};
const IMP_PREVIEW_COLS=5;

/* ══════ SUPABASE AUTH ══════ */
const _SB_URL='https://sgfbplozrpjnsudoawpz.supabase.co';
const _SB_ANON='eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InNnZmJwbG96cnBqbnN1ZG9hd3B6Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODY1NTAyMjksImV4cCI6MjEwMjEyNjIyOX0.ry1F3IaKFd7yMFD8-pjj2j06xTZl6Xm8iUnweztCSMA';
// Lido antes de criar o cliente, que consome e limpa o endereço de retorno.
const _retornoAuth=Conta.lerRetorno(location.search,location.hash);
const _sb = supabase.createClient(_SB_URL,_SB_ANON);
if(_retornoAuth.tipo==='recovery'&&!_retornoAuth.erro)Conta.marcarRecuperacao();
// Registrado já aqui: o evento sai antes do fim da carga da página.
_sb.auth.onAuthStateChange(ev=>{if(ev==='PASSWORD_RECOVERY'){Conta.marcarRecuperacao();Conta.mostrar('nova');openAuthModal();}});
let _profile=null;
let currentLeadId=null;
let currentLeadData=null;   // ficha aberta — usada pela prévia do relatório DNS
let _pendingRoute=null;   // rota que o usuário tentou abrir antes de logar

// Rota canônica do produto — precisa estar na allowlist de Redirect URLs do Supabase
const _AUTH_REDIRECT=window.location.origin+'/app';

async function getToken(){
  const {data}=await _sb.auth.getSession();
  return data.session?.access_token||null;
}

async function authFetch(url,opts={}){
  const token=await getToken();
  if(!token){openAuthModal();throw new Error('not_authenticated');}
  const resp=await fetch(url,{...opts,headers:{'Content-Type':'application/json','Authorization':`Bearer ${token}`,...(opts.headers||{})}});
  if(resp.status===403&&resp.headers?.get('X-Duas-Etapas'))Mfa.pedirCodigo(_sb);
  return resp;
}

/* Traduz a recusa do servidor para uma frase que diz o que fazer. Sem isto o
   login "dá certo" no Google, o /api/me responde 401 e a tela volta ao estado
   deslogado sem explicar nada — o usuário fica clicando em Entrar para sempre. */
function _motivoRecusa(status,detalhe){
  if(status===401)return 'O provedor autenticou você, mas o servidor recusou a credencial (401). '
    +(detalhe||'');
  if(status===503)return 'O servidor está sem chave para verificar o login. '
    +'Nenhum login real é aceito enquanto isso não for configurado.';
  return `O servidor recusou a sessão (HTTP ${status}).`+(detalhe?` ${detalhe}`:'');
}

/* Pergunta ao servidor POR QUE a credencial foi recusada. As causas possíveis
   (segredo de outro projeto, chave de assinatura não publicada, projeto
   trocado, sessão expirada, deploy sem variável) chegam à tela como o mesmo
   401 — só o servidor sabe diferenciar, e mandar a pessoa ler o log de uma
   função serverless é o mesmo que não dizer nada. */
async function _diagnosticoDeLogin(){
  try{
    const token=await getToken();
    const resp=await fetch('/api/auth/diagnostico',
      {headers:token?{Authorization:`Bearer ${token}`}:{}});
    if(!resp.ok)return null;
    return await resp.json();
  }catch(_){return null;}
}

/* Carrega o perfil. Devolve true só quando o servidor aceitou a sessão — quem
   chama precisa saber a diferença entre "logado" e "logou no provedor mas o
   backend não reconhece". */
async function loadProfile(){
  if(!await Mfa.conferirEntrada(_sb)){_profile=null;updateNavUser();return false;}
  let resp;
  try{
    resp=await authFetch('/api/me');
  }catch(e){
    if(e&&e.message==='not_authenticated')return false;
    _profile=null;updateNavUser();
    showAuthMsg('Não foi possível confirmar seu login. Verifique a conexão e tente de novo.','err',true);
    return false;
  }
  if(resp.ok){
    _profile=await resp.json();
    clearAuthMsg();
    updateNavUser();loadTodayFollowupsCount();loadRecent();loadWaStatus();
    return true;
  }
  let detalhe='';
  try{const j=await resp.json();detalhe=j.detail||'';}catch(_){}
  _profile=null;updateNavUser();
  showAuthMsg(_motivoRecusa(resp.status,detalhe),'err',true);
  openAuthModal();
  // O diagnóstico vem depois porque é uma segunda ida ao servidor: a mensagem
  // curta aparece na hora e ganha o motivo exato assim que ele chega.
  _diagnosticoDeLogin().then(d=>{if(d)mostrarDiagnosticoDeLogin(d);});
  return false;
}

/* Repete o /api/me com a sessão que já está no navegador.

   Existe porque a recusa nem sempre é definitiva: propagação de chave nova,
   oscilação de rede, deploy no ar naquele segundo. Sem isto a tela fica presa
   num erro que já não é verdade, e a única saída é o usuário adivinhar que
   precisa recarregar a página. */
async function tentarLoginDeNovo(botao){
  if(botao){botao.disabled=true;botao.textContent='Verificando…';}
  const ok=await loadProfile();
  if(ok){
    closeAuthModal();
    loadIntegrations();
    applyRoute();focusSearch();
    return;
  }
  // loadProfile já reescreveu a mensagem com o motivo desta tentativa.
  const novo=document.getElementById('auth-retry');
  if(novo){novo.disabled=false;novo.textContent='Tentar de novo';}
}

async function loadTodayFollowupsCount(){
  try{
    const resp=await authFetch('/api/followups/today');
    if(resp.ok){
      const fus=await resp.json();
      const badge=document.getElementById('nav-today-count');
      if(badge){
        if(fus.length>0){badge.textContent=fus.length;badge.style.display='inline-block';}
        else badge.style.display='none';
      }
    }
  }catch(_){}
}

/* Situação do WhatsApp: alimenta o aviso na barra lateral e decide se o botão
   "Iniciar contato" da ficha aparece ativo ou apagado. Carregado uma vez no
   início; a tela de conversas atualiza sozinha enquanto está aberta. */
async function loadWaStatus(){
  try{
    const resp=await authFetch('/api/wa/status');
    if(resp.ok){
      _waStatus=await resp.json();
      atualizarBadgeConversas(_waStatus);
    }
  }catch(_){}
}

/* Rodapé da sidebar: quem está logado neste navegador. */
function updateNavUser(){
  const preauth=document.getElementById('header-preauth');
  const postauth=document.getElementById('header-postauth');
  if(!preauth)return;
  if(!_profile){
    preauth.style.display='flex';
    if(postauth)postauth.style.display='none';
    return;
  }
  preauth.style.display='none';
  if(postauth)postauth.style.display='block';

  const mail=_profile.email||'';
  _pintarConta(_nomeDoEmail(mail),mail);
  // O nome de verdade vem do provedor (Google, Microsoft…), na sessão do
  // Supabase. Sem ele, fica o nome tirado do e-mail.
  _sb.auth.getSession().then(({data})=>{
    const meta=data&&data.session&&data.session.user&&data.session.user.user_metadata||{};
    const nome=(meta.full_name||meta.name||'').trim();
    if(nome&&_profile)_pintarConta(nome,mail);
  }).catch(()=>{});
}

/* "joao.silva@empresa.com" → "Joao Silva": melhor que mostrar o e-mail duas vezes. */
function _nomeDoEmail(mail){
  const local=(mail||'').split('@')[0]||'';
  const partes=local.split(/[._-]+/).filter(Boolean);
  if(!partes.length)return mail||'Sua conta';
  return partes.slice(0,2).map(p=>p[0].toUpperCase()+p.slice(1)).join(' ');
}

function _pintarConta(nome,mail){
  const set=(id,txt)=>{const el=document.getElementById(id);if(el)el.textContent=txt;};
  const ini=_avIniciais(nome||mail||'?');
  set('sb-avatar',ini);set('sb-menu-avatar',ini);
  set('sb-user-name',nome);set('sb-menu-name',nome);
  set('sb-user-mail',mail);set('sb-menu-mail',mail);
  const btn=document.getElementById('sb-acct');
  if(btn)btn.title=`${nome} · ${mail}`;
}

/* ══════ MENU DA CONTA ══════
   Abre acima do botão (ao lado, no trilho estreito; abaixo, no celular).
   Fecha com Esc, clique fora ou ao escolher um item; setas navegam. */
function toggleAcctMenu(forcar){
  const menu=document.getElementById('sb-menu');
  const btn=document.getElementById('sb-acct');
  if(!menu||!btn)return;
  const abrir=forcar!=null?forcar:menu.hidden;
  menu.hidden=!abrir;
  btn.setAttribute('aria-expanded',abrir?'true':'false');
  if(abrir)menu.querySelector('.sb-menu-item')?.focus();
}
function closeAcctMenu(devolverFoco){
  const menu=document.getElementById('sb-menu');
  if(!menu||menu.hidden)return;
  toggleAcctMenu(false);
  if(devolverFoco)document.getElementById('sb-acct')?.focus();
}
function acctIr(secao){
  closeAcctMenu();
  _setTab=secao;
  if(location.hash==='#settings')loadSettings();
  else nav('settings');
}
document.addEventListener('click',e=>{
  const user=document.querySelector('.sb-user');
  if(user&&!user.contains(e.target))closeAcctMenu();
});
document.addEventListener('keydown',e=>{
  const menu=document.getElementById('sb-menu');
  if(!menu||menu.hidden)return;
  if(e.key==='Escape'){e.preventDefault();closeAcctMenu(true);return;}
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){
    e.preventDefault();
    const itens=[...menu.querySelectorAll('.sb-menu-item')];
    const i=itens.indexOf(document.activeElement);
    const n=(i+(e.key==='ArrowDown'?1:-1)+itens.length)%itens.length;
    itens[n].focus();
  }
});

function openAuthModal(){document.getElementById('auth-modal').classList.add('open');checarProvedores();}
function closeAuthModal(){document.getElementById('auth-modal').classList.remove('open');Conta.fechou();}

/* `comRetentativa` só faz sentido quando já existe sessão do provedor no
   navegador — é ela que o botão reenvia ao servidor. */
function showAuthMsg(texto,tipo='err',comRetentativa=false){
  const el=document.getElementById('auth-msg');if(!el)return;
  el.className='auth-msg '+tipo;el.style.display='block';
  el.textContent=texto;
  if(comRetentativa){
    const btn=document.createElement('button');
    btn.type='button';btn.id='auth-retry';btn.className='auth-retry-btn';
    btn.textContent='Tentar de novo';
    btn.onclick=()=>tentarLoginDeNovo(btn);
    el.appendChild(btn);
  }
}
function clearAuthMsg(){
  const el=document.getElementById('auth-msg');if(!el)return;
  el.textContent='';el.style.display='none';
}

/* Escreve na tela o motivo exato da recusa e o que fazer, com os dados
   técnicos dobrados logo abaixo — é o que se cola numa conversa com quem
   administra o projeto Supabase, em vez de descrever de memória. */
function mostrarDiagnosticoDeLogin(d){
  const el=document.getElementById('auth-msg');if(!el||!d||!d.veredito)return;
  if(d.veredito.situacao==='ok')return;   // /api/me já teria passado
  const antigo=el.querySelector('.auth-diag');if(antigo)antigo.remove();

  const cx=document.createElement('span');cx.className='auth-diag';
  const motivo=document.createElement('span');
  motivo.className='auth-diag-motivo';
  motivo.textContent=d.veredito.resumo;
  const acao=document.createElement('span');
  acao.className='auth-diag-acao';
  acao.textContent=d.veredito.como_resolver;

  const det=document.createElement('details');det.className='auth-diag-tec';
  const sum=document.createElement('summary');sum.textContent='Dados técnicos';
  const pre=document.createElement('pre');pre.textContent=JSON.stringify(d,null,2);
  const copiar=document.createElement('button');
  copiar.type='button';copiar.className='auth-retry-btn';copiar.textContent='Copiar';
  copiar.onclick=()=>{
    navigator.clipboard.writeText(JSON.stringify(d,null,2))
      .then(()=>{copiar.textContent='Copiado';})
      .catch(()=>{copiar.textContent='Não foi possível copiar';});
  };
  det.append(sum,pre,copiar);
  cx.append(motivo,acao,det);
  // Antes do "Tentar de novo": o botão é a última coisa a fazer depois de ler,
  // e no meio do texto ele parte a explicação em duas.
  const retentar=document.getElementById('auth-retry');
  if(retentar)el.insertBefore(cx,retentar);
  else el.appendChild(cx);
}

/* Quais provedores estão realmente ligados no projeto Supabase. Botão de
   provedor desligado continua na tela, apagado e explicando o porquê — some
   seria pior: ninguém descobre que faltou habilitar. */
const _PROV_BTN={google:'google',github:'github',azure:'microsoft',apple:'apple'};
let _provChecados=false;
async function checarProvedores(){
  if(_provChecados)return;_provChecados=true;
  let ext;
  try{
    const r=await fetch(`${_SB_URL}/auth/v1/settings`,{headers:{apikey:_SB_ANON}});
    if(!r.ok)return;
    ext=(await r.json()).external||{};
  }catch(_){return;}
  Object.entries(_PROV_BTN).forEach(([prov,slug])=>{
    const btn=document.querySelector(`.auth-oauth-btn[data-prov="${slug}"]`);
    if(!btn)return;
    const ligado=ext[prov]===true;
    btn.classList.toggle('desligado',!ligado);
    btn.title=ligado?'':'Provedor não habilitado no projeto Supabase.';
  });
}

/* ══════ RETORNO DO PROVEDOR ══════
   O caminho que some sem deixar rastro: o provedor autentica, o Supabase
   devolve o navegador — e sem credencial nenhuma, nem erro. Acontece quando a
   URL de retorno não está na allowlist de Redirect URLs do projeto: o Supabase
   descarta o `redirect_to` e manda a pessoa para a Site URL, que pode até ser
   esta mesma página. Da tela é indistinguível de "não cliquei em nada".

   Por isso o clique fica anotado. Se o app recarregar sem sessão com a anotação
   fresca, foi este caminho — e aí dá para dizer qual URL precisa ser cadastrada
   em vez de deixar a pessoa clicando em Entrar para sempre. */
const _OAUTH_PEND='le_oauth_pendente';
const _OAUTH_PEND_MS=10*60*1000;   // depois disso é outra visita, não este retorno

function _marcarLoginIniciado(nome){
  try{localStorage.setItem(_OAUTH_PEND,JSON.stringify(
    {em:Date.now(),volta:_AUTH_REDIRECT,provedor:nome}));}catch(_){}
}
function _limparLoginPendente(){try{localStorage.removeItem(_OAUTH_PEND);}catch(_){}}
function _loginPendente(){
  try{
    const m=JSON.parse(localStorage.getItem(_OAUTH_PEND)||'null');
    if(!m||!m.em||Date.now()-m.em>_OAUTH_PEND_MS){_limparLoginPendente();return null;}
    return m;
  }catch(_){_limparLoginPendente();return null;}
}

async function signInWithProvider(provider,nome){
  clearAuthMsg();
  _marcarLoginIniciado(nome);
  const{error}=await _sb.auth.signInWithOAuth({provider,options:{redirectTo:_AUTH_REDIRECT}});
  // signInWithOAuth não lança: sem checar o `error`, provedor desabilitado vira
  // um clique que não faz absolutamente nada.
  if(error){
    _limparLoginPendente();
    showAuthMsg(`Não foi possível abrir o login com ${nome}: ${error.message}`);
  }
}
async function signInWithGoogle(){await signInWithProvider('google','Google');}
async function signInWithGitHub(){await signInWithProvider('github','GitHub');}
async function signInWithMicrosoft(){await signInWithProvider('azure','Microsoft');}
async function signInWithApple(){await signInWithProvider('apple','Apple');}

/* O provedor devolve erro no fragmento (#error=…) ou na query (?error=…). Sem
   ler isso, "consentimento negado" e "provedor não habilitado" chegam na tela
   como um retorno silencioso ao estado deslogado. */
function _erroDeRetornoOAuth(){
  const params=new URLSearchParams(location.search);
  const hash=new URLSearchParams(location.hash.replace(/^#/,''));
  const code=hash.get('error')||params.get('error');
  if(!code)return null;
  const desc=hash.get('error_description')||params.get('error_description')||code;
  // Limpa a URL para o erro não reaparecer a cada F5.
  history.replaceState(null,'',location.pathname+location.search.replace(/[?&](error|error_code|error_description)=[^&]*/g,'').replace(/^&/,'?'));
  return decodeURIComponent(desc.replace(/\+/g,' '));
}

async function signOut(){
  if(typeof notifSair==='function')await notifSair();
  await _sb.auth.signOut();
  _profile=null;_integr=null;currentLeadId=null;
  hideResults();hideError();
  const rg=document.getElementById('recent-grid');if(rg)rg.innerHTML='';
  const rb=document.getElementById('recent-block');if(rb)rb.style.display='none';
  updateNavUser();
  if(location.hash)history.replaceState(null,'',location.pathname);
  showView('search');
}

function closeIfBackdrop(e,id){if(e.target===document.getElementById(id)){document.getElementById(id).classList.remove('open');if(id==='auth-modal')Conta.fechou();}}

/* ══════ ROUTER (views por hash) ══════ */
const ROUTES=['','inicio','relatorios','produtos','orcamentos','agendamento','captacao','lote','import','sheet','dashboard','pipeline','negocios','contatos','agenda','followups','conversas','chat','history','settings'];

function nav(route){
  if(route&&!_profile){_pendingRoute=route;openAuthModal();return;}
  if(location.hash.slice(1)===route)applyRoute();   // re-clique recarrega a view
  else location.hash=route;
}

/* Cada view se apresenta na topbar: o que é a tela e para que serve. */
const VIEW_META={
  convite:{
    title:'Convite',
    sub:'Entrar em uma equipe.',
  },
  produtos:{
    title:'Produtos',
    sub:'O que você vende, com preço.',
  },
  orcamentos:{
    title:'Orçamentos',
    sub:'Propostas de preço dos seus negócios.',
  },
  relatorios:{
    title:'Relatórios',
    sub:'Vendas, atividades, equipe e orçamentos no período escolhido.',
  },
  agendamento:{
    title:'Link de agendamento',
    sub:'O cliente escolhe um horário livre com você.',
  },
  captacao:{
    title:'Captação',
    sub:'Formulários do seu site e quem respondeu.',
  },
  inicio:{
    title:'Início',
    sub:'O que pede sua atenção hoje.',
  },
  search:{
    title:'Analisar empresa',
    sub:'Digite o site e receba a ficha em segundos.',
  },
  lote:{
    title:'Análise em lote',
    sub:'Várias empresas de uma vez, sem esperar cada uma.',
  },
  import:{
    title:'Importar planilha',
    sub:'Traga sua planilha; cada linha vira um lead.',
  },
  sheet:{
    title:'Planilha',
    sub:'Suas colunas e as que descobrimos, lado a lado.',
  },
  negocios:{
    title:'Negócios',
    sub:'Suas vendas em andamento, por etapa.',
  },
  contatos:{
    title:'Contatos',
    sub:'As pessoas com quem você negocia.',
  },
  pipeline:{
    title:'Estágios da prospecção',
    sub:'Seus leads por estágio.',
  },
  agenda:{
    title:'Fila de contato',
    sub:'Quem contatar hoje. Comece pelas atrasadas.',
  },
  followups:{
    title:'Atividades',
    sub:'Tarefas, reuniões, ligações e e-mails marcados.',
  },
  dashboard:{
    title:'Indicadores da prospecção',
    sub:'Ligações, contatos e reuniões do período.',
  },
  conversas:{
    title:'Conversas',
    sub:'WhatsApp com os leads.',
  },
  chat:{
    title:'Assistente',
    sub:'Pergunte sobre o pipeline. Use @ para citar um lead.',
  },
  history:{
    title:'Empresas',
    sub:'Todas as empresas analisadas.',
  },
  settings:{
    title:'Configurações',
    sub:'Conta, equipe, cadastros e integrações.',
  },
};

function showView(v){
  document.querySelectorAll('.view').forEach(s=>s.classList.toggle('active',s.id==='view-'+v));
  const route=v==='search'?'':v;
  document.querySelectorAll('[data-route]').forEach(b=>b.classList.toggle('active',b.dataset.route===route));
  const meta=VIEW_META[v]||VIEW_META.search;
  const t=document.getElementById('tb-title'),s=document.getElementById('tb-sub');
  if(t)t.textContent=meta.title;
  if(s)s.textContent=meta.sub;
  // Só as ações da tela atual ficam visíveis — nada de botão sem contexto.
  document.querySelectorAll('.tb-slot').forEach(el=>el.classList.toggle('active',el.dataset.slot===v));
  window.scrollTo({top:0});
}

function applyRoute(troca){
  // Um orçamento com alterações se salva antes de a tela trocar, ou segura a troca.
  if(troca?.oldURL&&typeof quoteLeave==='function'&&!quoteLeave(troca.oldURL))return;
  let h=location.hash.slice(1);
  // O simulador virou a "conversa de teste" dentro de Conversas — link/aba
  // salva do endereço antigo continua levando a algum lugar útil.
  if(h==='simulador')h='conversas';
  if(h.startsWith('lead-')){
    const id=parseInt(h.slice(5),10);
    if(!_profile){_pendingRoute=h;showView('search');openAuthModal();return;}
    showView('search');
    if(id)openLead(id);
    return;
  }
  if(/^negocio-\d+$/.test(h)&&typeof loadDeal==='function'){
    if(!_profile){_pendingRoute=h;showView('search');openAuthModal();return;}
    showView('negocios');
    loadDeal(Number(h.slice(8)));
    return;
  }
  if(/^contato-\d+$/.test(h)&&typeof loadContact==='function'){
    if(!_profile){_pendingRoute=h;showView('search');openAuthModal();return;}
    showView('contatos');
    loadContact(Number(h.slice(8)));
    return;
  }
  if(/^orcamento-\d+$/.test(h)&&typeof loadQuote==='function'){
    if(!_profile){_pendingRoute=h;showView('search');openAuthModal();return;}
    showView('orcamentos');
    loadQuote(Number(h.slice(10)));
    return;
  }
  if(/^convite-[\w-]+$/.test(h)&&typeof openInvite==='function'){
    showView('convite');
    openInvite(h.slice(8));
    return;
  }
  if(!ROUTES.includes(h))h='';
  if(h&&!_profile){
    _pendingRoute=h;
    history.replaceState(null,'',location.pathname);
    showView('search');openAuthModal();
    return;
  }
  showView(h||'search');
  if(h==='lote')loadLote();
  else if(h==='import')loadImport();
  // A grade vive em sheet.js: se o arquivo não carregou, a view não trava a navegação.
  else if(h==='sheet'&&typeof loadSheet==='function')loadSheet();
  else if(h==='inicio'&&typeof loadInicio==='function')loadInicio();
  else if(h==='produtos'&&typeof loadProducts==='function')loadProducts();
  else if(h==='orcamentos'&&typeof loadQuotes==='function')loadQuotes();
  else if(h==='relatorios'&&typeof loadReports==='function')loadReports();
  else if(h==='agendamento')loadBooking(document.getElementById('agendamento-body'));
  else if(h==='captacao')loadLeadForms(document.getElementById('captacao-body'));
  else if(h==='dashboard')loadDashboard();
  else if(h==='pipeline')loadPipeline();
  else if(h==='negocios'&&typeof loadDeals==='function')loadDeals();
  else if(h==='contatos'&&typeof loadContacts==='function')loadContacts();
  else if(h==='agenda')loadAgenda();
  else if(h==='followups'&&typeof loadActivities==='function')loadActivities();
  else if(h==='conversas')loadConversas();
  else if(h==='chat')loadChat();
  else if(h==='history')loadHistory();
  else if(h==='settings')loadSettings();
}
window.addEventListener('hashchange',applyRoute);

function focusSearch(){
  if(matchMedia('(pointer: coarse)').matches)return; // não abre teclado no mobile
  document.getElementById('domain-input')?.focus();
}

/* Fecha a ficha aberta e devolve a tela de busca ao estado inicial. */
function clearResult(){
  currentLeadId=null;currentLeadData=null;
  hideResults();hideError();
  if(location.hash.startsWith('#lead-'))history.replaceState(null,'',location.pathname);
  const input=document.getElementById('domain-input');
  if(input)input.value='';
  focusSearch();
  window.scrollTo({top:0,behavior:'smooth'});
}

/* ══════ ÚLTIMAS ANÁLISES (preenche a tela antes da primeira busca) ══════ */
async function loadRecent(){
  const block=document.getElementById('recent-block');
  const grid=document.getElementById('recent-grid');
  if(!block||!grid||!_profile)return;
  try{
    const resp=await authFetch('/api/leads?per_page=6');
    if(!resp.ok)return;
    const leads=await resp.json();
    if(!leads.length){block.style.display='none';return;}
    grid.innerHTML=leads.slice(0,6).map(l=>{
      const name=l.company_name||l.domain||'—';
      const when=l.created_at?new Date(l.created_at).toLocaleDateString('pt-BR',{day:'2-digit',month:'2-digit'}):'';
      const stage=l.stage||'novo';
      return `<button class="recent-card" onclick="loadLeadIntoView(${l.id})" title="Abrir a ficha de ${esc(name)}">
        ${logoHtml(l.domain,name,'lg')}
        <span class="recent-txt">
          <span class="recent-name">${esc(name)}</span>
          <span class="recent-meta">${esc(l.domain||'')}</span>
        </span>
        <span class="recent-side">
          <span class="stage-chip" data-stage="${esc(stage)}">${esc(STAGE_LABELS[stage]||stage)}</span>
          ${tierBadgeHtml(l)}
          <span class="recent-date">${esc(when)}</span>
          <svg class="recent-chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>
        </span>
      </button>`;
    }).join('');
    // Só aparece quando não há uma ficha aberta ocupando a tela
    const hasResult=document.getElementById('view-search')?.classList.contains('has-result');
    block.style.display=hasResult?'none':'block';
  }catch(_){}
}

/* ══════ ENRICH ══════ */
async function enrich(){
  const input=document.getElementById('domain-input');
  const domain=input.value.trim();
  if(!domain){showError('Digite o site da empresa, como nubank.com.br.');return;}
  const token=await getToken();
  if(!token){openAuthModal();return;}
  document.getElementById('cnpj-busca')?.remove();
  if(/^[0-9a-z]{2}\.?[0-9a-z]{3}\.?[0-9a-z]{3}\/?[0-9a-z]{4}-?\d{2}$/i.test(domain)){
    hideError();hideResults();
    const alvo=document.createElement('div');
    alvo.id='cnpj-busca';
    document.getElementById('search-layout').after(alvo);
    cnpjCard(alvo,{cnpj:domain.toUpperCase()});
    return;
  }
  setLoading(true);hideError();hideResults();startLoad();
  try{
    const resp=await authFetch('/api/enrich',{method:'POST',body:JSON.stringify({domain})});
    const json=await resp.json();
    if(!resp.ok){showError(json.detail||'Não foi possível analisar este site. Tente de novo.');return;}
    if(!json.success||!json.data){showError(json.message||'Não foi possível coletar dados.');return;}
    renderResult(json.data,true);
    if(json.data.id)history.replaceState(null,'','#lead-'+json.data.id);
  }catch(e){
    if(e.message==='not_authenticated')return;
    // Um erro de render (elemento que sumiu da ficha, campo inesperado na
    // resposta) caia no mesmo catch da falha de rede e virava "erro de
    // conexao" — mensagem que mandava o usuario olhar para o lugar errado.
    // TypeError/ReferenceError so acontecem no nosso proprio codigo.
    console.error('enrich:',e);
    const bug=(e instanceof TypeError)||(e instanceof ReferenceError);
    showError(bug
      ? 'Não foi possível mostrar a ficha. Recarregue a página.'
      : 'Sem conexão com o servidor. Tente de novo.');
  }finally{setLoading(false);stopLoad();}
}


/* ══════ REGISTRO DE LIGAÇÕES ══════ */
function toggleMeetRow(){
  const el=document.getElementById('meet-row');
  if(el)el.style.display=el.style.display==='none'?'flex':'none';
}

async function logCall(outcome){
  if(!currentLeadId)return;
  const body={type:'call',outcome};
  if(outcome==='meeting_scheduled'){
    const w=document.getElementById('meet-when').value;
    if(!w){document.getElementById('meet-when').focus();return;}
    body.meeting_at=new Date(w).toISOString();
  }
  const fb=document.getElementById('call-feedback');
  try{
    const resp=await authFetch(`/api/leads/${currentLeadId}/activities`,{method:'POST',body:JSON.stringify(body)});
    const json=await resp.json();
    if(!resp.ok){fb.textContent=json.detail||'Não foi possível registrar. Tente de novo.';fb.classList.add('show');return;}
    const meeting=(json.derived||[]).find(d=>d.type==='meeting');
    const ics=meeting?` <a href="#" onclick="downloadIcs(${meeting.id});return false">Baixar convite .ics</a>`:'';
    fb.innerHTML=`${esc(json.message)}${ics}`;
    fb.classList.add('show');
    if(outcome==='meeting_scheduled')document.getElementById('meet-row').style.display='none';
    loadTimeline();loadTodayFollowupsCount();
  }catch(e){if(e.message!=='not_authenticated'){fb.textContent='Sem conexão. Tente de novo.';fb.classList.add('show');}}
}

async function downloadIcs(activityId){
  const token=await getToken();if(!token)return;
  const resp=await fetch(`/api/activities/${activityId}/ics`,{headers:{Authorization:`Bearer ${token}`}});
  if(!resp.ok){alert('Não foi possível gerar o convite.');return;}
  const blob=await resp.blob();
  const url=URL.createObjectURL(blob);
  const a=document.createElement('a');
  a.href=url;a.download=`leadenricher_${activityId}.ics`;
  document.body.appendChild(a);a.click();
  setTimeout(()=>{URL.revokeObjectURL(url);a.remove();},1000);
}

/* ══════ VIEW: ANÁLISE EM LOTE ══════
   O lote não roda sozinho no servidor: cada chamada de /run processa uma
   rodada curta e devolve quantos faltam. Quem pede a próxima rodada é esta
   tela — assim nenhuma requisição chega perto do limite de tempo da função, e
   o progresso aparece de verdade em vez de um spinner de dois minutos. */
let _loteId=null;      // lote em andamento
let _loteRodando=false;

function loadLote(){
  atualizarContagemLote();
  carregarLotesRecentes();
}

/* Conta quantos domínios plausíveis há no texto — feedback antes de enviar. */
function contarDominios(texto){
  const vistos=new Set();
  (texto||'').split(/[\n,;\t|]+/).forEach(p=>{
    const t=(p||'').trim().replace(/^https?:\/\//,'').replace(/^www\./,'').split('/')[0].toLowerCase();
    if(t.includes('.')&&!t.includes(' '))vistos.add(t.includes('@')?t.split('@')[1]:t);
  });
  return vistos.size;
}

function atualizarContagemLote(){
  const el=document.getElementById('lote-count');
  const input=document.getElementById('lote-input');
  if(!el||!input)return;
  const n=contarDominios(input.value);
  el.textContent=n?`${n} ${n===1?'domínio':'domínios'}`:'';
}

async function iniciarLote(){
  const input=document.getElementById('lote-input');
  const fb=document.getElementById('lote-feedback');
  const texto=(input.value||'').trim();
  if(!texto){fb.className='set-feedback err';fb.textContent='Cole os domínios ou envie um CSV.';return;}

  const btn=document.getElementById('lote-start');
  btn.disabled=true;fb.className='set-feedback';fb.textContent='Criando o lote…';
  try{
    const resp=await authFetch('/api/batches',{method:'POST',body:JSON.stringify({text:texto})});
    const json=await resp.json();
    if(!resp.ok){fb.className='set-feedback err';fb.textContent=json.detail||'Não foi possível criar o lote. Tente de novo.';return;}

    _loteId=json.batch_id;
    fb.className='set-feedback ok';
    fb.textContent=json.message;
    document.getElementById('lote-progress-panel').style.display='block';
    renderProgressoLote(json.progresso||{total:json.total,concluidos:0,na_fila:json.total,rodando:0,com_erro:0,finalizado:false,itens:[]});
    processarLote();
  }catch(e){
    if(e.message!=='not_authenticated'){fb.className='set-feedback err';fb.textContent='Sem conexão. Tente de novo.';}
  }finally{btn.disabled=false;}
}

/* Pede rodadas em sequência até a fila esvaziar (ou o usuário pausar). */
async function processarLote(){
  if(!_loteId||_loteRodando)return;
  _loteRodando=true;
  document.getElementById('lote-stop').textContent='Pausar';
  try{
    while(_loteRodando&&_loteId){
      const resp=await authFetch(`/api/batches/${_loteId}/run`,{method:'POST'});
      if(!resp.ok)break;
      const json=await resp.json();
      renderProgressoLote(json.progresso);
      if(json.progresso.finalizado||json.remaining===0)break;
    }
  }catch(_){ }
  finally{
    _loteRodando=false;
    document.getElementById('lote-stop').textContent='Retomar';
    carregarLotesRecentes();
  }
}

function pararLote(){
  if(_loteRodando){_loteRodando=false;return;}
  processarLote();
}

const LOTE_RESULT_LABEL={
  enriched:['Pronto','ok'],partial:['Incompleto','warn'],cached:['Já analisado','ok'],
  failed:['Sem dados','warn'],error:['Erro','err'],
};

function renderProgressoLote(p){
  if(!p)return;
  const pct=p.total?Math.round((p.concluidos/p.total)*100):0;
  document.getElementById('lote-bar').style.width=pct+'%';
  document.getElementById('lote-progress-title').textContent=
    p.finalizado?'Lote concluído':`Analisando ${p.concluidos} de ${p.total}`;
  document.getElementById('lote-progress-sub').textContent=
    `${p.na_fila} na fila · ${p.com_erro} com erro`;

  const itens=document.getElementById('lote-items');
  itens.innerHTML=(p.itens||[]).map(item=>{
    const [rotulo,classe]=LOTE_RESULT_LABEL[item.result]||
      (item.status==='running'?['Analisando…','']:['Na fila','']);
    const link=item.lead_id?`<button class="btn-link" onclick="loadLeadIntoView(${item.lead_id})">Ver ficha →</button>`:'';
    return `<div class="lote-item">
      <span class="lote-item-dom">${logoHtml(item.domain,item.domain,'sm')}${esc(item.domain||'')}</span>
      <span class="lote-item-st ${classe}">${rotulo}</span>
      ${link}
    </div>`;
  }).join('');
}

async function carregarLotesRecentes(){
  const painel=document.getElementById('lote-recent-panel');
  const alvo=document.getElementById('lote-recent');
  if(!alvo)return;
  try{
    const resp=await authFetch('/api/batches');
    if(!resp.ok)return;
    const lotes=await resp.json();
    if(!lotes.length){painel.style.display='none';return;}
    painel.style.display='block';
    alvo.innerHTML=lotes.map(l=>{
      const retomar=l.finalizado?'':`<button class="btn-link" onclick="retomarLote('${l.batch_id}')">Retomar →</button>`;
      return `<div class="set-row">
        <span class="set-lbl">${l.concluidos} de ${l.total}${l.com_erro?` · ${l.com_erro} com erro`:''}</span>
        <span class="set-val">${l.finalizado?'Concluído':`${l.na_fila} na fila`} ${retomar}</span>
      </div>`;
    }).join('');
  }catch(_){ }
}

async function retomarLote(batchId){
  _loteId=batchId;
  document.getElementById('lote-progress-panel').style.display='block';
  try{
    const resp=await authFetch(`/api/batches/${batchId}`);
    if(resp.ok)renderProgressoLote(await resp.json());
  }catch(_){ }
  processarLote();
}

/* ══════ VIEW: DASHBOARD ══════ */
const STAGE_LABELS={novo:'Novo',contatado:'Contatado',reuniao_agendada:'Reunião agendada',oportunidade:'Oportunidade',ganho:'Ganho',perdido:'Perdido'};
const STAGE_ORDER=['novo','contatado','reuniao_agendada','oportunidade','ganho','perdido'];

let _dashDays=30;

function setDashPeriod(days){
  _dashDays=days;
  document.querySelectorAll('.seg-btn[data-days]').forEach(b=>b.classList.toggle('active',+b.dataset.days===days));
  loadDashboard();
}

async function loadDashboard(){
  const body=document.getElementById('dashboard-body');
  body.innerHTML='<div class="panel"><div class="muted-box">Carregando…</div></div>';
  try{
    const resp=await authFetch(`/api/dashboard/metrics?days=${_dashDays}`);
    const m=await resp.json();
    if(!resp.ok){body.innerHTML='<div class="panel"><div class="muted-box">Não foi possível carregar. Tente de novo.</div></div>';return;}
    document.getElementById('dash-period').textContent=`Últimos ${m.period_days} dias`;
    if(!m.leads_pesquisados){
      body.innerHTML=`<div class="panel"><div class="muted-box">
        Sem dados neste período.
        <a class="empty-cta" href="#" onclick="nav('');focusSearch();return false">Analisar empresa</a>
      </div></div>`;
      return;
    }
    const pct=v=>Math.round(v*100)+'%';
    // O que cada número mede fica no tooltip: na tela, só o valor e o nome.
    const kpi=(val,lbl,desc,warn)=>`<div class="kpi${warn?' warn':''}" title="${esc(desc)}">
      <span class="kpi-val">${val}</span>
      <span class="kpi-lbl">${lbl}</span>
    </div>`;
    const funilMax=Math.max(1,...STAGE_ORDER.map(s=>m.funil_por_estagio[s]||0));
    const funil=STAGE_ORDER.map(s=>{
      const v=m.funil_por_estagio[s]||0;
      return `<div class="fn-row"><span class="fn-lbl">${STAGE_LABELS[s]}</span><div class="fn-track"><div class="fn-bar" style="width:${Math.max(2,(v/funilMax)*100)}%"></div></div><span class="fn-val">${v}</span></div>`;
    }).join('');

    const dicas=[];
    const atr=m.followups_atrasados;
    if(atr)dicas.push(`<b>${atr} ${atr===1?'tarefa atrasada':'tarefas atrasadas'}.</b> <a class="btn-link" href="#followups">Ver tarefas</a>`);
    if(!m.ligacoes_realizadas)dicas.push('Nenhuma ligação registrada. Registre na ficha do lead.');
    if(m.ligacoes_realizadas&&m.taxa_contato<0.2)dicas.push('Poucos atendimentos. Tente outro horário ou outro cargo.');
    if((m.funil_por_estagio.novo||0)>5)dicas.push(`<b>${m.funil_por_estagio.novo} leads em "Novo"</b> ainda sem contato.`);
    if(!dicas.length)dicas.push('Tudo em dia.');

    body.innerHTML=`
      <div id="dash-tiers"></div>
      <div class="kpi-grid">
        ${kpi(m.leads_pesquisados,'Leads analisados','Empresas analisadas no período')}
        ${kpi(m.ligacoes_realizadas,'Ligações','Tentativas registradas na ficha do lead')}
        ${kpi(pct(m.taxa_contato),'Taxa de contato','Ligações em que você falou com alguém')}
        ${kpi(pct(m.taxa_reuniao),'Taxa de reunião','Ligações que terminaram em reunião marcada')}
        ${kpi(pct(m.conversao_oportunidade),'Viraram oportunidade','Leads que chegaram a oportunidade ou ganho')}
        ${kpi(m.followups_pendentes+(m.followups_atrasados?` <small>(${m.followups_atrasados} ${m.followups_atrasados===1?'atrasada':'atrasadas'})</small>`:''),'Tarefas abertas','Tarefas em aberto na sua fila',m.followups_atrasados>0)}
      </div>
      <div class="dash-cols">
        <div class="panel panel-pad">
          <div class="dash-sec-title">Funil por estágio</div>
          <div class="funnel">${funil}</div>
        </div>
        <div class="panel panel-pad">
          <div class="dash-sec-title">O que fazer agora</div>
          <div class="next-list">
            ${dicas.map(d=>`<div class="next-item"><span class="next-dot"></span><span>${d}</span></div>`).join('')}
          </div>
        </div>
      </div>`;
    loadDashTiers();
  }catch(e){if(e.message!=='not_authenticated')body.innerHTML='<div class="panel"><div class="muted-box">Sem conexão. Tente de novo.</div></div>';}
}

/* ══════ VIEW: PIPELINE (KANBAN) ══════ */
/* O que cada coluna significa — o vendedor não deveria ter que deduzir. */
const STAGE_DESC={
  novo:'Analisado, ainda sem contato',
  contatado:'Já houve tentativa de contato',
  reuniao_agendada:'Reunião marcada com data',
  oportunidade:'Proposta ou negociação em andamento',
  ganho:'Fechou negócio',
  perdido:'Sem interesse ou fora do perfil',
};

async function loadPipeline(){
  const body=document.getElementById('pipeline-body');
  body.innerHTML='<div class="panel"><div class="muted-box">Carregando…</div></div>';
  try{
    const resp=await authFetch('/api/leads?per_page=100');
    const leads=await resp.json();
    if(!resp.ok){body.innerHTML='<div class="panel"><div class="muted-box">Não foi possível carregar. Tente de novo.</div></div>';return;}
    if(!leads.length){
      body.innerHTML=`<div class="panel"><div class="muted-box">
        Nenhum lead no pipeline ainda.<br/>
        Toda empresa analisada entra automaticamente na coluna "Novo".
        <a class="empty-cta" href="#" onclick="nav('');focusSearch();return false">Analisar um domínio</a>
      </div></div>`;
      return;
    }
    const byStage={};STAGE_ORDER.forEach(s=>byStage[s]=[]);
    leads.forEach(l=>{(byStage[l.stage||'novo']||byStage.novo).push(l)});
    body.innerHTML=`<div class="kanban-wrap"><div class="kanban">${STAGE_ORDER.map(stage=>{
      const i=STAGE_ORDER.indexOf(stage);
      const cards=byStage[stage].map(l=>{
        const nome=esc(l.company_name||l.domain||'—');
        const left=i>0
          ? `<button class="kb-move" title="Mover para ${STAGE_LABELS[STAGE_ORDER[i-1]]}" onclick="moveLead(${l.id},'${STAGE_ORDER[i-1]}')">◀ Voltar</button>`
          : '<span class="kb-move ghost">◀ Voltar</span>';
        const right=i<STAGE_ORDER.length-1
          ? `<button class="kb-move" title="Mover para ${STAGE_LABELS[STAGE_ORDER[i+1]]}" onclick="moveLead(${l.id},'${STAGE_ORDER[i+1]}')">Avançar ▶</button>`
          : '<span class="kb-move ghost">Avançar ▶</span>';
        // Uma linha por dado que existir, cada uma com seu ícone — como no CRM de referência.
        const linhas=[
          l.domain&&[KB_IC.site,esc(l.domain)],
          l.sector&&[KB_IC.setor,esc(l.sector)],
          _empTxt(l)&&[KB_IC.porte,`${esc(_empTxt(l))} funcionários`],
          l.created_at&&[KB_IC.data,`Analisado em ${new Date(l.created_at).toLocaleDateString('pt-BR')}`],
        ].filter(Boolean).map(([ic,txt])=>`<div class="kb-line">${ic}<span>${txt}</span></div>`).join('');
        const busca=esc(`${l.company_name||''} ${l.domain||''} ${l.sector||''}`.toLowerCase());
        return `<div class="kb-card" draggable="true" data-lead-id="${l.id}" data-busca="${busca}" ondragstart="dragStart(event)" title="Arraste para outra coluna para mudar o estágio">
          <div class="kb-card-top">${logoHtml(l.domain,l.company_name,'sm')}<button class="kb-name" onclick="loadLeadIntoView(${l.id})" title="Abrir a ficha de ${nome}">${nome}</button>${tierBadgeHtml(l)}</div>
          <div class="kb-lines">${linhas}</div>
          <div class="kb-card-actions">${left}${right}</div>
        </div>`;
      }).join('')||'<div class="kb-empty">Nenhum lead aqui</div>';
      // Lead novo nasce de uma análise: o "+" da primeira coluna leva para a busca.
      const novo=stage==='novo'
        ? `<button class="kb-add" onclick="nav('');focusSearch()" title="Analisar um domínio; a empresa entra nesta coluna">+ Analisar empresa</button>`
        : '';
      return `<div class="kb-col" data-stage="${stage}" ondrop="dragDropCol(event)" ondragover="dragOverCol(event)" ondragleave="dragLeaveCol(event)">
        <div class="kb-col-hdr" title="${esc(STAGE_DESC[stage]||'')}">
          <div class="kb-col-name"><span class="kb-dot" aria-hidden="true"></span>${STAGE_LABELS[stage]} <span class="kb-count">${byStage[stage].length}</span></div>
          <div class="kb-col-desc">${STAGE_DESC[stage]||''}</div>
        </div><div class="kb-cards">${cards}</div>${novo}</div>`;
    }).join('')}</div></div>`;
    document.querySelectorAll('.kb-card').forEach(c=>{
      c.addEventListener('dragend',()=>{c.classList.remove('dragging');document.querySelectorAll('.kb-col.drag-over').forEach(k=>k.classList.remove('drag-over'));});
    });
    filterPipeline(_plBusca);
  }catch(e){if(e.message!=='not_authenticated')body.innerHTML='<div class="panel"><div class="muted-box">Sem conexão. Tente de novo.</div></div>';}
}

const KB_IC={
  site:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a14 14 0 0 1 0 18a14 14 0 0 1 0-18"/></svg>',
  setor:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="7" width="18" height="13" rx="2"/><path d="M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2"/></svg>',
  porte:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7"/><path d="M18 14a6.5 6.5 0 0 1 3.5 6"/></svg>',
  data:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="17" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>',
};

/* Busca do pipeline: só esconde cartões na tela, sem nova chamada à API.
   Fica guardada para sobreviver ao recarregamento depois de mover um lead. */
let _plBusca='';
function filterPipeline(q){
  _plBusca=(q||'').trim().toLowerCase();
  document.querySelectorAll('.kb-col').forEach(col=>{
    let visiveis=0;
    col.querySelectorAll('.kb-card').forEach(c=>{
      const ok=!_plBusca||c.dataset.busca.includes(_plBusca);
      c.hidden=!ok;if(ok)visiveis++;
    });
    const n=col.querySelector('.kb-count');
    const total=col.querySelectorAll('.kb-card').length;
    if(n)n.textContent=_plBusca?`${visiveis}/${total}`:total;
  });
}

let draggedCard=null;
function dragStart(e){draggedCard=e.target.closest('.kb-card');draggedCard?.classList.add('dragging');}
function dragOverCol(e){e.preventDefault();e.currentTarget.classList.add('drag-over');}
function dragLeaveCol(e){if(!e.currentTarget.contains(e.relatedTarget))e.currentTarget.classList.remove('drag-over');}
function dragDropCol(e){
  e.preventDefault();
  const col=e.currentTarget;col.classList.remove('drag-over');
  if(!draggedCard)return;
  const leadId=parseInt(draggedCard.dataset.leadId,10);
  draggedCard=null;
  moveLead(leadId,col.dataset.stage);
}

async function moveLead(id,stage){
  try{
    await authFetch(`/api/leads/${id}/stage`,{method:'PATCH',body:JSON.stringify({stage})});
    loadPipeline();
  }catch(_){}
}

/* ══════ INTEGRAÇÕES (IA + CRM) ══════ */
let _integr=null;
async function loadIntegrations(){
  try{
    const resp=await authFetch('/api/integrations/status');
    if(resp.ok)_integr=await resp.json();
  }catch(_){_integr=null;}
}

const IC_SPARK='<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3l1.9 5.7L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.3z"/></svg>';
const IC_PUSH='<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 14v5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/><polyline points="7 8 12 3 17 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>';
const IC_PHONE='<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/></svg>';
const IC_CHAT='<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>';

/* ══════ SOBRE A EMPRESA (resumo por IA) ══════
   Só a empresa que a pessoa acabou de pesquisar ganha resumo sozinha, e depois
   de a ficha já estar na tela. Ficha antiga sem resumo espera o clique: abrir
   uma lista inteira não pode gastar IA. O resumo guardado não gasta nada, mas
   vem pela mesma rota porque é o servidor que o devolve limpo. */
const _resumoBusy={};   // leadId → pedido em andamento
const _resumoBtn=(txt,force)=>`<button type="button" class="btn-link" onclick="genAiSummary(${force?'true':'false'})">${txt}</button>`;
const _resumoEspera=(txt)=>`<p class="ai-loading"><span class="spinner" aria-hidden="true"></span>${txt}</p>`;
const RESUMO_DESLIGADO='<p class="ai-loading">O resumo por IA não está ligado neste servidor.</p>';

function _resumoTexto(txt){
  const refazer=_integr&&_integr.ai?`<div class="ai-foot"><span>Escrito por IA com os dados desta ficha.</span>${_resumoBtn('Gerar de novo',true)}</div>`:'';
  return `<p class="ai-text">${esc(txt)}</p>${refazer}`;
}

/* Quem estava com o foco no botão que sumiu continua na área, e não no topo da página. */
function _resumoPinta(leadId,html,ocupado){
  const box=document.getElementById('ai-box');
  if(!box||currentLeadId!==leadId)return;
  const foco=box.contains(document.activeElement);
  box.setAttribute('aria-busy',ocupado?'true':'false');
  box.innerHTML=html;
  if(foco)box.focus();
}

function renderSobre(data,novo){
  if(_resumoBusy[data.id])_resumoPinta(data.id,_resumoEspera('Escrevendo o resumo…'),true);
  else if(data.ai_summary||(novo&&!(_integr&&_integr.ai===false)))genAiSummary(false);
  else if(_integr&&_integr.ai===false)_resumoPinta(data.id,RESUMO_DESLIGADO);
  else _resumoPinta(data.id,`<p class="ai-loading">Esta empresa ainda não tem resumo.</p>${_resumoBtn('Gerar resumo')}`);
}

async function genAiSummary(force){
  const id=currentLeadId;
  if(!id||_resumoBusy[id])return;
  const anterior=(currentLeadData&&currentLeadData.ai_summary)||'';
  _resumoBusy[id]=true;
  _resumoPinta(id,_resumoEspera(anterior&&!force?'Carregando…':'Escrevendo o resumo…'),true);
  let html;
  try{
    const resp=await authFetch(`/api/leads/${id}/ai-summary${force?'?force=true':''}`,{method:'POST'});
    const json=await _jsonOrNull(resp);
    if(resp.ok&&json&&json.summary){
      if(currentLeadData&&currentLeadData.id===id)currentLeadData.ai_summary=json.summary;
      html=_resumoTexto(json.summary);
    }else if(resp.status===503)html=RESUMO_DESLIGADO;
    else if(resp.status===422)html=`<p class="ai-loading">${esc(_detailMsg(json,'Faltam dados para resumir esta empresa.'))}</p>`;
    else html=`<p class="ai-loading ai-err">Não foi possível gerar o resumo.</p>${_resumoBtn('Tentar de novo',force)}`;
  }catch(e){
    if(e.message==='not_authenticated'){html='';return;}
    html=`<p class="ai-loading ai-err">Sem conexão.</p>${_resumoBtn('Tentar de novo',force)}`;
  }finally{
    delete _resumoBusy[id];
    // Refazer que falhou não apaga o resumo que já estava bom.
    _resumoPinta(id,(force&&anterior&&!html.includes('ai-text')?`<p class="ai-text">${esc(anterior)}</p>`:'')+html);
  }
}

/* Quadros de outros arquivos: um que falhe não leva a ficha junto. */
function _encaixe(id,nome,opts){
  const el=document.getElementById(id);
  if(!el||typeof window[nome]!=='function')return;
  try{window[nome](el,opts);}catch(e){console.error(nome,e);el.innerHTML='';}
}

/* Abre a Planilha em "todas as empresas", já na linha desta: por padrão ela
   abre no último arquivo importado, onde a empresa pesquisada não está. */
function verNaPlanilha(){
  const d=currentLeadData||{};
  if(typeof _sh!=='undefined')
    Object.assign(_sh,{batch:{id:'all'},loaded:false,page:1,only:null,sort:null,q:d.domain||d.company_name||''});
  nav('sheet');
}

async function pushToCrm(){
  if(!currentLeadId)return;
  const fb=document.getElementById('call-feedback');
  fb.textContent='Enviando ao CRM...';fb.classList.add('show');
  try{
    const resp=await authFetch(`/api/leads/${currentLeadId}/push`,{method:'POST'});
    const json=await resp.json();
    fb.textContent=resp.ok?'✓ Enviado ao CRM.':(json.detail||'Não foi possível enviar ao CRM.');
    if(resp.ok)loadTimeline();
  }catch(e){if(e.message!=='not_authenticated')fb.textContent='Sem conexão. Tente de novo.';}
}

/* ══════ TIMELINE ══════ */
const ACT_LABELS={call:'Ligação',voicemail:'Caixa postal',no_answer:'Sem resposta',meeting:'Reunião',note:'Nota',followup:'Follow-up',task:'Tarefa',email:'E-mail',whatsapp:'WhatsApp',crm_push:'Envio ao CRM'};
/* Etapas da cadência (ActivityOut.step) no idioma do vendedor. */
const STEP_LABELS={
  primeiro_contato:'1º contato',
  tentativa_2:'2ª tentativa',
  tentativa_3:'3ª tentativa',
  contato_alternativo:'Mapear contato alternativo',
  reuniao_qualificacao:'Reunião de qualificação',
  proposta:'Proposta comercial',
  aquec_email_1:'Aquecimento — e-mail 1',
  aquec_email_2:'Aquecimento — e-mail 2',
  aquec_email_3:'Aquecimento — e-mail 3',
  aquec_whatsapp:'Aquecimento — WhatsApp',
};
const OUT_LABELS={no_answer:'não atendeu',busy:'ocupado',voicemail:'caixa postal',talked:'conversou',meeting_scheduled:'reunião agendada'};

async function loadTimeline(){
  if(!currentLeadId)return;
  const box=document.getElementById('timeline-box');
  if(!box)return;
  try{
    const resp=await authFetch(`/api/leads/${currentLeadId}/activities`);
    const acts=await resp.json();
    if(!acts.length){box.style.display='none';return;}
    box.style.display='block';
    const tl=acts.map(a=>{
      const cls=a.type==='meeting'?' ok':(a.outcome==='no_answer'||a.outcome==='busy'?' warn':'');
      const pendente=!a.completed_at&&a.due_at;
      // Nota não tem prazo nem conclusão: vale a data em que foi escrita.
      const when=a.completed_at?new Date(a.completed_at).toLocaleDateString('pt-BR'):(a.due_at?'previsto para '+new Date(a.due_at).toLocaleDateString('pt-BR'):(a.created_at?new Date(a.created_at).toLocaleDateString('pt-BR'):''));
      const tipo=ACT_LABELS[a.type]||a.type;
      // Etapa da cadência vem primeiro: "2ª tentativa · Ligação" diz mais que "Ligação".
      const label=STEP_LABELS[a.step]?`${STEP_LABELS[a.step]} · ${tipo}`:tipo;
      const out=a.outcome?(OUT_LABELS[a.outcome]||a.outcome):'';
      return `<div class="tl-item${cls}${pendente?' open':''}"><span class="tl-dot"></span><span class="tl-content"><span><strong>${esc(label)}</strong>${out?' · '+esc(out):''}${when?' · '+esc(when):''}</span>${a.notes?`<small>${esc(a.notes)}</small>`:''}</span></div>`;
    }).join('');
    box.innerHTML=`<div class="tl-title">Atividade</div><div class="timeline-rail">${tl}</div>`;
  }catch(_){}
}

/* Nota livre na ficha: vira uma atividade "note" sem prazo — não entra em
   nenhuma fila (todas exigem due_at) e aparece na lista de Atividade. */
async function addLeadNote(){
  const ta=document.getElementById('note-text');
  const fb=document.getElementById('note-fb');
  const btn=document.getElementById('note-add');
  const txt=(ta&&ta.value||'').trim();
  if(!currentLeadId||!ta)return;
  if(!txt){fb.textContent='Escreva a nota antes de salvar.';ta.focus();return;}
  btn.disabled=true;fb.textContent='Salvando…';
  try{
    const resp=await authFetch(`/api/leads/${currentLeadId}/activities`,{method:'POST',body:JSON.stringify({type:'note',notes:txt})});
    if(!resp.ok){const j=await resp.json().catch(()=>({}));fb.textContent=j.detail||'Não foi possível salvar a nota.';return;}
    ta.value='';fb.textContent='Nota salva.';
    loadTimeline();
  }catch(e){if(e.message!=='not_authenticated')fb.textContent='Sem conexão. Tente de novo.';}
  finally{btn.disabled=false;}
}

/* ══════ RENDER RESULT ══════ */
async function openLead(leadId){
  try{
    const resp=await authFetch(`/api/leads/${leadId}`);
    if(!resp.ok){showError('Lead não encontrado.');return;}
    const lead=await resp.json();
    hideError();
    renderResult(lead);
  }catch(_){}
}

function loadLeadIntoView(leadId){
  const h='lead-'+leadId;
  if(location.hash.slice(1)===h){showView('search');openLead(leadId);}
  else location.hash=h;
}

/* Site que recusou o robô (403, 429, desafio anti-bot) deixa setor,
   localização e descrição vazios — exatamente como uma empresa sobre a qual
   não há nada publicado. A ficha precisa dizer qual dos dois casos é: no
   primeiro, o dado existe e vale abrir o site na mão. */
const BLOCK_LABELS={
  http_403:'o site recusou a leitura automática (HTTP 403)',
  http_429:'o site limitou o número de acessos (HTTP 429)',
  http_451:'o site bloqueou o acesso por motivo legal (HTTP 451)',
  bot_wall:'o site respondeu com um desafio anti-robô',
};
function blockNoteHtml(data){
  const motivo=data&&data.site_block_reason;
  if(!motivo)return'';
  const txt=BLOCK_LABELS[motivo]||'o site bloqueou a coleta automática';
  const site=_linkedinHref(data.website||data.domain);
  return `<div class="block-note">
    <span aria-hidden="true">⚠</span>
    <span><b>Dados incompletos:</b> ${esc(txt)}. Campo vazio aqui não quer dizer que a informação não existe. <a href="${esc(site)}" target="_blank" rel="noopener">Abrir o site</a></span>
  </div>`;
}

/* `novo`: a empresa acabou de ser pesquisada nesta tela. */
function renderResult(data,novo){
  currentLeadId=data.id;
  currentLeadData=data;
  setTimeout(loadTimeline,300);
  setTimeout(loadPopularContacts,500);
  // Com uma ficha na tela, o formulário encolhe e o painel de apoio sai
  document.getElementById('view-search')?.classList.add('has-result');
  const recent=document.getElementById('recent-block');
  if(recent)recent.style.display='none';
  const root=document.getElementById('results-section');root.innerHTML='';
  const smap={enriched:['Pronto','enriched'],partial:['Incompleto','partial'],failed:['Sem dados','failed']};
  const[sl,sc]=smap[data.status]||['—','partial'];
  const init=(data.company_name||data.domain||'?').trim()[0].toUpperCase();
  const fav=logoUrl(data.domain);
  const IC={
    globe:`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>`,
    li:`<svg viewBox="0 0 24 24" fill="currentColor"><path d="M20.45 20.45h-3.55v-5.57c0-1.33-.02-3.04-1.85-3.04-1.85 0-2.13 1.45-2.13 2.94v5.67h-3.55V9h3.41v1.56h.05c.48-.9 1.64-1.85 3.37-1.85 3.6 0 4.27 2.37 4.27 5.45v6.29zM5.34 7.43A2.06 2.06 0 1 1 5.34 3.3a2.06 2.06 0 0 1 0 4.13zM7.12 20.45H3.56V9h3.56v11.45z"/></svg>`,
    mail:`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"/><polyline points="22,6 12,13 2,6"/></svg>`,
    users:`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>`,
    pin:`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"/><circle cx="12" cy="10" r="3"/></svg>`,
    phone:`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/></svg>`,
    tag:`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><line x1="7" y1="7" x2="7.01" y2="7"/></svg>`,
    stage:`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9" stroke-dasharray="3 3"/></svg>`,
  };
  const cb=(conf)=>{if(!conf||conf==='none')return'';const m={verified:['OK','verified'],probable:['~','probable'],unverified:['?','unverified'],high:['OK','verified'],medium:['~','probable'],low:['?','unverified']};const[l,c]=m[conf]||[conf,'probable'];return ` <span class="conf-badge ${c}">${l}</span>`;};
  let emp='';
  if(data.employee_count){if(typeof data.employee_count==='object'){const e=data.employee_count;if(e.exact)emp=e.exact.toLocaleString('pt-BR');else if(e.min&&e.max)emp=`${e.min.toLocaleString('pt-BR')}–${e.max.toLocaleString('pt-BR')} (faixa)`;else if(e.min)emp=`${e.min.toLocaleString('pt-BR')}+ (faixa)`;else if(e.band)emp=e.band;else emp=e.raw||'';}else emp=data.employee_count;}
  const cell=(lbl,val,opts={})=>{const d=opts.delay||0;if(!val)return `<div class="data-cell" style="animation-delay:${d}ms"><span class="data-lbl">${opts.ic||''}${lbl}</span><span class="data-val muted">—</span></div>`;if(opts.isLink)return `<div class="data-cell" style="animation-delay:${d}ms"><span class="data-lbl">${opts.ic||''}${lbl}</span><a class="data-val link" href="${val}" target="_blank" rel="noopener">${esc(opts.disp||val)}</a></div>`;return `<div class="data-cell" style="animation-delay:${d}ms"><span class="data-lbl">${opts.ic||''}${lbl}</span><span class="data-val">${esc(val)}</span></div>`;};
  const ws=data.website?data.website.replace(/^https?:\/\/(www\.)?/,'').replace(/\/$/,''):'';
  const li=data.linkedin_url?data.linkedin_url.replace(/^https?:\/\/(www\.)?/,'').replace(/\/$/,''):'';
  let d=0;
  const stage=data.stage||'novo';
  const cards=[
    // Estágio primeiro, como no detalhe do CRM de referência; muda pelo Pipeline.
    `<div class="data-cell" style="animation-delay:${d+=50}ms"><span class="data-lbl">${IC.stage}Estágio</span><span class="data-val"><span class="stage-chip" data-stage="${esc(stage)}">${esc(STAGE_LABELS[stage]||stage)}</span></span></div>`,
    cell('Site',esc(_linkedinHref(data.website)),{ic:IC.globe,isLink:true,disp:ws,delay:d+=50}),
    `<div class="data-cell" style="animation-delay:${d+=50}ms"><span class="data-lbl">${IC.li}LinkedIn</span>${data.linkedin_url?`<a class="data-val link" href="${esc(_linkedinHref(data.linkedin_url))}" target="_blank" rel="noopener">${esc(li)}</a>${cb(data.linkedin_confidence)}`:`<a class="data-val link" href="https://www.google.com/search?q=${encodeURIComponent('site:linkedin.com/company "'+(data.company_name||data.domain||'')+'"')}" target="_blank" rel="noopener">Procurar no Google →</a>`}</div>`,
    cell('Funcionários',emp,{ic:IC.users,delay:d+=50}),
    cell('Localização',data.location,{ic:IC.pin,delay:d+=50}),
    cell('Setor',data.sector,{ic:IC.tag,delay:d+=50}),
  ];
  cards.push(phoneCellHtml(d+=50));
  const dns=renderInfra(data);
  root.innerHTML=`<div class="result-card">
    <div class="result-hdr">
      <div class="result-co">
        <div class="result-fav">${fav?`<img src="${fav}" onload="logoCarregou(this)" onerror="this.style.display='none'" alt=""/>`:''}${init}</div>
        <div class="result-co-txt"><div class="result-name">${esc(data.company_name||data.domain||'Empresa')}</div><div class="result-domain">${esc(data.domain||'')}</div></div>
      </div>
      <div class="result-hdr-right"><span id="result-tier-badge"></span><span class="status-pill ${sc}">${sl}</span></div>
      <div class="result-tier-reason" id="result-tier-reason" style="display:none"></div>
    </div>
    <div class="crm-slot" id="crm-slot"></div>
    <div class="crm-slot" id="quem-decide"></div>
    <section class="about" aria-labelledby="about-title">
      <h4 id="about-title">${IC_SPARK} Sobre a empresa</h4>
      <div class="about-body" id="ai-box" tabindex="-1" aria-live="polite"></div>
    </section>
    <div class="lead-actions" id="lead-actions"></div>
    <section class="np-section" id="np-section" aria-label="Próximo passo">
      <div class="np-empty">Carregando…</div>
    </section>
    <div class="sec-head"><span class="sec-num">1</span><h4>Empresa</h4></div>
    ${blockNoteHtml(data)}
    <div class="result-grid">${cards.join('')}</div>
    <div class="cnpj-slot" id="cnpj-slot"></div>
    ${dns}
    <div class="dec-section mc-section">
      <div class="mc-head">
        <div>
          <div class="dec-title"><span class="dec-icon"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg></span>Contatos do decisor</div>
          <div class="dec-sub">O contato <strong>principal</strong> é quem a Agenda chama.</div>
        </div>
        <button type="button" class="set-btn primary mc-add" id="mc-add" onclick="mcNovo()">+ Adicionar contato</button>
      </div>
      <div id="mc-list" class="mc-list"><div class="np-empty">Carregando…</div></div>
    </div>
    <div class="dec-section">
      <div class="dec-title"><span class="dec-icon"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 11l-3-3m0 0l-3 3m3-3v12"/></svg></span>Outros contatos da empresa</div>
      <div id="decisores-list" class="dec-list">
        <div class="empty-state-box">
          <div class="empty-icon"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/></svg></div>
          <div class="empty-title">Buscando contatos…</div>
        </div>
      </div>
    </div>
    <!-- Registro avulso (anterior à cadência): fica recolhido. O caminho
         principal é o painel "Próximo passo", no topo da ficha. -->
    <details class="call-legacy" id="call-legacy">
    <summary>Registrar ligação fora da cadência</summary>
    <div class="call-section">
      <div class="dec-sub">Clique no que aconteceu. Sem resposta, criamos uma tarefa de retorno.</div>
      <div class="call-row">
        <button class="call-btn" onclick="logCall('no_answer')" title="Cria um follow-up para daqui a 2 dias">Não atendeu</button>
        <button class="call-btn" onclick="logCall('busy')" title="Cria um follow-up para daqui a 2 dias">Ocupado</button>
        <button class="call-btn" onclick="logCall('voicemail')" title="Cria um follow-up para daqui a 2 dias">Caixa postal</button>
        <button class="call-btn" onclick="logCall('talked')" title="Registra o contato e move o lead para Contatado">Conversou</button>
        <button class="call-btn meet" onclick="toggleMeetRow()" title="Informar a data e gerar o convite de calendário">Reunião agendada</button>
      </div>
      <div class="meet-row" id="meet-row" style="display:none">
        <input type="datetime-local" id="meet-when" class="role-inp" style="max-width:230px;flex:none"/>
        <button class="role-srch-btn" onclick="logCall('meeting_scheduled')">Confirmar reunião</button>
      </div>
    </div>
    </details>
    <div id="call-feedback" class="call-feedback call-feedback-out"></div>
    <button type="button" class="btn-outline deal-from-lead" data-deal-lead="${esc(data.company_name||data.domain||'')}" onclick="dealFromLead()">Criar negócio</button>
    <section class="note-box" aria-label="Notas">
      <div class="note-head"><h4>Notas</h4><button type="button" class="note-add" id="note-add" onclick="addLeadNote()">+ Adicionar nota</button></div>
      <textarea id="note-text" class="note-text" rows="3" placeholder="Escreva uma nota sobre esta empresa…" onkeydown="if((event.ctrlKey||event.metaKey)&&event.key==='Enter')addLeadNote()"></textarea>
      <div class="note-fb" id="note-fb" aria-live="polite"></div>
    </section>
    <div id="timeline-box" style="display:none"></div>
  </div>`;
  renderLeadActions(data);
  // Tier e próximo passo: a primeira coisa que o vendedor precisa entender.
  _mcEdit=null;_cad=null;_mc=[];
  renderTierHeader(data);
  renderSobre(data,novo);
  // Ficha aberta por link chega antes da situação da IA e do CRM.
  if(!_integr)loadIntegrations().finally(()=>{
    if(currentLeadId!==data.id)return;
    renderLeadActions(currentLeadData);
    if(!_resumoBusy[data.id]&&!novo)renderSobre(currentLeadData);
  });
  _encaixe('crm-slot','crmMatchCard',{leadId:data.id});
  _encaixe('quem-decide','quemDecide',{leadId:data.id});
  _encaixe('cnpj-slot','cnpjCard',{leadId:data.id,cnpj:data.cnpj||null,companyName:data.company_name||''});
  loadCadencia();
  loadManualContacts();
  // Os contatos chegam sozinhos (loadPopularContacts): nao ha mais campo de
  // cargo na ficha, entao nao ha listener de teclado para prender aqui.
  const wrap=root.closest('.results-wrap');
  if(wrap){
    const top=wrap.getBoundingClientRect().top+window.scrollY-100;
    window.scrollTo({top,behavior:'smooth'});
  }
}

/* ══════ VIEW: CHAT DE IA ══════
   Pergunta sobre o pipeline, no estilo do chat do CRM de referência. Só lê:
   a rota /api/chat não grava nada. A conversa vive nesta aba (sem tabela no
   banco) e volta inteira para a IA a cada pergunta, até 10 trocas. */
const _chat={hist:[],leads:null,mencoes:{},enviando:false};

const CHAT_SUGESTOES=[
  'Quais leads estão parados em "Novo" há mais tempo?',
  'Quais tarefas estão atrasadas e com quem?',
  'Resuma meu pipeline por estágio e por tier.',
];

async function loadChat(){
  const body=document.getElementById('chat-body');
  if(!document.getElementById('chat-wrap')){
    body.innerHTML=`<div id="chat-wrap" class="chat-wrap">
      <div class="chat-log" id="chat-log" aria-live="polite"></div>
      <div class="chat-compose">
        <div class="chat-mention" id="chat-mention" role="listbox" hidden></div>
        <textarea id="chat-input" class="chat-input" rows="2" maxlength="2000"
          placeholder="Pergunte algo ou @cite um lead…" aria-label="Pergunta para a IA"
          oninput="chatMencaoBusca()" onkeydown="chatTecla(event)"></textarea>
        <button type="button" class="chat-send" id="chat-send" onclick="chatEnviar()" title="Enviar (Enter)" aria-label="Enviar">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5"/><path d="M5 12l7-7 7 7"/></svg>
        </button>
      </div>
      <div class="chat-foot" id="chat-foot">A IA pode errar. Confira na ficha antes de agir.</div>
    </div>`;
    _chatRender();
  }
  // A lista para o @ é carregada uma vez por visita à tela.
  try{
    const resp=await authFetch('/api/leads?per_page=100');
    if(resp.ok)_chat.leads=(await resp.json()).map(l=>({id:l.id,nome:l.company_name||l.domain||`Lead ${l.id}`,dominio:l.domain||''}));
  }catch(_){}
  if(!matchMedia('(pointer: coarse)').matches)document.getElementById('chat-input')?.focus();
}

function chatNova(){
  _chat.hist=[];_chat.mencoes={};
  const inp=document.getElementById('chat-input');
  if(inp)inp.value='';
  _chatRender();
}

function _chatRender(){
  const log=document.getElementById('chat-log');
  if(!log)return;
  if(!_chat.hist.length){
    log.innerHTML=`<div class="chat-empty">
      <div class="chat-empty-title">Pergunte sobre o seu pipeline</div>
      <div class="chat-empty-sub">Telefones e e-mails não são enviados à IA.</div>
      <div class="chat-sugs">${CHAT_SUGESTOES.map((s,i)=>`<button type="button" class="chat-sug" onclick="chatSugestao(${i})">${esc(s)}</button>`).join('')}</div>
    </div>`;
    return;
  }
  log.innerHTML=_chat.hist.map((m,mi)=>m.role==='user'
    ? `<div class="chat-msg user"><div class="chat-bubble">${esc(m.content)}</div></div>`
    : `<div class="chat-msg ai${m.fora?' erro':''}"><div class="chat-ai-lbl">${IC_SPARK} IA</div><div class="chat-md">${_chatMd(m.content)}</div>${_chatPropostasHtml(m,mi)}${_chatLeadsHtml(m.leads)}${m.aviso?`<div class="chat-aviso">${esc(m.aviso)}</div>`:''}</div>`
  ).join('')+(_chat.enviando?'<div class="chat-msg ai"><div class="chat-ai-lbl">'+IC_SPARK+' IA</div><div class="chat-typing"><span class="ldot"></span><span class="ldot"></span><span class="ldot"></span></div></div>':'');
  log.lastElementChild?.scrollIntoView({block:'end',behavior:'smooth'});
}

/* Propostas da IA (Fase 5b): um cartão por mudança, aplicada só com o clique.
   O clique chama a mesma rota que o resto da tela usa — o servidor confere
   dono e estágio como sempre — e deixa uma nota no lead dizendo de onde veio. */
const CHAT_ACAO_LBL={mover_estagio:'Mover estágio',criar_tarefa:'Criar tarefa',adicionar_nota:'Adicionar nota'};

function _chatPropostasHtml(m,mi){
  if(!m.propostas||!m.propostas.length)return '';
  return `<div class="chat-props">${m.propostas.map((p,pi)=>{
    const detalhe=p.acao==='adicionar_nota'?`<div class="chat-prop-txt">${esc(p.texto)}</div>`:'';
    const estado={
      pendente:`<button type="button" class="chat-prop-btn ok" onclick="chatAplicar(${mi},${pi})">Aplicar</button><button type="button" class="chat-prop-btn" onclick="chatDescartar(${mi},${pi})">Descartar</button>`,
      aplicando:'<span class="chat-prop-st">Aplicando…</span>',
      aplicada:'<span class="chat-prop-st ok">✓ Aplicada</span>',
      descartada:'<span class="chat-prop-st">Descartada</span>',
      erro:`<span class="chat-prop-st err">${esc(p.erro||'Não foi possível aplicar.')}</span><button type="button" class="chat-prop-btn" onclick="chatAplicar(${mi},${pi})">Tentar de novo</button>`,
    }[p.estado]||'';
    return `<div class="chat-prop ${esc(p.estado)}">
      <div class="chat-prop-main">
        <div class="chat-prop-tipo">${esc(CHAT_ACAO_LBL[p.acao]||p.acao)}</div>
        <div class="chat-prop-resumo">${esc(p.resumo)} <a class="chat-ref" href="#lead-${Number(p.lead_id)}" title="Abrir a ficha">↗</a></div>
        ${detalhe}
        ${p.motivo?`<div class="chat-prop-motivo">${esc(p.motivo)}</div>`:''}
      </div>
      <div class="chat-prop-acts">${estado}</div>
    </div>`;
  }).join('')}</div>`;
}

function chatDescartar(mi,pi){
  const p=_chat.hist[mi]?.propostas?.[pi];
  if(!p||p.estado!=='pendente')return;
  p.estado='descartada';
  _chatRender();
}

async function chatAplicar(mi,pi){
  const p=_chat.hist[mi]?.propostas?.[pi];
  if(!p||(p.estado!=='pendente'&&p.estado!=='erro'))return;
  p.estado='aplicando';p.erro='';
  _chatRender();
  const id=Number(p.lead_id);
  const atividade=corpo=>authFetch(`/api/leads/${id}/activities`,{method:'POST',body:JSON.stringify(corpo)});
  try{
    let resp,registro;
    if(p.acao==='mover_estagio'){
      resp=await authFetch(`/api/leads/${id}/stage`,{method:'PATCH',body:JSON.stringify({stage:p.estagio})});
      registro=`Aplicado pelo chat de IA: estágio de ${STAGE_LABELS[p.estagio_atual]||p.estagio_atual} para ${STAGE_LABELS[p.estagio]||p.estagio}.`;
    }else if(p.acao==='criar_tarefa'){
      resp=await atividade({type:'task',notes:p.titulo,due_at:p.due_at});
      registro=`Aplicado pelo chat de IA: tarefa "${p.titulo}" para ${new Date(p.due_at).toLocaleDateString('pt-BR')}.`;
    }else{
      // A própria nota já é o registro: sai com a origem no começo.
      resp=await atividade({type:'note',notes:`Nota sugerida pelo chat de IA: ${p.texto}`});
    }
    if(!resp.ok){
      const j=await resp.json().catch(()=>({}));
      p.estado='erro';p.erro=typeof j.detail==='string'?j.detail:'Não foi possível aplicar.';
    }else{
      p.estado='aplicada';
      // A mudança já valeu; se a nota de origem falhar, ela não é desfeita.
      if(registro)await atividade({type:'note',notes:registro+(p.motivo?` Motivo: ${p.motivo}`:'')}).catch(()=>{});
      loadTodayFollowupsCount();
    }
  }catch(e){
    p.estado=e.message==='not_authenticated'?'pendente':'erro';
    if(p.estado==='erro')p.erro='Sem conexão. Tente de novo.';
  }
  _chatRender();
}

function _chatLeadsHtml(leads){
  if(!leads||!leads.length)return '';
  const dom=id=>((_chat.leads||[]).find(x=>x.id===Number(id))||{}).dominio;
  return `<div class="chat-leads">${leads.map(l=>`<a class="chat-lead" href="#lead-${Number(l.id)}">${logoHtml(dom(l.id),l.nome,'sm')}${esc(l.nome)}<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M7 17L17 7"/><path d="M8 7h9v9"/></svg></a>`).join('')}</div>`;
}

/* Markdown mínimo da resposta. O texto é escapado ANTES de qualquer marcação:
   tudo o que vira tag aqui foi escrito por este código, nunca pela IA. */
function _chatMd(texto){
  const inline=s=>s
    .replace(/\*\*([^*]+)\*\*/g,'<b>$1</b>')
    .replace(/\[\[lead:(\d+)\]\]/g,(_,id)=>`<a class="chat-ref" href="#lead-${Number(id)}" title="Abrir a ficha">↗</a>`);
  const linhas=esc(texto||'').split('\n');
  const out=[];let i=0;
  while(i<linhas.length){
    const l=linhas[i].trim();
    if(l.startsWith('|')){
      const tab=[];
      while(i<linhas.length&&linhas[i].trim().startsWith('|')){tab.push(linhas[i].trim());i++;}
      const cel=r=>r.replace(/^\||\|$/g,'').split('|').map(c=>c.trim());
      const corpo=tab.filter(r=>!/^\|?\s*:?-{2,}/.test(r));
      if(corpo.length){
        const [cab,...rest]=corpo;
        out.push(`<div class="tbl-scroll"><table class="chat-tbl"><thead><tr>${cel(cab).map(c=>`<th>${inline(c)}</th>`).join('')}</tr></thead><tbody>${rest.map(r=>`<tr>${cel(r).map(c=>`<td>${inline(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`);
      }
      continue;
    }
    if(/^[-*] /.test(l)){
      const itens=[];
      while(i<linhas.length&&/^[-*] /.test(linhas[i].trim())){itens.push(linhas[i].trim().slice(2));i++;}
      out.push(`<ul>${itens.map(t=>`<li>${inline(t)}</li>`).join('')}</ul>`);
      continue;
    }
    if(/^\d+\. /.test(l)){
      const itens=[];
      while(i<linhas.length&&/^\d+\. /.test(linhas[i].trim())){itens.push(linhas[i].trim().replace(/^\d+\. /,''));i++;}
      out.push(`<ol>${itens.map(t=>`<li>${inline(t)}</li>`).join('')}</ol>`);
      continue;
    }
    if(/^#{1,6} /.test(l)){out.push(`<p class="chat-h">${inline(l.replace(/^#+ /,''))}</p>`);i++;continue;}
    if(l)out.push(`<p>${inline(l)}</p>`);
    i++;
  }
  return out.join('');
}

function chatSugestao(i){
  const inp=document.getElementById('chat-input');
  inp.value=CHAT_SUGESTOES[i];
  chatEnviar();
}

function chatTecla(e){
  const box=document.getElementById('chat-mention');
  if(box&&!box.hidden){
    const itens=[...box.querySelectorAll('.chat-mention-item')];
    const at=itens.findIndex(b=>b.classList.contains('on'));
    if(e.key==='ArrowDown'||e.key==='ArrowUp'){
      e.preventDefault();
      const n=(at+(e.key==='ArrowDown'?1:-1)+itens.length)%itens.length;
      itens.forEach((b,k)=>b.classList.toggle('on',k===n));
      return;
    }
    if(e.key==='Enter'||e.key==='Tab'){e.preventDefault();(itens[at]||itens[0])?.click();return;}
    if(e.key==='Escape'){box.hidden=true;return;}
  }
  if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();chatEnviar();}
}

/* @ + o começo do nome abre a lista; escolher troca o trecho pelo nome
   completo e guarda o id — é o id que vai para o servidor, não o texto. */
function chatMencaoBusca(){
  const inp=document.getElementById('chat-input');
  const box=document.getElementById('chat-mention');
  const antes=inp.value.slice(0,inp.selectionStart);
  const m=antes.match(/@([^\s@]{0,40})$/);
  if(!m||!_chat.leads){box.hidden=true;return;}
  const q=m[1].toLowerCase();
  const achados=_chat.leads.filter(l=>l.nome.toLowerCase().includes(q)||l.dominio.includes(q)).slice(0,6);
  if(!achados.length){box.hidden=true;return;}
  box.innerHTML=achados.map((l,k)=>`<button type="button" class="chat-mention-item${k===0?' on':''}" role="option" onmousedown="event.preventDefault()" onclick="chatMencaoEscolher(${l.id})">${logoHtml(l.dominio,l.nome,'sm')}<b>${esc(l.nome)}</b><span>${esc(l.dominio)}</span></button>`).join('');
  box.hidden=false;
}

function chatMencaoEscolher(id){
  const l=(_chat.leads||[]).find(x=>x.id===id);
  const inp=document.getElementById('chat-input');
  if(!l||!inp)return;
  const pos=inp.selectionStart;
  const antes=inp.value.slice(0,pos).replace(/@([^\s@]{0,40})$/,`@${l.nome} `);
  inp.value=antes+inp.value.slice(pos);
  inp.setSelectionRange(antes.length,antes.length);
  _chat.mencoes[l.nome]=l.id;
  document.getElementById('chat-mention').hidden=true;
  inp.focus();
}

async function chatEnviar(){
  const inp=document.getElementById('chat-input');
  const pergunta=(inp&&inp.value||'').trim();
  if(!pergunta||_chat.enviando)return;
  // Só vale a citação que ainda está no texto: apagar o "@Nome" desfaz.
  const mencionados=Object.entries(_chat.mencoes).filter(([nome])=>pergunta.includes('@'+nome)).map(([,id])=>id);
  // Pergunta que não teve resposta e o aviso de erro ficam só na tela.
  const historico=_chat.hist.filter(m=>!m.fora).map(m=>({role:m.role,content:m.content})).slice(-20);
  const minha={role:'user',content:pergunta};
  _chat.hist.push(minha);
  _chat.mencoes={};
  inp.value='';
  _chat.enviando=true;
  document.getElementById('chat-send').disabled=true;
  _chatRender();
  let msg;
  try{
    const resp=await authFetch('/api/chat',{method:'POST',body:JSON.stringify({pergunta,historico,mencionados})});
    const j=await resp.json().catch(()=>({}));
    if(resp.ok){
      const aviso=j.total_leads>j.leads_no_contexto
        ?`A IA viu os ${j.leads_no_contexto} mais recentes de ${j.total_leads} leads. Use @ para os outros.`:'';
      msg={role:'assistant',content:j.resposta||'',leads:j.leads||[],aviso,
        propostas:(j.propostas||[]).map(p=>({...p,estado:'pendente'}))};
    }else{
      const motivo=resp.status===503?'IA desligada neste servidor.'
        :resp.status===429?'Muitas perguntas seguidas. Espere um minuto.'
        :(typeof j.detail==='string'?j.detail:'Não foi possível responder agora.');
      msg={role:'assistant',content:motivo,fora:true};
    }
  }catch(e){
    if(e.message==='not_authenticated'){_chat.hist.pop();}
    else msg={role:'assistant',content:'Sem conexão. Tente de novo.',fora:true};
  }
  _chat.enviando=false;
  document.getElementById('chat-send').disabled=false;
  if(msg){
    if(msg.fora)minha.fora=true;
    _chat.hist.push(msg);
  }
  _chatRender();
}

/* ══════ CONVERSAS DE WHATSAPP ══════
   A tela de controle humano. A regra que ela precisa deixar óbvia o tempo
   todo: quem está respondendo agora — a automação ou você. Por isso o selo é
   grande, vem pronto do servidor e traz uma frase explicando o que significa;
   e por isso "Assumir agora" fica visível em toda conversa, inclusive nas que
   já estão paradas. */

let _conversas=[];          // último carregamento da lista
let _conversasCarga=0;      // resposta atrasada da lista é descartada
let _cvBuscaTimer=null;
let _conversaAberta=null;   // id da conversa no painel da direita (ou TESTE_ID)
let _conversasTimer=null;   // polling enquanto a tela está aberta
let _waStatus=null;         // o que está configurado no servidor
let _waMetrics=null;        // números do período (só nesta tela)

// A "conversa de teste" é a sessão do simulador, mostrada como um card fixo
// no topo da lista — mesmo agente, sem nada saindo para a Meta. Um id
// reservado (nunca um Conversation.id de verdade, que é inteiro) é o que
// distingue os dois caminhos em abrirConversa()/renderPainelConversa().
const TESTE_ID='__teste__';
let _simStatus=null;
let _simSessao=null;
let _simOcupado=false;   // um turno por vez: dois em paralelo bagunçam o histórico

async function loadConversas(){
  const root=document.getElementById('conversas-body');
  if(!root)return;
  if(!document.getElementById('cv-wrap'))root.innerHTML='<div class="muted-box">Carregando conversas…</div>';
  const carga=++_conversasCarga;
  const consulta=typeof conversationTeamQuery==='function'?conversationTeamQuery(_cvBusca):'';
  try{
    const [st,lista,met,simSt,simSess]=await Promise.all([
      authFetch('/api/wa/status').then(r=>r.ok?r.json():null),
      authFetch('/api/wa/conversations'+consulta).then(r=>{if(!r.ok)throw new Error('lista');return r.json();}),
      authFetch('/api/wa/metrics').then(r=>r.ok?r.json():null),
      authFetch('/api/wa/sandbox/status').then(r=>r.ok?r.json():null).catch(()=>null),
      authFetch('/api/wa/sandbox').then(r=>r.ok?r.json():null).catch(()=>null),
    ]);
    if(carga!==_conversasCarga)return;   // resposta velha
    _waStatus=st;_conversas=lista||[];_waMetrics=met;
    _simStatus=simSt;_simSessao=simSess||_simSessao||{empresa:'',mensagens:[],turnos:[]};
    renderConversas();
    atualizarBadgeConversas(st);
  }catch(_){
    if(!document.getElementById('cv-wrap'))
      root.innerHTML='<div class="muted-box">Não foi possível carregar as conversas.</div>';
  }
  // Recarrega sozinho enquanto a tela está aberta: mensagem que chega enquanto
  // o usuário olha a tela precisa aparecer sem ele ter que atualizar a página.
  clearInterval(_conversasTimer);
  _conversasTimer=setInterval(()=>{
    if(location.hash.slice(1)==='conversas')loadConversas();
    else clearInterval(_conversasTimer);
  },15000);
}

function atualizarBadgeConversas(st){
  const badge=document.getElementById('nav-wa-count');
  if(!badge)return;
  const n=(st&&st.aguardando)||0;
  if(n>0){badge.textContent=n;badge.style.display='inline-block';}
  else badge.style.display='none';
}

/* Por que a automação está calada agora. Sem isto a tela parece quebrada: as
   conversas estão lá, o lead escreveu e nada acontece. */
function avisoHorarioHtml(st){
  if(!st.configurado)return '';
  const j=janelaWa();
  if(!j||j.pode_enviar)return '';
  return `<div class="cv-warn">
      <strong>${j.indeterminado?'Horário indefinido no servidor.':'Fora do horário de envio.'}</strong>
      ${esc(j.explicacao)}
      Você ainda pode responder à mão.
    </div>`;
}

function renderConversas(){
  const root=document.getElementById('conversas-body');
  if(!root)return;
  const st=_waStatus||{};

  // Serviço não configurado: a tela continua existindo e diz o que falta. Some
  // da tela é o que impede alguém de descobrir que a função existe.
  const aviso=st.configurado?'':`<div class="cv-warn">
      <strong>Nenhum WhatsApp conectado nesta conta.</strong>
      Nada é enviado até configurar:
      <span class="cv-vars">${(st.faltando||[]).map(v=>`<code>${esc(v)}</code>`).join(' ')}</span>
      ${st.webhook_assinado?'':' <code>WHATSAPP_APP_SECRET</code>'}
    </div>`;

  // Caixa fixa: fica no HTML mesmo vazia, para o recarregamento de 15 s poder
  // preenchê-la quando a janela virar, sem redesenhar a tela inteira.
  const horario=`<div id="cv-aviso-horario">${avisoHorarioHtml(st)}</div>`;

  // Recarga do polling: a tela já está montada. Redesenhar tudo apagaria o
  // texto que está sendo digitado e tiraria o foco da busca a cada 15 s — só
  // a lista e a conversa aberta precisam de notícia nova.
  if(document.getElementById('cv-wrap')){
    const caixa=document.getElementById('cv-aviso-horario');
    if(caixa)caixa.innerHTML=avisoHorarioHtml(st);
    _redesenharLista();
    if(_conversaAberta)abrirConversa(_conversaAberta,true);
    return;
  }

  root.innerHTML=`${aviso}${horario}${faixaMetricas()}
  <div class="cv-wrap${_conversaAberta?' lendo':''}" id="cv-wrap">
    <aside class="cv-side">
      <div class="cv-side-head">
        <div class="cv-search">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
          <input id="cv-busca" placeholder="Buscar empresa, contato ou número"
                 autocomplete="off" aria-label="Buscar conversa" value="${esc(_cvBusca)}"
                 oninput="filtrarConversas(this.value)" />
        </div>
        <div class="ct-filtros" id="ct-filtros"></div>
        <div class="cv-filters" id="cv-filters">${filtrosConversas()}</div>
      </div>
      <div class="cv-list-teste" id="cv-teste-slot">${cardConversaTeste()}</div>
      <div class="cv-list" id="cv-list">${listaConversas()}</div>
    </aside>
    <section class="cv-panel" id="cv-panel">${painelVazio()}</section>
  </div>`;
  if(typeof conversationTeamFilters==='function')conversationTeamFilters(document.getElementById('ct-filtros'));
  if(_conversaAberta)abrirConversa(_conversaAberta,true);
}

/* ══════ LISTA: busca e filtros ══════
   A busca e os filtros da equipe vão ao servidor (conversation-team.js); os
   botões abaixo só recortam o que ele devolveu. */
let _cvBusca='';
let _cvFiltro='todas';

const _CV_FILTROS=[
  {id:'todas',rotulo:'Todas',teste:()=>true},
  {id:'aguardando',rotulo:'Aguardando você',teste:c=>c.aguardando_voce},
  {id:'ia',rotulo:'IA ativa',teste:c=>c.ai_status==='AI_ACTIVE'},
  {id:'abertas',rotulo:'Janela aberta',teste:c=>c.janela_aberta},
  // A Coexistência traz o WhatsApp inteiro do celular: clientes, fornecedores,
  // conhecidos. Separar é o que impede a prospecção de se perder no meio.
  {id:'leads',rotulo:'Leads',teste:c=>c.lead_id!=null},
  {id:'contatos',rotulo:'Outros contatos',teste:c=>c.lead_id==null},
];

/* Como chamar a conversa: a empresa do lead; sem lead, o nome da agenda do
   celular; sem nome, o próprio número — nunca "Empresa" para quem não é uma. */
function nomeDaConversa(c){
  return c.company_name||c.contato||c.phone_e164||'Contato';
}

function filtrosConversas(){
  return _CV_FILTROS.map(f=>{
    const n=_conversas.filter(f.teste).length;
    if(f.id!=='todas'&&!n)return '';   // filtro sem nada para mostrar não aparece
    return `<button type="button" class="cv-filter${_cvFiltro===f.id?' on':''}"
      onclick="filtroConversas('${f.id}')" title="Mostrar só estas conversas">
      ${f.rotulo}<span class="cv-filter-n">${n}</span></button>`;
  }).join('');
}

function conversasVisiveis(){
  const f=(_CV_FILTROS.find(x=>x.id===_cvFiltro)||_CV_FILTROS[0]).teste;
  return _conversas.filter(f);
}

function listaConversas(){
  const visiveis=conversasVisiveis();
  const filtrado=_cvBusca||_cvFiltro!=='todas'
    ||(typeof conversationTeamHasFilter==='function'&&conversationTeamHasFilter());
  if(!visiveis.length){
    if(!_conversas.length&&!filtrado){
      return `<div class="cv-nada">Nenhuma conversa ainda.<br/>
        Na ficha de um lead, clique em <strong>Chamar no WhatsApp</strong>.
        Para testar sem gastar, use a conversa de teste acima.</div>`;
    }
    return `<div class="cv-nada">${filtrado
      ? 'Nenhuma conversa com esse filtro.'
      : 'Nenhuma conversa ainda.'}</div>`;
  }
  return visiveis.map(cardConversa).join('');
}

function _redesenharLista(){
  const lista=document.getElementById('cv-list');
  const filtros=document.getElementById('cv-filters');
  const testeSlot=document.getElementById('cv-teste-slot');
  if(lista)lista.innerHTML=listaConversas();
  if(filtros)filtros.innerHTML=filtrosConversas();
  if(testeSlot)testeSlot.innerHTML=cardConversaTeste();
}

function filtrarConversas(valor){
  _cvBusca=valor||'';
  clearTimeout(_cvBuscaTimer);
  _cvBuscaTimer=setTimeout(loadConversas,300);
}
function filtroConversas(id){_cvFiltro=id;_redesenharLista();}

/* ══════ AVATAR ══════
   Iniciais sobre uma cor derivada do nome. A Cloud API da Meta não entrega a
   foto de perfil do contato, e pôr um rosto genérico no lugar seria mostrar
   alguém que não é a pessoa. A cor é estável para o mesmo nome — é o que
   permite reconhecer a conversa de relance. */
const _AV_CORES=['#CFE0FF','#BFE3FF','#D6D9FF','#CDEBF2','#DCD3FF','#D0E8FF','#C5D5F7','#E1D6FF'];

function _avCor(txt){
  let h=0;
  for(let i=0;i<(txt||'').length;i++)h=(h*31+txt.charCodeAt(i))>>>0;
  return _AV_CORES[h%_AV_CORES.length];
}

function _avIniciais(txt){
  const partes=(txt||'?').trim().split(/\s+/).filter(Boolean);
  if(!partes.length)return '?';
  if(partes.length===1)return partes[0].slice(0,2).toUpperCase();
  return (partes[0][0]+partes[partes.length-1][0]).toUpperCase();
}

function avatarHtml(nome,tom,pequeno){
  const dot=tom?`<span class="cv-av-dot ${esc(tom)}" title="${esc(tom)}"></span>`:'';
  return `<span class="cv-av-wrap">
    <span class="cv-av${pequeno?' g':''}" style="background:${_avCor(nome)}" aria-hidden="true">${esc(_avIniciais(nome))}</span>
    ${dot}</span>`;
}

/* Números do período. Cada um traz embaixo o que ele significa — número solto
   numa tela é o tipo de coisa que se interpreta errado com confiança. */
function faixaMetricas(){
  const m=_waMetrics;
  if(!m||!m.conversas_iniciadas)return '';
  const pct=(v)=>Math.round((v||0)*100)+'%';
  const q=m.qualidade_do_numero;
  const alerta=q&&q.tom&&q.tom!=='ok'&&q.tom!=='desconhecido'
    ? `<div class="cv-quality ${esc(q.tom)}"><strong>Qualidade do número: ${esc(q.rating)}.</strong> ${esc(q.recado)}</div>`
    : '';
  const bloco=(valor,rotulo,ajuda)=>`<div class="cv-kpi">
      <span class="cv-kpi-num">${valor}</span>
      <span class="cv-kpi-lbl">${rotulo}</span>
      <span class="cv-kpi-sub">${ajuda}</span>
    </div>`;
  const motivos=(m.motivos_de_handoff||[]).slice(0,3)
    .map(x=>`<li>${esc(x.motivo)} <span class="cv-motivo-n">${x.vezes}×</span></li>`).join('');
  return `${alerta}<div class="cv-metrics">
    <div class="cv-kpis">
      ${bloco(m.convites_enviados,'Convites enviados','Cada um é cobrado pela Meta')}
      ${bloco(pct(m.taxa_de_resposta),'Responderam','Dos leads que receberam convite')}
      ${bloco(m.respostas_da_ia,'Respostas da IA','Dentro da janela de 24h, sem custo')}
      ${bloco(m.respostas_suas,'Respostas suas','Escritas por você na tela')}
      ${bloco(pct(m.taxa_de_handoff),'Passaram para você','Das conversas que tiveram resposta')}
      ${bloco(m.pediram_para_parar,'Pediram para parar','Número bloqueado permanentemente')}
    </div>
    ${motivos?`<div class="cv-motivos"><span>Por que passaram para você:</span><ul>${motivos}</ul></div>`:''}
    <div class="cv-metrics-sub" title="O preço do convite muda por país e categoria: use a tabela atual da Meta">Últimos ${m.dias} dias.</div>
  </div>`;
}

function painelVazio(){
  return `<div class="cv-empty">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>
    <strong>Escolha uma conversa</strong>
  </div>`;
}

function cardConversa(c){
  const nome=nomeDaConversa(c);
  const ativo=_conversaAberta===c.id?' aberta':'';
  const pendente=c.aguardando_voce?' pendente':'';
  // A prévia repete o tique quando a última mensagem foi nossa: é como se sabe,
  // sem abrir, se o que você mandou chegou.
  const tique=c.last_outbound_at&&(!c.last_inbound_at||new Date(c.last_outbound_at)>new Date(c.last_inbound_at))
    ? tickHtml('delivered') : '';
  const previa=c.last_message_body?esc(c.last_message_body.slice(0,80)):'Nenhuma mensagem ainda';
  const quando=_horaCurta(c.last_inbound_at||c.last_outbound_at||c.updated_at);
  return `<button type="button" class="cv-card${ativo}${pendente}" onclick="abrirConversa(${c.id})"
    title="${esc(nome)} — ${esc(c.selo.explicacao)}">
    ${avatarHtml(nome,c.selo.tom)}
    <span class="cv-card-mid">
      <span class="cv-card-nome">${esc(nome)}</span>
      <span class="cv-card-previa">${tique}${previa}</span>
      ${typeof conversationTeamMarks==='function'?conversationTeamMarks(c):''}
    </span>
    <span class="cv-card-end">
      <span class="cv-card-hora">${esc(quando)}</span>
      <span class="cv-selo ${esc(c.selo.tom)}">${esc(c.selo.rotulo)}</span>
    </span>
  </button>`;
}

/* O card fixo da conversa de teste: mesma aparência de um card real, sempre
   no topo, para a IA já configurada poder ser testada mesmo sem nenhum lead
   ter respondido ainda. Por baixo é a sessão do simulador — nada sai para a
   Meta e nenhum lead real é tocado. */
function cardConversaTeste(){
  const ativo=_conversaAberta===TESTE_ID?' aberta':'';
  const st=_simStatus||{};
  const msgs=(_simSessao&&_simSessao.mensagens)||[];
  const ultima=msgs[msgs.length-1];
  const previa=ultima?esc((ultima.body||'').slice(0,80)):'Escreva uma mensagem como se fosse o lead';
  const tom=st.ia_configurada?'ativa':'pausada';
  const selo=st.ia_configurada?'IA de teste':'IA desligada';
  return `<button type="button" class="cv-card cv-card-teste${ativo}" id="cv-card-teste"
    onclick="abrirConversa('${TESTE_ID}')"
    title="Conversa de teste — nada sai para a Meta e nenhum lead real é tocado">
    ${avatarHtml('Conversa de teste',tom)}
    <span class="cv-card-mid">
      <span class="cv-card-nome">Conversa de teste <span class="cv-tag-teste">TESTE</span></span>
      <span class="cv-card-previa">${previa}</span>
    </span>
    <span class="cv-card-end">
      <span class="cv-selo ${tom}">${esc(selo)}</span>
    </span>
  </button>`;
}

/* ══════ TIQUES DE ENTREGA ══════
   Um risco = saiu daqui. Dois = a Meta entregou. Dois em azul = o lead abriu.
   Vermelho = falhou. É o único lugar da tela que diz se a mensagem chegou, e
   `status` vem do webhook de confirmação da Meta — quando ela não confirma, o
   tique fica no estágio em que parou, que é a verdade. */
function tickHtml(status){
  if(!status)return '';
  if(status==='failed'){
    return `<span class="cv-tick falhou" title="A Meta não conseguiu entregar">
      <svg viewBox="0 0 18 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="5" y1="3" x2="13" y2="9"/><line x1="13" y1="3" x2="5" y2="9"/></svg></span>`;
  }
  const duplo=status==='delivered'||status==='read';
  const lida=status==='read';
  const titulo=lida?'Lida pelo lead':duplo?'Entregue no aparelho':'Enviada';
  const segundo=duplo?'<polyline points="9 7.2 12 10 17.4 3.2"/>':'';
  return `<span class="cv-tick${lida?' lida':''}" title="${titulo}">
    <svg viewBox="0 0 18 12" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
      <polyline points="1 7.2 4 10 11 2.6"/>${segundo}</svg></span>`;
}

async function abrirConversa(id,silencioso){
  _conversaAberta=id;
  document.querySelectorAll('.cv-card').forEach(el=>el.classList.remove('aberta'));
  const painel=document.getElementById('cv-panel');
  if(!painel)return;
  if(id===TESTE_ID)return abrirConversaTeste(silencioso);
  if(!silencioso)painel.innerHTML='<div class="muted-box">Abrindo conversa…</div>';
  try{
    const resp=await authFetch(`/api/wa/conversations/${id}`);
    if(_conversaAberta!==id)return;
    if(!resp.ok){painel.innerHTML='<div class="muted-box">Conversa não encontrada.</div>';return;}
    const det=await resp.json();
    if(_conversaAberta===id)renderPainelConversa(det);
  }catch(_){painel.innerHTML='<div class="muted-box">Sem conexão. Tente de novo.</div>';}
}

/* A conversa de teste não tem um id de servidor para consultar — a sessão do
   simulador já foi carregada por loadConversas(). Só busca de novo se ainda
   não tiver chegado (ex.: clique antes do primeiro carregamento terminar). */
async function abrirConversaTeste(silencioso){
  const painel=document.getElementById('cv-panel');
  if(!painel)return;
  if(!_simSessao&&!silencioso)painel.innerHTML='<div class="muted-box">Abrindo conversa de teste…</div>';
  if(!_simStatus||!_simSessao){
    try{
      const [st,sess]=await Promise.all([
        authFetch('/api/wa/sandbox/status').then(r=>r.ok?r.json():null),
        authFetch('/api/wa/sandbox').then(r=>r.ok?r.json():null),
      ]);
      _simStatus=st;_simSessao=sess||{empresa:'',mensagens:[],turnos:[]};
    }catch(_){painel.innerHTML='<div class="muted-box">Sem conexão. Tente de novo.</div>';return;}
  }
  renderPainelConversa({teste:true});
}

/* ══════ O CHAT ══════
   Mensagens agrupadas por dia e por autor, como em qualquer cliente de
   conversa. O agrupamento não é enfeite: sem ele, cinco frases seguidas da
   mesma pessoa viram cinco blocos com cinco assinaturas repetidas.
   A mesma função desenha a conversa real e a de teste — o que se testa é
   exatamente o que o lead veria, e uma bolha com aparência própria testaria
   outra coisa. `opts.teste` muda só o que de fato é diferente: a data vem em
   epoch (não ISO), a saída é sempre rotulada "IA" e não há tique de entrega
   (nada foi de fato entregue a ninguém). */
function bolhasDeMensagens(mensagens,opts){
  opts=opts||{};
  if(!mensagens||!mensagens.length){
    return `<div class="cv-msg-vazio">${opts.vazio||'Nenhuma mensagem trocada ainda.'}</div>`;
  }
  let dia='',autorAnterior='';
  return mensagens.map(m=>{
    const lado=m.direction==='in'?'in':'out';
    const autor=m.direction==='in'?(opts.quemEscreve||'Lead'):(opts.teste?'IA':(m.sent_by==='ai'?'IA':(opts.quemResponde||'Você')));
    const quando=opts.teste?new Date((m.created_at||0)*1000):new Date(m.created_at);
    const diaMsg=isNaN(quando)?'':quando.toDateString();
    let sep='';
    if(diaMsg&&diaMsg!==dia){
      sep=`<div class="cv-day">${esc(_diaLabel(quando))}</div>`;
      dia=diaMsg;autorAnterior='';
    }
    const seguida=autor===autorAnterior?' seguida':'';
    autorAnterior=autor;

    const corpo=m.type==='template'
      ? `<span class="cv-msg-tmpl">Convite de abertura enviado${m.template_name?` (template ${esc(m.template_name)})`:''}</span>`
      : esc(m.body||'');
    // Só a saída leva tique, e só na conversa real: mensagem que chegou já
    // chegou, por definição, e a conversa de teste não entrega nada de verdade.
    const tique=(lado==='out'&&!opts.teste)?tickHtml(m.status):'';
    const quemIA=autor==='IA'?' ia':'';
    return `${sep}<div class="cv-msg ${lado}${seguida}">
      <div class="cv-msg-bolha">${corpo}
        <div class="cv-msg-meta">
          <span class="cv-autor${quemIA}">${autor}</span>
          <span>${esc(_horaCurta(quando))}</span>${tique}
        </div>
      </div>
    </div>`;
  }).join('');
}

/* "IA está escrevendo…" — aparece quando o lead falou por último e a automação
   ainda está com a conversa. É inferência, não um evento da Meta, então a
   frase diz o que está acontecendo em vez de imitar o "digitando" do
   WhatsApp: prometer que alguém digita quando ninguém digita seria mentir. */
function digitandoHtml(c,ultima){
  if(c.ai_status!=='AI_ACTIVE')return '';
  if(!ultima||ultima.direction!=='in')return '';
  return `<div class="cv-typing" role="status">
    <span class="cv-dots"><i></i><i></i><i></i></span>
    <span class="cv-typing-txt">A IA está preparando a resposta</span>
  </div>`;
}

/* ══════ O PAINEL DA DIREITA ══════
   Uma função só para a conversa real e para a de teste: as duas usam o mesmo
   chat (bolhasDeMensagens) e a mesma caixa de resposta — o que muda é o que
   aparece ao lado (ficha do lead de um lado, raio-x da IA do outro). */
function renderPainelConversa(det){
  const painel=document.getElementById('cv-panel');
  if(!painel)return;

  // O painel é remontado a cada recarga do polling. Sem guardar isto, a
  // resposta pela metade some do campo enquanto a pessoa escreve, e a rolagem
  // volta ao fim no meio da leitura do histórico.
  const anterior=document.getElementById('cv-texto');
  // O texto pela metade só volta para a mesma conversa.
  const rascunho=anterior&&anterior.dataset.id===String(det.teste?TESTE_ID:det.card.id)?anterior.value:'';
  const colado=estaNoFim('cv-msgs');
  const emojisAbertos=!!document.getElementById('cv-emojis')?.classList.contains('aberta');
  const buscandoVinculo=document.activeElement?.id==='cv-vinculo-q';

  if(det.teste)return _renderPainelTeste(painel,rascunho,colado,emojisAbertos);

  const c=det.card;
  const mensagens=det.messages||[];
  const nome=nomeDaConversa(c);
  const sub=c.lead_id==null
    ?(c.company_name||!c.contato?'Contato fora da base de leads':'Fora da base de leads')
    :(c.contato||'Contato não identificado');

  // A janela de 24h é regra da Meta: fora dela, o campo de resposta aparece
  // desabilitado explicando o porquê — em vez de sumir ou dar erro no envio.
  const podeResponder=c.janela_aberta&&det.numero_conectado;
  const caixa=podeResponder
    ? `<div class="cv-emojis" id="cv-emojis">${paletaEmoji('cv-texto')}</div>
       <div class="cv-reply">
         <button type="button" class="cv-icon-btn" id="cv-emoji-btn"
                 onclick="alternarEmojis('cv-emojis','cv-emoji-btn')"
                 title="Inserir um emoji no texto" aria-label="Emoji">☺</button>
         <textarea id="cv-texto" class="cv-textarea" rows="1" data-id="${c.id}"
                   placeholder="Escreva sua resposta…" aria-label="Sua resposta"
                   oninput="autoCrescer(this)"
                   onkeydown="if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();enviarResposta(${c.id})}"></textarea>
         <button type="button" class="cv-send" onclick="enviarResposta(${c.id})"
                 title="Enviar (Enter)" aria-label="Enviar">
           <svg viewBox="0 0 24 24" fill="currentColor"><path d="M3.4 20.4 21 12 3.4 3.6 3.4 10.2 15 12 3.4 13.8z"/></svg>
         </button>
       </div>
       ${typeof conversationTeamTemplateButton==='function'?conversationTeamTemplateButton():''}
       <div class="cv-reply-sub" id="cv-msg">${c.do_meu_numero
         ?'Ao responder, você assume a conversa e a IA para.'
         :'A mensagem sai pelo número do dono da conversa.'}</div>`
    : `<div class="cv-reply off">
         ${c.janela_aberta
           ? (c.do_meu_numero?'Nenhum WhatsApp conectado nesta conta.':'O WhatsApp do dono desta conversa não está conectado.')
           : 'Passaram 24 h sem resposta do lead. Só um novo convite (pago) reabre a conversa.'}
       </div>`;

  // O bloco da equipe sobrevive ao redesenho: nota pela metade e campo em uso ficam.
  const equipe=painel.querySelector(`#cv-equipe[data-id="${c.id}"]`);
  const foco=painel.contains(document.activeElement)?document.activeElement:null;

  painel.innerHTML=`
    <div class="cv-panel-chat">
      <div class="cv-head">
        <button type="button" class="cv-voltar" onclick="voltarParaLista()" title="Voltar para a lista" aria-label="Voltar">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
        </button>
        ${avatarHtml(nome,c.selo.tom,true)}
        <div class="cv-head-txt">
          <div class="cv-head-nome">${esc(nome)}</div>
          <div class="cv-head-sub">${esc(sub)} · <span class="mono">${esc(c.phone_e164)}</span></div>
        </div>
        <span class="cv-selo grande ${esc(c.selo.tom)}">${esc(c.selo.rotulo)}</span>
      </div>
      <div class="cv-explica">${esc(c.selo.explicacao)}${c.handoff_reason?` <span class="cv-motivo">${esc(c.handoff_reason)}</span>`:''}</div>
      <div class="cv-acoes">${botoesConversa(c)}</div>
      <div class="cv-msgs" id="cv-msgs">${bolhasDeMensagens(mensagens,{
        // Sem lead, "Lead" seria rotular de prospect um fornecedor ou cliente.
        quemEscreve:c.lead_id==null?(c.contato||'Contato'):'Lead',
        vazio:c.lead_id==null?'Nenhuma mensagem ainda.':'Convite enviado. Aguardando o lead responder.',
        quemResponde:c.responsavel?'Equipe':''})}${digitandoHtml(c,mensagens[mensagens.length-1])}</div>
      ${caixa}
    </div>
    <aside class="cv-panel-aside cv-ficha"><div id="cv-equipe" data-id="${c.id}"></div>${fichaHtml(c,det)}</aside>`;
  if(equipe)document.getElementById('cv-equipe').replaceWith(equipe);
  if(typeof conversationTeamPanel==='function')conversationTeamPanel(document.getElementById('cv-equipe'));

  document.querySelectorAll('.cv-card').forEach(el=>el.classList.remove('aberta'));
  const card=document.querySelector(`.cv-card[onclick="abrirConversa(${c.id})"]`);
  if(card)card.classList.add('aberta');
  document.getElementById('cv-wrap')?.classList.add('lendo');

  const campo=document.getElementById('cv-texto');
  if(campo&&rascunho){campo.value=rascunho;autoCrescer(campo);}
  if(emojisAbertos){
    document.getElementById('cv-emojis')?.classList.add('aberta');
    document.getElementById('cv-emoji-btn')?.classList.add('on');
  }
  if(colado)irParaOFim('cv-msgs');
  if(foco){
    if(foco.isConnected)foco.focus({preventScroll:true});
    else if(foco.id==='cv-texto')campo?.focus({preventScroll:true});
  }
  if(buscandoVinculo){
    const q=document.getElementById('cv-vinculo-q');
    if(q){q.focus();q.setSelectionRange(q.value.length,q.value.length);}
  }
}

/* Ficha + funil + agendamentos + atalhos — o que se sabe deste lead sem sair
   do chat. `det.ficha`/`det.agendamentos` já vêm prontos de
   GET /api/wa/conversations/{id} (routers/wa.py). */
function fichaHtml(c,det){
  const tel=(c.phone_e164||'').replace(/\D/g,'');
  return `<div class="cv-ficha-acoes">
      ${tel&&c.do_meu_numero?`<a class="cv-btn" href="https://wa.me/${tel}" target="_blank" rel="noopener">Abrir WhatsApp</a>`:''}
      <button type="button" class="cv-btn" onclick="copiarTelefone(this,'${esc(c.phone_e164||'')}')">Copiar número</button>
    </div>
    ${c.lead_id==null&&c.do_meu_numero?vinculoHtml(c):''}
    ${funilHtml(c.stage)}
    ${janelaHtml(c)}
    ${fichaCamposHtml(det.ficha)}
    ${agendamentosHtml(det.agendamentos)}`;
}

/* "X de 5" só entre as etapas ativas do funil (routers/leads.py::PIPELINE_STAGES,
   reaproveitando STAGE_ORDER/STAGE_LABELS do dashboard) — "perdido" é um selo
   à parte, não uma posição na barra: recuar não é "estar mais perto do fim". */
function funilHtml(stage){
  if(!stage)return '';
  if(stage==='perdido'){
    return `<div class="cv-ficha-sec"><div class="cv-ficha-sec-tit">Etapa do funil</div>
      <span class="cv-selo pausada">Perdido</span></div>`;
  }
  const ativas=STAGE_ORDER.filter(s=>s!=='perdido');
  const i=ativas.indexOf(stage);
  return `<div class="cv-ficha-sec">
    <div class="cv-ficha-sec-tit">Etapa do funil${i>=0?` · ${i+1} de ${ativas.length}`:''}</div>
    <div class="cv-funil-nome">${esc(STAGE_LABELS[stage]||stage)}</div>
  </div>`;
}

function janelaHtml(c){
  if(!c.janela_expira_em)return '';
  return `<div class="cv-ficha-janela ${c.janela_aberta?'aberta':'fechada'}">
    ${c.janela_aberta?'🔓':'🔒'} Janela de 24h: ${esc(c.janela_expira_em)}
  </div>`;
}

function fichaCamposHtml(ficha){
  const linhas=Object.entries(ficha||{});
  if(!linhas.length)return '';
  return `<div class="cv-ficha-sec">
    <div class="cv-ficha-sec-tit">Ficha (planilha)</div>
    <dl class="cv-ficha-campos">
      ${linhas.map(([k,v])=>`<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}
    </dl>
  </div>`;
}

function agendamentosHtml(lista){
  if(!lista||!lista.length)return '';
  return `<div class="cv-ficha-sec">
    <div class="cv-ficha-sec-tit">Agendamentos</div>
    <ul class="cv-agenda-lista">
      ${lista.map(a=>`<li class="${a.ja_passou?'passou':''}">
        ${esc(_horaCurta(a.quando))}${a.notas?` · ${esc(a.notas.slice(0,60))}`:''}
        ${a.ja_passou?'<span class="cv-agenda-tag">já passou</span>':''}
      </li>`).join('')}
    </ul>
  </div>`;
}

function copiarTelefone(btn,tel){
  if(!tel||!navigator.clipboard)return;
  navigator.clipboard.writeText(tel).then(()=>{
    if(!btn)return;
    const original=btn.textContent;
    btn.textContent='Copiado!';
    setTimeout(()=>{btn.textContent=original;},1500);
  }).catch(()=>{});
}

function voltarParaLista(){
  _conversaAberta=null;
  document.getElementById('cv-wrap')?.classList.remove('lendo');
  const painel=document.getElementById('cv-panel');
  if(painel)painel.innerHTML=painelVazio();
  document.querySelectorAll('.cv-card').forEach(el=>el.classList.remove('aberta'));
}

/* ══════ PEÇAS COMPARTILHADAS COM O SIMULADOR ══════ */

/* Rolagem: a conversa abre no fim, onde está a mensagem nova. Só rola sozinho
   quando o usuário já estava no fim — puxar a tela de quem está lendo o
   histórico é a forma mais rápida de fazer alguém perder a linha. */
function irParaOFim(id,suave){
  const el=document.getElementById(id);
  if(!el)return;
  el.scrollTo({top:el.scrollHeight,behavior:suave?'smooth':'auto'});
}
function estaNoFim(id,folga){
  const el=document.getElementById(id);
  if(!el)return true;
  return el.scrollHeight-el.scrollTop-el.clientHeight<(folga||120);
}

/* A caixa cresce com o texto até o teto do CSS — dois cliques a menos do que
   arrastar a alça de redimensionar a cada mensagem longa. */
function autoCrescer(el){
  if(!el)return;
  el.style.height='auto';
  el.style.height=Math.min(el.scrollHeight,132)+'px';
}

/* Emoji: uma grade curta dos que se usa numa conversa comercial. Um seletor
   completo seria 3.600 símbolos com busca — trabalho de sobra para o que aqui
   é um atalho. */
const _EMOJIS=['👍','🙏','✅','❌','😀','🙂','😉','😅','🤝','👋','💬','📞','📅','⏰','📎','📄','💰','🚀','⭐','❤️','🔥','👏','🎯','📊'];

function paletaEmoji(alvoId){
  return _EMOJIS.map(e=>`<button type="button" onclick="inserirEmoji('${alvoId}','${e}')"
    title="Inserir ${e}" aria-label="Emoji ${e}">${e}</button>`).join('');
}

function alternarEmojis(paletaId,botaoId){
  document.getElementById(paletaId)?.classList.toggle('aberta');
  document.getElementById(botaoId)?.classList.toggle('on');
}

function inserirEmoji(alvoId,emoji){
  const el=document.getElementById(alvoId);
  if(!el)return;
  const i=el.selectionStart??el.value.length;
  const j=el.selectionEnd??i;
  el.value=el.value.slice(0,i)+emoji+el.value.slice(j);
  el.selectionStart=el.selectionEnd=i+emoji.length;
  el.focus();autoCrescer(el);
}

/* Hoje / Ontem / a data. O separador existe para a hora solta da bolha não
   ficar ambígua entre "14:20 de hoje" e "14:20 da semana passada". */
function _diaLabel(d){
  const hoje=new Date(),ontem=new Date();ontem.setDate(hoje.getDate()-1);
  if(d.toDateString()===hoje.toDateString())return 'Hoje';
  if(d.toDateString()===ontem.toDateString())return 'Ontem';
  return d.toLocaleDateString('pt-BR',{day:'2-digit',month:'long',year:
    d.getFullYear()===hoje.getFullYear()?undefined:'numeric'});
}

/* Na lista: hora se foi hoje, "Ontem", o dia da semana na última semana, data
   depois disso — a mesma escala de qualquer app de mensagem. */
function _horaCurta(iso){
  if(!iso)return '';
  const d=iso instanceof Date?iso:new Date(iso);
  if(isNaN(d))return '';
  const hoje=new Date(),ontem=new Date();ontem.setDate(hoje.getDate()-1);
  if(d.toDateString()===hoje.toDateString())
    return d.toLocaleTimeString('pt-BR',{hour:'2-digit',minute:'2-digit'});
  if(d.toDateString()===ontem.toDateString())return 'Ontem';
  if((hoje-d)/86400000<7)return d.toLocaleDateString('pt-BR',{weekday:'short'}).replace('.','');
  return d.toLocaleDateString('pt-BR',{day:'2-digit',month:'2-digit'});
}

/* "Assumir agora" aparece sempre — é a saída de emergência, e saída de
   emergência que só aparece em certos estados não serve para nada. */
function botoesConversa(c){
  const b=(acao,rotulo,titulo,cls)=>`<button type="button" class="cv-btn ${cls||''}" onclick="acaoConversa(${c.id},'${acao}')" title="${titulo}">${rotulo}</button>`;
  if(!c.do_meu_numero){
    // Quem recebeu a conversa não liga a IA nem encerra.
    if(c.lead_id==null||c.ai_status==='STOPPED')return '';
    return b('assumir','Assumir','A IA para e você responde','destaque')
      +(c.ai_status==='AI_ACTIVE'?b('pausar','Pausar IA','Ninguém responde até você retomar'):'');
  }
  if(c.lead_id==null){
    // Sem lead não há automação: nem "assumir" (já é sua) nem "devolver para
    // a IA" (o portão recusaria). Vincular a um lead fica na coluna da ficha.
    return c.ai_status!=='STOPPED'?b('encerrar','Encerrar','Nada mais é enviado'):'';
  }
  const botoes=[b('assumir','Assumir','A IA para e você responde','destaque')];
  if(c.ai_status==='AI_ACTIVE')botoes.push(b('pausar','Pausar IA','Ninguém responde até você retomar'));
  else if(c.ai_status!=='STOPPED')botoes.push(b('retomar','Devolver à IA','A IA volta a responder'));
  if(c.ai_status!=='STOPPED')botoes.push(b('encerrar','Encerrar','Nada mais é enviado'));
  return botoes.join('');
}

/* ══════ VÍNCULO: conversa sem lead → lead ══════
   Contato que veio do celular (Coexistência) e que é, na verdade, um lead.
   Os candidatos com o mesmo telefone aparecem sem precisar digitar nada — são
   quase certamente a mesma pessoa. A busca e o resultado ficam guardados aqui
   porque o painel é remontado a cada 15 s pelo polling. */
let _vinculo={conversa:null,q:'',itens:null,carregando:false};
let _vinculoTimer=null;

function vinculoHtml(c){
  if(_vinculo.conversa!==c.id){
    _vinculo={conversa:c.id,q:'',itens:null,carregando:false};
    buscarLeadsParaVincular(c.id,'');
  }
  const itens=_vinculo.itens;
  const lista=_vinculo.carregando&&!itens
    ?'<div class="cv-vinculo-nada">Procurando…</div>'
    :(itens&&itens.length
      ?itens.map(l=>`<button type="button" class="cv-vinculo-item" onclick="vincularLead(${c.id},${Number(l.id)})"
            title="Ligar esta conversa a ${esc(l.company_name||l.domain||'este lead')}">
          <span>${esc(l.company_name||l.domain||'Lead #'+l.id)}</span>
          ${l.mesmo_telefone?'<span class="cv-vinculo-tag">mesmo telefone</span>':''}
        </button>`).join('')
      :`<div class="cv-vinculo-nada">${_vinculo.q?'Nenhum lead com esse nome.':'Nenhum lead com este telefone. Busque pela empresa.'}</div>`);
  return `<div class="cv-ficha-sec cv-vinculo">
      <div class="cv-ficha-sec-tit">Vincular a um lead</div>
      <p class="cv-vinculo-desc">Esta conversa ainda não é de nenhum lead.</p>
      <input id="cv-vinculo-q" class="cv-vinculo-q" placeholder="Buscar empresa"
             autocomplete="off" value="${esc(_vinculo.q)}"
             oninput="digitarBuscaVinculo(${c.id},this.value)" aria-label="Buscar lead para vincular"/>
      <div class="cv-vinculo-lista" id="cv-vinculo-lista">${lista}</div>
    </div>`;
}

function digitarBuscaVinculo(id,valor){
  _vinculo.q=valor||'';
  clearTimeout(_vinculoTimer);
  _vinculoTimer=setTimeout(()=>buscarLeadsParaVincular(id,_vinculo.q),300);
}

async function buscarLeadsParaVincular(id,q){
  _vinculo.carregando=true;
  try{
    const resp=await authFetch(`/api/wa/conversations/${id}/leads-sugeridos?q=${encodeURIComponent(q||'')}`);
    if(_vinculo.conversa!==id||_vinculo.q!==(q||''))return;   // resposta velha
    _vinculo.itens=resp.ok?await resp.json():[];
  }catch(_){_vinculo.itens=[];}
  finally{_vinculo.carregando=false;}
  const caixa=document.getElementById('cv-vinculo-lista');
  const c=_conversas.find(x=>x.id===id);
  if(caixa&&c){
    // Só a lista: redesenhar o bloco tiraria o foco do campo de busca.
    const tmp=document.createElement('div');
    tmp.innerHTML=vinculoHtml(c);
    const nova=tmp.querySelector('#cv-vinculo-lista');
    if(nova)caixa.innerHTML=nova.innerHTML;
  }
}

async function vincularLead(id,leadId){
  try{
    const resp=await authFetch(`/api/wa/conversations/${id}/lead`,{method:'PATCH',body:JSON.stringify({lead_id:leadId})});
    if(!resp.ok){alert((await resp.json()).detail||'Não foi possível vincular.');return;}
    _vinculo={conversa:null,q:'',itens:null,carregando:false};
    await loadConversas();
    abrirConversa(id,true);
  }catch(_){alert('Sem conexão. Tente de novo.');}
}

async function acaoConversa(id,acao){
  if(acao==='encerrar'&&!confirm('Encerrar esta conversa? Nada mais será enviado.'))return;
  try{
    const resp=await authFetch(`/api/wa/conversations/${id}`,{method:'PATCH',body:JSON.stringify({acao})});
    if(!resp.ok){alert((await resp.json()).detail||'Não foi possível concluir.');return;}
    await loadConversas();
    abrirConversa(id,true);
  }catch(_){alert('Sem conexão. Tente de novo.');}
}

async function enviarResposta(id){
  const campo=document.getElementById('cv-texto');
  const msg=document.getElementById('cv-msg');
  const texto=(campo&&campo.value||'').trim();
  if(!texto){campo&&campo.focus();return;}
  msg.className='cv-reply-sub';msg.textContent='Enviando…';
  // Limpa o campo antes da resposta do servidor: se der erro, o texto volta
  // logo abaixo — e enquanto isso ninguém manda a mesma frase duas vezes por
  // achar que o primeiro Enter não pegou.
  campo.value='';autoCrescer(campo);
  try{
    const resp=await authFetch(`/api/wa/conversations/${id}/reply`,{method:'POST',body:JSON.stringify({texto})});
    const json=await resp.json();
    if(!resp.ok){
      campo.value=texto;autoCrescer(campo);
      msg.className='cv-reply-sub sub-err';msg.textContent=json.detail||'Não foi possível enviar.';
      return;
    }
    renderPainelConversa(json);
    irParaOFim('cv-msgs',true);
    loadConversas();
  }catch(_){
    campo.value=texto;autoCrescer(campo);
    msg.className='cv-reply-sub sub-err';msg.textContent='Sem conexão. A mensagem não foi enviada.';
  }
}

/* ════════════════════════════════════════════════════════════════
   CONVERSA DE TESTE (ex-"Simulador da IA")
   Mesma conversa que o lead teria, sem nada sair para a Meta e sem tocar
   num lead real — agora como um card fixo dentro de Conversas, em vez de
   uma tela própria. Ao lado do chat, o raio-x: o que a IA classificou, com
   quanta confiança e qual regra decidiu o resto. O chat sozinho mostra a
   resposta; ele não mostra o porquê — que é o que se precisa saber antes
   de deixar isto falando com clientes.
   ════════════════════════════════════════════════════════════════ */

/* Uma frase típica por intenção. Existem para o teste percorrer os nove
   caminhos sem a pessoa ter que adivinhar como um lead escreveria cada um. */
const _SIM_SUGESTOES=[
  {txt:'Sou eu mesmo, pode falar',esperado:'CONFIRMOU_PESSOA'},
  {txt:'O que exatamente vocês fazem?',esperado:'CONVERSANDO'},
  {txt:'Prefiro falar com uma pessoa, não com robô',esperado:'QUER_HUMANO'},
  {txt:'Quanto custa? Me manda uma proposta',esperado:'NEGOCIANDO'},
  {txt:'Não sou eu quem cuida disso aqui',esperado:'PESSOA_ERRADA'},
  {txt:'Já somos clientes de vocês',esperado:'JA_E_CLIENTE'},
  {txt:'Não quero mais receber mensagens',esperado:'PEDIU_PARAR'},
  {txt:'Vocês emitem nota fiscal avulsa em Manaus?',esperado:'FORA_DA_BASE'},
  {txt:'ok',esperado:'AMBIGUO'},
];

const _SIM_ACAO_LBL={
  respondeu:'Respondeu',
  chamou_humano:'Chamou você',
  encerrou:'Encerrou',
  nao_enviou:'Não enviou',
};

/* O painel da conversa de teste: mesmo chat e mesma caixa de resposta do
   painel real (renderPainelConversa), com o raio-x no lugar da ficha —
   aqui não há lead de verdade para mostrar. */
function _renderPainelTeste(painel,rascunho,colado,emojisAbertos){
  const st=_simStatus||{};
  const s=_simSessao||{mensagens:[],turnos:[],empresa:''};
  const tom=st.ia_configurada?'ativa':'pausada';

  const aviso=st.ia_configurada?'':`<div class="cv-warn">
    <strong>IA desligada neste servidor.</strong>
    Toda mensagem vai cair em "chamou você".
    <span class="cv-vars"><code>GROQ_API_KEY</code></span></div>`;

  const horario=st.pode_enviar_agora
    ? (st.fora_do_horario
        ? '<span class="sim-chip neutro" title="Fora do horário comercial a IA responde em uma frase só">Fora do expediente · resposta curta</span>'
        : '<span class="sim-chip ok">Horário comercial</span>')
    : '<span class="sim-chip neutro" title="Neste horário a produção ficaria calada; a conversa de teste ignora a trava para você poder testar">Horário de silêncio · trava ignorada</span>';

  painel.innerHTML=`
    <div class="cv-panel-chat">
      <div class="cv-head">
        <button type="button" class="cv-voltar" onclick="voltarParaLista()" title="Voltar para a lista" aria-label="Voltar">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
        </button>
        ${avatarHtml('Conversa de teste',tom,true)}
        <div class="cv-head-txt">
          <div class="cv-head-nome">Conversa de teste <span class="cv-tag-teste">TESTE</span></div>
          <div class="cv-head-sub">
            <input id="sim-empresa" value="${esc(s.empresa||'')}" placeholder="Empresa do lead fictício"
                   aria-label="Nome da empresa fictícia" title="Este nome vai no prompt, igual ao de um lead real" />
          </div>
        </div>
        ${st.ia_configurada
          ? `<span class="sim-chip ok" title="Modelo que classifica e redige">IA ativa · <code>${esc(st.modelo||'')}</code></span>`
          : '<span class="sim-chip off">IA desligada</span>'}
      </div>
      ${aviso}
      <div class="cv-explica">Você escreve como o <strong>lead</strong> e a IA responde. Nada é enviado. ${horario}</div>
      <div class="cv-acoes">
        <button type="button" class="cv-btn destaque" onclick="reiniciarConversaTeste()"
                title="Apaga a conversa de teste e começa outra">Recomeçar</button>
      </div>
      <div class="cv-msgs" id="cv-msgs">${bolhasDeMensagens(s.mensagens,{teste:true,vazio:'Escreva como se fosse o lead.'})}</div>
      <div class="sim-sug">
        <span class="sim-sug-lbl">Exemplos:</span>
        <div class="sim-sug-row">
          ${_SIM_SUGESTOES.map((x,i)=>`<button type="button" onclick="usarSugestao(${i})"
            title="Deveria ser classificada como ${x.esperado}">${esc(x.txt)}</button>`).join('')}
        </div>
      </div>
      <div class="cv-emojis" id="cv-emojis">${paletaEmoji('cv-texto')}</div>
      <div class="cv-reply">
        <button type="button" class="cv-icon-btn" id="cv-emoji-btn"
                onclick="alternarEmojis('cv-emojis','cv-emoji-btn')"
                title="Inserir um emoji" aria-label="Emoji">☺</button>
        <textarea id="cv-texto" class="cv-textarea" rows="1"
                  placeholder="Escreva como se fosse o lead…" aria-label="Mensagem do lead fictício"
                  oninput="autoCrescer(this)"
                  onkeydown="if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();enviarMensagemTeste()}"></textarea>
        <button type="button" class="cv-send" id="cv-send" onclick="enviarMensagemTeste()"
                title="Enviar como o lead (Enter)" aria-label="Enviar">
          <svg viewBox="0 0 24 24" fill="currentColor"><path d="M3.4 20.4 21 12 3.4 3.6 3.4 10.2 15 12 3.4 13.8z"/></svg>
        </button>
      </div>
      <div class="cv-reply-sub" id="cv-msg">A leitura da IA aparece ao lado.</div>
    </div>
    <aside class="cv-panel-aside sim-xray">
      <div class="sim-xray-head">
        <strong>O que a IA entendeu</strong>
        <span>Mais recente primeiro. Mesmas regras da produção.</span>
      </div>
      <div class="sim-xray-body" id="cv-aside-body">${raioX(s.turnos)}</div>
    </aside>`;

  document.querySelectorAll('.cv-card').forEach(el=>el.classList.remove('aberta'));
  document.getElementById('cv-card-teste')?.classList.add('aberta');
  document.getElementById('cv-wrap')?.classList.add('lendo');

  const campo=document.getElementById('cv-texto');
  if(campo&&rascunho){campo.value=rascunho;autoCrescer(campo);}
  if(emojisAbertos){
    document.getElementById('cv-emojis')?.classList.add('aberta');
    document.getElementById('cv-emoji-btn')?.classList.add('on');
  }
  if(colado)irParaOFim('cv-msgs');
}

function raioX(turnos){
  if(!turnos||!turnos.length){
    return `<div class="sim-xray-vazio">Mande uma mensagem ao lado.</div>`;
  }
  return turnos.slice().reverse().map((t,i)=>blocoTurno(t,i===0)).join('');
}

function blocoTurno(t,atual){
  const corte=(_simStatus&&_simStatus.confianca_minima)||0.7;
  const pct=Math.round((t.confianca||0)*100);
  const baixa=!t.confiavel?' baixa':'';
  // A barra mostra o corte como um risco porque o número sozinho não explica
  // por que 68% reprova e 71% aprova.
  const conf=t.intencao?`<div class="sim-conf">
    <div class="sim-conf-topo"><span>Confiança</span><b>${pct}%</b></div>
    <div class="sim-conf-track">
      <div class="sim-conf-fill${baixa}" style="width:${pct}%"></div>
      <div class="sim-conf-corte" style="left:${Math.round(corte*100)}%"
           title="Corte de ${Math.round(corte*100)}%"></div>
    </div>
    <div class="sim-conf-nota">${t.confiavel
      ? `Acima de ${Math.round(corte*100)}%: vale.`
      : `Abaixo de ${Math.round(corte*100)}%: a conversa passa para você.`}</div>
  </div>`:'';

  return `<div class="sim-turno${atual?' atual':''}">
    <div class="sim-turno-top">
      <span class="sim-acao ${esc(t.acao)}">${esc(_SIM_ACAO_LBL[t.acao]||t.acao)}</span>
      <span class="sim-ms">${t.ms||0} ms</span>
    </div>
    <div class="sim-turno-body">
      <dl class="sim-linha">
        <dt>Intenção</dt>
        <dd><span class="sim-intencao">${esc(t.intencao||'—')}</span></dd>
      </dl>
      ${conf}
      ${t.fora_do_horario?'<div class="sim-motivo">Fora do expediente: o rascunho foi pedido em modo curto, de uma frase só.</div>':''}
      ${t.motivo?`<div class="sim-motivo${t.erro?' erro':''}">${esc(t.motivo)}</div>`:''}
    </div>
  </div>`;
}

function usarSugestao(i){
  const s=_SIM_SUGESTOES[i];
  if(!s)return;
  const campo=document.getElementById('cv-texto');
  if(!campo)return;
  campo.value=s.txt;autoCrescer(campo);campo.focus();
  enviarMensagemTeste();
}

async function enviarMensagemTeste(){
  if(_simOcupado)return;
  const campo=document.getElementById('cv-texto');
  const msg=document.getElementById('cv-msg');
  const texto=(campo&&campo.value||'').trim();
  if(!texto){campo&&campo.focus();return;}

  _simOcupado=true;
  document.getElementById('cv-send')?.setAttribute('disabled','');
  campo.value='';autoCrescer(campo);

  // A mensagem do lead entra na hora e o "digitando" aparece embaixo dela: é o
  // que faz a espera pela IA parecer uma conversa em vez de um formulário
  // travado. O que vier do servidor substitui isto.
  _simSessao.mensagens.push({direction:'in',body:texto,created_at:Date.now()/1000});
  const area=document.getElementById('cv-msgs');
  if(area){
    area.innerHTML=bolhasDeMensagens(_simSessao.mensagens,{teste:true})
      +`<div class="cv-typing"><span class="cv-dots"><i></i><i></i><i></i></span>
        <span class="cv-typing-txt">A IA está lendo e decidindo…</span></div>`;
    irParaOFim('cv-msgs',true);
  }
  if(msg){msg.className='cv-reply-sub';msg.textContent='Aguardando a IA…';}

  try{
    const resp=await authFetch('/api/wa/sandbox/message',
      {method:'POST',body:JSON.stringify({texto,ignorar_horario:true})});
    const turno=await resp.json();
    if(!resp.ok){
      if(msg){msg.className='cv-reply-sub sub-err';msg.textContent=turno.detail||'Não foi possível falar com a conversa de teste.';}
      campo.value=texto;autoCrescer(campo);
    }else{
      // Recarrega a sessão do servidor em vez de remendar a local: ele é quem
      // sabe o que entrou no histórico que a IA vai ler no próximo turno.
      const sess=await authFetch('/api/wa/sandbox').then(r=>r.ok?r.json():null);
      if(sess)_simSessao=sess;
      const area2=document.getElementById('cv-msgs');
      if(area2)area2.innerHTML=bolhasDeMensagens(_simSessao.mensagens,{teste:true});
      const aside=document.getElementById('cv-aside-body');
      if(aside)aside.innerHTML=raioX(_simSessao.turnos);
      if(msg){msg.className='cv-reply-sub';msg.innerHTML=_resumoDoTurno(turno);}
      irParaOFim('cv-msgs',true);
      // A prévia do card fixo (última mensagem) muda a cada turno.
      const slot=document.getElementById('cv-teste-slot');
      if(slot)slot.innerHTML=cardConversaTeste();
    }
  }catch(_){
    if(msg){msg.className='cv-reply-sub sub-err';msg.textContent='Sem conexão. Tente de novo.';}
    campo.value=texto;autoCrescer(campo);
  }finally{
    _simOcupado=false;
    document.getElementById('cv-send')?.removeAttribute('disabled');
    // O "digitando" some junto com o desbloqueio, mesmo quando deu erro.
    const area3=document.getElementById('cv-msgs');
    if(area3)area3.querySelector('.cv-typing')?.remove();
  }
}

/* A frase embaixo da caixa: o que teria acontecido de verdade. */
function _resumoDoTurno(t){
  if(t.acao==='respondeu')
    return `A IA respondeu. Em produção, isto iria para o lead.`;
  if(t.acao==='encerrou')
    return `A conversa seria <strong>encerrada</strong>.`;
  if(t.acao==='nao_enviou')
    return `Nada seria enviado agora.`;
  return `A conversa <strong>passaria para você</strong>.`;
}

async function reiniciarConversaTeste(){
  const empresa=document.getElementById('sim-empresa')?.value||'';
  try{
    const resp=await authFetch('/api/wa/sandbox/reset',
      {method:'POST',body:JSON.stringify({empresa})});
    if(!resp.ok){alert('Não foi possível recomeçar.');return;}
    _simSessao=await resp.json();
    renderPainelConversa({teste:true});
    const slot=document.getElementById('cv-teste-slot');
    if(slot)slot.innerHTML=cardConversaTeste();
  }catch(_){alert('Sem conexão. Tente de novo.');}
}

/* ══════ INICIAR CONTATO A PARTIR DA FICHA ══════
   O primeiro convite é a ação paga e irreversível do produto: chega no celular
   de uma pessoa e a Meta cobra por ela. Por isso pede confirmação explícita e
   mostra para qual número vai. */

/* Barra de ações da ficha. Fica em função separada porque o estado do WhatsApp
   pode mudar com a ficha aberta (a janela de horário vira de hora em hora) e a
   barra precisa ser redesenhada sem recarregar a ficha inteira. */
function renderLeadActions(data){
  const alvo=document.getElementById('lead-actions');
  if(!alvo)return;
  // Quando a integração não está configurada o botão continua visível, em
  // estado apagado, dizendo o que falta — some não ensina nada.
  const integ=_integr||{};
  alvo.innerHTML=[
    '<span class="la-lbl">Ações</span>',
    integ.crm_webhook
      ? `<button type="button" class="la-btn accent" onclick="pushToCrm()" title="Envia para o CRM conectado em Configurações">${IC_PUSH} Enviar ao CRM</button>`
      : `<button type="button" class="la-btn off la-ir" onclick="nav('settings')" title="Conecte seu CRM em Configurações">${IC_PUSH} Conectar CRM</button>`,
    // Exportar é de muitas empresas de uma vez, e isso se faz na Planilha.
    data&&data.id?`<span class="la-nota">Esta empresa já está na sua Planilha. <button type="button" class="btn-link" onclick="verNaPlanilha()">Ver na Planilha</button></span>`:'',
  ].filter(Boolean).join('');
}

/* O convite mora no cartão de cada decisor. Com um formulário de contato
   aberto a lista não é redesenhada, para não apagar o que está sendo digitado. */
function _redesenharConvites(){
  if(_mcEdit===null&&_mc.length)renderManualContacts();
}

/* A janela de horário como o servidor a descreveu, ou `null` quando a resposta
   guardada já venceu.

   `muda_em` é o instante em que aquela resposta deixa de valer. Comparar com o
   relógio do navegador só serve para saber que ela envelheceu — a regra
   continua morando inteira no portão, no servidor. Enquanto a resposta nova não
   chega, a tela não afirma nada sobre horário: prefere deixar o botão ativo e
   ouvir o "não" do servidor a apagá-lo por um palpite. */
let _waJanelaCarregando=false;
function janelaWa(){
  const j=_waStatus&&_waStatus.janela;
  if(!j)return null;
  if(j.muda_em&&Date.now()>=Date.parse(j.muda_em)){
    if(!_waJanelaCarregando){
      _waJanelaCarregando=true;
      loadWaStatus().finally(()=>{
        _waJanelaCarregando=false;
        // Resposta igual à vencida (servidor fora do ar): redesenhar só
        // dispararia outra consulta, sem fim.
        if(((_waStatus&&_waStatus.janela)||{}).muda_em!==j.muda_em)_redesenharConvites();
      });
    }
    return null;
  }
  return j;
}

/* O convite pago, no cartão de um decisor com número. Sem WhatsApp Business
   conectado ele não aparece: o link comum do WhatsApp, ao lado, continua. Fora
   do horário ele aparece apagado dizendo quando volta, em vez de aceitar o
   clique, pedir confirmação de um envio cobrado e só então recusar. */
function botaoWhatsappHtml(contato){
  if(!_podeWhatsapp(contato)||!(_waStatus&&_waStatus.configurado))return '';

  const j=janelaWa();
  if(j&&!j.pode_enviar){
    const rotulo=j.indeterminado
      ? 'Convite · horário indefinido'
      : (j.volta_em?`Convite · fora do horário · volta ${j.volta_em}`
                   :'Convite · fora do horário');
    return `<span class="mc-act off" title="${esc(j.explicacao)}">${IC_CHAT} ${esc(rotulo)}</span>`;
  }

  // Dentro da faixa de envio, mas fora do comercial: o convite sai igual; o que
  // muda é o tamanho da resposta automática, se o lead responder agora.
  const ressalva=j&&j.fora_do_horario
    ? ' Fora do horário comercial, a resposta automática é curta.'
    : '';
  return `<button type="button" class="mc-act" onclick="iniciarWhatsapp(${Number(contato.id)})" title="Envia o convite para ${esc(contato.phone)}. A Meta cobra esta mensagem.${esc(ressalva)}">${IC_CHAT} Enviar convite</button>`;
}

async function iniciarWhatsapp(contatoId){
  const c=_mc.find(x=>x.id===contatoId);
  if(!currentLeadId||!_podeWhatsapp(c))return;
  if(!confirm(`Enviar convite de WhatsApp para ${c.name||'este contato'}, ${c.phone}?\n\nA Meta cobra esta mensagem.`))return;
  try{
    // O número vai junto: sem ele, um decisor que perdeu o telefone noutra aba
    // faria o servidor cair no telefone geral da empresa.
    const resp=await authFetch('/api/wa/start',{method:'POST',
      body:JSON.stringify({lead_id:currentLeadId,decision_maker_id:c.id,phone:c.phone})});
    const json=await resp.json();
    if(!resp.ok){
      alert(json.detail||'Não foi possível iniciar a conversa.');
      // O portão é quem manda: se ele recusou, o que a tela sabia sobre a
      // janela está velho. Recarrega para o botão passar a mostrar o motivo em
      // vez de continuar convidando para o mesmo clique.
      if(resp.status===409)loadWaStatus().finally(_redesenharConvites);
      return;
    }
    nav('conversas');
  }catch(_){alert('Sem conexão. Tente de novo.');}
}

/* ══════ TELEFONE — o único campo da ficha que se corrige à mão ══════
   A coleta acha o telefone publicado no site: quase sempre a central. Dizer
   isso na tela evita a descoberta cara — ligar, cair na recepção e perder a
   janela de contato com o decisor. */

function phoneCellHtml(delay){
  const d=currentLeadData||{};
  const editar=`<button type="button" class="cell-edit" onclick="editPhone()" title="Corrigir o telefone">${d.phone?'Editar':'Informar'}</button>`;
  const topo=`<span class="data-lbl">${IC_PHONE}Telefone da empresa</span>`;
  if(!d.phone){
    return `<div class="data-cell" id="phone-cell" style="animation-delay:${delay}ms">${topo}
      <span class="data-val muted">—</span>
      <span class="data-sub">Não encontrado. ${editar}</span></div>`;
  }
  // O banco não guarda de onde o número veio. Só dá para afirmar o que
  // acabou de ser digitado aqui.
  const tipo=d.phone_is_mobile===false
    ? 'Central da empresa.'
    : (d.phone_is_mobile===true ? 'Celular.' : 'Telefone geral.');
  const sub=`${tipo} Origem: ${d._foneDigitado?'informado por você':'site da empresa ou cadastro'}.`;
  return `<div class="data-cell" id="phone-cell" style="animation-delay:${delay}ms">${topo}
    <span class="data-val">${esc(d.phone)}</span>
    <span class="data-sub">${sub} ${editar}</span></div>`;
}

function renderPhoneCell(){
  const cell=document.getElementById('phone-cell');
  if(cell)cell.outerHTML=phoneCellHtml(0);
}

function editPhone(){
  const cell=document.getElementById('phone-cell');
  if(!cell)return;
  const atual=(currentLeadData&&currentLeadData.phone)||'';
  cell.innerHTML=`<span class="data-lbl">${IC_PHONE}Telefone da empresa</span>
    <div class="cell-edit-row">
      <input id="phone-input" class="cell-inp" value="${esc(atual)}" placeholder="(11) 98888-7777" aria-label="Telefone da empresa"/>
      <button type="button" class="cell-save" onclick="savePhone()">Salvar</button>
      <button type="button" class="cell-cancel" onclick="renderPhoneCell()">Cancelar</button>
    </div>
    <span class="data-sub" id="phone-msg">Com DDD. Em branco apaga.</span>`;
  const inp=document.getElementById('phone-input');
  inp.focus();inp.select();
  inp.addEventListener('keydown',e=>{
    if(e.key==='Enter')savePhone();
    if(e.key==='Escape')renderPhoneCell();
  });
}

async function savePhone(){
  const inp=document.getElementById('phone-input');
  const msg=document.getElementById('phone-msg');
  if(!inp||!currentLeadId)return;
  msg.className='data-sub';msg.textContent='Salvando…';
  try{
    const resp=await authFetch(`/api/leads/${currentLeadId}`,{method:'PATCH',body:JSON.stringify({phone:inp.value})});
    const json=await resp.json();
    if(!resp.ok){msg.className='data-sub sub-err';msg.textContent=json.detail||'Não foi possível salvar.';return;}
    currentLeadData={...json,_foneDigitado:true};
    renderPhoneCell();
    if(_mcEdit===null)loadManualContacts();   // o número novo pode ser igual ao de um decisor
  }catch(e){msg.className='data-sub sub-err';msg.textContent='Sem conexão. Não foi salvo.';}
}


/* ══════ CONTATOS DA EMPRESA (Lusha Prospecting) ══════

   A API separa listar de revelar, e a tela reflete isso: os cards chegam com
   nome, cargo e localização já visíveis (listar 25 custa 1 crédito), e cada um
   tem um botão que revela e-mail/telefone (1 e 5 créditos, respectivamente).
   Revelar acontece um contato por vez, sob clique — nunca em lote, nunca em
   segundo plano. O crédito é da conta Lusha do próprio usuário.

   Sem chave conectada nada disso chama a Lusha: a lista vem do caminho
   gratuito e a tela diz de onde veio. */

const _prosp={
  page:0, pageSize:20, total:0, fonte:'free', contatos:[], erro:null,
  cargo:'', senioridade:new Set(), departamentos:new Set(), dataPoints:new Set(),
  vocab:null, carregando:false,
};

async function _prospVocab(){
  if(_prosp.vocab)return _prosp.vocab;
  try{
    const resp=await authFetch('/api/lusha/filters');
    _prosp.vocab=await resp.json();
  }catch(e){
    // Sem o vocabulário a sidebar não aparece, mas a lista continua vindo —
    // filtro é conveniência, lista é o produto.
    _prosp.vocab={seniority:[],departments:[],data_points:[],pricing:{}};
  }
  return _prosp.vocab;
}

async function loadPopularContacts(){
  if(!currentLeadId)return;
  const list=document.getElementById('decisores-list');
  if(!list)return;
  _prosp.page=0;
  _prosp.cargo='';_prosp.senioridade.clear();_prosp.departamentos.clear();_prosp.dataPoints.clear();
  await _prospVocab();
  await _prospBuscar();
}

function _prospQuery(){
  const q=new URLSearchParams();
  q.set('page',_prosp.page);
  q.set('page_size',_prosp.pageSize);
  if(_prosp.cargo)q.set('job_titles',_prosp.cargo);
  _prosp.senioridade.forEach(v=>q.append('seniority',v));
  _prosp.departamentos.forEach(v=>q.append('departments',v));
  _prosp.dataPoints.forEach(v=>q.append('data_points',v));
  return q.toString();
}

async function _prospBuscar(){
  const list=document.getElementById('decisores-list');
  if(!list||!currentLeadId)return;
  _prosp.carregando=true;
  list.innerHTML='<div class="muted-box">Carregando…</div>';
  try{
    const resp=await authFetch(`/api/leads/${currentLeadId}/contacts?${_prospQuery()}`);
    const json=await resp.json();
    if(!resp.ok||!json.success){
      list.innerHTML=`<div class="muted-box">${esc(json.detail||'Não foi possível carregar os contatos.')}</div>`;
      return;
    }
    _prosp.contatos=json.contatos||[];
    _prosp.total=json.total||0;
    _prosp.fonte=json.fonte||'free';
    _prosp.page=json.page||0;
    _prosp.pageSize=json.page_size||20;
    _prosp.erro=json.erro||null;
    renderProspecting();
  }catch(e){
    list.innerHTML='<div class="muted-box">Sem conexão. Tente de novo.</div>';
  }finally{_prosp.carregando=false;}
}

/* Cada mudança de filtro volta para a primeira página: manter a página atual
   mostraria "página 3 de 1" e uma lista vazia que parece falha do produto. */
function prospFiltro(tipo,valor){
  const alvo={seniority:_prosp.senioridade,dep:_prosp.departamentos,dp:_prosp.dataPoints}[tipo];
  if(!alvo)return;
  const v=tipo==='seniority'?Number(valor):valor;
  if(alvo.has(v))alvo.delete(v);else alvo.add(v);
  _prosp.page=0;
  _prospBuscar();
}

function prospCargo(valor){
  _prosp.cargo=(valor||'').trim();
  _prosp.page=0;
  _prospBuscar();
}

function prospPagina(delta){
  const ultima=Math.max(0,Math.ceil(_prosp.total/_prosp.pageSize)-1);
  const nova=Math.min(ultima,Math.max(0,_prosp.page+delta));
  if(nova===_prosp.page)return;
  _prosp.page=nova;
  _prospBuscar();
}

function _prospSidebar(){
  const v=_prosp.vocab||{seniority:[],departments:[],data_points:[]};
  const chk=(marcado,rotulo,onclick)=>
    `<label class="pr-chk"><input type="checkbox" ${marcado?'checked':''} onchange="${onclick}"><span>${esc(rotulo)}</span></label>`;

  const sen=(v.seniority||[]).map(s=>
    chk(_prosp.senioridade.has(s.id),s.pt||s.label,`prospFiltro('seniority',${s.id})`)).join('');
  const dep=(v.departments||[]).map(d=>
    chk(_prosp.departamentos.has(d),d,`prospFiltro('dep','${d.replace(/'/g,"\\'")}')`)).join('');

  // Só dois pontos de dados na sidebar, e são os que mudam a decisão de quem
  // prospecta: "tem celular" e "tem e-mail". Listar os oito nomes técnicos da
  // API (unknown_phone, no_dnc_phone…) só ocuparia espaço.
  const dp=[['mobile_phone','Só com celular'],['work_email','Só com e-mail']].map(([k,r])=>
    chk(_prosp.dataPoints.has(k),r,`prospFiltro('dp','${k}')`)).join('');

  return `<aside class="pr-side">
    <div class="pr-side-grp">
      <div class="pr-side-t">Cargo</div>
      <input class="pr-busca" type="text" placeholder="ex.: Diretor de TI" value="${esc(_prosp.cargo)}"
             onchange="prospCargo(this.value)" onkeydown="if(event.key==='Enter'){event.preventDefault();prospCargo(this.value)}">
    </div>
    ${dp?`<div class="pr-side-grp"><div class="pr-side-t">Dados</div>${dp}</div>`:''}
    ${sen?`<div class="pr-side-grp"><div class="pr-side-t">Senioridade</div>${sen}</div>`:''}
    ${dep?`<div class="pr-side-grp"><div class="pr-side-t">Departamento</div>
      <div class="pr-side-scroll">${dep}</div></div>`:''}
  </aside>`;
}

function _prospBadges(dp){
  if(!dp)return '';
  const cel=(dp.mobile_phone||0)+(dp.direct_phone||0);
  const mail=(dp.work_email||0)+(dp.email||0)+(dp.private_email||0);
  const out=[];
  if(cel)out.push(`<span class="pr-badge" title="${cel} telefone(s) disponível(is)">📱${cel>1?`<sup>${cel}</sup>`:''}</span>`);
  if(mail)out.push(`<span class="pr-badge" title="${mail} e-mail(s) disponível(is)">✉${mail>1?`<sup>${mail}</sup>`:''}</span>`);
  return out.join('');
}

function _prospSetores(lista){
  if(!lista||!lista.length)return '';
  const mostra=lista.slice(0,2).map(s=>`<span class="pr-tag">${esc(s)}</span>`).join('');
  const resto=lista.length-2;
  return `<div class="pr-tags">${mostra}${resto>0?`<span class="pr-tag pr-tag-mais">+${resto}</span>`:''}</div>`;
}

function _prospCusto(canReveal){
  if(!canReveal||!canReveal.length)return null;
  return canReveal.reduce((soma,i)=>soma+(i&&typeof i.credits==='number'?i.credits:0),0);
}

function _prospCard(p){
  const init=((p.name||'?').trim()[0]||'?').toUpperCase();
  const perfil=_linkedinHref(p.linkedin_url);
  const li=perfil?`<a class="pr-li" href="${esc(perfil)}" target="_blank" rel="noopener" title="Abrir LinkedIn">in</a>`:'';
  const cargo=p.title_found||p.title_searched||'';
  const email=(p.probable_emails||[])[0];
  const endereco=typeof email==='string'?email:(email&&email.email);
  const custo=_prospCusto(p.can_reveal);

  let acao;
  if(p.revealed){
    // Revelado: dado à vista e ações. Nenhuma delas chama a Lusha de novo.
    const linhas=[];
    if(p.phone)linhas.push(`<div class="pr-row"><span class="pr-row-ic">📱</span><span class="pr-val">${esc(p.phone)}</span>
      <button class="pr-copy" onclick="prospCopiar(this.previousElementSibling.textContent)" title="Copiar telefone">copiar</button></div>`);
    if(endereco)linhas.push(`<div class="pr-row"><span class="pr-row-ic">✉</span><span class="pr-val">${esc(endereco)}</span>
      <button class="pr-copy" onclick="prospCopiar(this.previousElementSibling.textContent)" title="Copiar e-mail">copiar</button></div>`);
    if(!linhas.length)linhas.push('<div class="pr-row pr-vazio">Sem e-mail nem telefone.</div>');
    acao=`<div class="pr-dados">${linhas.join('')}</div>`;
  }else if(p.source==='lusha'&&p.can_reveal&&p.can_reveal.length){
    // O custo aparece ANTES do clique. Quem paga tem que saber quanto vai
    // gastar antes de gastar — 5 créditos por telefone não é detalhe.
    acao=`<button class="pr-reveal" onclick="prospRevelar(${p.id},this)">Mostrar detalhes${custo?` · ${custo} crédito${custo>1?'s':''}`:''}</button>`;
  }else if(p.source==='lusha'){
    acao='<div class="pr-row pr-vazio">Sem e-mail nem telefone revelável.</div>';
  }else{
    const linhas=[];
    if(p.phone)linhas.push(`<div class="pr-row"><span class="pr-row-ic">📱</span><span class="pr-val">${esc(p.phone)}</span></div>`);
    if(endereco)linhas.push(`<div class="pr-row"><span class="pr-row-ic">✉</span><span class="pr-val">${esc(endereco)}</span>
      <span class="pr-palpite" title="E-mail deduzido do padrão do domínio, não verificado">palpite</span></div>`);
    acao=linhas.length?`<div class="pr-dados">${linhas.join('')}</div>`:'';
  }

  return `<div class="pr-card" id="pr-${p.id}">
    <div class="pr-head">
      <div class="pr-ava">${init}</div>
      <div class="pr-info">
        <div class="pr-name">${esc(p.name||'—')}${li}${_prospBadges(p.data_points)}</div>
        ${cargo?`<div class="pr-cargo">${esc(cargo)}</div>`:''}
        ${p.location?`<div class="pr-loc">${esc(p.location)}</div>`:''}
        ${_prospSetores(p.company_industries)}
      </div>
    </div>
    ${acao}
  </div>`;
}

function _prospRodape(){
  const ultima=Math.max(1,Math.ceil(_prosp.total/_prosp.pageSize));
  if(_prosp.total<=_prosp.pageSize)return '';
  const ini=_prosp.page*_prosp.pageSize+1;
  const fim=Math.min(_prosp.total,ini+_prosp.contatos.length-1);
  return `<div class="pr-pag">
    <button class="pr-pag-btn" ${_prosp.page<=0?'disabled':''} onclick="prospPagina(-1)">Anterior</button>
    <span class="pr-pag-txt">${ini}–${fim} de ${_prosp.total}</span>
    <button class="pr-pag-btn" ${_prosp.page>=ultima-1?'disabled':''} onclick="prospPagina(1)">Próxima</button>
  </div>`;
}

function renderProspecting(){
  const root=document.getElementById('decisores-list');
  if(!root)return;

  // A tela diz de onde veio a lista: pago e gratuito têm garantias diferentes,
  // e esconder isso faria o usuário culpar o produto por um limite da fonte.
  const fonte=_prosp.fonte==='lusha'
    ? '<span class="pr-fonte pr-fonte-paga">Lusha · verificados</span>'
    : '<span class="pr-fonte">Fontes públicas</span>';

  const aviso=_prosp.erro
    ? `<div class="pr-aviso">${esc(_prosp.erro)}${/Configura/.test(_prosp.erro)?' <a href="/configuracoes">Abrir Configurações</a>':''}</div>`
    : '';

  const lista=_prosp.contatos.length
    ? _prosp.contatos.map(_prospCard).join('')
    : `<div class="empty-state-box"><div class="empty-title">Nenhum contato com esses filtros</div></div>`;

  root.innerHTML=`<div class="pr-wrap">
    ${_prospSidebar()}
    <div class="pr-main">
      <div class="pr-topo">${fonte}</div>
      ${aviso}
      <div class="pr-lista">${lista}</div>
      ${_prospRodape()}
    </div>
  </div>`;
}

async function prospRevelar(id,btn){
  if(!btn||btn.disabled)return;
  const rotulo=btn.textContent;
  btn.disabled=true;btn.textContent='Revelando…';
  try{
    const resp=await authFetch(`/api/decision-makers/${id}/reveal`,{method:'POST',body:JSON.stringify({})});
    const json=await resp.json();
    if(!resp.ok){
      // 402 (sem crédito) e 429 (rate limit) pedem ações diferentes; a
      // mensagem já vem separada do backend.
      btn.disabled=false;btn.textContent=rotulo;
      const card=document.getElementById('pr-'+id);
      if(card&&!card.querySelector('.pr-erro')){
        const div=document.createElement('div');
        div.className='pr-erro';div.textContent=json.detail||'Não foi possível revelar.';
        card.appendChild(div);
      }
      return;
    }
    const i=_prosp.contatos.findIndex(c=>c.id===id);
    if(i>=0){
      _prosp.contatos[i]=json.contato;
      const card=document.getElementById('pr-'+id);
      if(card)card.outerHTML=_prospCard(json.contato);
    }
    // Revelar é escolher: a pessoa passa para "Contatos do decisor", onde fica o WhatsApp.
    if(_mcEdit===null)loadManualContacts();
  }catch(e){
    btn.disabled=false;btn.textContent=rotulo;
  }
}

function prospCopiar(txt){
  if(!txt)return;
  if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(txt);
}

function renderDecisores(list){
  const root=document.getElementById('decisores-list');
  if(!list||!list.length){root.innerHTML=`<div class="empty-state-box"><div class="empty-icon"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/></svg></div><div class="empty-title">Nenhum resultado</div><div class="empty-sub">Tente variar o cargo — "Diretor TI" em vez de "Diretor de TI".</div></div>`;return;}
  const mB=(c)=>{const m={high:['✓','verified'],medium:['~','probable'],low:['?','unverified']};const[l,cl]=m[c]||['?','unverified'];return `<span class="conf-badge ${cl}">${l}</span>`;};
  const eC=(e)=>{if(typeof e==='string')return `<span class="meta-chip email">${esc(e)}</span>`;const m={valid:['✓','email-valid'],catch_all:['~','email-catchall'],invalid:['✗','email-invalid'],unknown:['?','']};const[ic,cl]=m[e.status]||m.unknown;return `<span class="meta-chip email ${cl}">${ic} ${esc(e.email)}</span>`;};
  _decisores=list;
  root.innerHTML=list.map((p,i)=>{
    const init=(p.name||'?').trim()[0].toUpperCase();
    const emails=(p.probable_emails||[]).slice(0,4).map(eC).join('');
    const perfil=_linkedinHref(p.linkedin_url);
    const li=perfil?`<a class="meta-chip linkedin" href="${esc(perfil)}" target="_blank" rel="noopener">LinkedIn</a>`:'';
    return `<div class="dec-card" style="animation-delay:${i*60}ms"><div class="dec-ava">${init}</div><div class="dec-info"><div class="dec-name">${esc(p.name||'—')} ${mB(p.match_confidence)}</div><div class="dec-role-txt">${esc(p.title_searched||'')}</div>${p.snippet?`<div class="dec-snippet">${esc(p.snippet.slice(0,200))}</div>`:''}<div class="dec-meta" id="dec-meta-${p.id}">${li}${emails}${decPhoneHtml(p)}</div></div></div>`;
  }).join('');
}

/* ══════ TESTE: card de decisor estilo extensão Lusha ══════
   Mascara telefone/e-mail até o usuário clicar em "Revelar" — os dados já
   vieram na resposta da busca, então revelar é só trocar o texto na tela,
   sem custo nem chamada nova. */
function _mascararTelefone(e164){
  if(!e164)return null;
  // Não dá para saber o tamanho do DDI de cabeça (+1 dos EUA vs +55 do Brasil
  // vs +598 do Uruguai) sem uma tabela de países. Mais simples e sempre
  // correto: mostrar os 4 primeiros dígitos após o "+" e mascarar o resto —
  // é o suficiente para reconhecer o país/DDD sem expor a linha inteira.
  const visivel=Math.min(5,e164.length);
  const mask=e164.slice(0,visivel)+'•'.repeat(Math.max(0,e164.length-visivel));
  return {mask,full:e164};
}
function _mascararEmail(email){
  if(!email)return null;
  const at=email.indexOf('@');
  if(at<0)return {mask:email,full:email};
  return {mask:`${'•'.repeat(Math.min(at,6))}@${email.slice(at+1)}`,full:email};
}

function renderDecisoresV2(list){
  const root=document.getElementById('decisores-list');
  if(!list||!list.length){root.innerHTML=`<div class="empty-state-box"><div class="empty-icon"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/></svg></div><div class="empty-title">Nenhum resultado</div><div class="empty-sub">Tente variar o cargo — "Diretor TI" em vez de "Diretor de TI".</div></div>`;return;}
  _decisores=list;
  root.innerHTML=list.map((p,i)=>{
    const init=(p.name||'?').trim()[0].toUpperCase();
    const perfil=_linkedinHref(p.linkedin_url);
    const li=perfil?`<a class="dec2-li" href="${esc(perfil)}" target="_blank" rel="noopener" title="Abrir LinkedIn">in</a>`:'';
    const melhorEmail=(p.probable_emails||[])[0];
    const emailObj=_mascararEmail(typeof melhorEmail==='string'?melhorEmail:melhorEmail?.email);
    const phoneObj=_mascararTelefone(p.phone);
    const fonte=p.phone_is_mobile===true?'lusha':'';

    const rows=[];
    if(phoneObj)rows.push(`<div class="dec2-row" data-full="${esc(phoneObj.full)}" data-kind="phone">
        <span class="dec2-row-ic">${IC_PHONE_SM}</span><span class="dec2-masked">${esc(phoneObj.mask)}</span>
        ${fonte?'<span class="dec2-src">Lusha</span>':''}
      </div>`);
    if(emailObj)rows.push(`<div class="dec2-row" data-full="${esc(emailObj.full)}" data-kind="email">
        <span class="dec2-row-ic">${IC_MAIL_SM}</span><span class="dec2-masked">${esc(emailObj.mask)}</span>
      </div>`);
    if(!rows.length)rows.push(`<div class="dec2-row"><span class="dec2-masked">Sem telefone nem e-mail encontrado para este cargo.</span></div>`);

    return `<div class="dec2-card" style="animation-delay:${i*60}ms" id="dec2-${p.id}">
      <div class="dec2-head">
        <div class="dec2-ava">${init}</div>
        <div>
          <div class="dec2-name-row"><span class="dec2-name">${esc(p.name||'—')}</span>${li}</div>
          <div class="dec2-role">${esc(p.title_searched||p.title_found||'')}</div>
        </div>
      </div>
      ${(phoneObj||emailObj)?`<button type="button" class="dec2-reveal" onclick="revelarDec2(${p.id})">Revelar contato</button>`:''}
      <div class="dec2-rows">${rows.join('')}</div>
    </div>`;
  }).join('');
}

const IC_PHONE_SM='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.127.96.362 1.903.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.907.338 1.85.573 2.81.7A2 2 0 0 1 22 16.92z"/></svg>';
const IC_MAIL_SM='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 4h16v16H4z" opacity="0"/><path d="M22 6c0-1.1-.9-2-2-2H4c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V6z"/><path d="m22 6-10 7L2 6"/></svg>';

function revelarDec2(id){
  const card=document.getElementById('dec2-'+id);
  if(!card)return;
  card.querySelectorAll('.dec2-row[data-full]').forEach(row=>{
    const full=row.getAttribute('data-full');
    const span=row.querySelector('.dec2-masked');
    if(span){span.textContent=full;span.classList.remove('dec2-masked');span.classList.add('dec2-value');}
  });
  const btn=card.querySelector('.dec2-reveal');
  if(btn)btn.remove();
}

/* ══════ CELULAR DO DECISOR ══════
   A coleta gratuita não entrega celular pessoal — ela entrega o telefone da
   empresa. Este campo existe para o número certo entrar depois de confirmado
   por quem prospecta; sem ele não há como falar direto com o decisor. */
let _decisores=[];

function decPhoneHtml(p){
  if(!p||!p.id)return '';
  if(p.phone){
    const aviso=p.phone_is_mobile===false?' <span class="dec-warn">central</span>':'';
    return `<span class="meta-chip phone">${esc(p.phone)}${aviso}</span><button type="button" class="meta-chip act" onclick="editDecPhone(${p.id})" title="Corrigir o celular de ${esc(p.name||'este decisor')}">Trocar</button>`;
  }
  return `<button type="button" class="meta-chip act" onclick="editDecPhone(${p.id})" title="Guardar o celular de ${esc(p.name||'este decisor')} — a coleta pública não encontra celular pessoal">+ Celular</button>`;
}

function editDecPhone(id){
  const box=document.getElementById('dec-meta-'+id);
  if(!box)return;
  const p=_decisores.find(x=>x.id===id)||{};
  box.innerHTML=`<div class="cell-edit-row">
      <input id="dec-inp-${id}" class="cell-inp" value="${esc(p.phone||'')}" placeholder="(11) 98888-7777" aria-label="Celular do decisor"/>
      <button type="button" class="cell-save" onclick="saveDecPhone(${id})">Salvar</button>
      <button type="button" class="cell-cancel" onclick="renderDecisores(_decisores)">Cancelar</button>
    </div>
    <span class="dec-msg" id="dec-msg-${id}">Com DDD. Em branco apaga o celular guardado.</span>`;
  const inp=document.getElementById('dec-inp-'+id);
  inp.focus();inp.select();
  inp.addEventListener('keydown',e=>{
    if(e.key==='Enter')saveDecPhone(id);
    if(e.key==='Escape')renderDecisores(_decisores);
  });
}

async function saveDecPhone(id){
  const inp=document.getElementById('dec-inp-'+id);
  const msg=document.getElementById('dec-msg-'+id);
  if(!inp)return;
  msg.className='dec-msg';msg.textContent='Salvando…';
  try{
    const resp=await authFetch(`/api/decisores/${id}`,{method:'PATCH',body:JSON.stringify({phone:inp.value})});
    const json=await resp.json();
    if(!resp.ok){msg.className='dec-msg sub-err';msg.textContent=json.detail||'Não foi possível salvar.';return;}
    renderDecisores(_decisores.map(p=>p.id===id?json:p));
  }catch(e){msg.className='dec-msg sub-err';msg.textContent='Sem conexão. Não foi salvo.';}
}

/* ══════ INFRAESTRUTURA DE DNS E E-MAIL ══════
   À vista ficam só o serviço de e-mail e a hospedagem. O relatório técnico
   completo fica atrás de "Ver mais", fechado ao abrir: registros MX,
   NS, TXT, SOA, CAA, SRV, autenticação de e-mail, hosts com ASN/PTR/banner
   HTTP e o registro do domínio. A coleta é sob demanda (~15-25 s) e o
   resultado fica guardado no lead — abrir de novo é instantâneo. */
const VERIF_LABELS={google_verify:'Google',ms_verify:'Microsoft',fb_verify:'Facebook',atlassian_verify:'Atlassian'};
const _dnsFull={};    // leadId → relatório completo já coletado
const _dnsBusy={};    // leadId → coleta em andamento

/* Servidor MX de menor prioridade: o que a ficha mostra quando o serviço por
   trás dele não foi reconhecido. */
function primaryMx(data){
  const list=(data.dns_report&&data.dns_report.mx)||data.mx_records||[];
  if(!list.length)return null;
  const sorted=[...list].sort((a,b)=>(a.priority==null?99:a.priority)-(b.priority==null?99:b.priority));
  return {host:sorted[0].host,count:list.length};
}

function _fmtDate(iso){
  if(!iso)return null;
  const d=new Date(iso);
  return isNaN(d)?null:d.toLocaleDateString('pt-BR',{day:'2-digit',month:'2-digit',year:'numeric'});
}
function _fmtTtl(s){
  if(s==null)return '';
  if(s>=86400)return Math.round(s/86400)+'d';
  if(s>=3600)return Math.round(s/3600)+'h';
  if(s>=60)return Math.round(s/60)+'min';
  return s+'s';
}

/* Os dois dados à vista e o "Ver mais", com o corpo do relatório ainda vazio. */
function renderInfra(data){
  const mx=primaryMx(data);
  if(!data.domain&&!mx)return'';
  const provider=data.mx_provider||(data.dns_report&&data.dns_report.mx_provider);
  const dado=(lbl,val,mono)=>`<div class="data-cell"><span class="data-lbl">${lbl}</span><span class="data-val${val?(mono?' mono':''):' muted'}">${val?esc(val):'Não identificado'}</span></div>`;
  return `<section class="dnsx" id="dnsx" aria-labelledby="dnsx-title">
    <h4 class="dnsx-title" id="dnsx-title">Domínio e hospedagem</h4>
    <div class="dnsx-fatos">
      ${dado('Servidor de e-mail',provider||(mx&&mx.host),!provider)}
      ${dado('Hospedagem do site',data.hosting_provider)}
    </div>
    <button type="button" class="dnsx-toggle" id="dnsx-toggle" aria-expanded="false" aria-controls="dnsx-body" onclick="toggleDnsPanel()">
      <span id="dnsx-toggle-txt">Ver mais</span>
      <span class="dnsx-chev"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg></span>
    </button>
    <div class="dnsx-body" id="dnsx-body" role="region" aria-label="Relatório DNS completo" hidden></div>
  </section>`;
}

async function toggleDnsPanel(){
  const sec=document.getElementById('dnsx');
  const body=document.getElementById('dnsx-body');
  const btn=document.getElementById('dnsx-toggle');
  if(!sec||!body)return;
  const open=!sec.classList.contains('open');
  sec.classList.toggle('open',open);
  btn.setAttribute('aria-expanded',open?'true':'false');
  document.getElementById('dnsx-toggle-txt').textContent=open?'Ver menos':'Ver mais';
  body.hidden=!open;
  if(!open)return;
  const id=currentLeadId;
  if(_dnsFull[id]){body.innerHTML=renderDnsFull(_dnsFull[id]);return;}
  await loadDnsReport(false);
}

async function loadDnsReport(refresh){
  const body=document.getElementById('dnsx-body');
  const id=currentLeadId;
  if(!body||!id)return;
  // O que o enriquecimento já coletou aparece na hora; o relatório completo
  // substitui quando chega — ninguém fica olhando para um spinner vazio.
  body.innerHTML=renderDnsBasic(currentLeadData)+
    `<div class="dnsx-load" role="status"><span class="spinner" aria-hidden="true"></span>Consultando o DNS… pode levar até 25 s.</div>`;
  if(_dnsBusy[id])return;   // a mesma ficha foi reaberta com a coleta em andamento
  _dnsBusy[id]=true;
  // A ficha pode ter sido redesenhada durante a espera: escreve na que está na tela.
  const mostra=(html)=>{
    const alvo=document.getElementById('dnsx-body');
    if(currentLeadId===id&&alvo&&!alvo.hidden)alvo.innerHTML=html;
  };
  try{
    const resp=await authFetch(`/api/leads/${id}/dns${refresh?'?refresh=true':''}`);
    const json=await resp.json();
    if(!resp.ok||!json.report)throw new Error(json.detail||json.message||'falhou');
    _dnsFull[id]=json.report;
    mostra(renderDnsFull(json.report));
  }catch(err){
    if(err.message==='not_authenticated')return;
    mostra(renderDnsBasic(currentLeadData)+
      `<div class="dnsx-err" role="alert">Não foi possível montar o relatório. <button type="button" class="btn-link" onclick="loadDnsReport(true)">Tentar de novo</button></div>`);
  }finally{_dnsBusy[id]=false;}
}

function copyDnsJson(){
  const rep=_dnsFull[currentLeadId];
  if(!rep)return;
  navigator.clipboard.writeText(JSON.stringify(rep,null,2)).then(()=>{
    const btn=document.getElementById('dnsx-copy');
    if(!btn)return;
    const old=btn.textContent;btn.textContent='Copiado ✓';
    setTimeout(()=>{btn.textContent=old;},1600);
  }).catch(()=>{});
}

/* Prévia com o que a ficha já tem guardado (sem rede). */
function renderDnsBasic(data){
  const dns=(data&&data.dns_report)||((data&&(data.mx_records||[]).length)?{mx:data.mx_records}:null);
  if(!dns)return'';
  const e=(s)=>esc(String(s==null?'':s));
  const mx=dns.mx||[];
  const ns=dns.ns_records&&dns.ns_records.length?dns.ns_records:(dns.ns||[]).map(h=>({host:h,ip:null}));
  if(!mx.length&&!ns.length)return'';
  const mxRows=mx.map(m=>`<div class="ir">
    <div class="ir-c"><span class="ir-line"><span class="ir-prio">${e(m.priority)}</span><span class="ir-mx">${e(m.host)}</span></span></div>
    <div class="ir-c">${m.ip?`<span class="ir-ip">${e(m.ip)}</span>`:'<span class="ir-nil">sem IP</span>'}${m.ptr&&m.ptr!==m.host?`<span class="ir-sub">${e(m.ptr)}</span>`:''}</div>
    <div class="ir-c">${m.asn?`<span class="ir-line"><span class="ir-k">ASN:</span><span class="ir-asn">${e(m.asn)}</span></span>`:'<span class="ir-nil">—</span>'}${m.asn_cidr?`<span class="ir-sub net">${e(m.asn_cidr)}</span>`:''}</div>
    <div class="ir-c">${m.asn_org?`<span class="ir-org">${e(m.asn_org)}</span>`:'<span class="ir-nil">—</span>'}${(m.country_name||m.country)?`<span class="ir-sub geo">${e(m.country_name||m.country)}</span>`:''}</div>
  </div>`).join('');
  return `<div class="infra-panel">
    <div class="infra-blk">
      <div class="infra-blk-hdr">Registros MX<span class="infra-count">${mx.length}</span></div>
      ${mx.length?mxRows:'<div class="infra-empty">Nenhum registro MX publicado — o domínio não recebe e-mail.</div>'}
    </div>
  </div>`;
}

/* ── Relatório completo ──────────────────────────────────────────────────── */
function renderDnsFull(r){
  const e=(s)=>esc(String(s==null?'':s));
  const nil='<span class="ir-nil">—</span>';
  const s=r.summary||{},rec=r.records||{},em=r.email||{},reg=r.registration||null;
  const mono=(v)=>v?`<span class="dcode">${e(v)}</span>`:nil;
  const blk=(title,count,inner,meta)=>`<div class="infra-blk">
    <div class="infra-blk-hdr">${title}${count!=null?`<span class="infra-count">${count}</span>`:''}${meta?`<span class="infra-hdr-meta">${meta}</span>`:''}</div>
    ${inner}</div>`;
  const tab=(cols,rows)=>rows.length?`<div class="dtab-wrap"><table class="dtab">
    <thead><tr>${cols.map(c=>`<th>${c}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(cells=>`<tr>${cells.map(c=>`<td>${c==null||c===''?nil:c}</td>`).join('')}</tr>`).join('')}</tbody>
  </table></div>`:'<div class="infra-empty">Nada publicado.</div>';
  const net=(x)=>[x.asn?`<span class="dcode">AS${e(x.asn)}</span>`:'',x.asn_cidr?`<span class="ir-sub net">${e(x.asn_cidr)}</span>`:''].filter(Boolean).join('<br/>')||nil;
  const org=(x)=>[x.asn_org?e(x.asn_org):'',(x.country_name||x.country)?`<span class="ir-sub geo">${e(x.country_name||x.country)}</span>`:''].filter(Boolean).join('<br/>')||nil;

  /* resumo */
  const tile=(lbl,val,extra)=>`<div class="dtile"><span class="dtile-lbl">${lbl}</span><span class="dtile-val">${val||nil}</span>${extra?`<span class="dtile-sub">${extra}</span>`:''}</div>`;
  const dmarcTag=s.dmarc_policy?`<span class="ir-pol ${e(s.dmarc_policy)}">p=${e(s.dmarc_policy)}</span>`:'<span class="ir-nil">sem DMARC</span>';
  const summary=`<div class="dsum">
    ${tile('Servidor MX',s.mx_host?mono(s.mx_host):nil,s.mx_count>1?`+${s.mx_count-1} de reserva`:'')}
    ${tile('Provedor de e-mail',s.mx_provider?`<span class="mx-tag">${e(s.mx_provider)}</span>`:nil)}
    ${tile('Hospedagem do site',s.hosting_provider?e(s.hosting_provider):nil,[s.hosting_asn?'AS'+e(s.hosting_asn):'',s.hosting_country?e(s.hosting_country):''].filter(Boolean).join(' · '))}
    ${tile('Autenticação',`${s.spf?'<span class="dnsx-chip ok">SPF</span>':'<span class="dnsx-chip off">sem SPF</span>'} ${dmarcTag} ${s.dkim_selectors?`<span class="dnsx-chip ok">DKIM ${s.dkim_selectors}</span>`:'<span class="dnsx-chip off">sem DKIM</span>'}`)}
    ${tile('Titular do domínio',reg&&(reg.owner||reg.registrar)?e(reg.owner||reg.registrar):nil,reg&&reg.owner_cnpj?`CNPJ ${e(reg.owner_cnpj)}`:(reg&&reg.registrar&&reg.owner?`Registrar: ${e(reg.registrar)}`:''))}
    ${tile('Registro',_fmtDate(s.registered_on)?e(_fmtDate(s.registered_on)):nil,_fmtDate(s.expires_on)?`expira em ${e(_fmtDate(s.expires_on))}`:'')}
    ${tile('DNSSEC',s.dnssec?'<span class="dnsx-chip ok">assinado</span>':'<span class="dnsx-chip off">não assinado</span>')}
    ${tile('Volume',`${e(s.records_total||0)} registros`,`${e(s.hosts_total||0)} hosts mapeados`)}
  </div>`;

  /* MX */
  const mxBlk=blk('Registros MX',(rec.mx||[]).length,
    tab(['Prio','Servidor de e-mail','IP · PTR','ASN · rede','Organização · país','TTL'],
      (rec.mx||[]).map(m=>[
        `<span class="ir-prio">${e(m.priority)}</span>`,
        `<span class="ir-mx">${e(m.host)}</span>`,
        [m.ip?`<span class="ir-ip">${e(m.ip)}</span>`:'',m.ptr&&m.ptr!==m.host?`<span class="ir-sub">${e(m.ptr)}</span>`:''].filter(Boolean).join('<br/>'),
        net(m),org(m),`<span class="ir-sub">${e(_fmtTtl(m.ttl))}</span>`,
      ])),
    s.mx_provider?`<span class="ir-tag">${e(s.mx_provider)}</span>`:'');

  /* NS */
  const nsBlk=blk('Servidores DNS (NS)',(rec.ns||[]).length,
    tab(['Servidor','IP','ASN','Organização · país','TTL'],
      (rec.ns||[]).map(n=>[
        `<span class="ir-ns">${e(n.host)}</span>`,
        n.ip?`<span class="ir-ip">${e(n.ip)}</span>`:'',
        n.asn?`<span class="dcode">AS${e(n.asn)}</span>`:'',
        org(n),`<span class="ir-sub">${e(_fmtTtl(n.ttl))}</span>`,
      ])));

  /* Hosts */
  const roleLbl={site:'site',mx:'MX',ns:'NS',host:'host'};
  const http=(h)=>{
    if(!h.http)return '';
    const st=h.http.status;
    const cls=st>=200&&st<300?'ok':(st>=300&&st<400?'warn':'off');
    return [`<span class="dnsx-chip ${cls}">${e(st)}</span>`,
            h.http.server?`<span class="ir-sub">${e(h.http.server)}</span>`:'',
            h.http.powered_by?`<span class="ir-sub">${e(h.http.powered_by)}</span>`:'',
            h.http.title?`<span class="ir-sub geo">${e(h.http.title)}</span>`:''].filter(Boolean).join('<br/>');
  };
  const hostsBlk=blk('Hosts e subdomínios',(r.hosts||[]).length,
    tab(['Host','Tipo','IP · PTR','ASN · rede','Organização · país','HTTP'],
      (r.hosts||[]).map(h=>[
        `<span class="ir-ns">${e(h.host)}</span>`,
        `<span class="ir-tag">${e(roleLbl[h.role]||h.role)}</span>`,
        [h.ip?`<span class="ir-ip">${e(h.ip)}</span>`:'',h.ptr&&h.ptr!==h.host?`<span class="ir-sub">${e(h.ptr)}</span>`:''].filter(Boolean).join('<br/>'),
        net(h),org(h),http(h),
      ])),
    'IP, PTR e ASN de cada nome encontrado em logs de certificado e na varredura de nomes comuns');

  /* Autenticação de e-mail */
  const spf=em.spf,dmarc=em.dmarc;
  const spfBlk=blk('SPF — quem pode enviar como '+e(r.domain),spf?spf.mechanisms.length:null,
    spf?`<div class="dnsx-raw">${e(spf.raw)}</div>`+
      tab(['Mecanismo','Valor','Efeito'],
        spf.mechanisms.map(m=>[
          `<span class="ir-tag">${e(m.type)}</span>`,
          m.value?`<span class="dcode">${e(m.value)}</span>`:'',
          `${e(m.qualifier_label)}${m.costs_lookup?' <span class="ir-sub">(consulta DNS)</span>':''}`,
        ]))+
      `<div class="infra-auth"><div class="ia"><div class="ia-k">Política final</div><div class="ia-v"><span class="dcode">${e(spf.all||'—')}</span><span class="ir-sub geo">${e(spf.policy_label)}</span></div></div>
       <div class="ia"><div class="ia-k">Consultas DNS</div><div class="ia-v">${e(spf.lookups)} de ${e(spf.lookup_limit)}${spf.over_limit?' <span class="dnsx-chip off">acima do limite — SPF inválido</span>':''}</div></div></div>`
    :'<div class="infra-empty">Sem SPF publicado — qualquer servidor pode enviar e-mail em nome do domínio.</div>');

  const dmarcRows=dmarc?Object.entries(dmarc.tags).map(([k,v])=>[
    `<span class="dcode">${e(k)}</span>`,`<span class="ir-sub">${e(v)}</span>`,
    e({v:'Versão do protocolo',p:'Política para o domínio',sp:'Política para subdomínios',pct:'% das mensagens sob a política',rua:'Relatórios agregados',ruf:'Relatórios forenses',adkim:'Alinhamento DKIM',aspf:'Alinhamento SPF',fo:'Quando gerar relatório',ri:'Intervalo dos relatórios'}[k]||''),
  ]):[];
  const dmarcBlk=blk('DMARC — o que fazer com o e-mail falso',dmarc?dmarcRows.length:null,
    dmarc?`<div class="dnsx-raw">${e(dmarc.raw)}</div>`+tab(['Tag','Valor','O que significa'],dmarcRows)+
      `<div class="infra-auth"><div class="ia"><div class="ia-k">Efeito</div><div class="ia-v"><span class="ir-pol ${e(dmarc.policy||'none')}">p=${e(dmarc.policy||'—')}</span><span class="ir-sub geo">${e(dmarc.policy_label)}</span></div></div></div>`
    :'<div class="infra-empty">Sem DMARC publicado — ninguém é avisado quando o domínio é usado em fraude.</div>');

  const dkimBlk=blk('DKIM — chaves de assinatura',(em.dkim||[]).length,
    tab(['Seletor','Registro','Tipo','Tamanho da chave'],
      (em.dkim||[]).map(d=>[
        `<span class="ir-tag">${e(d.selector)}</span>`,
        `<span class="dcode">${e(d.host)}</span>`,
        e(d.key_type||'—'),
        d.key_bits?`${e(d.key_bits)} bits${d.weak_key?' <span class="dnsx-chip off">fraca</span>':' <span class="dnsx-chip ok">ok</span>'}`:'',
      ])),
    // Não existe enumeração de seletor DKIM no DNS: o que aparece é o que
    // respondeu na varredura dos nomes que os provedores usam.
    (em.dkim||[]).length?'<span class="ir-sub">encontrados por varredura de seletores conhecidos</span>'
      :'<span class="ir-sub">nenhum seletor conhecido respondeu</span>');

  const policyRows=[];
  if(em.mta_sts)policyRows.push(['<span class="ir-tag">MTA-STS</span>',`<span class="dcode">${e(em.mta_sts.host)}</span>`,[em.mta_sts.txt?e(em.mta_sts.txt):'',em.mta_sts.policy?`modo <span class="dcode">${e(em.mta_sts.policy.mode)}</span> · MX na política: ${e((em.mta_sts.policy.mx||[]).join(', '))}`:''].filter(Boolean).join('<br/>')]);
  if(em.tls_rpt)policyRows.push(['<span class="ir-tag">TLS-RPT</span>',`<span class="dcode">${e(em.tls_rpt.host)}</span>`,e(em.tls_rpt.raw)]);
  if(em.bimi)policyRows.push(['<span class="ir-tag">BIMI</span>',`<span class="dcode">${e(em.bimi.host)}</span>`,e(em.bimi.raw)]);
  const policyBlk=policyRows.length?blk('Políticas de transporte e marca',policyRows.length,tab(['Padrão','Registro','Conteúdo'],policyRows)):'';

  /* TXT */
  const txtBlk=blk('Registros TXT',(rec.txt||[]).length,
    tab(['Tipo','Valor publicado'],
      (rec.txt||[]).map(t=>[
        t.label?`<span class="ir-tag">${e(t.label)}</span>`:'<span class="ir-sub">não classificado</span>',
        `<span class="dcode wrap">${e(t.value)}</span>`,
      ])),
    rec.ttl&&rec.ttl.TXT?`<span class="ir-sub">TTL ${e(_fmtTtl(rec.ttl.TXT))}</span>`:'');

  /* Stack */
  const stackBlk=(r.stack||[]).length?blk('Ferramentas identificadas',(r.stack||[]).length,
    `<div class="infra-chips">${r.stack.map(x=>`<span class="ir-tag">${e(x.label)}</span>`).join('')}</div>`,
    'Serviços que a empresa verificou no próprio DNS'):'';

  /* Endereços do site */
  const ipsBlk=((rec.a||[]).length||(rec.aaaa||[]).length)?blk('Endereços do site (A / AAAA)',(rec.a||[]).length+(rec.aaaa||[]).length,
    `<div class="infra-chips">${(rec.a||[]).map(ip=>`<span class="ir-ip">${e(ip)}</span>`).join('')}${(rec.aaaa||[]).map(ip=>`<span class="ir-ip v6">${e(ip)}</span>`).join('')}</div>`,
    (rec.cname||[]).length?`<span class="ir-sub">CNAME: ${(rec.cname||[]).map(c=>e(c.host)+' → '+e(c.target)).join(' · ')}</span>`:''):'';

  /* SOA / CAA / SRV / DNSSEC */
  const soa=rec.soa;
  const soaBlk=soa?blk('SOA — autoridade da zona',null,
    tab(['Campo','Código','Valor'],[
      ['Servidor primário','<span class="dcode">MNAME</span>',`<span class="dcode">${e(soa.mname)}</span>`],
      ['Contato responsável','<span class="dcode">RNAME</span>',`<span class="dcode">${e(soa.rname)}</span>`],
      ['Versão da zona','<span class="dcode">SERIAL</span>',`<span class="dcode">${e(soa.serial)}</span>`],
      ['Atualização','<span class="dcode">REFRESH</span>',e(_fmtTtl(soa.refresh))],
      ['Nova tentativa','<span class="dcode">RETRY</span>',e(_fmtTtl(soa.retry))],
      ['Expiração','<span class="dcode">EXPIRE</span>',e(_fmtTtl(soa.expire))],
      ['Cache negativo','<span class="dcode">MINIMUM</span>',e(_fmtTtl(soa.minimum))],
    ])):'';

  const caaBlk=(rec.caa||[]).length?blk('CAA — quem pode emitir certificado',(rec.caa||[]).length,
    tab(['Flags','Tag','Autoridade'],(rec.caa||[]).map(c=>[`<span class="dcode">${e(c.flags)}</span>`,`<span class="ir-tag">${e(c.tag)}</span>`,`<span class="dcode">${e(c.value)}</span>`]))):'';

  const srvBlk=(rec.srv||[]).length?blk('Registros SRV',(rec.srv||[]).length,
    tab(['Serviço','Registro','Destino','Prioridade · peso'],(rec.srv||[]).map(x=>[
      e(x.service),`<span class="dcode">${e(x.name)}</span>`,
      `<span class="dcode">${e(x.target)}:${e(x.port)}</span>`,
      `<span class="ir-sub">${e(x.priority)} · ${e(x.weight)}</span>`,
    ]))):'';

  const ds=r.dnssec||{};
  const dnssecBlk=blk('DNSSEC',null,
    ds.signed?tab(['Key tag','Algoritmo','Digest'],(ds.ds||[]).map(d=>[`<span class="dcode">${e(d.key_tag)}</span>`,`<span class="dcode">${e(d.algorithm)}</span>`,`<span class="dcode">${e(d.digest_type)}</span>`]))
      :'<div class="infra-empty">Zona não assinada — as respostas DNS deste domínio não podem ser validadas criptograficamente.</div>',
    ds.dnskey_count?`<span class="ir-sub">${e(ds.dnskey_count)} DNSKEY</span>`:'');

  /* Registro do domínio */
  const regBlk=reg?blk('Registro do domínio',null,
    tab(['Campo','Valor'],[
      ['Titular',reg.owner?e(reg.owner):''],
      ['CNPJ',reg.owner_cnpj?`<span class="dcode">${e(reg.owner_cnpj)}</span>`:''],
      ['Registrar',reg.registrar?e(reg.registrar):''],
      ['Registrado em',_fmtDate(reg.registered_on)?e(_fmtDate(reg.registered_on)):''],
      ['Expira em',_fmtDate(reg.expires_on)?e(_fmtDate(reg.expires_on)):''],
      ['Última alteração',_fmtDate(reg.changed_on)?e(_fmtDate(reg.changed_on)):''],
      ['Status',(reg.status||[]).map(x=>`<span class="ir-tag">${e(x)}</span>`).join(' ')],
      ['Contatos',(reg.contacts||[]).map(c=>`${e(c.name||'—')}${c.email?` <span class="dcode">${e(c.email)}</span>`:''} <span class="ir-sub">${e((c.roles||[]).join(', '))}</span>`).join('<br/>')],
      ['NS declarados',(reg.nameservers||[]).map(n=>`<span class="dcode">${e(n)}</span>`).join(' ')],
    ].filter(row=>row[1])),
    `<span class="ir-sub">fonte: ${e(reg.source||'RDAP')}</span>`):'';

  const warn=(r.warnings||[]).length?`<div class="dnsx-warn">${r.warnings.map(w=>`<div>${e(w)}</div>`).join('')}</div>`:'';
  const when=r.collected_at?new Date(r.collected_at).toLocaleString('pt-BR',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'}):'';

  return `${summary}
    <div class="infra-panel">
      ${mxBlk}${spfBlk}${dmarcBlk}${dkimBlk}${policyBlk}${txtBlk}${stackBlk}${nsBlk}${ipsBlk}${hostsBlk}${soaBlk}${caaBlk}${srvBlk}${dnssecBlk}${regBlk}
    </div>
    ${warn}
    <div class="dnsx-foot">
      <span>Coletado em ${e(when)}${r.elapsed_ms?` · ${(r.elapsed_ms/1000).toFixed(1)}s`:''} · DNS ao vivo, Team Cymru (ASN), Cert Spotter (certificados) e RDAP</span>
      <span class="dnsx-foot-btns">
        <button class="la-btn" id="dnsx-copy" onclick="copyDnsJson()">Copiar JSON</button>
        <button class="la-btn" onclick="loadDnsReport(true)">Recoletar</button>
      </span>
    </div>`;
}

/* ══════ VIEW: HISTÓRICO ══════ */
let _histLeads=[];

async function loadHistory(){
  const body=document.getElementById('history-body');
  body.innerHTML='<div class="muted-box">Carregando…</div>';
  document.getElementById('history-filter').value='';
  try{
    const resp=await authFetch('/api/leads?per_page=100');
    if(!resp.ok){body.innerHTML='<div class="muted-box">Não foi possível carregar. Tente de novo.</div>';return;}
    _histLeads=await resp.json();
    renderHistory('');
  }catch(e){if(e.message!=='not_authenticated')body.innerHTML='<div class="muted-box">Sem conexão. Tente de novo.</div>';}
}

function filterHistory(q){renderHistory(q);}

/* Ordenação da tabela de histórico */
let _histSort={key:'created_at',dir:-1};

/* Porte para exibir: `employee_count` chega como objeto ({exact, band, raw})
   ou, em leads antigos, como texto/número solto. Vazio quando não há nada. */
function _empTxt(l){
  const e=l&&l.employee_count;
  if(e==null||e==='')return '';
  if(typeof e!=='object')return String(e);
  return e.exact?e.exact.toLocaleString('pt-BR'):(e.band||e.raw||'');
}

function _histEmpMin(l){
  const e=l.employee_count;
  if(!e||typeof e!=='object')return -1;
  return e.exact||e.min||-1;
}
function _histSortVal(l,key){
  switch(key){
    case 'company':return (l.company_name||l.domain||'').toLowerCase();
    case 'domain':return (l.domain||'').toLowerCase();
    case 'stage':return STAGE_ORDER.indexOf(l.stage||'novo');
    case 'employees':return _histEmpMin(l);
    // Ainda não classificado vai para depois do T4 na ordem crescente.
    case 'tier':return l.tier==null?9:l.tier;
    default:return l.created_at||'';
  }
}
function sortHistory(key){
  if(_histSort.key===key)_histSort.dir*=-1;
  else _histSort={key,dir:(key==='created_at'||key==='employees')?-1:1};   // tier: T1 primeiro
  renderHistory(document.getElementById('history-filter').value);
}

function renderHistory(q){
  const body=document.getElementById('history-body');
  const count=document.getElementById('history-count');
  const norm=(q||'').trim().toLowerCase();
  const tf=document.getElementById('history-tier-filter');
  if(tf)tf.innerHTML=histTierChipsHtml();
  const leads=_histLeads.filter(l=>{
    if(norm&&!((l.company_name||'').toLowerCase().includes(norm)||(l.domain||'').toLowerCase().includes(norm)))return false;
    return _histTierPassa(l);
  }).sort((a,b)=>{
    const va=_histSortVal(a,_histSort.key),vb=_histSortVal(b,_histSort.key);
    return (va<vb?-1:va>vb?1:0)*_histSort.dir;
  });
  count.textContent=_histLeads.length
    ? `${leads.length} de ${_histLeads.length}`
    : '';
  if(!_histLeads.length){
    body.innerHTML=`<div class="muted-box">Nenhuma empresa analisada ainda.<a class="empty-cta" href="#" onclick="nav('');focusSearch();return false">Analisar empresa</a></div>`;
    return;
  }
  if(!leads.length){
    const temFiltroTier=_histTier!=='all'||_histNaoExec;
    body.innerHTML=`<div class="muted-box">Nada com esse filtro.${temFiltroTier?'<a class="empty-cta" href="#" onclick="limparFiltroTier();return false">Limpar filtro</a>':''}</div>`;
    return;
  }

  const th=(label,key)=>{
    if(!key)return `<th>${label}</th>`;
    const on=_histSort.key===key;
    const arrow=on?(_histSort.dir>0?' ↑':' ↓'):'';
    return `<th><button class="th-sort${on?' on':''}" onclick="sortHistory('${key}')">${label}${arrow}</button></th>`;
  };
  const rows=leads.map(l=>{
    const date=new Date(l.created_at).toLocaleDateString('pt-BR',{day:'2-digit',month:'2-digit',year:'2-digit'});
    const emp=_empTxt(l)||'—';
    return `<tr id="row-${l.id}">
      <td class="td-co"><span class="td-co-in">${logoHtml(l.domain,l.company_name,'sm')}<button class="td-name" onclick="openLeadSummary(${l.id})">${esc(l.company_name||l.domain||'—')}</button></span></td>
      <td class="td-tier">${tierBadgeHtml(l,{leadId:l.id})||'<span class="muted">—</span>'}</td>
      <td class="td-mono">${esc(l.domain||'—')}</td>
      <td><span class="stage-chip" data-stage="${esc(l.stage||'novo')}">${STAGE_LABELS[l.stage||'novo']||esc(l.stage||'')}</span></td>
      <td class="td-mono">${esc(String(emp))}</td>
      <td class="td-mono td-date">${date}</td>
      <td class="td-actions">
        <button class="hist-btn primary" onclick="openLeadSummary(${l.id})">Ver</button>
        <button class="hist-btn danger" onclick="deleteLead(${l.id})" title="Remover">✕</button>
      </td>
    </tr>`;
  }).join('');
  body.innerHTML=`<div class="tbl-scroll"><table class="lead-tbl">
    <thead><tr>
      ${th('Empresa','company')}${th('Tier','tier')}${th('Domínio','domain')}${th('Estágio','stage')}${th('Pessoas associadas','employees')}${th('Data','created_at')}${th('Ações',null)}
    </tr></thead>
    <tbody>${rows}</tbody>
  </table></div>`;
}

async function deleteLead(leadId){
  if(!confirm('Remover este lead do histórico?'))return;
  try{
    const resp=await authFetch(`/api/leads/${leadId}`,{method:'DELETE'});
    if(resp.ok||resp.status===204){
      _histLeads=_histLeads.filter(l=>l.id!==leadId);
      renderHistory(document.getElementById('history-filter').value);
    }else alert(_detailMsg(await _jsonOrNull(resp),'Não foi possível excluir. Tente de novo.'));
  }catch(e){
    if(e.message!=='not_authenticated')alert('Sem conexão. Tente de novo.');
  }
}

/* ══════ RESUMO RÁPIDO (popup) ══════ */
function openLeadSummary(leadId){
  const lead=_histLeads.find(l=>l.id===leadId);
  if(!lead)return;
  document.getElementById('lead-summary-body').innerHTML=renderLeadSummary(lead);
  document.getElementById('lead-summary-modal').classList.add('open');
  if(lead.ai_summary)_resumoNoPopup(lead);
}
/* Só mostra resumo já guardado, na versão limpa do servidor; não gera nenhum. */
async function _resumoNoPopup(lead){
  let txt='';
  try{
    const resp=await authFetch(`/api/leads/${lead.id}/ai-summary`,{method:'POST'});
    const json=await _jsonOrNull(resp);
    if(resp.ok&&json)txt=lead.ai_summary=json.summary||'';
  }catch(_){}
  const box=document.getElementById('ls-about-'+lead.id);
  if(!box)return;   // o popup já mostra outra empresa
  if(txt)box.querySelector('.ai-text').textContent=txt;
  else box.remove();
}
function closeLeadSummary(){document.getElementById('lead-summary-modal').classList.remove('open');}

function renderLeadSummary(l){
  const smap={enriched:['Pronto','enriched'],partial:['Incompleto','partial'],failed:['Sem dados','failed']};
  const[sl,sc]=smap[l.status]||['—','partial'];
  const init=(l.company_name||l.domain||'?').trim()[0].toUpperCase();
  const fav=logoUrl(l.domain);
  const cb=(conf)=>{if(!conf||conf==='none')return'';const m={verified:['OK','verified'],probable:['~','probable'],unverified:['?','unverified'],high:['OK','verified'],medium:['~','probable'],low:['?','unverified']};const[lb,c]=m[conf]||[conf,'probable'];return ` <span class="conf-badge ${c}">${lb}</span>`;};
  let emp='';
  if(l.employee_count){if(typeof l.employee_count==='object'){const e=l.employee_count;if(e.exact)emp=e.exact.toLocaleString('pt-BR');else if(e.min&&e.max)emp=`${e.min.toLocaleString('pt-BR')}–${e.max.toLocaleString('pt-BR')} (faixa)`;else if(e.min)emp=`${e.min.toLocaleString('pt-BR')}+ (faixa)`;else if(e.band)emp=e.band;else emp=e.raw||'';}else emp=l.employee_count;}
  const ws=l.website?l.website.replace(/^https?:\/\/(www\.)?/,'').replace(/\/$/,''):'';
  const li=l.linkedin_url?l.linkedin_url.replace(/^https?:\/\/(www\.)?/,'').replace(/\/$/,''):'';
  const row=(lbl,val)=>val?`<div class="set-row"><span class="set-lbl">${lbl}</span><span class="set-val">${val}</span></div>`:'';
  const rows=[
    row('Site',ws?`<a class="data-val link" href="${esc(_linkedinHref(l.website))}" target="_blank" rel="noopener">${esc(ws)}</a>`:''),
    row('LinkedIn',l.linkedin_url?`<a class="data-val link" href="${esc(_linkedinHref(l.linkedin_url))}" target="_blank" rel="noopener">${esc(li)}</a>${cb(l.linkedin_confidence)}`:''),
    row('Funcionários',emp?esc(String(emp)):''),
    row('Localização',l.location?esc(l.location):''),
    row('Setor',l.sector?esc(l.sector):''),
    row('Servidor de e-mail',l.mx_provider?`<span class="mx-tag">${esc(l.mx_provider)}</span>${cb(l.mx_provider_confidence)}`:''),
    row('Estágio',`<span class="stage-chip">${STAGE_LABELS[l.stage||'novo']||esc(l.stage||'')}</span>`),
    row('Tier',l.tier!==undefined?`${tierBadgeHtml(l,{long:true})}${l.tier_reason?`<small class="ls-tier-why">${esc(l.tier_reason)}</small>`:''}`:''),
    row('Analisado em',new Date(l.created_at).toLocaleDateString('pt-BR',{day:'2-digit',month:'2-digit',year:'2-digit'})),
  ].join('');
  const ai=l.ai_summary?`<section class="ls-about" id="ls-about-${Number(l.id)}"><h4>${IC_SPARK} Sobre a empresa</h4><p class="ai-text" aria-live="polite">Carregando…</p></section>`:'';
  return `
    <div class="ls-hdr">
      <div class="ls-co">
        <div class="result-fav">${fav?`<img src="${fav}" onload="logoCarregou(this)" onerror="this.style.display='none'" alt=""/>`:''}${init}</div>
        <div><div class="result-name">${esc(l.company_name||l.domain||'Empresa')}</div><div class="result-domain">${esc(l.domain||'')}</div></div>
      </div>
      <span class="status-pill ${sc}">${sl}</span>
    </div>
    <div class="ls-rows">${rows}</div>
    ${ai}
    <div class="ls-footer">
      <button class="la-btn" onclick="closeLeadSummary();loadLeadIntoView(${l.id})">Abrir ficha →</button>
    </div>`;
}

/* ══════ EXPORTAÇÃO EM MASSA ══════ */
function openExportModal(){
  document.getElementById('export-modal').classList.add('open');
  setExportPreset('30days');
}
function closeExportModal(){document.getElementById('export-modal').classList.remove('open');}

function setExportPreset(preset){
  document.querySelectorAll('.export-opt').forEach(b=>b.classList.toggle('active',b.dataset.preset===preset));
  document.getElementById('export-custom-range').style.display=preset==='custom'?'flex':'none';
  document.getElementById('export-modal').dataset.preset=preset;
}

async function runExport(fmt){
  const preset=document.getElementById('export-modal').dataset.preset||'30days';
  const params=new URLSearchParams({format:fmt,preset});
  if(preset==='custom'){
    const start=document.getElementById('export-date-start').value;
    const end=document.getElementById('export-date-end').value;
    if(!start||!end){alert('Escolha as duas datas.');return;}
    params.set('date_start',start);params.set('date_end',end);
  }
  const token=await getToken();if(!token)return;
  const btn=document.getElementById(`export-btn-${fmt}`);
  const label=btn.textContent;btn.disabled=true;btn.textContent='Gerando…';
  try{
    const resp=await fetch(`/api/export?${params.toString()}`,{headers:{Authorization:`Bearer ${token}`}});
    if(!resp.ok){
      const j=await resp.json().catch(()=>({}));
      alert(j.detail||'Nenhum lead nesse período.');
      return;
    }
    const blob=await resp.blob();
    const url=URL.createObjectURL(blob);
    const cd=resp.headers.get('content-disposition')||'';
    const match=cd.match(/filename="([^"]+)"/);
    const a=document.createElement('a');
    a.href=url;a.download=match?match[1]:`leads.${fmt==='xlsx'?'xlsx':'csv'}`;
    document.body.appendChild(a);a.click();
    setTimeout(()=>{URL.revokeObjectURL(url);a.remove();},1000);
    closeExportModal();
  }catch(e){alert('Sem conexão. Tente de novo.');}
  finally{btn.disabled=false;btn.textContent=label;}
}

/* ══════ VIEW: CONFIGURAÇÕES ══════ */
async function loadSettings(){
  const body=document.getElementById('settings-body');
  body.innerHTML='<div class="panel"><div class="muted-box">Carregando…</div></div>';
  try{
    const[meR,connR,waR,lushaR,esR]=await Promise.all([
      authFetch('/api/me'),
      authFetch('/api/crm/connections'),
      authFetch('/api/wa/connection'),
      authFetch('/api/me/lusha'),
      authFetch('/api/wa/connection/embedded/config').catch(()=>null),
    ]);
    _esConfig=esR&&esR.ok?await esR.json():null;
    const me=meR.ok?await meR.json():_profile;
    const conns=connR.ok?await connR.json():[];
    const wa=waR.ok?await waR.json():null;
    const lusha=lushaR.ok?await lushaR.json():null;
    if(me)_profile=me;
    updateNavUser();
    renderSettings(me,conns,wa,lusha);
  }catch(e){
    if(e.message!=='not_authenticated')body.innerHTML='<div class="panel"><div class="muted-box">Sem conexão. Tente de novo.</div></div>';
  }
}

const _setHead=(icon,title,desc)=>`<div class="set-head">
  <span class="set-ic">${icon}</span>
  <span><div class="set-title">${title}</div>${desc?`<p class="set-desc">${desc}</p>`:''}</span>
</div>`;
const IC_USER='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>';
const IC_PLUG='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 2v6M15 2v6"/><path d="M6 8h12v4a6 6 0 0 1-12 0z"/><path d="M12 18v4"/></svg>';
const IC_FIELDS='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="6" rx="1.5"/><rect x="3" y="14" width="11" height="6" rx="1.5"/><path d="M19 14v6M16 17h6"/></svg>';
const IC_LIST='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 6h12M9 12h12M9 18h12M4 6h.01M4 12h.01M4 18h.01"/></svg>';
const IC_TEAM='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0M16 4.8a3.5 3.5 0 0 1 0 6.4M18 14.5a6.5 6.5 0 0 1 3.5 5.5"/></svg>';
const IC_TAG='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12.6 2.6 21 11a2 2 0 0 1 0 2.8L13.8 21a2 2 0 0 1-2.8 0L2.6 12.6A2 2 0 0 1 2 11.2V4a2 2 0 0 1 2-2h7.2a2 2 0 0 1 1.4.6z"/><circle cx="7.5" cy="7.5" r="1.2"/></svg>';
const IC_EXT='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="8" height="8" rx="2"/><rect x="13" y="13" width="8" height="8" rx="2"/><rect x="13" y="3" width="8" height="8" rx="2"/><rect x="3" y="13" width="8" height="8" rx="2"/></svg>';
const IC_EXIT='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>';
const IC_WA='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 11.5a8.5 8.5 0 0 1-12.6 7.4L3 20.5l1.7-5.2A8.5 8.5 0 1 1 21 11.5z"/><path d="M8.5 9.5c0 3.3 2.7 6 6 6"/></svg>';
const IC_LUSHA='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a4 4 0 0 1 4-4h2a4 4 0 0 1 4 4v4"/></svg>';

/* ══════ CONFIGURAÇÕES: seções ══════
   A tela reunia conta, CRM, WhatsApp, Lusha, extensão e sessão numa pilha só
   — seis formulários abertos ao mesmo tempo, e o usuário caçando o campo
   certo. Agora cada assunto é uma seção com lugar próprio na sub-navegação da
   esquerda, e o painel da direita mostra uma de cada vez. */

/* Qual seção está aberta. Vive fora do render porque salvar qualquer
   formulário chama loadSettings() de novo — sem isso o usuário voltaria para
   "Conta" toda vez que clicasse em salvar. */
let _setTab='conta';

const SET_SECOES=[
  {id:'conta',      lbl:'Conta',       desc:'Perfil e sessão',       icon:IC_USER},
  {id:'integracoes',lbl:'Integrações', desc:'CRM e Lusha',           icon:IC_PLUG},
  {id:'whatsapp',   lbl:'WhatsApp',    desc:'Seu número',            icon:IC_WA},
  {id:'extensao',   lbl:'Extensão',    desc:'LinkedIn no navegador', icon:IC_EXT},
  {id:'equipe',     lbl:'Equipe',      desc:'Pessoas e convites',    icon:IC_TEAM, tela:el=>renderTeamAdmin(el)},
  {id:'etiquetas',  lbl:'Etiquetas',   desc:'Negócios e contatos',   icon:IC_TAG, tela:el=>renderTagsAdmin(el)},
  {id:'campos',     lbl:'Campos',      desc:'Negócios e contatos',   icon:IC_FIELDS, tela:el=>renderCustomFieldsAdmin(el)},
  {id:'cadastros',  lbl:'Cadastros',   desc:'Motivos e origens',     icon:IC_LIST, tela:el=>renderCatalogAdmin(el)},
  {id:'modelos',    lbl:'Modelos',     desc:'E-mail e WhatsApp',     icon:IC_LIST, tela:el=>renderMessageTemplates(el)},
  {id:'tarefas',    lbl:'Tarefas automáticas', desc:'Ao mudar de etapa', icon:IC_LIST, tela:el=>renderStageTasks(el)},
  {id:'avisos',     lbl:'Avisos',      desc:'O que você quer receber', icon:IC_LIST, tela:el=>renderNotificationPrefs(el)},
  {id:'seguranca',  lbl:'Segurança',   desc:'Verificação em duas etapas', icon:IC_USER, tela:el=>renderMfa(el)},
];

/* Seção que tem tela própria: carrega só quando é aberta. */
function abrirTelaDaSecao(id){
  const secao=SET_SECOES.find(s=>s.id===id),el=document.querySelector(`#set-sec-${id} .set-tela`);
  if(secao?.tela&&el)secao.tela(el);
}

function setTab(id){
  if(!SET_SECOES.some(s=>s.id===id))id='conta';
  _setTab=id;
  document.querySelectorAll('.set-nav-btn').forEach(b=>{
    const on=b.dataset.tab===id;
    b.classList.toggle('active',on);
    b.setAttribute('aria-selected',on?'true':'false');
  });
  document.querySelectorAll('.set-sec').forEach(s=>s.classList.toggle('active',s.dataset.sec===id));
  abrirTelaDaSecao(id);
}

/* Cabeçalho de uma sub-área dentro de um painel — separa credenciais de
   mensagem de abertura sem precisar de mais um cartão. Abre a <div>; quem
   chama fecha. */
const _setSub=(t)=>`<div class="set-sub"><div class="set-sub-t">${t}</div>`;

/* Bolinha de estado na sub-navegação: verde = funcionando, âmbar = existe mas
   incompleto, nada = ainda não configurado. Sem ela o usuário abre as quatro
   seções só para descobrir o que falta. */
const _setDot=(estado)=>estado?`<span class="set-nav-dot ${estado}" aria-hidden="true"></span>`:'';

/* O cartão do WhatsApp. Diz sempre por qual número as mensagens saem: com a
   conta conectada, o do usuário; sem ela, o do servidor — e "configurado"
   sozinho não distingue os dois. */
function _cardWhatsApp(wa){
  if(!wa){
    return`<div class="panel panel-pad">
      <div class="muted-box">Não foi possível carregar. Tente de novo.</div>
    </div>`;
  }
  const conectado=!!wa.conectado;
  const estado=conectado
    ?`<div class="crm-conn">
        <div class="crm-conn-info">
          <span class="crm-conn-name">${esc(wa.display_phone_number||'Número conectado')}</span>
          <span class="crm-conn-meta">ID ${esc(wa.phone_number_id||'—')}${wa.verificado_em?' · confirmado em '+new Date(wa.verificado_em).toLocaleDateString('pt-BR'):' · não confirmado'}</span>
        </div>
        <div class="crm-conn-acts">
          <span class="crm-conn-state ${wa.configurado?'on':'off'}">${wa.configurado?'pronto':'incompleto'}</span>
          <button class="set-btn danger" onclick="disconnectWhatsApp()">Desconectar</button>
        </div>
      </div>`
    :(wa.configurado
      ?`<div class="muted-box">Hoje as mensagens saem pelo número do servidor. Conecte o seu.</div>`
      :'');

  const pendencias=(wa.faltando||[]).length
    ?`<p class="set-feedback err">Falta: ${(wa.faltando||[]).map(esc).join(', ')}.</p>`:'';
  const erro=wa.erro?`<p class="set-feedback err">${esc(wa.erro)}</p>`:'';

  // Credenciais à mão ficam recolhidas quando o popup da Meta está disponível:
  // é o caminho de quem já tem um app próprio na Meta, não o de todo mundo.
  const manualAberto=!(_esConfig&&_esConfig.disponivel)||wa.onboarding==='manual';

  return`
    ${_blocoMeta(wa)}
    <div class="panel panel-pad">
      ${_setHead(IC_WA,'Seu número','Segredos ficam cifrados e não voltam a aparecer.')}
      ${estado}
      ${erro}
      <div class="set-form">
        <details class="set-details"${manualAberto?' open':''}>
        <summary>Configuração manual (avançado)</summary>
        <p class="set-desc">Em <strong>Meta Business</strong> → Apps → WhatsApp → Configuração da API.</p>
        ${_setSub('Credenciais')}
          <div class="set-field">
            <label for="wa-pnid">ID do número (Phone Number ID)</label>
            <input id="wa-pnid" class="set-input" placeholder="Ex.: 109876543210987" autocomplete="off" spellcheck="false" value="${esc(wa.phone_number_id||'')}"/>
          </div>
          <div class="set-field">
            <label for="wa-token">Token de acesso${wa.tem_token?' · salvo':''}</label>
            <input id="wa-token" class="set-input" type="password" placeholder="${wa.tem_token?'••••••••••••':'EAAG…'}" autocomplete="off" spellcheck="false"/>
          </div>
          <div class="set-field">
            <label for="wa-secret" title="Sem ele, nenhuma resposta chega">App Secret${wa.tem_app_secret?' · salvo':''}</label>
            <input id="wa-secret" class="set-input" type="password" placeholder="${wa.tem_app_secret?'Em branco mantém o atual':'App Secret do app na Meta'}" autocomplete="off" spellcheck="false"/>
          </div>
          <div class="set-field">
            <label for="wa-verify">Token de verificação${wa.tem_verify_token?' · salvo':''}</label>
            <input id="wa-verify" class="set-input" type="password" placeholder="${wa.tem_verify_token?'Em branco mantém o atual':'Uma frase sua, repetida na Meta'}" autocomplete="off" spellcheck="false"/>
          </div>
        </div>
        </details>
        ${_setSub('Mensagem de abertura')}
          <div class="set-field">
            <label for="wa-template" title="O único formato que a Meta deixa enviar antes de o lead responder">Template aprovado</label>
            <input id="wa-template" class="set-input" placeholder="Ex.: primeiro_contato" autocomplete="off" spellcheck="false" value="${esc(wa.template_name||'')}"/>
          </div>
        </div>
        <div class="set-actions">
          <button class="set-btn primary" onclick="saveWhatsApp()">${conectado?'Atualizar':'Conectar WhatsApp'}</button>
        </div>
        ${pendencias}
        <p id="wa-feedback" class="set-feedback"></p>
      </div>
    </div>

    <div class="panel panel-pad">
      ${_setHead(IC_PLUG,'Webhook de respostas','Cadastre na Meta (WhatsApp → Configuração → Webhook) e assine <strong>messages</strong>.')}
      <div class="set-row set-row--stack">
        <span class="set-lbl">URL do webhook</span>
        <span class="set-val set-val--code">${esc(wa.webhook_url||'')}</span>
      </div>
    </div>`;
}

/* ══════ Conteúdo de cada seção ══════ */

function _secConta(me){
  return`
    <div class="panel panel-pad">
      ${_setHead(IC_USER,'Sua conta','Todas as funções liberadas, sem limite de uso.')}
      <div class="set-row"><span class="set-lbl">E-mail</span><span class="set-val">${esc(me?.email||'—')}</span></div>
    </div>

    <div class="panel panel-pad">
      ${_setHead(IC_EXIT,'Sair','Seus leads continuam salvos.')}
      <div class="set-actions"><button class="set-btn danger" onclick="signOut()">Sair deste navegador</button></div>
    </div>`;
}

function _secIntegracoes(webhook,lusha){
  const connCard=webhook
    ?`<div class="crm-conn">
        <div class="crm-conn-info">
          <span class="crm-conn-name">Webhook</span>
          <span class="crm-conn-meta">${webhook.webhook_configured?'URL salva':'Sem URL'}${webhook.updated_at?' · '+new Date(webhook.updated_at).toLocaleDateString('pt-BR'):''}</span>
        </div>
        <div class="crm-conn-acts">
          <span class="crm-conn-state ${webhook.is_active?'on':'off'}">${webhook.is_active?'ativo':'inativo'}</span>
          <button class="set-btn ghost" onclick="toggleCrmConn('webhook')">${webhook.is_active?'Desativar':'Ativar'}</button>
          <button class="set-btn danger" onclick="deleteCrmConn('webhook')">Remover</button>
        </div>
      </div>`
    :'';

  return`
    <div class="panel panel-pad">
      ${_setHead(IC_PLUG,'Seu CRM','Dynamics, HubSpot, Pipedrive ou uma planilha de clientes.')}
      <div id="crm-leitura"></div>
    </div>

    <div class="panel panel-pad">
      ${_setHead(IC_PLUG,'Enviar para outro sistema','Mande leads para Zapier, Make, Power Automate ou um sistema próprio.')}
      ${connCard}
      <div class="set-form">
        <div class="set-field">
          <label for="crm-url">URL do webhook</label>
          <input id="crm-url" class="set-input" placeholder="https://hooks.zapier.com/…" autocomplete="off" spellcheck="false"/>
        </div>
        <div class="set-field">
          <label for="crm-secret" title="Usado para assinar cada envio com HMAC-SHA256">Segredo (opcional)</label>
          <input id="crm-secret" class="set-input" placeholder="Uma frase que só você e seu sistema sabem" autocomplete="off" spellcheck="false"/>
        </div>
        <div class="set-actions">
          <button class="set-btn primary" onclick="saveCrmWebhook()">${webhook?'Atualizar':'Conectar'}</button>
        </div>
        <p id="crm-feedback" class="set-feedback"></p>
      </div>
    </div>

    <div class="panel panel-pad">
      ${_setHead(IC_LUSHA,'Lusha (opcional)','Telefones e e-mails verificados, com seus créditos Lusha. Sem ela, tudo segue grátis.')}
      ${lusha?.conectado
        ?`<div class="crm-conn">
          <div class="crm-conn-info">
            <span class="crm-conn-name">Conectado</span>
            <span class="crm-conn-meta">Chave salva e cifrada</span>
          </div>
          <div class="crm-conn-acts">
            <span class="crm-conn-state on">ativo</span>
            <button class="set-btn danger" onclick="desconectarLusha()">Desconectar</button>
          </div>
        </div>
        ${_lushaSaldo(lusha)}`
        :''}
      <div class="set-form">
        <div class="set-field">
          <label for="lusha-key" title="Em app.lusha.com → Hub de APIs → Copiar chave da API">Chave da API</label>
          <input id="lusha-key" class="set-input" type="password" placeholder="Cole a chave da sua conta Lusha" autocomplete="off" spellcheck="false" value=""/>
        </div>
        <div class="set-actions">
          <button class="set-btn primary" onclick="conectarLusha()">${lusha?.conectado?'Atualizar chave':'Conectar Lusha'}</button>
        </div>
        <p id="lusha-feedback" class="set-feedback"></p>
      </div>
    </div>`;
}

function _secExtensao(){
  return`
    <div class="panel panel-pad">
      ${_setHead(IC_EXT,'Conectar a extensão','Veja contatos e salve leads direto do LinkedIn.')}
      <div class="set-actions">
        <button class="set-btn primary" onclick="generatePairCode()">Gerar código</button>
        <span class="set-lbl">Vale por poucos minutos, uma vez</span>
      </div>
      <p id="ext-feedback" class="set-feedback"></p>
    </div>`;
}

function renderSettings(me,conns,wa,lusha){
  const body=document.getElementById('settings-body');
  const webhook=(conns||[]).find(c=>c.provider==='webhook');

  /* Estado de cada seção para a bolinha da sub-navegação. "warn" é o caso que
     mais confunde: existe configuração, mas ela não está funcionando. */
  const estados={
    conta:'on',
    integracoes:((webhook&&webhook.is_active)||lusha?.conectado)?'on':(webhook?'warn':''),
    whatsapp:wa?.conectado?(wa.configurado?'on':'warn'):(wa?.configurado?'warn':''),
    extensao:'',
  };

  const secoes={
    conta:{
      sub:'',
      html:_secConta(me),
    },
    integracoes:{
      sub:'',
      html:_secIntegracoes(webhook,lusha),
    },
    whatsapp:{
      sub:'',
      html:_cardWhatsApp(wa),
    },
    extensao:{
      sub:'',
      html:_secExtensao(),
    },
  };

  SET_SECOES.filter(s=>s.tela).forEach(s=>{secoes[s.id]={sub:'',html:'<div class="set-tela"></div>'};});

  if(!secoes[_setTab])_setTab='conta';

  const abas=SET_SECOES.map(s=>`
    <button class="set-nav-btn${s.id===_setTab?' active':''}" data-tab="${s.id}" role="tab"
            aria-selected="${s.id===_setTab?'true':'false'}" aria-controls="set-sec-${s.id}"
            onclick="setTab('${s.id}')">
      <span class="set-nav-ic">${s.icon}</span>
      <span class="set-nav-txt">
        <span class="set-nav-lbl">${s.lbl}</span>
        <span class="set-nav-desc">${s.desc}</span>
      </span>
      ${_setDot(estados[s.id])}
    </button>`).join('');

  const paineis=SET_SECOES.map(s=>`
    <section class="set-sec${s.id===_setTab?' active':''}" data-sec="${s.id}"
             id="set-sec-${s.id}" role="tabpanel" aria-label="${s.lbl}">
      <div class="set-sec-head">
        <h2>${s.lbl}</h2>
        ${secoes[s.id].sub?`<p>${secoes[s.id].sub}</p>`:''}
      </div>
      ${secoes[s.id].html}
    </section>`).join('');

  body.innerHTML=`
    <div class="set-layout">
      <nav class="set-nav" role="tablist" aria-label="Seções das configurações">${abas}</nav>
      <div class="set-pane">${paineis}</div>
    </div>`;
  abrirTelaDaSecao(_setTab);
  const crm=document.getElementById('crm-leitura');
  if(crm&&typeof crmConnectPanel==='function')crmConnectPanel(crm);
}

/* ══════ EXTENSÃO: código de pareamento ══════ */
async function generatePairCode(){
  const el=document.getElementById('ext-feedback');
  if(!el)return;
  el.textContent='Gerando…';el.className='set-feedback ok';
  try{
    const resp=await authFetch('/api/extension/pair-code',{method:'POST',body:'{}'});
    if(!resp.ok){el.textContent='Não foi possível gerar o código. Tente de novo.';el.className='set-feedback err';return;}
    const data=await resp.json();
    el.innerHTML=`Cole na extensão:<br><span class="pair-code">${esc(data.code)}</span>
      <br><span class="set-lbl">Vale por ${data.expires_in_minutes} minutos.</span>`;
    el.className='set-feedback ok';
  }catch(e){
    if(e.message!=='not_authenticated'){el.textContent='Sem conexão. Tente de novo.';el.className='set-feedback err';}
  }
}

/* ══════ WHATSAPP: conectar o número da conta ══════ */
function _waFeedback(msg,ok){
  const el=document.getElementById('wa-feedback');
  if(!el)return;
  el.textContent=msg;
  el.className='set-feedback '+(ok?'ok':'err');
}

async function saveWhatsApp(){
  const pnid=(document.getElementById('wa-pnid')?.value||'').trim();
  if(!pnid){_waFeedback('Informe o ID do número (Phone Number ID).',false);return;}

  const corpo={phone_number_id:pnid};
  // Campo em branco significa "mantenha o que está gravado" — só vai o que
  // foi digitado agora, para não apagar segredo que a tela nunca recebeu.
  const token=(document.getElementById('wa-token')?.value||'').trim();
  const secret=(document.getElementById('wa-secret')?.value||'').trim();
  const verify=(document.getElementById('wa-verify')?.value||'').trim();
  const template=(document.getElementById('wa-template')?.value||'').trim();
  if(token)corpo.access_token=token;
  if(secret)corpo.app_secret=secret;
  if(verify)corpo.verify_token=verify;
  corpo.template_name=template;

  _waFeedback('Conferindo com a Meta…',true);
  try{
    const resp=await authFetch('/api/wa/connection',{method:'POST',body:JSON.stringify(corpo)});
    const json=await resp.json();
    if(!resp.ok){_waFeedback(json.detail||'Não foi possível conectar.',false);return;}
    _waFeedback('WhatsApp conectado.',true);
    loadSettings();
  }catch(e){
    if(e.message!=='not_authenticated')_waFeedback('Sem conexão. Tente de novo.',false);
  }
}

async function disconnectWhatsApp(){
  if(!confirm('Desconectar o WhatsApp? As conversas ficam salvas, mas nada é enviado nem recebido.'))return;
  try{
    const resp=await authFetch('/api/wa/connection',{method:'DELETE'});
    if(!resp.ok){_waFeedback('Não foi possível desconectar.',false);return;}
    loadSettings();
  }catch(e){
    if(e.message!=='not_authenticated')_waFeedback('Sem conexão. Tente de novo.',false);
  }
}

/* ══════ WHATSAPP: conectar pelo popup da Meta (Embedded Signup) ══════
   O popup devolve duas coisas por caminhos diferentes e sem ordem garantida:
   o `code` (no callback do FB.login) e os ids da conta (numa mensagem postada
   para a janela). O servidor precisa dos dois, e o `code` expira em 30 s —
   por isso cada um, ao chegar, tenta enviar, e só o segundo consegue. */
let _esConfig=null;
let _sdkMeta=null;

function _carregarSdkMeta(cfg){
  if(window.FB)return Promise.resolve();
  if(_sdkMeta)return _sdkMeta;
  _sdkMeta=new Promise((ok,falha)=>{
    window.fbAsyncInit=()=>{
      FB.init({appId:cfg.app_id,autoLogAppEvents:true,xfbml:false,version:cfg.graph_version});
      ok();
    };
    const s=document.createElement('script');
    s.src='https://connect.facebook.net/pt_BR/sdk.js';
    s.async=true;s.defer=true;s.crossOrigin='anonymous';
    s.onerror=()=>{_sdkMeta=null;falha(new Error('sdk'));};
    document.head.appendChild(s);
  });
  return _sdkMeta;
}

const _HIST_ROTULO={
  solicitado:'Histórico pedido. Chega em alguns minutos.',
  importando:'Importando o histórico',
  concluido:'Histórico importado.',
  recusado:'Histórico não autorizado no celular. Conversas novas chegam normalmente.',
  falhou:'A Meta recusou o histórico. Conversas novas chegam normalmente.',
};

function _blocoMeta(wa){
  const cfg=_esConfig;
  if(!cfg)return '';
  const coex=wa&&wa.onboarding==='coexistencia';
  const ruim=wa&&['recusado','falhou'].includes(wa.historico_status);
  const pct=wa&&wa.historico_status==='importando'&&wa.historico_progresso!=null
    ?` — ${Number(wa.historico_progresso)}%`:'';
  const hist=coex&&wa.historico_status
    ?`<p class="set-feedback ${ruim?'err':'ok'}">${esc(_HIST_ROTULO[wa.historico_status]||wa.historico_status)}${pct}</p>`
    :'';
  const falta=cfg.disponivel?'':`<p class="set-feedback err">Indisponível neste servidor. Falta: ${(cfg.faltando||[]).map(v=>`<code>${esc(v)}</code>`).join(' ')}.</p>`;
  return`
    <div class="panel panel-pad">
      ${_setHead(IC_WA,'Conectar pela Meta (recomendado)','Use o WhatsApp Business do seu celular. Ele continua funcionando lá, e até 6 meses de conversas aparecem aqui.')}
      ${coex?`<div class="muted-box">O que você responder pelo celular aparece aqui, e a automação para naquela conversa.</div>`:''}
      ${hist}
      ${falta}
      <div class="set-actions">
        <button class="set-btn primary" onclick="conectarPelaMeta()" ${cfg.disponivel?'':'disabled'}>
          ${wa&&wa.conectado?'Reconectar':'Conectar pela Meta'}</button>
      </div>
      <p id="wa-meta-feedback" class="set-feedback"></p>
    </div>`;
}

function _metaFeedback(msg,ok){
  const el=document.getElementById('wa-meta-feedback');
  if(!el)return;
  el.textContent=msg;
  el.className='set-feedback '+(ok?'ok':'err');
}

async function conectarPelaMeta(){
  const cfg=_esConfig;
  if(!cfg||!cfg.disponivel){_metaFeedback('Indisponível neste servidor.',false);return;}
  try{await _carregarSdkMeta(cfg);}
  catch(_){_metaFeedback('O login da Meta não abriu. Desative bloqueadores para connect.facebook.net.',false);return;}

  let codigo=null,sessao=null,enviado=false;
  const sair=()=>window.removeEventListener('message',ouvir);
  const enviar=async()=>{
    if(enviado||!codigo||!sessao)return;
    enviado=true;sair();
    _metaFeedback('Conectando e conferindo com a Meta…',true);
    try{
      const resp=await authFetch('/api/wa/connection/embedded',{method:'POST',body:JSON.stringify({
        code:codigo,waba_id:sessao.waba_id,phone_number_id:sessao.phone_number_id||null,evento:sessao.evento||null})});
      const json=await resp.json();
      if(!resp.ok){_metaFeedback(json.detail||'Não foi possível conectar.',false);return;}
      const avisos=(json.avisos||[]).join(' ');
      _metaFeedback(avisos?`Conectado, com ressalvas: ${avisos}`:'WhatsApp conectado. As conversas começam a chegar em instantes.',!avisos);
      setTimeout(loadSettings,avisos?6000:1500);
    }catch(e){
      if(e.message!=='not_authenticated')_metaFeedback('Sem conexão. Tente de novo.',false);
    }
  };
  const ouvir=(ev)=>{
    if(!String(ev.origin||'').endsWith('facebook.com'))return;
    let d;
    try{d=typeof ev.data==='string'?JSON.parse(ev.data):ev.data;}catch(_){return;}
    if(!d||d.type!=='WA_EMBEDDED_SIGNUP')return;
    if(d.event==='CANCEL'){
      sair();
      const info=d.data||{};
      _metaFeedback(info.error_message
        ?`A Meta informou um erro: ${info.error_message}`
        :`Conexão cancelada${info.current_step?` (parou em ${info.current_step})`:''}.`,false);
      return;
    }
    if(d.data&&d.data.waba_id){
      sessao={waba_id:d.data.waba_id,phone_number_id:d.data.phone_number_id,evento:d.event};
      enviar();
    }
  };
  window.addEventListener('message',ouvir);
  _metaFeedback('Siga os passos na janela da Meta…',true);

  FB.login((resp)=>{
    if(!resp||!resp.authResponse||!resp.authResponse.code){
      sair();
      if(!enviado)_metaFeedback('Conexão cancelada.',false);
      return;
    }
    codigo=resp.authResponse.code;
    enviar();
    // O `code` vence em 30 s. Se os ids da conta não chegaram até lá, não
    // adianta esperar: melhor dizer agora do que falhar em silêncio.
    setTimeout(()=>{
      if(!enviado){sair();_metaFeedback('A Meta não informou qual conta foi conectada. Tente de novo.',false);}
    },20000);
  },{
    config_id:cfg.config_id,
    response_type:'code',
    override_default_response_type:true,
    extras:{setup:{},featureType:cfg.feature_type,sessionInfoVersion:'3'},
  });
}

/* ══════ LUSHA: enriquecimento pago (BYOA) ══════ */

/* Saldo e custo à vista em Configurações.

   Os créditos são da conta Lusha DO USUÁRIO — o produto não revende nada. Duas
   consequências que a tela precisa deixar claras: o saldo é dele, e o custo de
   cada ação também. Listar contatos é barato (1 crédito por 25); revelar
   telefone custa 5, ou seja, cinco vezes o e-mail. Quem não sabe disso
   descobre no extrato. */
function _lushaSaldo(lusha){
  if(!lusha||!lusha.conectado)return '';
  const c=lusha.creditos;
  const p=lusha.precos||{};
  const porTel=(p.revealPhone&&p.revealPhone.credits)||5;
  const porEmail=(p.revealEmail&&p.revealEmail.credits)||1;
  const busca=p.contactSearch||{credits:1,per:25};

  let saldo;
  if(!c||c.restantes===null||c.restantes===undefined){
    // Nulo é "não deu para consultar agora", não "zero". Acusar o usuário de
    // estar sem crédito quando a Lusha é que não respondeu seria pior que
    // não mostrar nada.
    saldo='<span class="lu-saldo-off">Saldo indisponível no momento</span>';
  }else{
    const baixo=c.restantes<=20;
    saldo=`<span class="lu-saldo ${baixo?'lu-saldo-baixo':''}">${c.restantes} crédito${c.restantes===1?'':'s'} restante${c.restantes===1?'':'s'}</span>`
      +(baixo?'<span class="lu-alerta">Saldo baixo. Recarregue em app.lusha.com.</span>':'');
  }

  const lim=lusha.limites&&lusha.limites.dia;
  const uso=(lim&&lim.restante!==null&&lim.restante!==undefined&&lim.limite)
    ?`<div class="lu-linha">Requisições hoje: ${lim.limite-lim.restante} de ${lim.limite}</div>`:'';

  return `<div class="lu-box">
    <div class="lu-topo">${saldo}</div>
    ${uso}
    <div class="lu-custos">
      <div class="lu-linha">Listar contatos de uma empresa · <strong>${busca.credits} crédito por ${busca.per}</strong></div>
      <div class="lu-linha">Revelar e-mail · <strong>${porEmail} crédito</strong></div>
      <div class="lu-linha">Revelar telefone · <strong>${porTel} créditos</strong></div>
    </div>
    <div class="lu-nota">Os créditos são da sua conta Lusha. Nada é debitado sem você clicar em <strong>Mostrar detalhes</strong> num contato.</div>
  </div>`;
}

function _lushaFeedback(msg,ok){
  const el=document.getElementById('lusha-feedback');
  if(!el)return;
  el.textContent=msg;
  el.className='set-feedback '+(ok?'ok':'err');
}

async function conectarLusha(){
  const chave=(document.getElementById('lusha-key')?.value||'').trim();
  if(!chave){_lushaFeedback('Cole a chave da Lusha.',false);return;}

  _lushaFeedback('Conferindo com a Lusha…',true);
  try{
    const resp=await authFetch('/api/me/lusha',{method:'PUT',body:JSON.stringify({api_key:chave})});
    const json=await resp.json();
    if(!resp.ok){_lushaFeedback(json.detail||'A Lusha recusou esta chave.',false);return;}
    _lushaFeedback('Lusha conectada.',true);
    document.getElementById('lusha-key').value='';
    loadSettings();
  }catch(e){
    if(e.message!=='not_authenticated')_lushaFeedback('Sem conexão. Tente de novo.',false);
  }
}

async function desconectarLusha(){
  if(!confirm('Desconectar a Lusha? A busca de contatos segue pelo caminho gratuito.'))return;
  try{
    const resp=await authFetch('/api/me/lusha',{method:'DELETE'});
    if(!resp.ok){_lushaFeedback('Não foi possível desconectar.',false);return;}
    loadSettings();
  }catch(e){
    if(e.message!=='not_authenticated')_lushaFeedback('Sem conexão. Tente de novo.',false);
  }
}

function _crmFeedback(msg,ok){
  const el=document.getElementById('crm-feedback');
  if(!el)return;
  el.textContent=msg;
  el.className='set-feedback '+(ok?'ok':'err');
}

async function saveCrmWebhook(){
  const url=(document.getElementById('crm-url')?.value||'').trim();
  const secret=(document.getElementById('crm-secret')?.value||'').trim();
  if(!url||!/^https?:\/\//.test(url)){_crmFeedback('Informe uma URL válida (https://…).',false);return;}
  try{
    const resp=await authFetch('/api/crm/connections',{method:'POST',body:JSON.stringify({provider:'webhook',webhook_url:url,webhook_secret:secret||null})});
    const json=await resp.json();
    if(!resp.ok){_crmFeedback(json.detail||'Não foi possível salvar. Tente de novo.',false);return;}
    _crmFeedback('Webhook salvo e ativado.',true);
    loadIntegrations();
    loadSettings();
  }catch(e){if(e.message!=='not_authenticated')_crmFeedback('Sem conexão. Tente de novo.',false);}
}

async function toggleCrmConn(provider){
  try{
    await authFetch(`/api/crm/connections/${provider}/toggle`,{method:'PATCH'});
    loadIntegrations();loadSettings();
  }catch(_){}
}

async function deleteCrmConn(provider){
  if(!confirm('Remover esta conexão CRM?'))return;
  try{
    await authFetch(`/api/crm/connections/${provider}`,{method:'DELETE'});
    loadIntegrations();loadSettings();
  }catch(_){}
}

/* ══════ IMPORTAÇÃO DE PLANILHA ══════
   Sobe .xlsx/.csv, mostra o que foi reconhecido e cria as linhas como leads.
   A grade em si vive em sheet.js — aqui fica só o caminho até ela. */
function loadImport(){
  _imp={preview:null,file:null,busy:false};
  renderImportDrop();
}

function renderImportDrop(errorMsg){
  document.getElementById('import-body').innerHTML=`
    <div class="panel panel-pad">
      ${errorMsg?`<div class="imp-error">${esc(errorMsg)}</div>`:''}
      <div class="imp-drop" id="imp-drop"
           ondragover="impDragOver(event)" ondragleave="impDragLeave(event)" ondrop="impDrop(event)"
           onclick="document.getElementById('imp-file').click()">
        <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>
        </svg>
        <strong>Arraste a planilha ou clique para escolher</strong>
        <span>.xlsx ou .csv · até 5.000 linhas</span>
      </div>
      <input type="file" id="imp-file" accept=".xlsx,.xlsm,.csv,.tsv" style="display:none"
             onchange="impFileChange(this)" />
      <div class="imp-hint">
        Suas colunas ficam como estão. Usamos <em>Empresa, Domínio, Site, LinkedIn, E-mail,
        Telefone</em> e <em>Funcionários</em> para analisar.
      </div>
    </div>`;
}

function impDragOver(e){e.preventDefault();document.getElementById('imp-drop').classList.add('over');}
function impDragLeave(e){
  const drop=document.getElementById('imp-drop');
  if(!drop.contains(e.relatedTarget))drop.classList.remove('over');
}
function impDrop(e){
  e.preventDefault();
  document.getElementById('imp-drop')?.classList.remove('over');
  const file=e.dataTransfer?.files?.[0];
  if(file)uploadImportFile(file);
}
function impFileChange(input){if(input.files&&input.files[0])uploadImportFile(input.files[0]);}

async function uploadImportFile(file,sheet){
  const token=await getToken();
  if(!token){openAuthModal();return;}
  _imp.file=file;
  document.getElementById('import-body').innerHTML=
    `<div class="panel"><div class="muted-box">Lendo <strong>${esc(file.name)}</strong>…</div></div>`;
  const form=new FormData();
  form.append('file',file,file.name);
  if(sheet)form.append('sheet',sheet);
  try{
    // FormData define o próprio Content-Type (com boundary) — por isso o fetch
    // aqui é manual, sem o header JSON do authFetch.
    console.log('uploadImportFile: iniciando upload com token', token?.substring(0,20)+'...');
    const resp=await fetch('/api/import/preview',{method:'POST',
      headers:{Authorization:`Bearer ${token}`},body:form});
    console.log('uploadImportFile: resposta recebida', resp.status);
    const json=await resp.json().catch(()=>({}));
    console.log('uploadImportFile: json parseado', json.message?.substring(0,50));
    if(!resp.ok){
      if(resp.status===401||resp.status===403){
        renderImportDrop('Sua sessão expirou. Entre de novo.');
        setTimeout(()=>location.reload(),2000);return;
      }
      renderImportDrop(json.detail||'Não foi possível ler esta planilha.');return;
    }
    if(!json||!json.columns){throw new Error('Resposta inválida do servidor: '+JSON.stringify(json).substring(0,100));}
    _imp.preview=json;
    console.log('uploadImportFile: renderizando preview', json.total_rows+'linhas');
    renderImportPreview();
  }catch(e){
    console.error('Import upload error:',e.message,e.stack);
    const msg=e.message.includes('Resposta inválida')?e.message:(e.name==='TypeError'?'Sem conexão. Verifique a internet e tente de novo.':'Não foi possível enviar o arquivo. Tente de novo.');
    renderImportDrop(msg);
  }
}

function renderImportPreview(){
  const p=_imp.preview;
  const mapped=p.columns.filter(c=>c.field);
  const chips=mapped.map(c=>
    `<span class="imp-chip"><span class="imp-chip-f">${IMP_FIELDS[c.field]||c.field}</span>${esc(c.label)}</span>`).join('');
  const extras=p.columns.length-mapped.length;

  const sheetPicker=p.sheets.length>1?`
    <div class="imp-sheets">
      <span class="imp-map-lbl">Aba</span>
      ${p.sheets.map(s=>`<button class="sh-chip${s.name===p.sheet?' on':''}"
        onclick="uploadImportFile(_imp.file,${JSON.stringify(s.name).replace(/"/g,'&quot;')})">
        ${esc(s.name)} <span class="imp-sheet-n">${s.rows}</span></button>`).join('')}
    </div>`:'';

  // Mostra as primeiras colunas do arquivo, do jeito que estão
  const cols=p.columns.slice(0,IMP_PREVIEW_COLS);
  const head=cols.map(c=>`<th>${esc(c.label)}</th>`).join('');
  const rows=p.rows.map(r=>{
    const st=IMP_STATUS[r.status]||{label:r.status,cls:''};
    const tds=cols.map(c=>{
      const v=r.cells[c.label];
      return `<td>${v==null?'':esc(String(v)).slice(0,80).replace(/\n/g,' ⏎ ')}</td>`;
    }).join('');
    return `<tr class="${r.status==='invalid'?'imp-row-off':''}">
      <td class="td-mono">${r.row_number}</td>${tds}
      <td><span class="imp-badge ${st.cls}">${st.label}</span></td>
    </tr>`;
  }).join('');

  document.getElementById('import-body').innerHTML=`
    <div class="panel">
      <div class="imp-head">
        <div>
          <div class="imp-file">${esc(p.filename)} <span class="imp-sheet-tag">${esc(p.sheet)}</span></div>
          <div class="imp-sum">${esc(p.message)}</div>
        </div>
        <button class="ghost-btn" onclick="loadImport()">Trocar arquivo</button>
      </div>
      ${sheetPicker}
      <div class="imp-map">
        <div class="imp-map-lbl">${p.columns.length} colunas · ${mapped.length} reconhecidas</div>
        <div class="imp-chips">${chips||'<span class="imp-unmapped">nenhuma</span>'}</div>
        ${extras?`<div class="imp-unmapped">As outras ${extras} entram como estão.</div>`:''}
      </div>
      ${p.truncated?'<div class="imp-warn">Só as primeiras 5.000 linhas foram lidas.</div>':''}
      <div class="tbl-scroll"><table class="lead-tbl imp-tbl">
        <thead><tr><th>Linha</th>${head}<th>Situação</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      <div class="imp-more">Prévia: ${p.rows.length} de ${p.total_rows} linhas.</div>
      <div class="imp-foot">
        <label class="imp-check">
          <input type="checkbox" id="imp-skip-dup" ${p.counts.duplicate_db?'checked':''} />
          Pular ${p.counts.duplicate_db||0} que já estão no histórico
        </label>
        <button class="app-btn-primary" id="imp-commit-btn" onclick="commitImport()"
                ${p.importable?'':'disabled'}>
          Importar ${p.importable} empresa(s)
        </button>
      </div>
    </div>`;
}

async function commitImport(){
  const p=_imp.preview;
  if(!p)return;
  const btn=document.getElementById('imp-commit-btn');
  if(btn){btn.disabled=true;btn.textContent='Importando…';}
  const skipExisting=document.getElementById('imp-skip-dup')?.checked!==false;
  try{
    const resp=await authFetch(`/api/import/${p.batch_id}/commit`,{method:'POST',
      body:JSON.stringify({skip_existing:skipExisting,skip_duplicates:false})});
    const json=await resp.json().catch(()=>({}));
    if(!resp.ok){renderImportPreview();alert(json.detail||'Não foi possível importar. Tente de novo.');return;}
    renderImportDone(json);
  }catch(e){
    if(e.message!=='not_authenticated'){renderImportPreview();alert('Sem conexão. Tente de novo.');}
  }
}

function renderImportDone(result){
  document.getElementById('import-body').innerHTML=`
    <div class="panel panel-pad imp-done">
      <div class="imp-done-ico">
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><polyline points="20 6 9 17 4 12"/></svg>
      </div>
      <h3>${result.created} ${result.created===1?'empresa importada':'empresas importadas'}</h3>
      <p class="imp-done-sub">
        ${result.skipped?`${result.skipped} ${result.skipped===1?'linha pulada':'linhas puladas'} (repetidas ou sem identificação).<br/>`:''}
        Abra a planilha para analisar as empresas.
      </p>
      <div class="imp-done-actions">
        <button class="app-btn-primary" onclick="nav('sheet')">Abrir a planilha</button>
        <button class="ghost-btn" onclick="loadImport()">Importar outra</button>
      </div>
    </div>`;
}

async function downloadImportTemplate(fmt){
  const token=await getToken();
  if(!token){openAuthModal();return;}
  const resp=await fetch(`/api/import/template?format=${fmt}`,{headers:{Authorization:`Bearer ${token}`}});
  if(!resp.ok){alert('Não foi possível baixar o modelo.');return;}
  const url=URL.createObjectURL(await resp.blob());
  const a=document.createElement('a');
  a.href=url;a.download=`modelo_importacao.${fmt}`;
  document.body.appendChild(a);a.click();
  setTimeout(()=>{URL.revokeObjectURL(url);a.remove();},1000);
}

/* Enriquecimento avulso de um lead importado (botão do histórico) */
async function enrichImportedLead(leadId,btn){
  if(btn){btn.disabled=true;btn.textContent='…';}
  try{
    const resp=await authFetch(`/api/leads/${leadId}/enrich`,{method:'POST'});
    const json=await resp.json().catch(()=>({}));
    if(!resp.ok){alert(json.detail||'Não foi possível analisar.');return;}
    loadHistory();
  }catch(e){
    if(e.message!=='not_authenticated')alert('Sem conexão. Tente de novo.');
  }finally{
    if(btn){btn.disabled=false;btn.textContent='Analisar';}
  }
}

/* ════════════════════════════════════════════════════════════════
   FLUXO COMERCIAL (docs/FLUXO_COMERCIAL_API.md)
   Tier, próximo passo da cadência, contatos cadastrados à mão, agenda do
   dia, lote de 1º contato e base de clientes. Toda regra mora no servidor:
   a tela só desenha o que ele devolve (tier, motivo, botões de ação).
   ════════════════════════════════════════════════════════════════ */

/* ── utilitários ── */
function _toast(msg,ms){
  if(!msg)return;
  if(typeof shToast==='function')shToast(msg,ms);
  else console.info(msg);
}
/* `detail` do FastAPI vem como texto (HTTPException) ou lista (422 de validação). */
function _detailMsg(json,fallback){
  const d=json&&json.detail;
  if(!d)return (json&&json.message)||fallback;
  if(typeof d==='string')return d;
  if(Array.isArray(d)){
    const t=d.map(x=>x&&x.msg?String(x.msg).replace(/^Value error, /,''):'').filter(Boolean).join(' · ');
    return t||fallback;
  }
  return fallback;
}
async function _jsonOrNull(resp){try{return await resp.json();}catch(_){return null;}}
function _pad2(n){return String(n).padStart(2,'0');}
function _isoDia(d){return `${d.getFullYear()}-${_pad2(d.getMonth()+1)}-${_pad2(d.getDate())}`;}
function _hojeIso(){return _isoDia(new Date());}
function _proxDiaUtil(){
  const d=new Date();d.setDate(d.getDate()+1);
  while(d.getDay()===0||d.getDay()===6)d.setDate(d.getDate()+1);
  return d;
}
/* Valor padrão do <input type="datetime-local">: próximo dia útil, 10:00 —
   o mesmo padrão que o servidor usa para `reuniao_marcada` sem data. */
function _dtLocalPadrao(){return `${_isoDia(_proxDiaUtil())}T10:00`;}
function _fmtQuando(iso){
  if(!iso)return 'sem data';
  const d=new Date(iso);if(isNaN(d))return '';
  const hora=d.toLocaleTimeString('pt-BR',{hour:'2-digit',minute:'2-digit'});
  const hoje=new Date();const amanha=new Date();amanha.setDate(hoje.getDate()+1);
  if(_isoDia(d)===_isoDia(hoje))return `hoje, ${hora}`;
  if(_isoDia(d)===_isoDia(amanha))return `amanhã, ${hora}`;
  return `${d.toLocaleDateString('pt-BR',{day:'2-digit',month:'2-digit'})}, ${hora}`;
}
/* Só deixa passar link com o esquema esperado — o href vai direto para a tela. */
function _safeHref(u,esquemas){
  if(!u||typeof u!=='string')return '';
  const s=u.trim();
  return esquemas.some(e=>s.toLowerCase().startsWith(e))?s:'';
}
function _linkedinHref(u){
  if(!u)return '';
  const s=String(u).trim();
  if(/^https?:\/\//i.test(s))return s;
  if(/^[a-z]+:/i.test(s))return '';   // javascript:, data: etc.
  return 'https://'+s.replace(/^\/+/,'');
}
function _telHref(phone){
  const s=String(phone||'').replace(/[^\d+]/g,'');
  return s?'tel:'+s:'';
}
/* wa.me pede DDI + DDD + número, só dígitos. Número brasileiro sem DDI
   (10 ou 11 dígitos) ganha o 55. */
function _waHref(phone){
  let d=String(phone||'').replace(/\D/g,'');
  if(!d)return '';
  if(d.length===10||d.length===11)d='55'+d;
  return 'https://wa.me/'+d;
}
function _kpi(val,lbl,desc,warn){
  return `<div class="kpi${warn?' warn':''}" title="${esc(desc)}">
    <span class="kpi-val">${val}</span>
    <span class="kpi-lbl">${lbl}</span>
  </div>`;
}
function _setBusy(root,busy){
  if(!root)return;
  root.querySelectorAll('button,input,select,textarea').forEach(el=>{el.disabled=busy;});
  root.classList.toggle('busy',busy);
}
const IC_MAIL='<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"/><polyline points="22,6 12,13 2,6"/></svg>';
const IC_LI_SM='<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M20.45 20.45h-3.55v-5.57c0-1.33-.02-3.04-1.85-3.04-1.85 0-2.13 1.45-2.13 2.94v5.67h-3.55V9h3.41v1.56h.05c.48-.9 1.64-1.85 3.37-1.85 3.6 0 4.27 2.37 4.27 5.45v6.29zM5.34 7.43A2.06 2.06 0 1 1 5.34 3.3a2.06 2.06 0 0 1 0 4.13zM7.12 20.45H3.56V9h3.56v11.45z"/></svg>';
const IC_STAR='<svg width="16" height="16" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>';

/* ══════ TIER ══════ */
const TIER_META={
  1:{lbl:'T1',cls:'t1',full:'Tier 1',nome:'Alvo prioritário'},
  2:{lbl:'T2',cls:'t2',full:'Tier 2',nome:'Usa Microsoft/Google'},
  3:{lbl:'T3',cls:'t3',full:'Tier 3',nome:'Grande porte'},
  4:{lbl:'T4',cls:'t4',full:'Tier 4',nome:'Fora do alvo'},
};
/* tier null = lead ainda não classificado (anterior à régua, ou coleta em
   andamento) — resolve com POST /api/tiers/reclassificar. */
const TIER_NONE={lbl:'—',cls:'none',full:'Sem tier',nome:'Ainda não classificado'};

/* Porte desconhecido: o servidor SUPÕE o tier pelo provedor de e-mail e marca
   para revisão. Na listagem vem `tier_needs_review`; na ficha completa,
   `tier_details.needs_review`. */
function _tierSuposto(l){
  if(!l)return false;
  if(l.tier_details&&l.tier_details.needs_review!=null)return !!l.tier_details.needs_review;
  return !!l.tier_needs_review;
}

/* Badge do tier. `opts.leadId` torna o badge clicável (abre "Por que Tier X?");
   `opts.long` acrescenta o nome do tier; `opts.why` mostra o convite "por quê?".
   Tier suposto ganha um "?" (e "porte suposto" na versão longa). Lead sem o
   campo, ou ainda não classificado, não ganha badge. */
function tierBadgeHtml(lead,opts={}){
  if(!lead||lead.tier==null)return '';
  const m=TIER_META[lead.tier]||TIER_NONE;
  const manual=lead.tier_manual!=null;
  const sup=_tierSuposto(lead)&&!manual;
  const txt=opts.long?`${m.lbl} · ${m.nome}`:m.lbl;
  const motivo=lead.tier_reason||m.nome;
  const titulo=`${m.full}${manual?' (definido por você)':''}${sup?' — porte suposto pelo e-mail; informe o nº de funcionários para confirmar':''} — ${motivo}`;
  const marca=sup?(opts.long?'<span class="tier-q">porte suposto</span>':'<span class="tier-q" aria-label="porte suposto">?</span>'):'';
  const extra=marca+(opts.long&&manual?'<span class="tier-manual">manual</span>':'')
    +(opts.why?'<span class="tier-why">por quê?</span>':'');
  const cls=`tier-badge ${m.cls}${sup?' sup':''}`;
  if(opts.leadId!=null){
    return `<button type="button" class="${cls}" title="${esc(titulo)} · clique para ver o porquê e ajustar" onclick="openTierModal(${Number(opts.leadId)})">${esc(txt)}${extra}</button>`;
  }
  return `<span class="${cls}" title="${esc(titulo)}">${esc(txt)}${extra}</span>`;
}

/* Cabeçalho da ficha: badge + a frase pronta do motivo, logo abaixo do nome. */
function renderTierHeader(data){
  const b=document.getElementById('result-tier-badge');
  if(b)b.innerHTML=tierBadgeHtml(data,{leadId:data.id,long:true,why:true});
  const r=document.getElementById('result-tier-reason');
  if(!r)return;
  if(data.tier===undefined){r.style.display='none';r.innerHTML='';return;}
  const semTier=data.tier===null;
  const sup=!semTier&&_tierSuposto(data)&&data.tier_manual==null;
  const motivo=data.tier_reason||(semTier?'Ainda sem tier.':'');
  const cliente=data.relationship==='CUSTOMER'?'<span class="tier-flag">Já é cliente</span>':'';
  let acao='';
  if(sup)acao=` <button type="button" class="btn-link" onclick="openTierModal(${Number(data.id)},'emp')">Confirmar porte</button>`;
  else if(semTier)acao=` <button type="button" class="btn-link" onclick="openTierModal(${Number(data.id)})">Classificar agora</button>`;
  r.className='result-tier-reason'+(sup||semTier?' rev':'');
  r.innerHTML=`${cliente}${sup?'<span class="tier-flag sup">Porte suposto</span>':''}<span>${esc(motivo)}</span>${acao}`;
  r.style.display=(motivo||cliente||acao)?'':'none';
}

let _tierLead=null;
async function openTierModal(leadId,foco){
  const modal=document.getElementById('tier-modal');
  const body=document.getElementById('tier-modal-body');
  if(!modal||!body)return;
  body.innerHTML='<div class="muted-box">Carregando…</div>';
  modal.classList.add('open');
  let lead=(currentLeadData&&currentLeadData.id===leadId&&currentLeadData.tier!==undefined)?currentLeadData:null;
  if(!lead){
    try{
      const resp=await authFetch(`/api/leads/${leadId}`);
      if(!resp.ok)throw new Error('falhou');
      lead=await resp.json();
    }catch(e){
      if(e.message==='not_authenticated')return;
      body.innerHTML='<div class="muted-box">Não foi possível carregar. Tente de novo.</div>';
      return;
    }
  }
  _tierLead=lead;
  body.innerHTML=tierModalHtml(lead);
  if(foco==='emp')document.getElementById('tier-emp')?.focus();
}
function closeTierModal(){document.getElementById('tier-modal')?.classList.remove('open');}

function _empDetTxt(e){
  if(!e)return '';
  const n=v=>Number(v).toLocaleString('pt-BR');
  let t='';
  if(e.exact)t=n(e.exact);
  else if(e.min&&e.max)t=`${n(e.min)}–${n(e.max)}`;
  else if(e.min)t=`${n(e.min)}+`;
  else if(e.max)t=`até ${n(e.max)}`;
  return t;
}

function tierModalHtml(l){
  const det=l.tier_details||{};
  const m=TIER_META[l.tier]||TIER_NONE;
  const manual=l.tier_manual!=null;
  const sup=l.tier!=null&&_tierSuposto(l);
  const titulo=l.tier!=null?`Por que Tier ${l.tier}?`:'Ainda sem tier';
  const motivo=l.tier_reason||(l.tier==null?'Clique em Reclassificar para calcular.':'');

  const caminho=(det.path||[]).map((p,i)=>`
    <li class="tp-step">
      <span class="tp-num" aria-hidden="true">${i+1}</span>
      <div class="tp-body">
        <span class="tp-q">${esc(p.pergunta)}</span>
        <span class="tp-a">${esc(p.resposta)}</span>
        ${p.detalhe?`<small class="tp-d">${esc(p.detalhe)}</small>`:''}
      </div>
    </li>`).join('');

  const es=det.email_service;
  const emp=det.employees;
  const empTxt=_empDetTxt(emp);
  const fatos=`
    <div class="tm-facts">
      <div class="tm-fact"><span class="tm-fact-lbl">E-mail da empresa</span>
        <span class="tm-fact-val">${es&&(es.rotulo||es.familia)?esc(es.rotulo||es.familia):'Não identificado'}</span>
        ${es&&es.evidencia?`<small>${esc(es.evidencia)}</small>`:''}</div>
      <div class="tm-fact"><span class="tm-fact-lbl">Funcionários usados</span>
        <span class="tm-fact-val">${empTxt?esc(empTxt):'Desconhecido'}</span>
        ${emp&&emp.fonte?`<small>Fonte: ${esc(emp.fonte)}</small>`:''}</div>
    </div>`;

  const seg=[1,2,3,4].map(t=>`<button type="button" class="tier-seg-btn${l.tier_manual===t?' active':''}" aria-pressed="${l.tier_manual===t}"
      onclick="setTierManual(${t})" title="${esc(TIER_META[t].full+' — '+TIER_META[t].nome)}"><span class="tier-dot t${t}" aria-hidden="true"></span>T${t}</button>`).join('');
  const autoTxt=l.tier_auto!=null?`T${l.tier_auto}`:'sem tier';
  const empVal=emp&&emp.exact?emp.exact:'';
  const semPorte=!empTxt;
  // Porte suposto: informar os funcionários é A ação desta tela, então vem
  // no topo, antes da explicação. Nos outros casos fica em "Ajustar".
  const empRow=`<div class="tm-row${sup?' tm-cta':''}">
        <label class="tm-row-lbl" for="tier-emp">${sup?'Quantos funcionários a empresa tem?':(semPorte?'Funcionários':'Corrigir funcionários')}</label>
        ${sup?`<small class="tm-cta-sub">Não achamos o porte; o ${esc(m.lbl)} veio do provedor de e-mail.</small>`:''}
        <div class="tm-inline">
          <input type="number" id="tier-emp" class="cell-inp" min="1" step="1" inputmode="numeric" placeholder="Ex.: 120" value="${esc(empVal)}"
                 onkeydown="if(event.key==='Enter')salvarFuncionarios()"/>
          <button type="button" class="set-btn primary" onclick="salvarFuncionarios()">Salvar</button>
        </div>
      </div>`;

  return `<div class="tm" id="tier-box">
    <div class="tm-hdr">
      <span class="tier-big ${m.cls}">${esc(m.lbl)}${sup?'<small>?</small>':''}</span>
      <div class="tm-hdr-txt">
        <h3 class="tm-title" id="tier-modal-title">${esc(titulo)}</h3>
        <div class="tm-sub">${esc(m.full)} · ${esc(m.nome)}${sup&&!manual?' · <b>porte suposto</b>':''}${manual?` · <b>definido por você</b> (automático: ${esc(autoTxt)})`:''}</div>
      </div>
    </div>
    ${sup?empRow:''}
    ${motivo?`<p class="tm-reason">${esc(motivo)}</p>`:''}
    ${caminho?`<div class="tm-sec-lbl">Como a régua decidiu</div><ol class="tier-path">${caminho}</ol>`:''}
    ${fatos}
    ${det.version?`<div class="tm-ver">Régua ${esc(det.version)}</div>`:''}

    <div class="tm-ctl" id="tier-ctl">
      <div class="tm-sec-lbl">Ajustar</div>
      ${sup?'':empRow}

      <div class="tm-row">
        <span class="tm-row-lbl">Escolher tier</span>
        <div class="tm-inline">
          <div class="seg tier-seg" role="group" aria-label="Tier manual">${seg}</div>
          <button type="button" class="set-btn ghost" onclick="setTierManual(null)" ${manual?'':'disabled'} title="Usar o tier calculado">Automático</button>
        </div>
      </div>

      <div class="tm-row tm-row-split">
        <label class="tm-check">
          <input type="checkbox" id="tier-cliente" ${l.relationship==='CUSTOMER'?'checked':''} onchange="toggleCliente(this)"/>
          <span><b>Já é cliente</b><small>Vira Tier 4 e sai da prospecção.</small></span>
        </label>
        <button type="button" class="set-btn ghost" onclick="reclassificarTier()" title="Calcular de novo com os dados atuais">Reclassificar</button>
      </div>
      <p class="set-feedback" id="tier-fb" role="status" aria-live="polite"></p>
    </div>
  </div>`;
}

async function _tierReq(url,opts,okMsg){
  const lead=_tierLead;if(!lead)return;
  const ctl=document.getElementById('tier-box');
  const fb=document.getElementById('tier-fb');
  if(fb){fb.className='set-feedback ok';fb.textContent='Salvando…';}
  _setBusy(ctl,true);
  try{
    const resp=await authFetch(url,opts);
    const json=await _jsonOrNull(resp);
    if(!resp.ok){
      _setBusy(ctl,false);
      if(fb){fb.className='set-feedback err';fb.textContent=resp.status===404
        ?'Indisponível neste servidor.'
        :_detailMsg(json,'Não foi possível salvar.');}
      return;
    }
    applyLeadUpdate(json);
    const fb2=document.getElementById('tier-fb');
    if(fb2){fb2.className='set-feedback ok';fb2.textContent=okMsg;}
    _toast(okMsg);
  }catch(e){
    _setBusy(ctl,false);
    if(e.message!=='not_authenticated'&&fb){fb.className='set-feedback err';fb.textContent='Sem conexão. Tente de novo.';}
  }
}
function setTierManual(t){
  if(!_tierLead)return;
  _tierReq(`/api/leads/${_tierLead.id}/tier`,{method:'PATCH',body:JSON.stringify({tier:t})},
    t==null?'Tier automático.':`Tier ${t} definido.`);
}
function reclassificarTier(){
  if(!_tierLead)return;
  _tierReq(`/api/leads/${_tierLead.id}/reclassificar`,{method:'POST'},'Tier recalculado.');
}
function salvarFuncionarios(){
  if(!_tierLead)return;
  const inp=document.getElementById('tier-emp');
  const v=parseInt(inp&&inp.value,10);
  if(!(v>0)){
    const fb=document.getElementById('tier-fb');
    if(fb){fb.className='set-feedback err';fb.textContent='Digite um número maior que zero.';}
    _toast('Digite um número maior que zero.');
    inp?.focus();return;
  }
  _tierReq(`/api/leads/${_tierLead.id}`,{method:'PATCH',body:JSON.stringify({employees:v})},
    `${v.toLocaleString('pt-BR')} funcionários. Tier recalculado.`);
}
function toggleCliente(cb){
  if(!_tierLead)return;
  _tierReq(`/api/leads/${_tierLead.id}`,{method:'PATCH',body:JSON.stringify({relationship:cb.checked?'CUSTOMER':'LEAD'})},
    cb.checked?'Marcado como cliente.':'Voltou para a prospecção.');
}

/* Um LeadOut novo chegou (tier, cadência ou relacionamento mudou): atualiza
   tudo o que mostra este lead, sem recarregar a ficha inteira. */
const _LEAD_LIST_FIELDS=['tier','tier_auto','tier_manual','tier_reason','relationship','cadence','cadence_attempt','first_contact_at','stage','employee_count'];
function applyLeadUpdate(lead){
  if(!lead||lead.id==null)return;
  if(currentLeadData&&currentLeadData.id===lead.id){
    currentLeadData={...currentLeadData,...lead};
    renderTierHeader(currentLeadData);
  }
  const i=_histLeads.findIndex(x=>x.id===lead.id);
  if(i>=0)_LEAD_LIST_FIELDS.forEach(k=>{if(lead[k]!==undefined)_histLeads[i][k]=lead[k];});
  if(location.hash==='#history')renderHistory(document.getElementById('history-filter')?.value||'');
  const modal=document.getElementById('tier-modal');
  if(_tierLead&&_tierLead.id===lead.id){
    _tierLead={..._tierLead,...lead};
    if(modal&&modal.classList.contains('open'))document.getElementById('tier-modal-body').innerHTML=tierModalHtml(_tierLead);
  }
}

/* ── Histórico: filtro por tier ── */
let _histTier='all';      // 'all' | 1..4 | 'rev'
let _histNaoExec=false;   // só leads que ainda não entraram na cadência

function _histTierPassa(l){
  if(_histTier==='rev'){if(!_tierSuposto(l))return false;}
  else if(_histTier!=='all'&&l.tier!==_histTier)return false;
  if(_histNaoExec&&l.cadence!=null)return false;
  return true;
}
function histTierChipsHtml(){
  if(!_histLeads.some(l=>l.tier!==undefined))return '';
  const opts=[['all','Todos'],[1,'T1'],[2,'T2'],[3,'T3'],[4,'T4'],['rev','Revisar']];
  const conta=v=>v==='all'?_histLeads.length:(v==='rev'?_histLeads.filter(_tierSuposto).length:_histLeads.filter(l=>l.tier===v).length);
  const chips=opts.map(([v,lbl])=>{
    const on=_histTier===v;
    const arg=typeof v==='number'?v:`'${v}'`;
    const dot=typeof v==='number'?`<span class="tier-dot t${v}" aria-hidden="true"></span>`:(v==='rev'?'<span class="tier-dot rev" aria-hidden="true"></span>':'');
    return `<button type="button" class="tf-chip${on?' on':''}" aria-pressed="${on}" onclick="setHistTier(${arg})">${dot}${lbl}<span class="tf-n">${conta(v)}</span></button>`;
  }).join('');
  const naoExec=_histLeads.filter(l=>l.cadence==null).length;
  return `<span class="tf-lbl">Tier</span>${chips}
    <label class="tf-toggle" title="Leads que ainda não receberam nenhuma tentativa">
      <input type="checkbox" ${_histNaoExec?'checked':''} onchange="setHistNaoExec(this.checked)"/>
      Só sem contato <span class="tf-n">${naoExec}</span>
    </label>`;
}
function setHistTier(v){_histTier=v;renderHistory(document.getElementById('history-filter')?.value||'');}
function setHistNaoExec(on){_histNaoExec=!!on;renderHistory(document.getElementById('history-filter')?.value||'');}
function limparFiltroTier(){_histTier='all';_histNaoExec=false;renderHistory(document.getElementById('history-filter')?.value||'');}
function goHistoryTier(t){_histTier=t;_histNaoExec=false;nav('history');}

/* ── Classificar fichas antigas (POST /api/tiers/reclassificar) ──
   Leads analisados antes da régua existir ficam com tier null até isto rodar.
   O aviso só aparece enquanto o resumo acusa fichas sem tier. */
function _classifCalloutHtml(semTier){
  const n=Number(semTier||0);
  if(!(n>0))return '';
  return `<div class="classif-callout">
    <span><b>${n} ${n===1?'lead sem tier':'leads sem tier'}.</b></span>
    <button type="button" class="set-btn primary" onclick="reclassificarTodos(this)">Classificar agora</button>
  </div>`;
}
async function reclassificarTodos(btn){
  const rotulo='Classificar agora';
  if(btn){btn.disabled=true;btn.textContent='Classificando…';}
  try{
    const resp=await authFetch('/api/tiers/reclassificar',{method:'POST'});
    const json=await _jsonOrNull(resp);
    if(!resp.ok){
      if(btn){btn.disabled=false;btn.textContent=rotulo;}
      _toast(_detailMsg(json,'Não foi possível classificar. Tente de novo.'));
      return;
    }
    _toast((json&&json.message)||`${Number(json&&json.reclassificados||0)} classificados.`);
    if(document.getElementById('dash-tiers'))loadDashTiers();
    if(document.getElementById('agl'))_agCarregarDisponiveis();
    if(_histLeads.length)loadHistory();
  }catch(e){
    if(btn){btn.disabled=false;btn.textContent=rotulo;}
    if(e.message!=='not_authenticated')_toast('Sem conexão. Tente de novo.');
  }
}

/* ── Dashboard: leads por tier ── */
async function loadDashTiers(){
  const box=document.getElementById('dash-tiers');
  if(!box)return;
  try{
    const resp=await authFetch('/api/tiers/resumo');
    if(!resp.ok){box.innerHTML='';return;}
    box.innerHTML=dashTiersHtml(await resp.json());
  }catch(_){box.innerHTML='';}
}
function dashTiersHtml(r){
  const pt=(r&&r.por_tier)||{},ne=(r&&r.nao_executados)||{};
  const tile=t=>`<button type="button" class="tier-kpi" onclick="goHistoryTier(${t})" title="Ver os leads Tier ${t} no histórico">
      <span class="tier-kpi-top"><span class="tier-badge t${t}">T${t}</span><span class="tier-kpi-val">${Number(pt[t]||0)}</span></span>
      <span class="tier-kpi-lbl">${esc(TIER_META[t].nome)}</span>
      <span class="tier-kpi-sub">${t<4?`${Number(ne[t]||0)} sem contato`:'Fora da prospecção'}</span>
    </button>`;
  const rev=Number((r&&r.revisar)||0);
  const naoExecTotal=[1,2,3].reduce((s,t)=>s+Number(ne[t]||0),0);
  return `<div class="panel panel-pad dash-tiers">
    ${_classifCalloutHtml(pt.sem_tier)}
    <div class="block-head">
      <div>
        <div class="dash-sec-title">Leads por tier</div>
        <div class="dash-sec-sub">${naoExecTotal?`<b>${naoExecTotal}</b> de T1 a T3 sem contato.`:'T1 a T3 já em cadência.'}</div>
      </div>
      <button type="button" class="set-btn ${Number(pt.sem_tier||0)>0?'ghost':'primary'}" onclick="nav('agenda')">Agendar 1º contato</button>
    </div>
    <div class="tier-kpis">
      ${[1,2,3,4].map(tile).join('')}
      <button type="button" class="tier-kpi" onclick="goHistoryTier('rev')" title="Porte desconhecido: confirme os funcionários">
        <span class="tier-kpi-top"><span class="tier-badge rev">Revisar</span><span class="tier-kpi-val">${rev}</span></span>
        <span class="tier-kpi-lbl">Porte suposto</span>
        <span class="tier-kpi-sub">Confirmar porte</span>
      </button>
    </div>
  </div>`;
}

/* ══════ PRÓXIMO PASSO (cadência do lead) ══════ */
const CAD_STEPS=[['agendado','Agendado'],['tentativas','Tentativas'],['qualificacao','Qualificação'],['proposta','Proposta']];
const CAD_HEADLINE={
  agendado:'1º contato agendado. No dia, ligue e registre aqui.',
  qualificacao:'Reunião marcada. Depois, registre o resultado.',
  proposta:'Qualificado. Envie a proposta.',
  aquecimento:'Em aquecimento: e-mails a cada 15 dias e WhatsApp.',
  encerrado:'Cadência encerrada.',
};
const DONE_STEPS=new Set(['aquec_email_1','aquec_email_2','aquec_email_3','aquec_whatsapp','contato_alternativo']);
const CALL_STEPS=new Set(['primeiro_contato','tentativa_2','tentativa_3']);
let _cad=null;        // {leadId, data}
let _cadPend=null;    // índice da ação que está esperando a data

async function loadCadencia(){
  const box=document.getElementById('np-section');
  if(!box||!currentLeadId)return;
  const id=currentLeadId;
  try{
    const resp=await authFetch(`/api/leads/${id}/cadencia`);
    if(id!==currentLeadId)return;   // o usuário já abriu outra ficha
    if(!resp.ok){_cadIndisponivel(resp.status);return;}
    _cad={leadId:id,data:await resp.json()};
    _cadPend=null;
    renderCadencia();
  }catch(e){if(e.message!=='not_authenticated')_cadIndisponivel(0);}
}
function _cadIndisponivel(status){
  const box=document.getElementById('np-section');
  if(!box)return;
  box.innerHTML=`<div class="np-head"><div class="dec-title">Próximo passo</div></div>
    <div class="np-empty">${status===404
      ?'Cadência indisponível neste servidor.'
      :'Não foi possível carregar a cadência.'}
      Registre a ligação mais abaixo.</div>`;
  const leg=document.getElementById('call-legacy');
  if(leg)leg.open=true;
}

function cadStepperHtml(c){
  const cad=c.cadence;
  const idx=CAD_STEPS.findIndex(s=>s[0]===cad);
  const enc=cad==='encerrado';
  const aq=cad==='aquecimento';
  const tent=Math.max(1,Math.min(3,Number(c.cadence_attempt)||1));
  const itens=CAD_STEPS.map(([k,lbl],i)=>{
    const st=enc?'done':(idx<0?(aq&&i<=1?'done':''):(i<idx?'done':(i===idx?'cur':'')));
    const nome=k==='tentativas'&&(cad==='tentativas')?`${lbl} (${tent}/3)`:lbl;
    return `<li class="cad-step ${st}"${st==='cur'?' aria-current="step"':''}><span class="cad-dot" aria-hidden="true"></span><span class="cad-lbl">${esc(nome)}</span></li>`;
  }).join('');
  return `<div class="cad-wrap">
    <ol class="cad-steps" aria-label="Etapas da cadência">${itens}</ol>
    <span class="cad-side${aq?' cur':''}" title="Lead frio: e-mails quinzenais e WhatsApp">${aq?'Em aquecimento':'Aquecimento'}</span>
  </div>`;
}

function _proxHtml(a){
  const titulo=STEP_LABELS[a.step]||ACT_LABELS[a.type]||'Tarefa';
  const late=a.due_at&&new Date(a.due_at).getTime()<Date.now();
  const feito=DONE_STEPS.has(a.step)
    ?`<button type="button" class="np-mini" onclick="cadConcluirTarefa(${Number(a.id)},this)" title="Marcar esta etapa como feita">Feito</button>`:'';
  return `<div class="np-task${late?' late':''}">
    <div class="np-task-txt"><b>${esc(titulo)}</b>
      <span class="np-task-when">${late?'Atrasada · ':''}${esc(_fmtQuando(a.due_at))}</span>
      ${a.notes?`<small>${esc(a.notes)}</small>`:''}</div>
    ${feito}
  </div>`;
}

function renderCadencia(){
  const box=document.getElementById('np-section');
  if(!box||!_cad||_cad.leadId!==currentLeadId)return;
  const c=_cad.data||{};
  const cad=c.cadence;
  const tent=Math.max(1,Math.min(3,Number(c.cadence_attempt)||1));
  const headline=cad==null
    ?'Ainda fora da cadência.'
    :(cad==='tentativas'?`Tentativa ${tent} de 3. Ligue e registre aqui.`:(CAD_HEADLINE[cad]||''));
  const prox=(c.proximas||[]);
  const tarefas=prox.length
    ?prox.slice(0,3).map(_proxHtml).join('')+(prox.length>3?`<div class="np-more">+${prox.length-3} depois</div>`:'')
    :'<div class="np-empty np-empty-sm">Nenhuma tarefa aberta.</div>';
  const acoes=c.acoes||[];
  const botoes=acoes.map((a,i)=>{
    const estilo=['primary','ghost','danger'].includes(a.estilo)?a.estilo:'ghost';
    return `<button type="button" class="np-btn ${estilo}" onclick="cadAcao(${i})">${esc(a.label)}</button>`;
  }).join('');
  box.innerHTML=`
    <div class="np-head">
      <div class="dec-title"><span class="dec-icon"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="9 18 15 12 9 6"/></svg></span>Próximo passo</div>
      <p class="np-state">${esc(headline)}</p>
    </div>
    ${cad!=null?cadStepperHtml(c):''}
    <div class="np-grid">
      <div class="np-col">
        <div class="np-lbl">Tarefas</div>
        ${tarefas}
      </div>
      <div class="np-col" id="np-acoes">
        <div class="np-lbl">${cad==null?'Começar':'O que aconteceu?'}</div>
        ${acoes.length?`
          <div class="np-actions">${botoes}</div>
          <div class="np-date" id="np-date" hidden>
            <label for="np-when" id="np-date-lbl">Quando?</label>
            <div class="np-date-row">
              <input type="datetime-local" id="np-when" class="cell-inp"/>
              <button type="button" class="np-btn primary" onclick="cadConfirmarData()">Confirmar</button>
              <button type="button" class="np-btn ghost" onclick="cadCancelarData()">Cancelar</button>
            </div>
          </div>
          <input id="np-notas" class="cell-inp np-notas" maxlength="500" placeholder="Anotação (opcional)" aria-label="Anotação sobre este contato"/>`
          :'<div class="np-empty np-empty-sm">Nada a fazer agora.</div>'}
      </div>
    </div>`;
}

function cadAcao(i){
  const a=_cad&&_cad.data&&(_cad.data.acoes||[])[i];
  if(!a)return;
  if(a.pede_data){
    _cadPend=i;
    const row=document.getElementById('np-date');
    const lbl=document.getElementById('np-date-lbl');
    const inp=document.getElementById('np-when');
    if(lbl)lbl.textContent=`Quando? — ${a.label}`;
    if(inp&&!inp.value)inp.value=_dtLocalPadrao();
    if(row){row.hidden=false;inp?.focus();}
    return;
  }
  if(a.estilo==='danger'&&!confirm(`${a.label}?\n\nIsso muda a cadência deste lead.`))return;
  cadEnviar(a.resultado,null);
}
function cadConfirmarData(){
  const a=_cad&&_cad.data&&(_cad.data.acoes||[])[_cadPend];
  const inp=document.getElementById('np-when');
  if(!a||!inp)return;
  if(!inp.value){inp.focus();return;}
  const d=new Date(inp.value);
  if(isNaN(d)){inp.focus();return;}
  cadEnviar(a.resultado,d.toISOString());
}
function cadCancelarData(){
  _cadPend=null;
  const row=document.getElementById('np-date');
  if(row)row.hidden=true;
}

async function cadEnviar(resultado,reuniaoEm){
  if(!currentLeadId)return;
  const id=currentLeadId;
  const box=document.getElementById('np-acoes');
  const notas=(document.getElementById('np-notas')?.value||'').trim();
  const body={resultado};
  if(notas)body.notas=notas;
  if(reuniaoEm)body.reuniao_em=reuniaoEm;
  _setBusy(box,true);
  try{
    const resp=await authFetch(`/api/leads/${id}/cadencia`,{method:'POST',body:JSON.stringify(body)});
    const json=await _jsonOrNull(resp);
    if(!resp.ok){
      _setBusy(box,false);
      _toast(_detailMsg(json,'Não foi possível registrar.'));
      return;
    }
    _toast(json&&json.message);
    if(json&&json.lead)applyLeadUpdate(json.lead);
    if(id!==currentLeadId)return;
    _cadPend=null;
    if(json&&json.cadencia){_cad={leadId:id,data:json.cadencia};renderCadencia();}
    else loadCadencia();
    loadTimeline();loadTodayFollowupsCount();
  }catch(e){
    _setBusy(box,false);
    if(e.message!=='not_authenticated')_toast('Sem conexão. Nada foi registrado.');
  }
}

async function cadConcluirTarefa(activityId,btn){
  if(btn)btn.disabled=true;
  try{
    const resp=await authFetch(`/api/activities/${activityId}`,{method:'PATCH',body:JSON.stringify({completed:true})});
    if(!resp.ok){if(btn)btn.disabled=false;_toast('Não foi possível concluir. Tente de novo.');return;}
    _toast('Etapa concluída.');
    loadCadencia();loadTimeline();loadTodayFollowupsCount();
  }catch(e){if(btn)btn.disabled=false;if(e.message!=='not_authenticated')_toast('Sem conexão. Tente de novo.');}
}

/* ══════ CONTATOS DO DECISOR (cadastro manual) ══════ */
let _mc=[];
let _mcEdit=null;   // null | 'new' | id do contato em edição

async function loadManualContacts(){
  const box=document.getElementById('mc-list');
  if(!box||!currentLeadId)return;
  const id=currentLeadId;
  try{
    const resp=await authFetch(`/api/leads/${id}/decisores`);
    if(id!==currentLeadId)return;
    if(!resp.ok){
      box.innerHTML=`<div class="np-empty">${resp.status===404
        ?'Contatos indisponíveis neste servidor.'
        :'Não foi possível carregar os contatos.'}</div>`;
      document.getElementById('mc-add')?.setAttribute('hidden','');
      return;
    }
    const lista=await resp.json();
    _mc=Array.isArray(lista)?lista:[];
    document.getElementById('mc-add')?.removeAttribute('hidden');
    renderManualContacts();
    if(!_waStatus)loadWaStatus().finally(_redesenharConvites);
  }catch(e){
    if(e.message!=='not_authenticated')box.innerHTML='<div class="np-empty">Sem conexão. Tente de novo.</div>';
  }
}

/* ── O número tem WhatsApp? ──
   Número sem WhatsApp abre um convite por SMS, que ninguém quer mandar. O botão
   só existe para celular da própria pessoa, e a equipe ensina o resto: depois
   do clique a tela pergunta o que aconteceu. */
const _waPergunta=new Set();   // contatos clicados que ainda não têm resposta

function _podeWhatsapp(c){
  return !!(c&&c.phone&&c.phone_is_mobile===true&&!c.phone_geral&&c.whatsapp!==false);
}

function _waSituacaoHtml(c){
  const id=Number(c.id);
  const corrigir=`<button type="button" class="btn-link" onclick="waResposta(${id},null)">Corrigir</button>`;
  if(c.phone&&c.whatsapp===false)return `<div class="mc-wa">Este número não tem WhatsApp. ${corrigir}</div>`;
  if(!_podeWhatsapp(c))return '';
  if(c.whatsapp===true)return `<div class="mc-wa ok">WhatsApp confirmado ${corrigir}</div>`;
  if(!_waPergunta.has(id))return '';
  return `<div class="mc-wa" role="group" aria-label="${esc(`${c.name||'Este contato'} tinha WhatsApp?`)}"><span>Tinha WhatsApp?</span>
    <button type="button" class="mc-mbtn" onclick="waResposta(${id},true)">Sim</button>
    <button type="button" class="mc-mbtn" onclick="waResposta(${id},false)">Não</button></div>`;
}

/* Redesenha só depois de o navegador abrir o link que foi clicado. */
function waPerguntar(id){
  const c=_mc.find(x=>x.id===id);
  if(!c||c.whatsapp!=null)return;
  _waPergunta.add(id);
  setTimeout(_redesenharConvites,0);
}

async function waResposta(id,valor){
  const lead=currentLeadId;
  try{
    const resp=await authFetch(`/api/decisores/${id}`,{method:'PATCH',body:JSON.stringify({whatsapp:valor})});
    const json=await _jsonOrNull(resp);
    if(!resp.ok||!json){_toast(_detailMsg(json,'Não foi possível guardar a resposta.'));return;}
    _waPergunta.delete(id);
    if(lead!==currentLeadId)return;
    const c=_mc.find(x=>x.id===id);
    if(c)c.whatsapp=json.whatsapp;
    _redesenharConvites();
    _toast(valor===true?'WhatsApp confirmado.':valor===false?'Botão retirado para toda a equipe.':'Resposta apagada.');
  }catch(e){if(e.message!=='not_authenticated')_toast('Sem conexão. Tente de novo.');}
}

const _MC_FONTE={manual:'',lusha:'Lusha',free:'Busca pública',linkedin:'LinkedIn'};
function _mcCardHtml(c){
  const id=Number(c.id);
  const pri=!!c.is_primary;
  const tel=c.phone?_telHref(c.phone):'';
  const wa=_podeWhatsapp(c)?_waHref(c.phone):'';
  const li=_linkedinHref(c.linkedin_url);
  const fonte=c.source&&c.source!=='manual'?(_MC_FONTE[c.source]||c.source):'';
  const nome=c.name||'Sem nome';
  const contatos=[
    tel?`<a class="mc-act call" href="${esc(tel)}" aria-label="Ligar para ${esc(nome)}">${IC_PHONE} Ligar</a>`:'',
    wa?`<a class="mc-act wa" href="${esc(wa)}" target="_blank" rel="noopener" onclick="waPerguntar(${id})" aria-label="WhatsApp de ${esc(nome)}">${IC_CHAT} WhatsApp</a>`:'',
    botaoWhatsappHtml(c),
    c.email?`<a class="mc-act" href="mailto:${esc(c.email)}" aria-label="E-mail para ${esc(nome)}">${IC_MAIL} E-mail</a>`:'',
    li?`<a class="mc-act" href="${esc(li)}" target="_blank" rel="noopener" aria-label="LinkedIn de ${esc(nome)}">${IC_LI_SM} LinkedIn</a>`:'',
  ].filter(Boolean).join('');
  return `<div class="mc-card${pri?' primary':''}">
    <button type="button" class="mc-star${pri?' on':''}" aria-pressed="${pri}" onclick="mcPrincipal(${id})"
      title="${pri?'Contato principal. Clique para desmarcar.':'Tornar contato principal'}"
      aria-label="${pri?'Desmarcar como contato principal':'Marcar como contato principal'}">${IC_STAR}</button>
    <div class="mc-info">
      <div class="mc-name">${esc(nome)}${pri?'<span class="mc-tag pri">Principal</span>':''}${fonte?`<span class="mc-tag">${esc(fonte)}</span>`:''}</div>
      ${c.title?`<div class="mc-title">${esc(c.title)}</div>`:''}
      <div class="mc-sub">${[c.phone,c.email].filter(Boolean).map(esc).join(' · ')||'<span class="muted">Sem telefone nem e-mail.</span>'}</div>
      ${contatos?`<div class="mc-acts">${contatos}</div>`:''}
      ${_waSituacaoHtml(c)}
    </div>
    <div class="mc-manage">
      <button type="button" class="mc-mbtn" onclick="mcEditar(${id})">Editar</button>
      <button type="button" class="mc-mbtn danger" onclick="mcExcluir(${id})">Excluir</button>
    </div>
  </div>`;
}

function _mcFormHtml(c){
  const novo=!c;
  const v=k=>esc((c&&c[k])||'');
  const alvo=novo?'null':Number(c.id);
  return `<form class="mc-form" onsubmit="mcSalvar(event,${alvo})" novalidate>
    <div class="mc-form-title">${novo?'Novo contato':'Editar contato'}</div>
    <div class="mc-form-grid">
      <label class="mc-field"><span>Nome <b aria-hidden="true">*</b></span><input name="name" class="cell-inp" required maxlength="160" autocomplete="name" value="${v('name')}"/></label>
      <label class="mc-field"><span>Cargo</span><input name="title" class="cell-inp" maxlength="160" autocomplete="organization-title" value="${v('title')}" placeholder="Ex.: Gerente de TI"/></label>
      <label class="mc-field"><span>Telefone</span><input name="phone" type="tel" inputmode="tel" class="cell-inp" maxlength="40" autocomplete="tel" value="${v('phone')}" placeholder="(11) 98888-7777"/></label>
      <label class="mc-field"><span>E-mail</span><input name="email" type="email" inputmode="email" class="cell-inp" maxlength="200" autocomplete="email" value="${v('email')}" placeholder="nome@empresa.com.br"/></label>
      <label class="mc-field mc-field-wide"><span>LinkedIn</span><input name="linkedin_url" type="url" inputmode="url" class="cell-inp" maxlength="300" value="${v('linkedin_url')}" placeholder="linkedin.com/in/…"/></label>
    </div>
    <label class="tm-check mc-check"><input type="checkbox" name="is_primary" ${c&&c.is_primary?'checked':(novo&&!_mc.some(x=>x.is_primary)?'checked':'')}/>
      <span><b>Contato principal</b><small>Quem a Agenda chama.</small></span></label>
    <p class="mc-err" role="alert"></p>
    <div class="mc-form-acts">
      <button type="submit" class="set-btn primary">Salvar</button>
      <button type="button" class="set-btn ghost" onclick="mcCancelar()">Cancelar</button>
    </div>
  </form>`;
}

function renderManualContacts(){
  const box=document.getElementById('mc-list');
  if(!box)return;
  const ordem=[..._mc].sort((a,b)=>(b.is_primary?1:0)-(a.is_primary?1:0));
  const partes=[];
  if(_mcEdit==='new')partes.push(_mcFormHtml(null));
  ordem.forEach(c=>partes.push(_mcEdit===c.id?_mcFormHtml(c):_mcCardHtml(c)));
  if(!partes.length){
    box.innerHTML=`<div class="mc-empty">Nenhum contato ainda.
      <button type="button" class="btn-link" onclick="mcNovo()">Adicionar contato</button></div>`;
    return;
  }
  box.innerHTML=partes.join('');
  const form=box.querySelector('.mc-form');
  if(form){form.querySelector('input[name=name]')?.focus();}
}
function mcNovo(){_mcEdit='new';renderManualContacts();}
function mcEditar(id){_mcEdit=id;renderManualContacts();}
function mcCancelar(){_mcEdit=null;renderManualContacts();}

async function mcSalvar(ev,id){
  ev.preventDefault();
  const f=ev.target;
  const err=f.querySelector('.mc-err');
  const val=n=>(f.elements[n]?.value||'').trim();
  const name=val('name');
  if(!name){err.textContent='Digite o nome.';f.elements.name.focus();return;}
  const campos={name,title:val('title'),phone:val('phone'),email:val('email'),linkedin_url:val('linkedin_url')};
  const body={is_primary:!!f.elements.is_primary?.checked};
  // Novo: só manda o que foi preenchido. Edição: "" apaga o campo no servidor.
  Object.entries(campos).forEach(([k,v])=>{if(id!=null||v)body[k]=v;});
  err.textContent='';
  _setBusy(f,true);
  try{
    const url=id==null?`/api/leads/${currentLeadId}/decisores`:`/api/decisores/${id}`;
    const resp=await authFetch(url,{method:id==null?'POST':'PATCH',body:JSON.stringify(body)});
    const json=await _jsonOrNull(resp);
    if(!resp.ok){
      _setBusy(f,false);
      err.textContent=resp.status===404?'Indisponível neste servidor.':_detailMsg(json,'Não foi possível salvar.');
      return;
    }
    _mcEdit=null;
    _toast(id==null?'Contato adicionado.':'Contato atualizado.');
    loadManualContacts();
  }catch(e){
    _setBusy(f,false);
    if(e.message!=='not_authenticated')err.textContent='Sem conexão. Não foi salvo.';
  }
}
async function mcPrincipal(id){
  const c=_mc.find(x=>x.id===id);if(!c)return;
  try{
    const resp=await authFetch(`/api/decisores/${id}`,{method:'PATCH',body:JSON.stringify({is_primary:!c.is_primary})});
    if(!resp.ok){_toast(_detailMsg(await _jsonOrNull(resp),'Não foi possível alterar.'));return;}
    _toast(c.is_primary?'Contato principal desmarcado.':`${c.name||'Contato'} é o contato principal.`);
    loadManualContacts();
  }catch(e){if(e.message!=='not_authenticated')_toast('Sem conexão. Tente de novo.');}
}
async function mcExcluir(id){
  const c=_mc.find(x=>x.id===id);if(!c)return;
  if(!confirm(`Excluir ${c.name||'este contato'}? Não dá para desfazer.`))return;
  try{
    const resp=await authFetch(`/api/decisores/${id}`,{method:'DELETE'});
    if(!(resp.ok||resp.status===204)){_toast(_detailMsg(await _jsonOrNull(resp),'Não foi possível excluir.'));return;}
    _toast('Contato excluído.');
    if(_mcEdit===id)_mcEdit=null;
    loadManualContacts();
  }catch(e){if(e.message!=='not_authenticated')_toast('Sem conexão. Tente de novo.');}
}

/* ══════ VIEW: AGENDA ══════ */
let _agDia=null;
let _agItens={};   // activity.id → item (para os botões de resultado)

function setAgendaDia(v){
  _agDia=v||_hojeIso();
  const inp=document.getElementById('agenda-dia');
  if(inp)inp.value=_agDia;
  loadAgenda();
}

async function loadAgenda(){
  const body=document.getElementById('agenda-body');
  if(!body)return;
  if(!_agDia)_agDia=_hojeIso();
  const inp=document.getElementById('agenda-dia');
  if(inp)inp.value=_agDia;
  // O esqueleto é montado uma vez só: o formulário do lote guarda o que o
  // vendedor digitou quando ele troca de dia ou volta para esta tela.
  if(!document.getElementById('ag-wrap')){
    body.innerHTML=`<div id="ag-wrap">
      <div id="ag-kpis"></div>
      <div class="ag-cols">
        <div class="ag-main" id="ag-main"></div>
        <aside class="ag-aside">${_agLoteCardHtml()}${_agClientesCardHtml()}</aside>
      </div>
    </div>`;
    const dia=document.getElementById('agl-dia');
    if(dia)dia.value=_isoDia(_proxDiaUtil());
  }
  const main=document.getElementById('ag-main');
  main.innerHTML='<div class="panel"><div class="muted-box">Carregando…</div></div>';
  _agCarregarDisponiveis();
  try{
    const resp=await authFetch(`/api/agenda?dia=${encodeURIComponent(_agDia)}`);
    if(!resp.ok){
      document.getElementById('ag-kpis').innerHTML='';
      main.innerHTML=`<div class="panel"><div class="muted-box">${resp.status===404
        ?'Agenda indisponível neste servidor.'
        :'Não foi possível carregar a agenda.'}
        <a class="empty-cta" href="#followups">Ver tarefas</a></div></div>`;
      return;
    }
    renderAgenda(await resp.json());
  }catch(e){
    if(e.message!=='not_authenticated')main.innerHTML='<div class="panel"><div class="muted-box">Sem conexão. Tente de novo.</div></div>';
  }
}

async function agConcluirNegocio(botao,id){
  botao.disabled=true;
  try{
    const resp=await authFetch(`/api/activities/${id}`,{method:'PATCH',body:JSON.stringify({completed:true})});
    if(!resp.ok)throw new Error();
    loadAgenda();loadTodayFollowupsCount();
  }catch(e){botao.disabled=false;botao.textContent='Tentar de novo';}
}

function renderAgenda(d){
  const res=(d&&d.resumo)||{};
  const atr=(d&&d.atrasadas)||[];
  const hoje=(d&&d.hoje)||[];
  const ehHoje=(d&&d.dia||_agDia)===_hojeIso();
  _agItens={};
  [...atr,...hoje].forEach(it=>{if(it&&it.activity)_agItens[it.activity.id]=it;});
  const pt=res.por_tier||{};
  const tiers=Object.keys(pt).sort().map(k=>{
    const m=TIER_META[k];
    return `<span class="ag-tier-n"><span class="tier-badge ${m?m.cls:'none'}">${m?m.lbl:'Sem tier'}</span><b>${Number(pt[k]||0)}</b></span>`;
  }).join('')||'<span class="muted">—</span>';
  const nAtr=Number(res.atrasadas!=null?res.atrasadas:atr.length);
  const nHoje=Number(res.hoje!=null?res.hoje:hoje.length);
  document.getElementById('ag-kpis').innerHTML=`<div class="kpi-grid ag-kpis">
    ${_kpi(nAtr,'Atrasadas','Ficaram de dias anteriores: comece por elas',nAtr>0)}
    ${_kpi(nHoje,ehHoje?'Para hoje':'Neste dia','Etapas da cadência agendadas')}
    <div class="kpi" title="Tarefas deste dia por tier do lead"><span class="kpi-lbl">Por tier</span><div class="ag-tier-row">${tiers}</div></div>
  </div>`;

  const main=document.getElementById('ag-main');
  const neg=(d&&d.negocios)||[];
  if(!atr.length&&!hoje.length&&!neg.length){
    main.innerHTML=`<div class="panel"><div class="muted-box">
      ${ehHoje?'Nada para hoje.':'Nada neste dia.'}
      <div class="ag-empty-acts">
        <a class="empty-cta" href="#" onclick="document.getElementById('agl-total')?.focus();return false">Agendar 1º contato</a>
        <a class="empty-cta ghost" href="#" onclick="nav('');focusSearch();return false">Analisar empresa</a>
      </div>
    </div></div>`;
    return;
  }
  const secao=(titulo,lista,late,classe)=>lista.length?`<section class="ag-sec">
      <div class="ag-sec-head"><h3>${titulo}</h3><span class="fu-tag ${classe}">${lista.length}</span></div>
      ${lista.map(it=>agItemHtml(it,late)).join('')}
    </section>`:'';
  const negocios=neg.length?`<section class="ag-sec">
      <div class="ag-sec-head"><h3>Tarefas de negócios</h3><span class="fu-tag">${neg.length}</span></div>
      <div class="panel"><ul class="deal-events">${neg.map(a=>`<li><span><a class="btn-link" href="#negocio-${a.deal_id}">${esc(a.deal_title)}</a> ${esc(ACT_LABELS[a.type]||a.type)}${a.notes?`: ${esc(a.notes)}`:''}</span>
        <span class="deal-row-act"><time class="${new Date(a.due_at)<new Date()?'deal-late':''}">${new Date(a.due_at).toLocaleString('pt-BR',{dateStyle:'short',timeStyle:'short'})}</time>
        <button type="button" class="btn-link" onclick="agConcluirNegocio(this,${a.id})">Concluir</button></span></li>`).join('')}</ul></div>
    </section>`:'';
  main.innerHTML=secao('Atrasadas',atr,true,'late')+negocios+secao(ehHoje?'Hoje':'Neste dia',hoje,false,'today');
}

function agItemHtml(it,late){
  const a=it.activity||{},l=it.lead||{},c=it.contato,ac=it.acao||{};
  const aid=Number(a.id),lid=Number(l.id);
  const step=a.step;
  const stepLbl=STEP_LABELS[step]||ACT_LABELS[a.type]||'Tarefa';
  const nome=l.company_name||l.domain||'—';
  const tel=_safeHref(ac.tel_url,['tel:']);
  const wa=_safeHref(ac.whatsapp_url,['https://']);
  const mail=_safeHref(ac.mailto_url,['mailto:']);
  const tentativa=CALL_STEPS.has(step)&&l.cadence_attempt?`<span class="ag-attempt">Tentativa ${Number(l.cadence_attempt)}/3</span>`:'';
  const contato=c
    ?`<div class="ag-contact">${IC_USER_INLINE}<span><b>${esc(c.name||'Contato')}</b>${c.title?` · ${esc(c.title)}`:''}</span></div>`
    :`<div class="ag-contact muted">Sem contato principal. <a class="btn-link" href="#lead-${lid}">Adicionar</a></div>`;
  const comm=[
    tel?`<a class="ag-act call" href="${esc(tel)}">${IC_PHONE} Ligar</a>`:'',
    wa?`<a class="ag-act wa" href="${esc(wa)}" target="_blank" rel="noopener">${IC_CHAT} WhatsApp</a>`:'',
    mail?`<a class="ag-act mail" href="${esc(mail)}">${IC_MAIL} E-mail</a>`:'',
    `<a class="ag-act ghost" href="#lead-${lid}">Abrir ficha</a>`,
  ].filter(Boolean).join('');
  let res;
  if(CALL_STEPS.has(step)){
    res=`<div class="ag-res"><span class="ag-res-lbl">Como foi?</span>
        <button type="button" class="ag-rbtn" onclick="agResultado(${aid},'sem_contato')">Sem contato</button>
        <button type="button" class="ag-rbtn" onclick="agResultado(${aid},'telefone_errado')">Telefone errado</button>
        <button type="button" class="ag-rbtn ok" onclick="agReuniao(${aid})">Reunião marcada</button>
      </div>
      <div class="ag-date" id="ag-date-${aid}" hidden>
        <label for="ag-when-${aid}">Data e hora da reunião</label>
        <div class="np-date-row">
          <input type="datetime-local" id="ag-when-${aid}" class="cell-inp"/>
          <button type="button" class="ag-rbtn ok" onclick="agReuniaoOk(${aid})">Confirmar</button>
          <button type="button" class="ag-rbtn" onclick="document.getElementById('ag-date-${aid}').hidden=true">Cancelar</button>
        </div>
      </div>`;
  }else if(step==='reuniao_qualificacao'||step==='proposta'){
    res=`<div class="ag-res"><a class="ag-rbtn ok" href="#lead-${lid}">Registrar resultado</a></div>`;
  }else{
    res=`<div class="ag-res"><button type="button" class="ag-rbtn ok" onclick="agFeito(${aid})">Feito</button></div>`;
  }
  return `<article class="ag-item${late?' late':''}" id="ag-item-${aid}">
    <div class="ag-top">
      <div class="ag-co">${logoHtml(l.domain,nome)}<a class="ag-name" href="#lead-${lid}">${esc(nome)}</a>${tierBadgeHtml(l)}</div>
      <span class="ag-when${late?' late':''}">${late?'Atrasada · ':''}${esc(_fmtQuando(a.due_at))}</span>
    </div>
    <div class="ag-step"><span class="ag-step-chip">${esc(stepLbl)}</span>${tentativa}</div>
    ${ac.titulo?`<div class="ag-title">${esc(ac.titulo)}</div>`:''}
    ${ac.dica?`<div class="ag-dica">${esc(ac.dica)}</div>`:''}
    ${contato}
    <div class="ag-comm">${comm}</div>
    ${res}
  </article>`;
}
const IC_USER_INLINE='<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>';

function _agSaiu(aid){
  const el=document.getElementById('ag-item-'+aid);
  if(el)el.classList.add('gone');
  setTimeout(loadAgenda,260);
  loadTodayFollowupsCount();
}
async function agResultado(aid,resultado,reuniaoEm){
  const it=_agItens[aid];if(!it||!it.lead)return;
  const card=document.getElementById('ag-item-'+aid);
  const body={resultado};
  if(it.contato&&it.contato.id!=null)body.contato_id=it.contato.id;
  if(reuniaoEm)body.reuniao_em=reuniaoEm;
  _setBusy(card,true);
  try{
    const resp=await authFetch(`/api/leads/${Number(it.lead.id)}/cadencia`,{method:'POST',body:JSON.stringify(body)});
    const json=await _jsonOrNull(resp);
    if(!resp.ok){_setBusy(card,false);_toast(_detailMsg(json,'Não foi possível registrar.'));return;}
    _toast(json&&json.message||'Registrado.');
    _agSaiu(aid);
  }catch(e){_setBusy(card,false);if(e.message!=='not_authenticated')_toast('Sem conexão. Nada foi registrado.');}
}
function agReuniao(aid){
  const row=document.getElementById('ag-date-'+aid);
  const inp=document.getElementById('ag-when-'+aid);
  if(!row||!inp)return;
  if(!inp.value)inp.value=_dtLocalPadrao();
  row.hidden=false;inp.focus();
}
function agReuniaoOk(aid){
  const inp=document.getElementById('ag-when-'+aid);
  if(!inp||!inp.value){inp?.focus();return;}
  const d=new Date(inp.value);
  if(isNaN(d)){inp.focus();return;}
  agResultado(aid,'reuniao_marcada',d.toISOString());
}
async function agFeito(aid){
  const card=document.getElementById('ag-item-'+aid);
  _setBusy(card,true);
  try{
    const resp=await authFetch(`/api/activities/${aid}`,{method:'PATCH',body:JSON.stringify({completed:true})});
    if(!resp.ok){_setBusy(card,false);_toast('Não foi possível concluir a tarefa.');return;}
    _toast('Tarefa concluída.');
    _agSaiu(aid);
  }catch(e){_setBusy(card,false);if(e.message!=='not_authenticated')_toast('Sem conexão. Tente de novo.');}
}

/* ── Lote de 1º contato (40/5/5) ── */
const _AGL_MIX={1:40,2:5,3:5};
let _aglPreviewOk=false;

function _agLoteCardHtml(){
  const mix=[1,2,3].map(t=>`<label class="agl-mix-f">
      <span class="tier-badge t${t}">T${t}</span>
      <input type="number" id="agl-mix-${t}" class="cell-inp" min="0" max="500" step="1" inputmode="numeric" value="${_AGL_MIX[t]}" oninput="aglMixMudou()" aria-label="Quantidade de leads Tier ${t}"/>
      <small id="agl-disp-${t}">— disponíveis</small>
    </label>`).join('');
  return `<section class="panel panel-pad ag-card" id="agl">
    <h3 class="ag-card-title">Agendar 1º contato</h3>
    <div id="agl-classif"></div>
    <p class="ag-card-sub">Cria tarefas às 9h para leads ainda sem contato, do T1 para baixo.</p>
    <div class="agl-row">
      <label class="mc-field"><span>Dia</span><input type="date" id="agl-dia" class="cell-inp" oninput="aglInvalidar()"/></label>
      <label class="mc-field"><span>Total</span><input type="number" id="agl-total" class="cell-inp" min="1" max="500" step="1" inputmode="numeric" value="50" oninput="aglInvalidar()"/></label>
    </div>
    <div class="agl-mix-lbl">Por tier</div>
    <div class="agl-mix">${mix}</div>
    <div class="agl-btns">
      <button type="button" class="set-btn ghost" id="agl-prev" onclick="aglEnviar(true)">Ver prévia</button>
      <button type="button" class="set-btn primary" id="agl-ok" onclick="aglEnviar(false)" hidden>Agendar</button>
    </div>
    <p class="set-feedback" id="agl-fb" role="status" aria-live="polite"></p>
    <div id="agl-res"></div>
  </section>`;
}
function aglMixMudou(){
  const soma=[1,2,3].reduce((s,t)=>s+(parseInt(document.getElementById('agl-mix-'+t)?.value,10)||0),0);
  const tot=document.getElementById('agl-total');
  if(tot&&soma>0)tot.value=soma;
  aglInvalidar();
}
function aglInvalidar(){
  _aglPreviewOk=false;
  const ok=document.getElementById('agl-ok');if(ok)ok.hidden=true;
  const r=document.getElementById('agl-res');if(r)r.innerHTML='';
  const fb=document.getElementById('agl-fb');if(fb){fb.className='set-feedback';fb.textContent='';}
}
function _aglDisponiveis(disp){
  if(!disp)return;
  [1,2,3].forEach(t=>{
    const el=document.getElementById('agl-disp-'+t);
    if(el&&disp[t]!=null)el.textContent=`${Number(disp[t])} disponíveis`;
  });
}
async function _agCarregarDisponiveis(){
  try{
    const resp=await authFetch('/api/tiers/resumo');
    if(!resp.ok)return;
    const r=await resp.json();
    _aglDisponiveis(r&&r.nao_executados);
    const slot=document.getElementById('agl-classif');
    if(slot)slot.innerHTML=_classifCalloutHtml(r&&r.por_tier&&r.por_tier.sem_tier);
  }catch(_){}
}
async function aglEnviar(preview){
  const fb=document.getElementById('agl-fb');
  const card=document.getElementById('agl');
  const dia=document.getElementById('agl-dia')?.value;
  const total=parseInt(document.getElementById('agl-total')?.value,10);
  const mix={};[1,2,3].forEach(t=>{mix[t]=Math.max(0,parseInt(document.getElementById('agl-mix-'+t)?.value,10)||0);});
  if(!dia){fb.className='set-feedback err';fb.textContent='Escolha o dia.';document.getElementById('agl-dia')?.focus();return;}
  if(!(total>0)){fb.className='set-feedback err';fb.textContent='O total precisa ser maior que zero.';document.getElementById('agl-total')?.focus();return;}
  if(!preview&&!_aglPreviewOk)return;
  fb.className='set-feedback ok';fb.textContent=preview?'Montando a prévia…':'Agendando…';
  _setBusy(card,true);
  try{
    const resp=await authFetch('/api/agenda/lote',{method:'POST',body:JSON.stringify({dia,total,mix,preview})});
    const json=await _jsonOrNull(resp);
    _setBusy(card,false);
    if(!resp.ok){
      fb.className='set-feedback err';
      fb.textContent=resp.status===404?'Indisponível neste servidor.':_detailMsg(json,'Não foi possível agendar.');
      return;
    }
    _aglDisponiveis(json.disponiveis);
    fb.className='set-feedback ok';fb.textContent=json.message||'';
    if(preview){
      const sel=json.selecionados||[];
      _aglPreviewOk=sel.length>0;
      document.getElementById('agl-ok').hidden=!_aglPreviewOk;
      document.getElementById('agl-res').innerHTML=_aglPreviaHtml(json);
    }else{
      _toast(json.message||'Lote agendado.');
      _aglPreviewOk=false;
      document.getElementById('agl-ok').hidden=true;
      document.getElementById('agl-res').innerHTML='';
      if(json.dia===_agDia||dia===_agDia)loadAgenda();
      else _agCarregarDisponiveis();
      loadTodayFollowupsCount();
    }
  }catch(e){
    _setBusy(card,false);
    if(e.message!=='not_authenticated'){fb.className='set-feedback err';fb.textContent='Sem conexão. Tente de novo.';}
  }
}
function _aglPreviaHtml(j){
  const sel=j.selecionados||[];
  const pt=j.por_tier||{};
  if(!sel.length)return `<div class="np-empty">Nenhum lead disponível.
    <button type="button" class="btn-link" onclick="nav('lote')">Analisar em lote</button></div>`;
  const chips=Object.keys(pt).sort().map(k=>`<span class="ag-tier-n"><span class="tier-badge t${esc(k)}">T${esc(k)}</span><b>${Number(pt[k]||0)}</b></span>`).join('');
  const lista=sel.map(s=>`<li>
      <a class="agl-li-name" href="#lead-${Number(s.lead_id)}">${logoHtml(s.domain,s.company_name,'sm')}${esc(s.company_name||s.domain||'—')}</a>
      <span class="agl-li-meta">${tierBadgeHtml({tier:s.tier==null?null:s.tier})}</span>
    </li>`).join('');
  return `<div class="agl-prev">
    <div class="agl-prev-head"><b>${sel.length} ${sel.length===1?'lead':'leads'}</b><span class="ag-tier-row">${chips}</span></div>
    <ol class="agl-list">${lista}</ol>
    <p class="agl-hint">Nada foi criado ainda. Confira e clique em <b>Agendar</b>.</p>
  </div>`;
}

/* ── Base de clientes do time (secundário: fica recolhido) ── */
function _agClientesCardHtml(){
  return `<details class="panel ag-card ag-cli" id="ag-cli" ontoggle="if(this.open)loadClientes()">
    <summary>
      <span class="ag-cli-sum"><b>Clientes do time</b><small>Viram Tier 4 e saem da prospecção.</small></span>
      <span class="ag-cli-n" id="cli-n"></span>
    </summary>
    <div class="ag-cli-body">
      <label class="mc-field"><span>Domínios, um por linha</span>
        <textarea id="cli-txt" class="lote-textarea cli-txt" spellcheck="false" placeholder="empresa.com.br&#10;outra.com"></textarea></label>
      <div class="agl-row">
        <label class="mc-field"><span>Tipo</span>
          <select id="cli-kind" class="cell-inp"><option value="skymail">Cliente Skymail</option><option value="revenda">Revenda</option></select></label>
        <button type="button" class="set-btn primary cli-add" onclick="addClientes(this)">Adicionar</button>
      </div>
      <p class="set-feedback" id="cli-fb" role="status" aria-live="polite"></p>
      <div id="cli-list" class="cli-list"></div>
    </div>
  </details>`;
}
const _CLI_KIND={skymail:'Skymail',revenda:'Revenda'};
async function loadClientes(){
  const box=document.getElementById('cli-list');
  if(!box)return;
  box.innerHTML='<div class="np-empty np-empty-sm">Carregando…</div>';
  try{
    const resp=await authFetch('/api/clientes');
    if(!resp.ok){box.innerHTML=`<div class="np-empty np-empty-sm">${resp.status===404?'Indisponível neste servidor.':'Não foi possível carregar.'}</div>`;return;}
    const r=await resp.json();
    const itens=(r&&r.itens)||[];
    const n=document.getElementById('cli-n');
    if(n)n.textContent=r&&r.total!=null?`${Number(r.total)}`:'';
    if(!itens.length){box.innerHTML=`<div class="np-empty np-empty-sm">Nenhum cliente ainda.</div>`;return;}
    box.innerHTML=`${r.team?`<div class="cli-team">Time ${esc(r.team)} · ${Number(r.total||itens.length)}</div>`:''}
      ${itens.map(i=>`<div class="cli-row">
        <span class="cli-dom">${esc(i.domain)}</span>
        <span class="cli-kind">${esc(_CLI_KIND[i.kind]||i.kind||'')}</span>
        <button type="button" class="mc-mbtn danger" data-dom="${esc(i.domain)}" onclick="delCliente(this.dataset.dom)" aria-label="Remover ${esc(i.domain)} da base">Remover</button>
      </div>`).join('')}`;
  }catch(e){if(e.message!=='not_authenticated')box.innerHTML='<div class="np-empty np-empty-sm">Sem conexão. Tente de novo.</div>';}
}
async function addClientes(btn){
  const txt=document.getElementById('cli-txt');
  const fb=document.getElementById('cli-fb');
  const texto=(txt?.value||'').trim();
  if(!texto){fb.className='set-feedback err';fb.textContent='Cole ao menos um domínio.';txt?.focus();return;}
  const kind=document.getElementById('cli-kind')?.value||'skymail';
  btn.disabled=true;fb.className='set-feedback ok';fb.textContent='Adicionando…';
  try{
    const resp=await authFetch('/api/clientes',{method:'POST',body:JSON.stringify({texto,kind})});
    const json=await _jsonOrNull(resp);
    btn.disabled=false;
    if(!resp.ok){fb.className='set-feedback err';fb.textContent=_detailMsg(json,'Não foi possível adicionar.');return;}
    fb.className='set-feedback ok';fb.textContent=json.message||'Base atualizada.';
    txt.value='';
    loadClientes();_agCarregarDisponiveis();
  }catch(e){btn.disabled=false;if(e.message!=='not_authenticated'){fb.className='set-feedback err';fb.textContent='Sem conexão. Tente de novo.';}}
}
async function delCliente(domain){
  if(!domain||!confirm(`Remover ${domain} dos clientes? Os leads dele voltam para a prospecção.`))return;
  try{
    const resp=await authFetch(`/api/clientes/${encodeURIComponent(domain)}`,{method:'DELETE'});
    if(!(resp.ok||resp.status===204)){_toast(_detailMsg(await _jsonOrNull(resp),'Não foi possível remover.'));return;}
    _toast(`${domain} removido.`);
    loadClientes();
  }catch(e){if(e.message!=='not_authenticated')_toast('Sem conexão. Tente de novo.');}
}

/* ══════ HELPERS ══════ */
function setLoading(s){
  const btn=document.getElementById('search-btn');
  const txt=document.getElementById('search-btn-text');
  const sp=document.getElementById('search-btn-spinner');
  btn.disabled=s;txt.textContent=s?'Analisando…':'Analisar';sp.style.display=s?'inline-block':'none';
}
function showError(m){const el=document.getElementById('error-banner');el.textContent=m;el.style.display='block';}
function hideError(){document.getElementById('error-banner').style.display='none';}
function hideResults(){
  document.getElementById('results-section').innerHTML='';
  document.getElementById('view-search')?.classList.remove('has-result');
  const block=document.getElementById('recent-block');
  if(block&&document.getElementById('recent-grid')?.children.length)block.style.display='block';
}
/* Logo da empresa: o maior ícone que o site publica (até 256px), pelo
   serviço de favicons do Google. É a mesma fonte para listas e ficha. */
function logoUrl(domain){
  const d=String(domain||'').replace(/^https?:\/\//,'').replace(/^www\./,'').split('/')[0];
  return d?`https://www.google.com/s2/favicons?domain=${encodeURIComponent(d)}&sz=256`:'';
}
/* Site que só publica ícone de 16–32px fica borrado se for esticado: nesse
   caso ele aparece no tamanho real, centralizado. */
function logoCarregou(img){
  if(img.naturalWidth&&img.naturalWidth<48)img.classList.add('nativo');
}
/* Se a imagem não carregar, fica a inicial por baixo: nunca um ícone quebrado. */
function logoHtml(domain,nome,tam){
  const ini=esc(((nome||domain||'?').trim()[0]||'?').toUpperCase());
  const src=logoUrl(domain);
  const img=src?`<img src="${src}" alt="" loading="lazy" decoding="async" onload="logoCarregou(this)" onerror="this.remove()">`:'';
  return `<span class="co-logo${tam?' '+tam:''}" aria-hidden="true"><span>${ini}</span>${img}</span>`;
}
function esc(s){if(s==null)return'';return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}

/* ══════ ATALHOS DE TECLADO ══════ */
document.addEventListener('keydown',e=>{
  if(e.key==='Escape'){
    document.querySelectorAll('.modal-overlay.open').forEach(m=>{m.classList.remove('open');if(m.id==='auth-modal')Conta.fechou();});
  }
});

/* ══════ INIT ══════ */
document.addEventListener('DOMContentLoaded',async()=>{
  document.getElementById('domain-input').addEventListener('keydown',e=>{if(e.key==='Enter')enrich();});

  // Lote: contagem ao digitar e leitura do CSV no próprio navegador (o
  // servidor recebe texto, não arquivo — uma dependência a menos).
  document.getElementById('lote-input')?.addEventListener('input',atualizarContagemLote);
  document.getElementById('lote-file')?.addEventListener('change',ev=>{
    const arquivo=ev.target.files&&ev.target.files[0];
    if(!arquivo)return;
    const leitor=new FileReader();
    leitor.onload=()=>{
      document.getElementById('lote-input').value=String(leitor.result||'');
      atualizarContagemLote();
    };
    leitor.readAsText(arquivo);
  });

  // domínio vindo da landing (/app?domain=…) — pré-preenche e foca
  const _qDomain=new URLSearchParams(window.location.search).get('domain');
  if(_qDomain){
    const inp=document.getElementById('domain-input');
    inp.value=_qDomain;inp.focus();
    window.history.replaceState({},'',window.location.pathname+window.location.hash);
  }

  // erro devolvido pelo provedor no retorno do OAuth
  const _erroOAuth=_erroDeRetornoOAuth();

  // sessão existente
  const{data:{session}}=await _sb.auth.getSession();
  if(session){
    _limparLoginPendente();
    const ok=await loadProfile();
    loadIntegrations();
    if(ok&&typeof resumeInvite==='function')resumeInvite();
    if(ok&&!location.hash&&!_qDomain)history.replaceState(null,'','#inicio');
    applyRoute();
  }else{
    updateNavUser();
    applyRoute();   // rota protegida sem sessão → volta pra busca e abre login
    if(!_qDomain)focusSearch();
  }
  if(Conta.linkVencido(_retornoAuth)){
    _limparLoginPendente();
    history.replaceState(null,'',location.pathname);
    Conta.mostrar('esqueci');openAuthModal();
    showAuthMsg('Este link venceu ou já foi usado. Para a senha, peça outro abaixo. Para confirmar a conta, tente entrar.');
  }else if(_erroOAuth){
    _limparLoginPendente();
    showAuthMsg(`O provedor recusou o login: ${_erroOAuth}`);openAuthModal();
  }else if(!session){
    // Voltou do provedor sem credencial e sem erro: o retorno foi descartado
    // antes de chegar aqui. Dizer isso na hora é a diferença entre uma
    // configuração de dois minutos no painel e horas achando que o login
    // "simplesmente não funciona".
    const pend=_loginPendente();
    if(pend){
      _limparLoginPendente();
      showAuthMsg(
        `O login com ${pend.provedor||'o provedor'} foi concluído, mas o Supabase `
        +'devolveu esta página sem credencial nenhuma. Isso acontece quando a URL '
        +`de retorno não está autorizada no projeto: cadastre ${pend.volta} em `
        +'Authentication > URL Configuration > Redirect URLs (e confira a Site URL) '
        +`no projeto ${_SB_URL.replace('https://','').split('.')[0]}.`);
      openAuthModal();
    }
  }

  if(session&&Conta.recuperando()){
    history.replaceState(null,'',location.pathname);
    Conta.mostrar('nova');applyRoute();openAuthModal();
  }

  // mudanças de auth (callback do OAuth)
  _sb.auth.onAuthStateChange(async(event,session)=>{
    if(session){
      _limparLoginPendente();   // chegou credencial: o retorno não se perdeu
      const wasLoggedIn=!!_profile;
      const ok=await loadProfile();
      // Só fecha o modal quando o servidor aceitou a sessão: fechar antes
      // esconderia justamente a mensagem que explica a recusa.
      if(!ok)return;
      if(!Conta.segurar())closeAuthModal();
      loadIntegrations();
      if(!wasLoggedIn){
        if(typeof resumeInvite==='function')resumeInvite();
        if(_pendingRoute){const r=_pendingRoute;_pendingRoute=null;location.hash=r;}
        else nav('inicio');
      }
    }else{
      _profile=null;
      updateNavUser();
    }
  });
});
