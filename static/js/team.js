/* Equipe (dentro de Configurações) e a tela do convite (#convite-CODIGO).
   Usa de app.js: esc, nav, signOut, openAuthModal, _profile e _pendingRoute;
   de deals.js: funnelApi, dealDialog, _dealErro e _campoInvalido; de tags.js: _team. */

const TEAM_ROLES={admin:'Administrador',seller:'Vendedor'};
const TEAM_ROLE_HELP='<p>Administrador muda a equipe, o funil e qualquer registro. Vendedor vê os negócios da equipe e altera os que são dele. Os outros papéis são criados em Papéis e grupos.</p>';
const INVITE_STATUS={pending:['Aguardando',''],expired:['Vencido','alerta'],void:['Precisa reenviar','alerta']};
let _teamEl=null;
let _teamDados=null;
let _teamCarga=0;

const teamApi=(path='',method,body)=>funnelApi('/api/team'+path,method,body);
const _teamPessoa=m=>'/members/'+encodeURIComponent(m.user_id);
const _teamDia=d=>new Date(d).toLocaleDateString('pt-BR');
const _teamNomeDoPapel=p=>p.role_name||TEAM_ROLES[p.role];
const _teamConta=(n,um,varios)=>`${n} ${n===1?um:varios}`;
const _teamEspera=txt=>`<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">${txt}</p>`;

/* ══════ EQUIPE ══════ */
function renderTeamAdmin(elemento){
  _teamEl=elemento;
  elemento.innerHTML='<p class="deal-notice" role="status" hidden></p><div class="team-saida"></div><div class="team-admin"></div>';
  return loadTeam();
}

function _teamAviso(txt,erro=false){
  const el=_teamEl.querySelector('.deal-notice');
  el.textContent=txt;el.classList.toggle('erro',erro);el.hidden=!txt;
}

async function loadTeam(silencioso=false){
  const carga=++_teamCarga,corpo=_teamEl.querySelector('.team-admin');
  if(!silencioso)corpo.innerHTML=_teamEspera('Carregando a equipe…');
  try{
    const dados=await teamApi();
    if(carga!==_teamCarga)return;
    _teamDados=dados;
    // As listas de responsável das outras telas voltam a ser buscadas.
    if(typeof _team!=='undefined')_team=null;
    corpo.innerHTML=_teamHtml();
  }catch(e){
    if(carga!==_teamCarga||e.message==='not_authenticated')return;
    corpo.innerHTML=_dealErro(e.message,'loadTeam()');
  }
}

function _teamHtml(){
  const {org,members,invites,can_manage}=_teamDados;
  return `<div class="team-topo"><h2>${esc(org.name)}</h2>${can_manage?`<div class="deal-actions">
      <button type="button" class="btn-outline" onclick="openOrgRename()">Renomear</button>
      <button type="button" class="btn-primary" onclick="openInviteForm()">Convidar pessoa</button></div>`:''}</div>
    ${can_manage?'':'<p class="view-note">Só um administrador convida pessoas e muda papéis.</p>'}
    <section class="team-sec"><h3>${_teamConta(members.length,'pessoa','pessoas')}</h3>
      <div class="panel"><ul class="team-list">${members.map(_teamLinha).join('')}</ul></div></section>
    ${can_manage?`<section class="team-sec"><h3>Convites em aberto</h3>
      <div class="panel">${invites.length?`<ul class="team-list">${invites.map(_teamConvite).join('')}</ul>`
        :'<div class="muted-box">Nenhum convite esperando resposta.</div>'}</div></section>`:''}`;
}

function _teamLinha(m,i){
  const eu=m.user_id===_teamDados.me,nome=esc(m.name);
  const botao=(txt,acao,classe='')=>`<button type="button" class="btn-link ${classe}" aria-label="${txt}: ${nome}" onclick="${acao}(${i})">${txt}</button>`;
  return `<li><div class="team-quem"><strong>${nome}${eu?' (você)':''}</strong>${m.email?`<small>${esc(m.email)}</small>`:''}${m.teams.length?`<small>${m.teams.length===1?'Grupo':'Grupos'}: ${esc(m.teams.map(t=>t.name+(t.leader?' (líder)':'')).join(', '))}</small>`:''}</div>
    <div class="team-selos"><span class="deal-flag">${esc(_teamNomeDoPapel(m))}</span><span class="deal-flag ${m.active?'ok':'atraso'}">${m.active?'Ativo':'Desativado'}</span></div>
    ${_teamDados.can_manage?`<div class="deal-row-act">${botao('Mudar papel','openRoleChange')}${botao('Passar carteira','openTransfer')}${
      eu?'':m.active?botao('Desativar','openDeactivate','deal-danger'):botao('Reativar','openReactivate')}</div>`:''}</li>`;
}

function _teamConvite(c,i){
  const [txt,classe]=INVITE_STATUS[c.status],email=esc(c.email);
  return `<li><div class="team-quem"><strong>${email}</strong><small>${esc(_teamNomeDoPapel(c))}${c.team_name?`, grupo ${esc(c.team_name)}`:''}, convite de ${esc(c.invited_by)}. ${
      c.status==='expired'?'Venceu':'Vale até'} ${_teamDia(c.expires_at)}.</small></div>
    <div class="team-selos"><span class="deal-flag ${classe}">${txt}</span></div>
    <div class="deal-row-act"><button type="button" class="btn-link" aria-label="Reenviar: ${email}" onclick="resendInvite(${i},this)">Reenviar</button>
      <button type="button" class="btn-link deal-danger" aria-label="Retirar convite: ${email}" onclick="openInviteCancel(${i})">Retirar</button></div></li>`;
}

/* A janela já fechou ou não mudou nada: a lista volta a mostrar o que o servidor tem. */
async function _teamFeito(txt){
  await loadTeam(true);
  _teamAviso(txt);
}

function openOrgRename(){
  dealDialog({
    titulo:'Renomear a organização',acao:'Salvar',
    campos:`<label>Nome<input name="name" maxlength="120" required autofocus autocomplete="organization" value="${esc(_teamDados.org.name)}"></label>`,
    enviar:async form=>{
      const name=form.elements.name.value.trim();
      if(!name)throw _campoInvalido('name','Informe o nome.');
      await teamApi('/org','PATCH',{name});
      await _teamFeito('Nome salvo.');
    },
  });
}

/* ══════ CONVITES ══════ */
/* Papel criado pela equipe vai como o número dele; os dois do sistema, pelo nome. */
const _teamPapel=(atual,papel)=>`<label>Papel<select name="role">${Object.entries(TEAM_ROLES).map(([v,t])=>
  `<option value="${v}"${v===atual&&!papel?' selected':''}>${t}</option>`).join('')}${_teamDados.roles.map(r=>
  `<option value="${r.id}"${r.id===papel?' selected':''}>${esc(r.name)}</option>`).join('')}</select></label>${TEAM_ROLE_HELP}`;
const _teamPapelLido=v=>TEAM_ROLES[v]?{role:v,role_id:null}:{role:'seller',role_id:Number(v)};

function openInviteForm(){
  dealDialog({
    titulo:'Convidar pessoa',acao:'Convidar',
    campos:`<label>E-mail<input name="email" type="email" maxlength="254" required autofocus autocomplete="off" placeholder="nome@empresa.com.br"></label>
      ${_teamPapel('seller')}
      ${_teamDados.teams.length?`<label>Grupo<select name="team"><option value="">Nenhum</option>${_teamDados.teams.map(t=>`<option value="${t.id}">${esc(t.name)}</option>`).join('')}</select></label>`:''}
      <p>A pessoa precisa entrar com este mesmo e-mail. O convite vale por 7 dias.</p>`,
    enviar:async form=>{
      const {email,role,team}=form.elements;
      if(!email.value.trim())throw _campoInvalido('email','Informe o e-mail.');
      let feito;
      try{feito=await teamApi('/invites','POST',{email:email.value.trim(),..._teamPapelLido(role.value),team_id:Number(team?.value)||null});}
      catch(e){if(e.status===409)e.campo='email';throw e;}
      await _teamEnviado(feito);
    },
  });
}

async function resendInvite(i,botao){
  botao.disabled=true;
  try{await _teamEnviado(await teamApi(`/invites/${_teamDados.invites[i].id}/resend`,'POST'),true);}
  catch(e){
    if(e.message==='not_authenticated')return;
    if(e.status===404)await loadTeam(true);
    _teamAviso(e.message,true);
  }finally{botao.disabled=false;}
}

/* Diz o que aconteceu de verdade com o e-mail; sem envio, mostra o link uma única vez. */
async function _teamEnviado({invite,email_sent,link},reenvio=false){
  const saida=_teamEl.querySelector('.team-saida');
  saida.innerHTML='';
  const antigo=reenvio?' O link anterior deixou de valer.':'';
  if(email_sent){await _teamFeito(`E-mail enviado para ${invite.email}.${antigo} Se não chegar, peça para olhar o spam ou reenvie.`);return;}
  await _teamFeito('');
  saida.innerHTML=`<div class="panel team-link" role="group" aria-labelledby="team-link-txt">
    <p id="team-link-txt"><strong>O e-mail não foi enviado.</strong> Copie o link e mande você mesmo para ${esc(invite.email)}. Ele só aparece agora e vale até ${_teamDia(invite.expires_at)}.${antigo}</p>
    <div><input readonly aria-label="Link do convite" value="${esc(link)}" onfocus="this.select()">
      <button type="button" class="btn-primary" onclick="copyInviteLink(this)">Copiar link</button>
      <button type="button" class="btn-outline" onclick="this.closest('.team-link').remove()">Fechar</button></div></div>`;
  // Depois que a janela fecha e devolve o foco ao botão que a abriu.
  setTimeout(()=>saida.querySelector('input')?.focus());
}

async function copyInviteLink(botao){
  const campo=botao.parentElement.querySelector('input');
  try{await navigator.clipboard.writeText(campo.value);botao.textContent='Copiado';}
  catch(e){campo.focus();_teamAviso('Não foi possível copiar. O link está selecionado: use Ctrl+C.',true);}
}

function openInviteCancel(i){
  const c=_teamDados.invites[i];
  dealDialog({
    titulo:'Retirar este convite?',acao:'Retirar',perigo:true,
    campos:`<p>O link enviado para ${esc(c.email)} deixa de valer.</p>`,
    enviar:async()=>{
      await teamApi('/invites/'+c.id,'DELETE');
      _teamEl.querySelector('.team-saida').innerHTML='';
      await _teamFeito('Convite retirado.');
    },
  });
}

/* ══════ PAPEL E ACESSO ══════ */
function openRoleChange(i){
  const m=_teamDados.members[i],eu=m.user_id===_teamDados.me;
  dealDialog({
    titulo:'Mudar papel',acao:'Salvar',
    campos:`<p>${esc(m.name)}</p>${_teamPapel(m.role,m.role_id)}${eu?'<p>Se você deixar de ser administrador, só outro administrador pode desfazer.</p>':''}`,
    enviar:async form=>{
      await teamApi(_teamPessoa(m),'PATCH',_teamPapelLido(form.elements.role.value));
      await _teamFeito('Papel salvo.');
    },
  });
}

function openReactivate(i){
  const m=_teamDados.members[i];
  dealDialog({
    titulo:'Reativar acesso?',acao:'Reativar',
    campos:`<p>${esc(m.name)} volta a entrar na equipe como ${esc(m.role_name||TEAM_ROLES[m.role].toLowerCase())}.</p>`,
    enviar:async()=>{
      await teamApi(_teamPessoa(m)+'/reactivate','POST');
      await _teamFeito('Acesso reativado.');
    },
  });
}

/* Conta no servidor antes de abrir: a pessoa decide sabendo quanto vai mudar de mãos. */
async function _teamCarteira(m){
  try{return await teamApi(_teamPessoa(m)+'/portfolio');}
  catch(e){if(e.message!=='not_authenticated')_teamAviso(e.message,true);return null;}
}

function _teamDestino(m,c,vazio){
  const outros=_teamDados.members.filter(p=>p.active&&p.user_id!==m.user_id);
  const total=c.open_deals+c.closed_deals+c.companies+c.contacts;
  if(!total)return '<p>Não há negócios, empresas nem contatos com esta pessoa.</p>';
  return `<p>Com esta pessoa: ${_teamConta(c.open_deals,'negócio aberto','negócios abertos')}, ${
      _teamConta(c.closed_deals,'encerrado','encerrados')}, ${_teamConta(c.companies,'empresa','empresas')} e ${_teamConta(c.contacts,'contato','contatos')}.</p>
    ${outros.length?`<label>Passar para<select name="para"><option value="">${vazio}</option>${outros.map(p=>
      `<option value="${esc(p.user_id)}">${esc(p.name)}${p.user_id===_teamDados.me?' (você)':''}</option>`).join('')}</select></label>
    ${c.closed_deals?`<label class="deal-check"><input type="checkbox" name="encerrados">Passar também os negócios encerrados</label>`:''}
    <p>As tarefas abertas dos negócios vão junto. A mudança fica no histórico de cada negócio.</p>`
      :'<p>Não há outra pessoa ativa para receber.</p>'}`;
}

const _teamResultado=r=>`Transferidos: ${_teamConta(r.deals,'negócio','negócios')}, ${_teamConta(r.companies,'empresa','empresas')}, ${_teamConta(r.contacts,'contato','contatos')} e ${_teamConta(r.tasks,'tarefa','tarefas')}.`;

async function openTransfer(i){
  const m=_teamDados.members[i],c=await _teamCarteira(m);
  if(!c)return;
  if(!(c.open_deals+c.closed_deals+c.companies+c.contacts)){_teamAviso(`${m.name} não tem negócios, empresas nem contatos para passar.`);return;}
  dealDialog({
    titulo:'Passar carteira',acao:'Passar',
    campos:`<p><strong>${esc(m.name)}</strong></p>${_teamDestino(m,c,'Escolha')}`,
    enviar:async form=>{
      const {para,encerrados}=form.elements;
      if(!para)throw new Error('Convide ou reative alguém antes.');
      if(!para.value)throw _campoInvalido('para','Escolha quem recebe.');
      const r=await teamApi(_teamPessoa(m)+'/transfer','POST',{to_user_id:para.value,include_closed:!!encerrados?.checked});
      await _teamFeito(_teamResultado(r));
    },
  });
}

async function openDeactivate(i){
  const m=_teamDados.members[i],c=await _teamCarteira(m);
  if(!c)return;
  dealDialog({
    titulo:'Desativar acesso?',acao:'Desativar',perigo:true,
    campos:`<p><strong>${esc(m.name)}</strong> perde o acesso aos negócios e contatos da equipe. O histórico continua com o nome dela. Dá para reativar depois.</p>
      ${_teamDestino(m,c,'Deixar com esta pessoa por enquanto')}`,
    enviar:async form=>{
      const {para,encerrados}=form.elements;
      const r=await teamApi(_teamPessoa(m)+'/deactivate','POST',{transfer_to:para?.value||null,include_closed:!!encerrados?.checked});
      await _teamFeito('Acesso desativado.'+(r.transferred?' '+_teamResultado(r.transferred):''));
    },
  });
}

/* ══════ TELA DO CONVITE ══════ */
/* O login com provedor recarrega a página; o código espera nesta aba até a volta. */
const INVITE_KEY='le_convite';
let _inviteCarga=0;
function _guardarConvite(codigo){
  try{codigo?sessionStorage.setItem(INVITE_KEY,codigo):sessionStorage.removeItem(INVITE_KEY);}catch(e){}
}

/* Chamada depois do login: devolve o endereço do convite que ficou esperando. */
function resumeInvite(){
  let codigo=null;
  try{codigo=sessionStorage.getItem(INVITE_KEY);}catch(e){}
  _guardarConvite(null);
  if(codigo&&!location.hash.slice(1))history.replaceState(null,'','#convite-'+codigo);
}

const _inviteCartao=(titulo,html)=>{
  document.getElementById('convite-body').innerHTML=`<div class="panel invite-card"><h2 tabindex="-1">${titulo}</h2>${html}</div>`;
};
const _inviteSair='<button type="button" class="btn-outline" onclick="leaveInvite()">Ir para o início</button>';

async function openInvite(codigo){
  const carga=++_inviteCarga;
  if(!_profile){
    _guardarConvite(codigo);
    _pendingRoute='convite-'+codigo;
    // Sem o código no endereço, voltar a ele depois do login dispara a rota.
    history.replaceState(null,'',location.pathname);
    _inviteCartao('Você recebeu um convite','<p>Entre com o e-mail que recebeu o convite para ver de quem é e aceitar.</p><div class="deal-actions"><button type="button" class="btn-primary" onclick="openAuthModal()">Entrar</button></div>');
    openAuthModal();
    return;
  }
  _guardarConvite(null);
  document.getElementById('convite-body').innerHTML=_teamEspera('Carregando o convite…');
  try{
    const c=await teamApi('/invite/preview','POST',{code:codigo});
    if(carga===_inviteCarga)_inviteMostrar(c,codigo);
  }catch(e){
    if(carga!==_inviteCarga||e.message==='not_authenticated')return;
    const outraConta=e.status===403;
    _inviteCartao('Não foi possível abrir o convite',`<p role="alert">${esc(e.message)}</p>${outraConta?`<p>Você entrou como <strong>${esc(_profile.email||'')}</strong>.</p>`:''}
      <div class="deal-actions">${outraConta?'<button type="button" class="btn-primary" data-trocar>Entrar com outra conta</button>'
        :e.status?'':'<button type="button" class="btn-primary" data-repetir>Tentar de novo</button>'}${_inviteSair}</div>`);
    const corpo=document.getElementById('convite-body');
    corpo.querySelector('[data-trocar]')?.addEventListener('click',()=>_inviteTrocarConta(codigo));
    corpo.querySelector('[data-repetir]')?.addEventListener('click',()=>openInvite(codigo));
  }
}

function _inviteMostrar(c,codigo){
  const autor=esc(c.invited_by)+(c.invited_by_email&&c.invited_by_email!==c.invited_by?` (${esc(c.invited_by_email)})`:'');
  _inviteCartao(`Convite para ${esc(c.org)}`,`
    <p><strong>${autor}</strong> convidou você para a equipe <strong>${esc(c.org)}</strong> como <strong>${esc(c.role_name||TEAM_ROLES[c.role].toLowerCase())}</strong>${c.team_name?`, no grupo <strong>${esc(c.team_name)}</strong>`:''}.</p>
    ${c.blocked?`<p role="alert">${esc(c.blocked)}</p><div class="deal-actions">${_inviteSair}</div>`
      :`${c.leaving?`<p>Você sai de “${esc(c.leaving)}”, que não tem negócios, contatos, produtos nem orçamentos. O que você ajustou lá, como funil e etiquetas, não vem junto.</p>`:''}
        ${c.companies_notice?`<p><strong>${esc(c.companies_notice)}</strong></p>`:''}
        <p>Se você não conhece esta pessoa ou a empresa, não aceite.</p>
        <p class="deal-error" role="alert" hidden></p>
        <div class="deal-actions"><button type="button" class="btn-primary" data-aceitar data-compartilha="${c.companies_notice?1:''}">${c.companies_notice?'Entrar e compartilhar as empresas':'Entrar na equipe'}</button>${_inviteSair}</div>`}`);
  const corpo=document.getElementById('convite-body');
  corpo.querySelector('h2').focus();
  corpo.querySelector('[data-aceitar]')?.addEventListener('click',e=>_inviteAceitar(e.currentTarget,codigo));
}

async function _inviteAceitar(botao,codigo){
  const erro=document.querySelector('#convite-body .deal-error'),rotulo=botao.textContent;
  erro.hidden=true;botao.disabled=true;botao.textContent='Entrando…';
  try{
    await teamApi('/invite/accept','POST',{code:codigo,share_companies:!!botao.dataset.compartilha});
    // Recarrega tudo: as telas abertas ainda guardam dados da organização anterior.
    history.replaceState(null,'',location.pathname+'#inicio');
    location.reload();
  }catch(e){
    botao.disabled=false;botao.textContent=rotulo;
    if(e.message==='not_authenticated')return;
    erro.textContent=e.message;erro.hidden=false;
  }
}

function leaveInvite(){_guardarConvite(null);history.replaceState(null,'',location.pathname);nav('inicio');}

async function _inviteTrocarConta(codigo){
  await signOut();
  location.hash='convite-'+codigo;
}
