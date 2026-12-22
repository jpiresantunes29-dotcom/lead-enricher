/* Conta por e-mail e senha: entrar, criar, recuperar e definir senha.
   Usa de app.js: _sb, _AUTH_REDIRECT, showAuthMsg e clearAuthMsg.
   Senha e token nunca vão para log, armazenamento ou mensagem. */
const Conta=(()=>{
  const ESPERA=60, MIN_SENHA=8, CHAVE='le_recuperando';
  const RESPOSTA_ENVIO='Se houver uma conta com esse e-mail, enviamos o link. Confira a caixa de entrada e o spam.';
  const TELAS={
    entrar:{titulo:'Entrar',sub:'Sem cartão.',botao:'Entrar'},
    criar:{titulo:'Criar conta',sub:'Grátis e sem cartão.',botao:'Criar conta'},
    esqueci:{titulo:'Redefinir senha',sub:'Informe o e-mail da sua conta.',botao:'Enviar link'},
    nova:{titulo:'Nova senha',sub:'Escolha uma senha com pelo menos 8 caracteres.',botao:'Salvar senha'},
    confirme:{titulo:'Confirme seu e-mail',sub:'',botao:'Reenviar e-mail'},
    pronto:{titulo:'Senha alterada',sub:'Sua nova senha já está valendo.',botao:'Continuar'},
  };
  let tela='entrar', enviando=false, email='', espera=0, relogio=null, recup=false;

  /* ══════ LÓGICA ══════ */
  function lerRetorno(search,hash){
    const q=new URLSearchParams(search||''), h=new URLSearchParams((hash||'').replace(/^#/,''));
    const pega=k=>h.get(k)||q.get(k)||'';
    return {tipo:pega('type'),erro:pega('error'),codigo:pega('error_code'),descricao:pega('error_description')};
  }
  const linkVencido=r=>!!r&&(r.codigo==='otp_expired'||/email link/i.test(r.descricao||''));

  const semRede=e=>!!e&&(e.name==='AuthRetryableFetchError'||e.status===0||e.name==='TypeError');
  function traduzir(e){
    const c=(e&&e.code)||'', m=(e&&e.message)||'';
    if(semRede(e))return 'Sem conexão. Verifique a internet e tente de novo.';
    if(c==='invalid_credentials'||/invalid login/i.test(m))return 'E-mail ou senha incorretos.';
    if((e&&e.status===429)||/rate_limit/.test(c))return 'Muitas tentativas. Aguarde um minuto e tente de novo.';
    if(c==='insufficient_aal')return 'Confirme o código da verificação em duas etapas antes.';
    if(c==='weak_password')return 'Senha fraca. Use mais caracteres, misturando letras e números.';
    if(c==='same_password')return 'A nova senha precisa ser diferente da atual.';
    if(c==='signup_disabled'||c==='email_provider_disabled')return 'O cadastro por e-mail está desligado no momento.';
    if(c==='session_not_found'||c==='session_expired'||/session missing/i.test(m))return 'O link venceu. Peça outro em "Esqueci a senha".';
    return 'Não foi possível concluir. Tente de novo.';
  }
  function validar(t,d){
    if(t==='criar'&&!d.nome)return 'Informe seu nome.';
    if(t!=='nova'&&!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(d.email))return 'Informe um e-mail válido.';
    if(t==='entrar'&&!d.senha)return 'Informe sua senha.';
    if((t==='criar'||t==='nova')&&d.senha.length<MIN_SENHA)return `A senha precisa de pelo menos ${MIN_SENHA} caracteres.`;
    return '';
  }
  async function chamar(f){
    try{return await f();}catch(e){return {error:e,data:null};}
  }
  async function entrar(sb,d){
    const {error}=await chamar(()=>sb.auth.signInWithPassword({email:d.email,password:d.senha}));
    if(!error)return {ok:true};
    if(error.code==='email_not_confirmed'||/not confirmed/i.test(error.message||''))return {tela:'confirme'};
    return {erro:traduzir(error)};
  }
  async function criar(sb,d,volta){
    const {data,error}=await chamar(()=>sb.auth.signUp({email:d.email,password:d.senha,
      options:{data:{full_name:d.nome},emailRedirectTo:volta}}));
    // Conta que já existe recebe a mesma tela de uma conta nova.
    if(error&&!['user_already_exists','email_exists'].includes(error.code))return {erro:traduzir(error)};
    return data&&data.session?{ok:true}:{tela:'confirme'};
  }
  // Exista ou não a conta, a resposta é a mesma; só a falta de rede aparece.
  async function recuperar(sb,endereco,volta){
    const {error}=await chamar(()=>sb.auth.resetPasswordForEmail(endereco,{redirectTo:volta}));
    return semRede(error)?{erro:traduzir(error)}:{aviso:RESPOSTA_ENVIO};
  }
  async function reenviar(sb,endereco,volta){
    const {error}=await chamar(()=>sb.auth.resend({type:'signup',email:endereco,options:{emailRedirectTo:volta}}));
    return semRede(error)?{erro:traduzir(error)}:{aviso:'Pedido recebido. Confira a caixa de entrada e o spam.'};
  }
  async function definirSenha(sb,senha){
    const {error}=await chamar(()=>sb.auth.updateUser({password:senha}));
    return error?{erro:traduzir(error)}:{tela:'pronto'};
  }

  /* ══════ TELA ══════ */
  const $=id=>typeof document==='undefined'?null:document.getElementById(id);
  const exibir=(id,sim)=>{const el=$(id);if(el)el.style.display=sim?'':'none';};
  function pintarBotao(){
    const b=$('auth-enviar');if(!b)return;
    const contando=tela==='confirme'&&espera>0;
    b.disabled=enviando||contando;
    b.textContent=enviando?'Enviando…':contando?`Reenviar em ${espera}s`:TELAS[tela].botao;
  }
  function contar(){
    clearInterval(relogio);espera=ESPERA;
    relogio=setInterval(()=>{if(--espera<=0)clearInterval(relogio);pintarBotao();},1000);
  }
  function verSenha(mostrar){
    const i=$('auth-senha'),b=$('auth-ver');if(!i||!b)return;
    i.type=mostrar?'text':'password';
    b.textContent=mostrar?'Ocultar senha':'Mostrar senha';
    b.setAttribute('aria-pressed',mostrar?'true':'false');
  }
  function mostrar(nova){
    tela=nova;
    if(!$('auth-form'))return;
    const t=TELAS[nova], comSenha=['entrar','criar','nova'].includes(nova);
    $('auth-titulo').textContent=t.titulo;
    $('auth-sub').textContent=nova==='confirme'
      ?`Enviamos um link para ${email}. Abra o e-mail e clique nele para ativar a conta.`:t.sub;
    exibir('auth-provedores',nova==='entrar'||nova==='criar');
    exibir('auth-campo-nome',nova==='criar');
    exibir('auth-campo-email',['entrar','criar','esqueci'].includes(nova));
    exibir('auth-campo-senha',comSenha);
    exibir('auth-ir-esqueci',nova==='entrar');
    exibir('auth-ir-criar',nova==='entrar');
    exibir('auth-ir-entrar',['criar','esqueci','confirme'].includes(nova));
    const s=$('auth-senha');
    s.value='';s.autocomplete=nova==='entrar'?'current-password':'new-password';
    verSenha(false);pintarBotao();
  }
  function ir(nova){if(typeof clearAuthMsg==='function')clearAuthMsg();mostrar(nova);}

  function marcarRecuperacao(){
    recup=true;
    try{sessionStorage.setItem(CHAVE,'1');}catch(_){}
  }
  function encerrarRecuperacao(){
    recup=false;
    try{sessionStorage.removeItem(CHAVE);}catch(_){}
  }
  function recuperando(){
    try{return recup||sessionStorage.getItem(CHAVE)==='1';}catch(_){return recup;}
  }
  // Enquanto a senha nova está na tela, o retorno do login não fecha a janela.
  const segurar=()=>tela==='nova'||tela==='pronto';
  function fechou(){encerrarRecuperacao();mostrar('entrar');}

  async function enviar(ev){
    if(ev)ev.preventDefault();
    if(tela==='pronto'){closeAuthModal();return;}
    if(enviando||(tela==='confirme'&&espera>0))return;
    const atual=tela;
    const d={nome:$('auth-nome').value.trim(),email:atual==='confirme'?email:$('auth-email').value.trim(),
      senha:$('auth-senha').value};
    const problema=atual==='confirme'?'':validar(atual,d);
    if(problema){showAuthMsg(problema);return;}
    clearAuthMsg();enviando=true;pintarBotao();
    let r;
    if(atual==='entrar')r=await entrar(_sb,d);
    else if(atual==='criar')r=await criar(_sb,d,_AUTH_REDIRECT);
    else if(atual==='esqueci')r=await recuperar(_sb,d.email,_AUTH_REDIRECT);
    else if(atual==='nova')r=await definirSenha(_sb,d.senha);
    else r=await reenviar(_sb,d.email,_AUTH_REDIRECT);
    enviando=false;
    if(r.ok)$('auth-senha').value='';
    if(r.tela){
      if(d.email)email=d.email;
      if(r.tela==='confirme')contar();
      if(r.tela==='pronto')encerrarRecuperacao();
      mostrar(r.tela);
    }else{
      if(atual==='confirme'&&r.aviso)contar();
      pintarBotao();
    }
    if(r.erro)showAuthMsg(r.erro);
    if(r.aviso)showAuthMsg(r.aviso,'ok');
  }

  return {lerRetorno,linkVencido,traduzir,validar,entrar,criar,recuperar,reenviar,definirSenha,
    RESPOSTA_ENVIO,mostrar,ir,enviar,verSenha,marcarRecuperacao,recuperando,segurar,fechou};
})();
if(typeof module!=='undefined')module.exports=Conta;
