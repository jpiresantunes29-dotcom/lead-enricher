/* Verificação em duas etapas com aplicativo autenticador (MFA do Supabase Auth).
   Usa de app.js: _sb, esc e signOut. Segredo, código e token nunca vão para
   log nem armazenamento. */
const Mfa=(()=>{
  const PERDEU='Entre usando outro aparelho que você tenha cadastrado, ou a chave em texto guardada em outro aplicativo. Sem nenhum dos dois, peça ao administrador do sistema para remover a verificação da sua conta.';

  /* ══════ LÓGICA ══════ */
  const limparCodigo=v=>String(v||'').replace(/\D/g,'').slice(0,6);

  function traduzir(e){
    const c=(e&&e.code)||'';
    if(e&&(e.name==='AuthRetryableFetchError'||e.status===0||e.name==='TypeError'))
      return 'Sem conexão. Verifique a internet e tente de novo.';
    if(c==='mfa_verification_failed')return 'Código incorreto ou vencido. Espere o próximo no aplicativo e tente de novo.';
    if(c==='mfa_challenge_expired')return 'O tempo acabou. Digite o código atual.';
    if((e&&e.status===429)||/rate_limit/.test(c))return 'Muitas tentativas. Aguarde um minuto e tente de novo.';
    if(c==='insufficient_aal')return 'Confirme o código da verificação em duas etapas antes.';
    if(c==='too_many_enrolled_mfa_factors')return 'Limite de aparelhos atingido. Remova um antes.';
    if(/^mfa_totp_(enroll|verify)_not_enabled$/.test(c))return 'A verificação em duas etapas está desligada no servidor de login.';
    if(c==='session_not_found'||c==='session_expired'||c==='refresh_token_not_found')return 'Sua sessão venceu. Entre de novo.';
    return 'Não foi possível concluir. Tente de novo.';
  }

  async function chamar(f){
    try{return await f();}catch(e){return {error:e,data:null};}
  }

  async function precisaDoCodigo(sb){
    const {data,error}=await chamar(()=>sb.auth.mfa.getAuthenticatorAssuranceLevel());
    if(error||!data)return {erro:traduzir(error)};
    return {precisa:data.nextLevel==='aal2'&&data.currentLevel!=='aal2'};
  }

  async function fatores(sb){
    const {data,error}=await chamar(()=>sb.auth.mfa.listFactors());
    if(error||!data)return {erro:traduzir(error)};
    const todos=(data.all||[]).filter(f=>f.factor_type==='totp');
    return {ativos:todos.filter(f=>f.status==='verified'),pendentes:todos.filter(f=>f.status!=='verified')};
  }

  // O código vale para qualquer um dos aparelhos informados.
  async function confirmarCodigo(sb,ids,codigo){
    const code=limparCodigo(codigo);
    if(code.length!==6)return {erro:'Digite os 6 números do aplicativo.'};
    let falha=null;
    for(const factorId of ids){
      const {error}=await chamar(()=>sb.auth.mfa.challengeAndVerify({factorId,code}));
      if(!error)return {ok:true};
      falha=error;
      if(error.code!=='mfa_verification_failed')break;
    }
    return {erro:traduzir(falha)};
  }

  // O SVG do QR só é usado dentro de <img>, onde não executa nada.
  function qrSrc(qr){
    const svg=String(qr||'').replace(/^data:image\/svg\+xml[^,]*,/,'');
    return 'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg);
  }

  async function iniciarAtivacao(sb,nome){
    const atuais=await fatores(sb);
    if(atuais.erro)return atuais;
    // Ativação abandonada antes: apaga para não acumular.
    for(const f of atuais.pendentes)await chamar(()=>sb.auth.mfa.unenroll({factorId:f.id}));
    const {data,error}=await chamar(()=>sb.auth.mfa.enroll({factorType:'totp',friendlyName:nome,issuer:'LeadEnricher'}));
    if(error||!data||!data.totp)return {erro:traduzir(error)};
    return {id:data.id,qr:qrSrc(data.totp.qr_code),segredo:data.totp.secret};
  }

  async function cancelarAtivacao(sb,factorId){
    await chamar(()=>sb.auth.mfa.unenroll({factorId}));
  }

  async function remover(sb,factorId,ids,codigo){
    const r=await confirmarCodigo(sb,ids,codigo);
    if(r.erro)return r;
    const {error}=await chamar(()=>sb.auth.mfa.unenroll({factorId}));
    if(error)return {erro:traduzir(error)};
    // Token novo, já sem a exigência.
    await chamar(()=>sb.auth.refreshSession());
    return {ok:true};
  }

  // O gancho do Supabase grava `duas_etapas` no token; sem ele o servidor não exige.
  function servidorExige(token){
    try{
      const parte=String(token).split('.')[1].replace(/-/g,'+').replace(/_/g,'/');
      return 'duas_etapas' in JSON.parse(atob(parte+'='.repeat((4-parte.length%4)%4)));
    }catch(_){return false;}
  }

  /* ══════ CAMPO DO CÓDIGO ══════ */
  const campo=(id,rotulo)=>`<div class="set-field mfa-campo">
    <label for="${id}">${rotulo}</label>
    <input id="${id}" class="set-input mfa-codigo" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="20" spellcheck="false">
  </div>`;
  const aviso='<p class="set-feedback mfa-aviso" role="alert"></p>';

  function mostrarErro(raiz,texto){
    const p=raiz.querySelector('.mfa-aviso');if(!p)return;
    p.textContent=texto||'';
    p.className='set-feedback mfa-aviso'+(texto?' err':'');
  }

  // Liga o formulário: filtra o que é colado, trava o botão e mostra o erro.
  function ligarFormulario(raiz,acao){
    const form=raiz.querySelector('form'),input=form.querySelector('.mfa-codigo'),botao=form.querySelector('[type=submit]');
    input.addEventListener('input',()=>{input.value=limparCodigo(input.value);});
    form.addEventListener('submit',async ev=>{
      ev.preventDefault();
      if(botao.disabled)return;
      const rotulo=botao.textContent;
      botao.disabled=true;botao.textContent='Conferindo…';mostrarErro(raiz,'');
      const r=await acao(input.value);
      botao.disabled=false;botao.textContent=rotulo;
      if(r&&r.erro){mostrarErro(raiz,r.erro);input.value='';input.focus();}
    });
    input.focus();
  }

  /* ══════ TELA DE ENTRADA ══════ */
  let tela=null,travados=[],assinatura=null;

  function fecharCodigo(){
    if(!tela)return;
    tela.remove();tela=null;
    travados.forEach(el=>{el.inert=false;});travados=[];
    if(assinatura){assinatura.unsubscribe();assinatura=null;}
  }

  async function pedirCodigo(sb,erroInicial){
    if(tela||typeof document==='undefined')return;
    tela=document.createElement('div');
    tela.className='mfa-tela';
    tela.setAttribute('role','dialog');tela.setAttribute('aria-modal','true');
    tela.setAttribute('aria-labelledby','mfa-titulo');
    tela.innerHTML=`<div class="mfa-caixa">
      <h2 id="mfa-titulo" class="mfa-titulo">Verificação em duas etapas</h2>
      <p class="set-desc">Abra seu aplicativo autenticador e digite o código desta conta.</p>
      <form novalidate>
        ${campo('mfa-entrada','Código de 6 números')}
        ${aviso}
        <div class="set-actions">
          <button type="submit" class="set-btn primary">Confirmar</button>
          <button type="button" class="set-btn ghost mfa-sair">Sair</button>
        </div>
      </form>
      <details class="mfa-ajuda"><summary>Perdi o celular</summary><p class="set-desc">${esc(PERDEU)}</p></details>
    </div>`;
    travados=[...document.body.children].filter(el=>!el.inert);
    travados.forEach(el=>{el.inert=true;});
    document.body.appendChild(tela);
    tela.querySelector('.mfa-sair').addEventListener('click',async()=>{
      fecharCodigo();
      if(typeof signOut==='function')await signOut();else await sb.auth.signOut();
    });
    // Nada de chamar o Supabase aqui dentro: o aviso de sessão trava se esperar.
    const s=sb.auth.onAuthStateChange(ev=>{if(ev==='SIGNED_OUT')fecharCodigo();});
    assinatura=s&&s.data&&s.data.subscription;
    ligarFormulario(tela,async codigo=>{
      const f=await fatores(sb);
      if(f.erro)return f;
      if(!f.ativos.length){await chamar(()=>sb.auth.refreshSession());fecharCodigo();return {ok:true};}
      const r=await confirmarCodigo(sb,f.ativos.map(x=>x.id),codigo);
      if(r.ok)fecharCodigo();
      return r;
    });
    if(erroInicial)mostrarErro(tela,erroInicial);
  }

  // Chamado antes de carregar o perfil. false = a tela do código está aberta.
  async function conferirEntrada(sb){
    const r=await precisaDoCodigo(sb);
    if(r.precisa===false){fecharCodigo();return true;}
    pedirCodigo(sb,r.erro);
    return false;
  }

  /* ══════ CONFIGURAÇÕES ══════ */
  const cartao=corpo=>`<div class="panel panel-pad mfa-cartao">
    <h3 class="set-title">Verificação em duas etapas</h3>
    <p class="set-desc">Além da senha ou do Google, você digita um código de um aplicativo autenticador no celular.</p>
    ${corpo}
  </div>`;

  const dataCurta=v=>{const d=new Date(v);return isNaN(d)?'':d.toLocaleDateString('pt-BR');};

  function htmlLista(ativos,protegido){
    if(!ativos.length)return cartao(`<p class="mfa-estado">Desativada.</p>${aviso}
      <div class="set-actions"><button type="button" class="set-btn primary mfa-ativar">Ativar</button></div>`);
    return cartao(`<p class="mfa-estado mfa-ligada">Ativada.</p>
      ${protegido?'':'<p class="mfa-alerta">Falta uma configuração no servidor: por enquanto o código é pedido só nesta tela.</p>'}
      <ul class="mfa-lista">${ativos.map(f=>`<li>
        <span class="mfa-nome">${esc(f.friendly_name||'Aplicativo autenticador')}<small>${esc(dataCurta(f.created_at))}</small></span>
        <button type="button" class="set-btn danger mfa-remover" data-id="${esc(f.id)}">${ativos.length>1?'Remover':'Desativar'}</button>
      </li>`).join('')}</ul>
      ${aviso}
      <div class="set-actions"><button type="button" class="set-btn ghost mfa-ativar">Adicionar outro aparelho</button></div>
      <p class="set-desc">Cadastre um segundo aparelho: é o que salva sua conta se você perder o celular. ${esc(PERDEU)}</p>`);
  }

  function htmlAtivacao(d){
    return cartao(`<p class="set-desc">1. No aplicativo autenticador, leia este QR code.</p>
      <img class="mfa-qr" src="${esc(d.qr)}" alt="QR code para o aplicativo autenticador">
      <p class="set-desc">Não consegue ler? Digite esta chave no aplicativo:</p>
      <code class="mfa-segredo">${esc(d.segredo)}</code>
      <p class="set-desc">2. Digite o código que o aplicativo mostrar.</p>
      <form novalidate>${campo('mfa-novo','Código de 6 números')}${aviso}
        <div class="set-actions">
          <button type="submit" class="set-btn primary">Confirmar</button>
          <button type="button" class="set-btn ghost mfa-cancelar">Cancelar</button>
        </div>
      </form>`);
  }

  const htmlRemocao=()=>cartao(`<p class="set-desc">Para confirmar, digite um código do aplicativo autenticador.</p>
    <form novalidate>${campo('mfa-remocao','Código de 6 números')}${aviso}
      <div class="set-actions">
        <button type="submit" class="set-btn danger">Confirmar remoção</button>
        <button type="button" class="set-btn ghost mfa-cancelar">Cancelar</button>
      </div>
    </form>`);

  async function render(el){
    if(!el)return;
    el.innerHTML=cartao('<div class="muted-box" role="status">Carregando…</div>');
    const f=await fatores(_sb);
    if(f.erro){
      el.innerHTML=cartao(`<p class="set-feedback err" role="alert">${esc(f.erro)}</p>
        <div class="set-actions"><button type="button" class="set-btn ghost mfa-repetir">Tentar de novo</button></div>`);
      el.querySelector('.mfa-repetir').addEventListener('click',()=>render(el));
      return;
    }
    const s=await chamar(()=>_sb.auth.getSession());
    const token=s.data&&s.data.session&&s.data.session.access_token;
    el.innerHTML=htmlLista(f.ativos,servidorExige(token));
    const ativar=el.querySelector('.mfa-ativar');
    ativar.addEventListener('click',async()=>{
      ativar.disabled=true;mostrarErro(el,'');
      const d=await iniciarAtivacao(_sb,`Aparelho de ${new Date().toLocaleString('pt-BR')}`);
      ativar.disabled=false;
      if(d.erro){mostrarErro(el,d.erro);return;}
      el.innerHTML=htmlAtivacao(d);
      el.querySelector('.mfa-cancelar').addEventListener('click',async()=>{
        await cancelarAtivacao(_sb,d.id);render(el);
      });
      ligarFormulario(el,async codigo=>{
        const r=await confirmarCodigo(_sb,[d.id],codigo);
        if(r.ok)await render(el);
        return r;
      });
    });
    el.querySelectorAll('.mfa-remover').forEach(b=>b.addEventListener('click',()=>{
      el.innerHTML=htmlRemocao();
      el.querySelector('.mfa-cancelar').addEventListener('click',()=>render(el));
      ligarFormulario(el,async codigo=>{
        const r=await remover(_sb,b.dataset.id,f.ativos.map(x=>x.id),codigo);
        if(r.ok)await render(el);
        return r;
      });
    }));
  }

  return {limparCodigo,traduzir,precisaDoCodigo,fatores,confirmarCodigo,qrSrc,iniciarAtivacao,
    cancelarAtivacao,remover,servidorExige,htmlLista,htmlAtivacao,conferirEntrada,pedirCodigo,fecharCodigo,render};
})();

/* Verificação em duas etapas (Configurações). */
function renderMfa(el){return Mfa.render(el);}
if(typeof module!=='undefined')module.exports=Mfa;
