/* Contatos: lista (#contatos) e ficha (#contato-ID).
   Usa de deals.js: funnelApi, dealDialog, dealNotice, dealFail e openDealForm. */

const CONTACT_BASIS={legitimate_interest:'Interesse comercial legítimo',consent:'A pessoa autorizou'};
let _contactFilter={q:'',opted_out:'',page:1};
let _contact=null;
let _contactsCarga=0;

const contactApi=(path='',method,body)=>funnelApi('/api/contacts'+path,method,body);

/* +5511988887777 vira (11) 98888-7777; número de fora do Brasil fica como está. */
function contactPhone(e164){
  const m=/^\+55(\d{2})(\d{4,5})(\d{4})$/.exec(e164||'');
  return m?`(${m[1]}) ${m[2]}-${m[3]}`:e164||'';
}
const contactCpf=cpf=>(cpf||'').replace(/^(\d{3})(\d{3})(\d{3})(\d{2})$/,'$1.$2.$3-$4');

const _contactSkeleton='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando contatos…</p>';

/* ══════ LISTA ══════ */
async function loadContacts(silencioso=false){
  const carga=++_contactsCarga,body=document.getElementById('contatos-body');
  _contact=null;
  if(!silencioso){dealNotice('');body.innerHTML=_contactSkeleton;}
  const f=_contactFilter,p=new URLSearchParams({page:f.page});
  if(f.q)p.set('q',f.q);
  if(f.opted_out)p.set('opted_out',f.opted_out);
  try{
    const dados=await contactApi('?'+p);
    if(carga!==_contactsCarga)return;
    if(!dados.contacts.length&&f.page>1){f.page=1;loadContacts(silencioso);return;}
    renderContacts(dados);
  }catch(e){
    if(carga!==_contactsCarga||e.message==='not_authenticated')return;
    body.innerHTML=_dealErro(e.message,'loadContacts()');
  }
}

function renderContacts({contacts,total,page,per_page}){
  const f=_contactFilter,filtrado=f.q||f.opted_out,paginas=Math.ceil(total/per_page);
  const opcao=(v,t)=>`<option value="${v}" ${f.opted_out===v?'selected':''}>${t}</option>`;
  const vazio=filtrado
    ?'<div class="panel"><div class="muted-box">Ninguém encontrado com esses filtros. <button type="button" class="empty-cta" onclick="clearContactFilter()">Limpar filtros</button></div></div>'
    :'<div class="panel"><div class="muted-box">Cadastre as pessoas com quem você negocia e ligue cada uma a uma empresa. <button type="button" class="empty-cta" onclick="openContactForm()">Cadastrar pessoa</button></div></div>';
  document.getElementById('contatos-body').innerHTML=`
    <form class="deal-bar" role="search" onsubmit="event.preventDefault();applyContactFilter(this)">
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Nome, e-mail, cargo, telefone ou CPF"></label>
      <label>Situação<select name="opted_out" onchange="this.form.requestSubmit()">${opcao('','Todas')}${opcao('false','Pode contatar')}${opcao('true','Não quer contato')}</select></label>
      <button type="submit" class="btn-outline">Buscar</button>
      ${filtrado?'<button type="button" class="btn-link" onclick="clearContactFilter()">Limpar</button>':''}
    </form>
    ${contacts.length?`<div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Lista de contatos"><table class="lead-tbl contact-tbl">
      <thead><tr><th>Nome</th><th>Empresa</th><th>E-mail</th><th>Telefone</th></tr></thead>
      <tbody>${contacts.map(c=>`<tr><td><a class="btn-link" href="#contato-${c.id}">${esc(c.name)}</a>
          ${c.job_title?`<br><small>${esc(c.job_title)}</small>`:''}${c.opted_out_at?'<br><span class="deal-flag alerta">Não quer contato</span>':''}</td>
        <td>${esc(c.lead?.name||'')}</td><td>${esc(c.email||'')}</td><td class="contact-tel">${esc(contactPhone(c.phone))}</td></tr>`).join('')}</tbody></table></div>
      <div class="deal-bar contact-pages"><span>${total} ${total===1?'pessoa':'pessoas'}</span>${paginas>1?`
        <button type="button" class="btn-outline" ${page>1?'':'disabled'} onclick="contactPage(${page-1})">Anterior</button>
        <span>Página ${page} de ${paginas}</span>
        <button type="button" class="btn-outline" ${page<paginas?'':'disabled'} onclick="contactPage(${page+1})">Próxima</button>`:''}</div>`:vazio}`;
}

function applyContactFilter(form){
  _contactFilter={q:form.elements.q.value.trim(),opted_out:form.elements.opted_out.value,page:1};
  loadContacts();
}
function clearContactFilter(){_contactFilter={q:'',opted_out:'',page:1};loadContacts();}
function contactPage(n){_contactFilter.page=n;loadContacts();window.scrollTo({top:0});}

/* ══════ FICHA ══════ */
async function loadContact(id,silencioso=false){
  const carga=++_contactsCarga,body=document.getElementById('contatos-body');
  if(!silencioso){dealNotice('');body.innerHTML=_contactSkeleton;}
  try{
    const dados=await contactApi('/'+id);
    if(carga!==_contactsCarga)return;
    _contact=dados;
    renderContact();
  }catch(e){
    if(carga!==_contactsCarga||e.message==='not_authenticated')return;
    body.innerHTML=e.status===404
      ?'<div class="panel"><div class="muted-box">Esta pessoa não está mais no cadastro. <a class="empty-cta" href="#contatos">Ver contatos</a></div></div>'
      :_dealErro(e.message,`loadContact(${Number(id)})`);
  }
}

function renderContact(){
  const c=_contact,livre=!c.opted_out_at;
  const linha=(rotulo,valor)=>valor?`<div><dt>${rotulo}</dt><dd>${valor}</dd></div>`:'';
  const canais=!livre?'':[
    c.phone&&`<a class="btn-outline" href="tel:${esc(c.phone)}">Ligar</a>`,
    c.phone&&`<a class="btn-outline" href="https://wa.me/${esc(c.phone.replace(/\D/g,''))}" target="_blank" rel="noopener">WhatsApp</a>`,
    c.email&&`<a class="btn-outline" href="mailto:${encodeURIComponent(c.email)}">E-mail</a>`,
  ].filter(Boolean).join('');
  document.getElementById('contatos-body').innerHTML=`
    <a class="btn-link" href="#contatos">Voltar aos contatos</a>
    <article class="panel deal-detail">
      <header><h2>${esc(c.name)}</h2>${c.job_title?`<p>${esc(c.job_title)}</p>`:''}</header>
      ${livre?'':`<p class="deal-result perdido">Pediu para não receber contato em ${dealWhen(c.opted_out_at)}.</p>`}
      <div class="deal-actions"><button type="button" class="btn-primary" onclick="openDealForm({contact:_contact})">Criar negócio</button>${canais}</div>
      <dl class="contact-data">
        ${linha('Empresa',c.lead&&`<button type="button" class="btn-link" onclick="loadLeadIntoView(${c.lead.id})">${esc(c.lead.name)}</button>`)}
        ${linha('E-mail',esc(c.email||''))}
        ${linha('Telefone',esc(contactPhone(c.phone)))}
        ${linha('CPF',esc(contactCpf(c.cpf)))}
        ${linha('Origem',c.source==='manual'?'Cadastro manual':esc(c.source))}
        ${linha('Motivo do contato (LGPD)',CONTACT_BASIS[c.legal_basis])}
      </dl>
      <h3>Negócios</h3>
      ${c.deals.length?`<ul class="deal-events">${c.deals.map(n=>`<li><a class="btn-link" href="#negocio-${n.id}">${esc(n.title)}</a>
        <span>${dealMoney(n.value_cents)}, ${{open:'aberto',won:'ganho',lost:'perdido'}[n.status]}</span></li>`).join('')}</ul>`
        :'<p class="deal-muted">Nenhum negócio com esta pessoa.</p>'}
      <div class="deal-actions">
        ${c.can_edit?'<button type="button" class="btn-outline" onclick="openContactForm(_contact)">Editar</button>':''}
        ${livre?'<button type="button" class="btn-outline" onclick="openContactOptOut()">Não quer mais contato</button>'
          :c.can_edit?'<button type="button" class="btn-outline" onclick="contactOptIn()">Voltar a permitir contato</button>':''}
        ${c.can_edit?'<button type="button" class="btn-outline deal-danger" onclick="openContactDelete()">Excluir</button>':''}
      </div>
    </article>`;
}

function openContactOptOut(){
  const {id,name}=_contact;
  dealDialog({
    titulo:'Registrar que não quer contato?',acao:'Registrar',
    campos:`<p>Os botões de ligar, WhatsApp e e-mail somem da ficha de ${esc(name)}. O cadastro e os negócios continuam.</p>`,
    enviar:async()=>{await contactApi(`/${id}/opt-out`,'POST');await loadContact(id,true);dealNotice('Pedido registrado.');},
  });
}

async function contactOptIn(){
  const id=_contact.id;
  try{await contactApi(`/${id}/opt-out`,'DELETE');await loadContact(id,true);dealNotice('Contato permitido de novo.');}
  catch(e){dealFail(e);}
}

function openContactDelete(){
  const {id,name}=_contact;
  dealDialog({
    titulo:'Excluir esta pessoa?',acao:'Excluir',perigo:true,
    campos:`<p>Os dados de ${esc(name)} serão apagados. Os negócios continuam, sem a pessoa. Não dá para desfazer.</p>`,
    enviar:async()=>{await contactApi('/'+id,'DELETE');nav('contatos');},
  });
}

/* ══════ CADASTRO ══════ */
function openContactForm(c=null){
  const v=campo=>esc(c?.[campo]||'');
  dealDialog({
    titulo:c?'Editar pessoa':'Nova pessoa',acao:c?'Salvar':'Cadastrar',
    campos:`<label>Nome<input name="name" maxlength="200" required autofocus autocomplete="off" value="${v('name')}"></label>
      <label>E-mail<input name="email" type="email" maxlength="254" autocomplete="off" value="${v('email')}"></label>
      <label>Telefone com DDD<input name="phone" type="tel" maxlength="40" autocomplete="off" value="${esc(contactPhone(c?.phone))}"></label>
      ${companyField(c?.lead)}
      <details class="contact-more"><summary>Mais dados</summary>
        <label>Cargo<input name="job_title" maxlength="120" value="${v('job_title')}"></label>
        <label>CPF<input name="cpf" inputmode="numeric" maxlength="20" autocomplete="off" value="${esc(contactCpf(c?.cpf))}"></label>
        <label>De onde veio o contato<input name="source" maxlength="60" placeholder="Ex.: indicação, feira, site" value="${c&&c.source!=='manual'?v('source'):''}"></label>
        <label>Motivo do contato (LGPD)<select name="legal_basis">${Object.entries(CONTACT_BASIS).map(([k,t])=>
          `<option value="${k}" ${c?.legal_basis===k?'selected':''}>${t}</option>`).join('')}</select></label>
      </details>`,
    enviar:async form=>{
      const e=form.elements,dados={};
      for(const campo of ['name','email','phone','job_title','cpf','source','legal_basis'])dados[campo]=e[campo].value.trim();
      if(!dados.name)throw _campoInvalido('name','Informe o nome.');
      dados.source=dados.source||'manual';
      dados.lead_id=Number(e.lead.value)||null;
      if(c){
        await contactApi('/'+c.id,'PATCH',dados);
        await loadContact(c.id,true);
        dealNotice('Dados salvos.');
        return;
      }
      const nova=await contactApi('','POST',{...dados,allow_duplicate:!!e.allow?.checked});
      nav('contato-'+nova.id);
    },
  });
  loadCompanies();
}

/* ══════ CAMPOS COMPARTILHADOS COM O NEGÓCIO ══════ */
/* A empresa atual já entra escolhida: salvar antes de a lista carregar não a apaga. */
const companyField=lead=>`<label>Empresa (opcional)<select name="lead"><option value="">Sem empresa</option>${
  lead?`<option value="${lead.id}" selected>${esc(lead.name)}</option>`:''}</select></label>`;

async function loadCompanies(){
  const sel=document.querySelector('#deal-dialog select[name=lead]');
  if(!sel)return;
  try{
    const resp=await authFetch('/api/leads?per_page=100');
    if(!resp.ok)throw new Error();
    const tem=new Set([...sel.options].map(o=>o.value));
    sel.insertAdjacentHTML('beforeend',(await resp.json()).filter(l=>!tem.has(String(l.id))).map(l=>
      `<option value="${l.id}">${esc(l.company_name||l.domain)}</option>`).join(''));
  }catch(_){sel.options[0].textContent='Não foi possível listar as empresas';}
}

const _pessoas=new Map();
const _pessoaRotulo=c=>[c.name,c.email||contactPhone(c.phone)].filter(Boolean).join(' · ');

function personField(c){
  _pessoas.clear();
  if(c)_pessoas.set(_pessoaRotulo(c),c.id);
  return `<label>Pessoa (opcional)<input name="contact" list="deal-people" autocomplete="off" placeholder="Digite para buscar nos contatos"
    value="${c?esc(_pessoaRotulo(c)):''}" oninput="searchPeople(this)"></label><datalist id="deal-people"></datalist>`;
}

let _pessoaEspera;
function searchPeople(campo){
  clearTimeout(_pessoaEspera);
  const q=campo.value.trim();
  if(!q||_pessoas.has(q))return;
  _pessoaEspera=setTimeout(async()=>{
    try{
      const {contacts}=await contactApi('?per_page=20&q='+encodeURIComponent(q));
      if(campo.value.trim()!==q)return;
      contacts.forEach(c=>_pessoas.set(_pessoaRotulo(c),c.id));
      document.getElementById('deal-people').innerHTML=contacts.map(c=>`<option value="${esc(_pessoaRotulo(c))}">`).join('');
    }catch(_){/* a busca é ajuda: sem ela, o envio avisa que falta escolher */}
  },250);
}

function chosenPerson(form){
  const txt=form.elements.contact.value.trim();
  if(!txt)return null;
  if(!_pessoas.has(txt))throw _campoInvalido('contact','Escolha uma pessoa da lista ou deixe o campo vazio.');
  return _pessoas.get(txt);
}
