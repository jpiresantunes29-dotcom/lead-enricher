/* A empresa já é de alguém? Aviso na ficha (crmMatchCard) e conexão do CRM
   (crmConnectPanel). Usa de app.js: authFetch, getToken e esc. */

const CRM_FRASE={
  cliente:['Já é cliente','Pode ser cliente'],
  revenda:['É revenda','Pode ser revenda'],
  em_negociacao:['Já está em negociação','Pode estar em negociação'],
  cadastrado:['Já está cadastrada','Pode já estar cadastrada'],
};
const CRM_COMBINOU={site:'mesmo site',cnpj:'mesmo CNPJ',nome:'nome parecido'};

async function _crmApi(caminho,opcoes={}){
  let resp;
  try{resp=await authFetch('/api/crm-match'+caminho,opcoes);}
  catch(e){
    if(e.message==='not_authenticated')throw e;
    throw new Error('Sem conexão. Tente de novo.');
  }
  return _crmResposta(resp);
}

async function _crmResposta(resp){
  const j=await resp.json().catch(()=>null);
  if(resp.ok&&j)return j;
  if(resp.status===403)throw new Error(typeof j?.detail==='string'?j.detail:'Você não tem permissão.');
  if(resp.status===429)throw new Error('Muitas tentativas. Espere um minuto.');
  if(typeof j?.detail==='string')throw new Error(j.detail);
  throw new Error('Algo deu errado. Tente de novo.');
}

/* ══════ AVISO NA FICHA ══════ */
function _crmLink(r){
  const l=String(r.link||'');
  if(l.startsWith('#'))return ` <a href="${esc(l)}">Abrir negócio</a>`;
  if(l.startsWith('https://'))return ` <a href="${esc(l)}" target="_blank" rel="noopener noreferrer">Abrir no ${esc(r.origem_rotulo)}</a>`;
  return '';
}

function _crmLinha(r){
  return `${esc(r.origem_rotulo)}${r.nome_no_crm?`: ${esc(r.nome_no_crm)}`:''} · ${CRM_COMBINOU[r.combinou]}${_crmLink(r)}`;
}

function _crmTitulo(r){
  const frase=(CRM_FRASE[r.situacao]||CRM_FRASE.cadastrado)[r.confianca==='certeza'?0:1];
  return `<strong>${frase}.</strong>${r.responsavel?` Responsável: <strong>${esc(r.responsavel)}</strong>`:''}`;
}

function _crmHtml(d){
  const p=d.principal;
  let tom='neutro',titulo;
  if(p){
    tom=p.confianca!=='certeza'?'duvida':p.situacao==='cadastrado'?'neutro':'alerta';
    titulo=_crmTitulo(p);
  }else if(d.falhas.length){
    tom='duvida';
    titulo='<strong>Não consegui consultar.</strong> Ainda não dá para saber se a empresa é de alguém.';
  }else titulo=d.crm_conectado?'<strong>Não achamos esta empresa</strong> com outra pessoa da equipe nem no CRM.'
    :'<strong>Nenhum cadastro repetido</strong> na equipe.';
  const falhas=d.falhas.map(f=>`<li>${esc(f.mensagem)}${f.conectado_por?` (conexão de ${esc(f.conectado_por)})`:''}</li>`).join('');
  const quando=d.consultado_em?`CRM consultado em ${new Date(d.consultado_em).toLocaleString('pt-BR',{dateStyle:'short',timeStyle:'short'})}.`
    :(d.crm_conectado?'':'Nenhum CRM conectado. Conecte em Configurações, Integrações.');
  return `<div class="crmm ${tom}">
    <p class="crmm-titulo" role="status">${titulo}</p>
    ${p?`<p class="crmm-det">${_crmLinha(p)}</p>`:''}
    ${d.outros.length?`<details class="crmm-mais"><summary>Ver mais ${d.outros.length}</summary><ul>${d.outros.map(r=>`<li>${_crmTitulo(r)}<br>${_crmLinha(r)}</li>`).join('')}</ul></details>`:''}
    ${falhas?`<ul class="crmm-falhas">${falhas}</ul>`:''}
    <div class="crmm-pe"><span>${quando}</span>
      <button type="button" class="set-btn ghost" data-crm-de-novo>Consultar de novo</button></div>
  </div>`;
}

async function crmMatchCard(el,opcoes={}){
  if(!el)return;
  const id=Number(opcoes.leadId);
  if(!id){el.innerHTML='';return;}
  const vez=el._crmVez=(el._crmVez||0)+1;
  el.innerHTML='<div class="crmm neutro" role="status">Vendo se a empresa já é de alguém…</div>';
  try{
    const dados=await _crmApi(`/leads/${id}`,opcoes.deNovo?{method:'POST'}:{});
    if(vez!==el._crmVez)return;
    el.innerHTML=_crmHtml(dados);
  }catch(e){
    if(vez!==el._crmVez)return;
    if(e.message==='not_authenticated'){el.innerHTML='';return;}
    el.innerHTML=`<div class="crmm duvida"><p class="crmm-titulo" role="alert"><strong>Não consegui consultar.</strong> ${esc(e.message)}</p>
      <div class="crmm-pe"><span></span><button type="button" class="set-btn ghost" data-crm-de-novo>Consultar de novo</button></div></div>`;
  }
  const botao=el.querySelector('[data-crm-de-novo]');
  if(botao)botao.onclick=()=>crmMatchCard(el,{leadId:id,deNovo:true});
}

/* ══════ CONEXÃO DO CRM ══════ */
const CRM_AJUDA={
  hubspot:'No HubSpot, crie um aplicativo privado com permissão de leitura de empresas e de proprietários, e copie o token.',
  pipedrive:'No Pipedrive, abra Preferências pessoais, depois API, e copie o seu token.',
  dynamics:'Peça ajuda a quem administra a Microsoft na sua empresa.',
};

const CRM_PASSOS_DYNAMICS=`<ol class="crmc-passos">
  <li>Em <strong>entra.microsoft.com</strong>, abra Registros de aplicativo e crie um registro novo.</li>
  <li>Na Visão geral dele, copie o ID do aplicativo (cliente) e o ID do diretório (locatário).</li>
  <li>Em Certificados e segredos, crie um segredo e copie o <strong>Valor</strong> (ele só aparece uma vez e tem validade).</li>
  <li>Em <strong>admin.powerplatform.microsoft.com</strong>, abra Gerenciar, Ambientes, o seu ambiente. Ali está o endereço do ambiente.</li>
  <li>No mesmo ambiente, abra Configurações, Usuários e permissões, Usuários de aplicativo. O administrador cria um usuário para o aplicativo com um perfil que <strong>só lê</strong> contas, contatos, oportunidades e leads.</li>
</ol>`;

function _crmCampo(id,rotulo,valor,dica=''){
  return `<div class="set-field"><label for="${id}">${rotulo}</label>
    <input id="${id}" class="set-input" value="${esc(valor)}" placeholder="${esc(dica)}" autocomplete="off" spellcheck="false" maxlength="500"></div>`;
}

function _crmProvedor(p){
  const id=`crmc-${p.id}`,m=p.mapa;
  const campoVazio=p.id==='pipedrive'?'Em branco: etiqueta':'';
  return `<form class="panel panel-pad crmc" data-crm="${p.id}">
    <div class="crmc-topo"><h3>${esc(p.nome)}</h3><span class="crm-conn-state ${p.conectado&&!p.ilegivel?'on':'off'}">${p.ilegivel?'grave a chave de novo':p.conectado?'conectado':'não conectado'}</span></div>
    <p class="set-desc">${CRM_AJUDA[p.id]} Só fazemos leitura.</p>
    ${p.id==='dynamics'?`<details class="set-details"><summary>Onde achar cada dado</summary>${CRM_PASSOS_DYNAMICS}</details>
      ${_crmCampo(id+'-ambiente','Endereço do ambiente',p.conta.ambiente,'https://suaempresa.crm2.dynamics.com')}
      ${_crmCampo(id+'-locatario','ID do locatário',p.conta.locatario)}
      ${_crmCampo(id+'-aplicativo','ID do aplicativo',p.conta.aplicativo)}`:''}
    <div class="set-field"><label for="${id}-chave">${p.id==='dynamics'?'Segredo do aplicativo':'Chave de acesso'}${p.conectado?' (salvo; em branco mantém)':''}</label>
      <input id="${id}-chave" class="set-input" type="password" autocomplete="off" spellcheck="false" maxlength="300"></div>
    <details class="set-details"><summary>Como o seu CRM marca cliente e revenda</summary>
      ${_crmCampo(id+'-cc','Campo que marca cliente',m.campo_cliente,campoVazio)}
      ${_crmCampo(id+'-vc','Valores que significam cliente (separe por vírgula)',m.valores_cliente.join(', '))}
      ${_crmCampo(id+'-cr','Campo que marca revenda',m.campo_revenda,campoVazio)}
      ${_crmCampo(id+'-vr','Valores que significam revenda (separe por vírgula)',m.valores_revenda.join(', '))}
      ${_crmCampo(id+'-cnpj','Campo do CNPJ (opcional)',m.campo_cnpj,'Nome interno do campo')}
    </details>
    <div class="set-actions">
      <button type="submit" class="set-btn primary">Salvar</button>
      <button type="button" class="set-btn ghost" data-testar>Testar chave</button>
      ${p.conectado?'<button type="button" class="set-btn danger" data-sair>Desconectar</button>':''}
    </div>
    <p class="set-feedback" role="status"></p>
  </form>`;
}

function _crmAviso(form,texto,ok){
  const p=form.querySelector('.set-feedback');
  p.textContent=texto;p.className='set-feedback '+(ok?'ok':'err');
}

async function _crmAcao(form,botao,acao){
  botao.disabled=true;
  try{await acao();}
  catch(e){if(e.message!=='not_authenticated')_crmAviso(form,e.message,false);}
  finally{botao.disabled=false;}
}

function _crmLigarProvedor(el,form){
  const prov=form.dataset.crm;
  const valor=sufixo=>form.querySelector(`#crmc-${prov}-${sufixo}`).value.trim();
  const lista=sufixo=>valor(sufixo).split(',').map(v=>v.trim()).filter(Boolean).slice(0,20);
  const dados=()=>prov==='dynamics'
    ?{chave:valor('chave'),ambiente:valor('ambiente'),locatario:valor('locatario'),aplicativo:valor('aplicativo')}
    :{chave:valor('chave')};
  form.onsubmit=ev=>{
    ev.preventDefault();
    _crmAcao(form,form.querySelector('[type=submit]'),async()=>{
      _crmAviso(form,'Conferindo…',true);
      await _crmApi(`/connections/${prov}`,{method:'PUT',body:JSON.stringify({...dados(),mapa:{
        campo_cliente:valor('cc'),valores_cliente:lista('vc'),campo_revenda:valor('cr'),
        valores_revenda:lista('vr'),campo_cnpj:valor('cnpj')}})});
      await crmConnectPanel(el);
      const novo=el.querySelector(`form[data-crm="${prov}"]`);
      if(novo)_crmAviso(novo,'Conexão salva.',true);
    });
  };
  const testar=form.querySelector('[data-testar]');
  testar.onclick=()=>_crmAcao(form,testar,async()=>{
    _crmAviso(form,'Testando…',true);
    await _crmApi(`/connections/${prov}/test`,{method:'POST',body:JSON.stringify(dados())});
    _crmAviso(form,'A chave funciona.',true);
  });
  const sair=form.querySelector('[data-sair]');
  if(sair)sair.onclick=()=>{
    if(!confirm('Desconectar este CRM? A equipe deixa de ver o que ele tem.'))return;
    _crmAcao(form,sair,async()=>{
      await _crmApi(`/connections/${prov}`,{method:'DELETE'});
      await crmConnectPanel(el);
    });
  };
}

function _crmCarteira(lista){
  return `<form class="panel panel-pad crmc" data-carteira>
    <div class="crmc-topo"><h3>Outro CRM: enviar a carteira em planilha</h3></div>
    <p class="set-desc">Arquivo CSV ou XLSX com as colunas Nome, Site, CNPJ, Responsável e Situação. Enviar de novo substitui a sua carteira.</p>
    ${lista.length?`<ul class="crmc-lista">${lista.map(c=>`<li><span>${esc(c.arquivo)} · ${Number(c.linhas)} empresas · ${esc(c.nome||'')}</span>${c.pode_remover?`<button type="button" class="set-btn danger" data-remover="${esc(c.id)}" aria-label="Remover ${esc(c.arquivo)}">Remover</button>`:''}</li>`).join('')}</ul>`
      :'<p class="set-desc">Nenhuma carteira enviada ainda.</p>'}
    <div class="set-field"><label for="crmc-arquivo">Planilha</label>
      <input id="crmc-arquivo" class="set-input" type="file" accept=".csv,.xlsx" required></div>
    <div class="set-field"><label for="crmc-padrao">Quando a linha não disser a situação</label>
      <select id="crmc-padrao" class="set-input">
        <option value="cadastrado">Só cadastrada</option><option value="cliente">É cliente</option><option value="revenda">É revenda</option>
      </select></div>
    <div class="set-actions"><button type="submit" class="set-btn primary">Enviar carteira</button></div>
    <p class="set-feedback" role="status"></p>
  </form>`;
}

function _crmLigarCarteira(el,form){
  form.onsubmit=ev=>{
    ev.preventDefault();
    const arquivo=form.querySelector('#crmc-arquivo').files[0];
    if(!arquivo){_crmAviso(form,'Escolha um arquivo.',false);return;}
    if(arquivo.size>4*1024*1024){_crmAviso(form,'Arquivo muito grande (máximo 4 MB).',false);return;}
    _crmAcao(form,form.querySelector('[type=submit]'),async()=>{
      _crmAviso(form,'Enviando…',true);
      const token=await getToken();
      if(!token){_crmAviso(form,'Entre na sua conta para enviar.',false);return;}
      const corpo=new FormData();
      corpo.append('file',arquivo);
      corpo.append('situacao_padrao',form.querySelector('#crmc-padrao').value);
      let resp;
      try{resp=await fetch('/api/crm-match/portfolio',{method:'POST',body:corpo,headers:{Authorization:`Bearer ${token}`}});}
      catch(_){throw new Error('Sem conexão. Tente de novo.');}
      const j=await _crmResposta(resp);
      await crmConnectPanel(el);
      const novo=el.querySelector('form[data-carteira]');
      if(novo)_crmAviso(novo,`Carteira enviada: ${j.linhas} empresas.`,true);
    });
  };
  form.querySelectorAll('[data-remover]').forEach(b=>{
    b.onclick=()=>{
      if(!confirm('Remover esta carteira? Para voltar, será preciso enviar a planilha de novo.'))return;
      _crmAcao(form,b,async()=>{
        await _crmApi(`/portfolio/${encodeURIComponent(b.dataset.remover)}`,{method:'DELETE'});
        await crmConnectPanel(el);
      });
    };
  });
}

async function crmConnectPanel(el){
  if(!el)return;
  const vez=el._crmVez=(el._crmVez||0)+1;
  if(!el.firstChild)el.innerHTML='<div class="muted-box" role="status">Carregando o seu CRM…</div>';
  let d;
  try{d=await _crmApi('/connections');}
  catch(e){
    if(vez!==el._crmVez)return;
    if(e.message==='not_authenticated'){el.innerHTML='';return;}
    el.innerHTML=`<div class="muted-box" role="alert">${esc(e.message)} <button type="button" class="empty-cta">Tentar de novo</button></div>`;
    el.querySelector('button').onclick=()=>{el.innerHTML='';crmConnectPanel(el);};
    return;
  }
  if(vez!==el._crmVez)return;
  el.innerHTML=`<div class="crmc-painel">
    <p class="set-desc">Saiba se uma empresa já é de alguém. O que a sua chave enxergar (nome, situação e responsável) aparece para a sua equipe.</p>
    ${d.equipe.length?`<p class="set-desc">Também conectados: ${d.equipe.map(x=>`${esc(x.nome||'')} (${esc(x.provedor)})`).join(', ')}.</p>`:''}
    ${d.provedores.map(_crmProvedor).join('')}
    ${_crmCarteira(d.carteiras)}
  </div>`;
  el.querySelectorAll('form[data-crm]').forEach(f=>_crmLigarProvedor(el,f));
  _crmLigarCarteira(el,el.querySelector('form[data-carteira]'));
}
