/* Papéis e grupos da equipe (dentro de Configurações).
   Usa de app.js: esc; de deals.js: funnelApi, dealDialog, _dealErro e _campoInvalido. */

const PAP_NIVEIS={none:'Não pode',mine:'Só os da própria pessoa',team:'Os do grupo dela',all:'Todos da equipe'};
const PAP_ORDEM=['none','mine','team','all'];
let _papEl=null;
let _papDados=null;
let _papCarga=0;
let _papEd=null;
let _papEspera=0;

const _papConta=(n,um,varios)=>`${n} ${n===1?um:varios}`;
const _papTodas=()=>_papDados.catalog.flatMap(g=>g.permissions);

/* ══════ LISTA ══════ */
function loadRolesAndTeams(el){
  _papEl=el;_papEd=null;
  el.innerHTML='<p class="deal-notice" role="status" hidden></p><div class="pap"></div>';
  return _papCarregar();
}

function _papAviso(txt,erro=false){
  const el=_papEl.querySelector('.deal-notice');
  el.textContent=txt;el.classList.toggle('erro',erro);el.hidden=!txt;
}

async function _papCarregar(silencioso=false){
  const carga=++_papCarga,corpo=_papEl.querySelector('.pap');
  if(!silencioso)corpo.innerHTML='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando os papéis…</p>';
  try{
    const dados=await funnelApi('/api/roles');
    if(carga!==_papCarga)return;
    _papDados=dados;_papEd=null;
    corpo.innerHTML=_papLista();
  }catch(e){
    if(carga!==_papCarga||e.message==='not_authenticated')return;
    corpo.innerHTML=e.status===403?'<div class="panel"><div class="muted-box">Só um administrador cria papéis e grupos.</div></div>'
      :_dealErro(e.message,'_papCarregar()');
  }
}

async function _papFeito(txt){await _papCarregar(true);_papAviso(txt);}

const _papNomes=lista=>lista.length?esc(lista.slice(0,4).map(p=>p.name).join(', ')+(lista.length>4?` e mais ${lista.length-4}`:'')):'Ninguém ainda';

function _papLinha(nome,ajuda,pessoas,botoes=''){
  return `<li><div class="pap-info"><strong>${esc(nome)}</strong>${ajuda?`<small>${esc(ajuda)}</small>`:''}<small>${_papNomes(pessoas)}</small></div>
    ${botoes?`<div class="deal-row-act">${botoes}</div>`:''}</li>`;
}

function _papLista(){
  const {roles,teams,members}=_papDados;
  const ativos=members.filter(m=>m.active);
  const botao=(txt,nome,acao,classe='')=>`<button type="button" class="btn-link ${classe}" aria-label="${txt}: ${esc(nome)}" onclick="${acao}">${txt}</button>`;
  return `<section class="pap-sec"><div class="pap-topo"><h2>Papéis</h2><button type="button" class="btn-primary" onclick="papEditar()">Novo papel</button></div>
      <p class="view-note">O papel diz o que a pessoa vê e pode fazer. Para dar um papel a alguém, abra Equipe e use Mudar papel.</p>
      <div class="panel"><ul class="pap-lista">
        ${_papLinha('Administrador','Pode tudo, inclusive cuidar de pessoas, papéis e cobrança. Não dá para mudar.',ativos.filter(m=>m.role==='admin'))}
        ${_papLinha('Vendedor','Sem papel escolhido. Vê os registros da equipe e muda pessoas e negócios que são dele.',ativos.filter(m=>m.role!=='admin'&&!m.role_id))}
        ${roles.map((r,i)=>_papLinha(r.name,_papResumo(r.permissions),members.filter(m=>m.role_id===r.id),
          botao('Editar',r.name,`papEditar(${i})`)+botao('Excluir',r.name,`papExcluir(${i})`,'deal-danger'))).join('')}
      </ul></div></section>
    <section class="pap-sec"><div class="pap-topo"><h2>Grupos</h2><button type="button" class="btn-primary" onclick="papGrupo()">Novo grupo</button></div>
      <p class="view-note">Quem tem um papel com a opção “Os do grupo dela” alcança o que é das pessoas do mesmo grupo. O líder é quem responde pelo grupo; isso não muda o acesso dele.</p>
      <div class="panel">${teams.length?`<ul class="pap-lista">${teams.map((t,i)=>{
        const lideres=t.members.filter(p=>p.leader);
        return _papLinha(t.name,_papConta(t.members.length,'pessoa','pessoas')+(lideres.length?`. Líder: ${lideres.map(p=>p.name).join(', ')}`:'. Sem líder'),t.members,
          botao('Editar',t.name,`papGrupo(${i})`)+botao('Excluir',t.name,`papExcluirGrupo(${i})`,'deal-danger'));}).join('')}</ul>`
        :'<div class="muted-box">Nenhum grupo ainda. Crie um para juntar, por exemplo, as pessoas de uma mesma região.</div>'}</div></section>`;
}

function _papResumo(p){
  const ver={mine:'só os próprios',team:'os do grupo',all:'todos'};
  return `Negócios: ${ver[p['deals.view']]}. Pessoas: ${ver[p['contacts.view']]}. Empresas: ${ver[p['companies.view']]}.`;
}

/* ══════ EDITOR ══════ */
function papEditar(i){
  const papel=i===undefined?null:_papDados.roles[i];
  const padrao=Object.fromEntries(_papTodas().map(p=>[p.key,p.default]));
  _papEd={id:papel?.id||null,permissoes:{...(papel?papel.permissions:padrao)},pessoa:'',padrao};
  _papAviso('');
  const {templates,roles,members}=_papDados;
  const opcoes=(rotulo,lista,tipo)=>lista.length?`<optgroup label="${rotulo}">${lista.map((t,n)=>`<option value="${tipo}:${n}">${esc(t.name)}</option>`).join('')}</optgroup>`:'';
  const pessoas=members.filter(m=>m.active&&m.role!=='admin');
  _papEl.querySelector('.pap').innerHTML=`<form class="pap-form" novalidate onsubmit="papSalvar(event)">
    <div class="pap-campos">
      <h2>${papel?'Editar papel':'Novo papel'}</h2>
      <label class="pap-campo">Nome do papel<input name="name" maxlength="60" required autocomplete="off" value="${esc(papel?.name||'')}" placeholder="Ex.: Pré-vendas"></label>
      ${papel?'':`<label class="pap-campo">Começar de<select name="base" onchange="papBase(this.value)"><option value="">Vendedor (acesso de sempre)</option>
        ${opcoes('Papéis prontos',templates,'pronto')}${opcoes('Papéis da equipe',roles,'papel')}</select><small id="pap-base-ajuda"></small></label>`}
      ${_papDados.catalog.map(g=>`<fieldset class="panel pap-grupo"><legend>${esc(g.name)}</legend>${g.permissions.map(_papCampo).join('')}</fieldset>`).join('')}
      <p class="deal-error" role="alert" hidden></p>
      <div class="deal-actions"><button type="submit" class="btn-primary">${papel?'Salvar':'Criar papel'}</button><button type="button" class="btn-outline" onclick="_papVoltar()">Cancelar</button></div>
    </div>
    <aside class="panel pap-previa" aria-label="Prévia do papel"><h3>Como fica para a pessoa</h3>
      <label class="pap-campo">Testar com<select name="pessoa" onchange="papPessoa(this.value)"><option value="">Ninguém</option>${pessoas.map(m=>`<option value="${esc(m.user_id)}">${esc(m.name)}</option>`).join('')}</select></label>
      <div class="pap-numeros" role="status"></div><div class="pap-texto"></div></aside></form>`;
  _papPintar();
  _papEl.querySelector('[name=name]').focus();
}

function _papCampo(p){
  const id='pap-'+p.key.replace('.','-');
  return `<div class="pap-linha"><div><label for="${id}">${esc(p.label)}</label><small id="${id}-ajuda">${esc(p.help)}</small></div>
    ${p.levels.length?`<select id="${id}" data-chave="${p.key}" aria-describedby="${id}-ajuda" onchange="papMudar(this)">${p.levels.map(n=>`<option value="${n}">${PAP_NIVEIS[n]}</option>`).join('')}</select>`
      :`<input type="checkbox" id="${id}" data-chave="${p.key}" aria-describedby="${id}-ajuda" onchange="papMudar(this)">`}</div>`;
}

function papMudar(campo){
  _papEd.permissoes[campo.dataset.chave]=campo.type==='checkbox'?campo.checked:campo.value;
  _papPintar();
}

function papBase(valor){
  const [tipo,n]=valor.split(':');
  const base=tipo==='pronto'?_papDados.templates[n]:tipo==='papel'?_papDados.roles[n]:null;
  _papEd.permissoes={...(base?base.permissions:_papEd.padrao)};
  document.getElementById('pap-base-ajuda').textContent=base?.help||'';
  const nome=_papEl.querySelector('[name=name]');
  if(tipo==='pronto'&&!nome.value.trim())nome.value=base.name;
  _papPintar();
}

function papPessoa(id){_papEd.pessoa=id;_papContar();}

/* Editar e excluir nunca passam do que a pessoa vê, como no servidor. */
function _papPintar(){
  const p=_papEd.permissoes;
  _papEl.querySelectorAll('[data-chave]').forEach(c=>{
    const chave=c.dataset.chave,[entidade,acao]=chave.split('.');
    if(c.type==='checkbox'){c.checked=!!p[chave];return;}
    if(acao==='edit'||acao==='delete'){
      const teto=PAP_ORDEM.indexOf(p[entidade+'.view']);
      if(PAP_ORDEM.indexOf(p[chave])>teto)p[chave]=PAP_ORDEM[teto];
      [...c.options].forEach(o=>{o.disabled=PAP_ORDEM.indexOf(o.value)>teto;});
    }
    c.value=p[chave];
  });
  _papTexto();
  _papContar();
}

function _papTexto(){
  const pode=[],naoPode=[],nomes={mine:'só os da própria pessoa',team:'os do grupo dela',all:'todos da equipe'};
  for(const item of _papTodas()){
    const v=_papEd.permissoes[item.key];
    if(v===false||v==='none')naoPode.push(item.label);
    else pode.push(item.levels.length?`${item.label}: ${nomes[v]}`:item.label);
  }
  naoPode.push('Mudar pessoas, papéis e cobrança');
  const lista=(titulo,itens)=>itens.length?`<h4>${titulo}</h4><ul>${itens.map(t=>`<li>${esc(t)}</li>`).join('')}</ul>`:'';
  _papEl.querySelector('.pap-texto').innerHTML=lista('Pode',pode)+lista('Não pode',naoPode);
}

function _papContar(){
  clearTimeout(_papEspera);
  const alvo=_papEl.querySelector('.pap-numeros'),ed=_papEd;
  if(!ed.pessoa){alvo.innerHTML='<p class="view-note">Escolha alguém para ver quantos registros essa pessoa alcançaria. Nada é salvo.</p>';return;}
  const pedido=ed.pedido=(ed.pedido||0)+1;
  _papEspera=setTimeout(async()=>{
    const valeu=()=>_papEd===ed&&ed.pedido===pedido&&alvo.isConnected;
    try{
      const r=await funnelApi('/api/roles/preview','POST',{permissions:ed.permissoes,user_id:ed.pessoa});
      if(!valeu())return;
      const usaGrupo=Object.values(ed.permissoes).includes('team');
      alvo.innerHTML=`<table><thead><tr><th scope="col"><span class="sr-only">Registro</span></th><th scope="col">Vê</th><th scope="col">Edita</th><th scope="col">Exclui</th></tr></thead><tbody>
        ${[['companies','Empresas'],['contacts','Pessoas'],['deals','Negócios']].map(([k,t])=>{const c=r.counts[k];
          return `<tr><th scope="row">${t}</th><td>${c.view} de ${c.total}</td><td>${c.edit}</td><td>${c.delete}</td></tr>`;}).join('')}</tbody></table>
        ${usaGrupo&&!r.in_team?'<p class="pap-alerta">Esta pessoa não divide grupo com ninguém: onde está “Os do grupo dela”, só alcança o que é dela.</p>':''}`;
    }catch(e){
      if(!valeu()||e.message==='not_authenticated')return;
      alvo.innerHTML=`<p role="alert">${esc(e.message)} <button type="button" class="btn-link" onclick="_papContar()">Tentar de novo</button></p>`;
    }
  },300);
}

function _papVoltar(){
  _papEd=null;clearTimeout(_papEspera);
  _papEl.querySelector('.pap').innerHTML=_papLista();
  _papEl.querySelector('.pap .btn-primary').focus();
}

async function papSalvar(evento){
  evento.preventDefault();
  const form=evento.target,botao=form.querySelector('[type=submit]'),erro=form.querySelector('.deal-error'),nome=form.elements.name;
  if(botao.disabled)return;
  erro.hidden=true;nome.removeAttribute('aria-invalid');
  const falha=(txt,noNome)=>{erro.textContent=txt;erro.hidden=false;if(noNome){nome.setAttribute('aria-invalid','true');nome.focus();}};
  if(!nome.value.trim()){falha('Dê um nome ao papel.',true);return;}
  const {id}=_papEd;
  botao.disabled=true;
  try{
    await funnelApi('/api/roles'+(id?'/'+id:''),id?'PUT':'POST',{name:nome.value.trim(),permissions:_papEd.permissoes});
    await _papFeito(id?'Papel salvo. Já vale para quem o usa.':'Papel criado. Dê a alguém em Equipe, Mudar papel.');
  }catch(e){
    if(e.message!=='not_authenticated')falha(e.message,e.status===409||e.campo==='name');
  }finally{botao.disabled=false;}
}

function papExcluir(i){
  const r=_papDados.roles[i],usam=_papDados.members.filter(m=>m.role_id===r.id);
  dealDialog({
    titulo:'Excluir este papel?',acao:'Excluir',perigo:true,
    campos:`<p><strong>${esc(r.name)}</strong> ${usam.length?`está com ${_papConta(usam.length,'pessoa','pessoas')}.`:'não está com ninguém da equipe.'}</p>
      <label>Papel que fica no lugar<select name="destino"><option value="">Escolha, se alguém usa</option><option value="seller">Vendedor (sem papel)</option>${_papDados.roles.filter(o=>o.id!==r.id).map(o=>`<option value="${o.id}">${esc(o.name)}</option>`).join('')}</select></label>
      <p>Vale também para convites em aberto com este papel. Vendedor pode ver e fazer mais do que o papel que sai.</p>`,
    enviar:async form=>{
      const destino=form.elements.destino.value;
      if(usam.length&&!destino)throw _campoInvalido('destino','Escolha o papel que fica no lugar.');
      await funnelApi(`/api/roles/${r.id}${destino?'?move_to='+destino:''}`,'DELETE');
      await _papFeito('Papel excluído.');
    },
  });
}

/* ══════ GRUPOS ══════ */
function papGrupo(i){
  const t=i===undefined?null:_papDados.teams[i],atuais=new Map((t?.members||[]).map(p=>[p.user_id,p.leader]));
  const pessoas=_papDados.members.filter(m=>m.active||atuais.has(m.user_id));
  dealDialog({
    titulo:t?'Editar grupo':'Novo grupo',acao:t?'Salvar':'Criar grupo',largo:true,
    campos:`<label>Nome do grupo<input name="name" maxlength="80" required autofocus autocomplete="off" value="${esc(t?.name||'')}" placeholder="Ex.: Região Sul"></label>
      <fieldset class="pap-pessoas"><legend>Pessoas</legend>${pessoas.map(m=>`<div>
        <label class="deal-check"><input type="checkbox" data-pessoa="${esc(m.user_id)}"${atuais.has(m.user_id)?' checked':''} onchange="papNoGrupo(this)"><span>${esc(m.name)}${m.active?'':' (desativado)'}</span></label>
        <label class="deal-check"><input type="checkbox" data-lider${atuais.get(m.user_id)?' checked':''}${atuais.has(m.user_id)?'':' disabled'}><span>Líder<span class="sr-only"> do grupo: ${esc(m.name)}</span></span></label></div>`).join('')}</fieldset>`,
    enviar:async form=>{
      const name=form.elements.name.value.trim();
      if(!name)throw _campoInvalido('name','Dê um nome ao grupo.');
      const members=[...form.querySelectorAll('[data-pessoa]:checked')].map(c=>({user_id:c.dataset.pessoa,leader:c.closest('div').querySelector('[data-lider]').checked}));
      try{await funnelApi('/api/teams'+(t?'/'+t.id:''),t?'PUT':'POST',{name,members});}
      catch(e){if(e.status===409)e.campo='name';throw e;}
      await _papFeito(t?'Grupo salvo.':'Grupo criado.');
    },
  });
}

function papNoGrupo(campo){
  const lider=campo.closest('.pap-pessoas>div').querySelector('[data-lider]');
  lider.disabled=!campo.checked;
  if(!campo.checked)lider.checked=false;
}

function papExcluirGrupo(i){
  const t=_papDados.teams[i];
  dealDialog({
    titulo:'Excluir este grupo?',acao:'Excluir',perigo:true,
    campos:`<p><strong>${esc(t.name)}</strong> deixa de existir. As pessoas continuam na equipe, mas quem só via os registros do grupo passa a ver os próprios.</p>`,
    enviar:async()=>{
      await funnelApi('/api/teams/'+t.id,'DELETE');
      await _papFeito('Grupo excluído.');
    },
  });
}
