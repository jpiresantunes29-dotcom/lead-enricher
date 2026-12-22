/* Contatos: lista (#contatos) e ficha (#contato-ID).
   Usa de deals.js: funnelApi, dealDialog, dealNotice, dealFail e openDealForm;
   de tags.js: etiquetas, responsável e a confirmação das ações em lote. */

const CONTACT_BASIS={legitimate_interest:'Interesse comercial legítimo',consent:'A pessoa autorizou'};
const CONTACT_NOFILTER={q:'',opted_out:'',company:'',has_email:'',has_phone:'',legal_basis:'',source:'',tag:'',owner:'',adv:null,sort:'name',page:1};
const CONTACT_FIELDS={name:'Nome',email:'E-mail',phone:'Telefone',cpf:'CPF',job_title:'Cargo',company:'Empresa (nome ou site)',source:'Origem'};
let _contactFilter={...CONTACT_NOFILTER};
let _contactList=null;
let _contactCompanies=null;
let _contactMore=false;
const _contactSel=new Set();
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
function contactParams(){
  const f=_contactFilter,p=new URLSearchParams({sort:f.sort});
  for(const k of ['q','opted_out','has_email','has_phone','legal_basis','source'])if(f[k])p.set(k,f[k]);
  if(f.tag)p.set('tag_id',f.tag);
  if(f.owner)p.set('owner_id',f.owner);
  filterQuery(p,f.adv?.definition,f.adv?.saved);
  if(f.company==='none')p.set('no_company','true');
  else if(f.company)p.set('lead_id',f.company);
  return p;
}
const contactActive=()=>Object.keys(CONTACT_NOFILTER).filter(k=>k!=='page'&&k!=='sort'&&_contactFilter[k]).length;

async function loadContacts(silencioso=false){
  const carga=++_contactsCarga,body=document.getElementById('contatos-body');
  _contact=null;
  _contactSel.clear();
  if(!silencioso){dealNotice('');body.innerHTML=_contactSkeleton;}
  const p=contactParams();
  p.set('page',_contactFilter.page);
  try{
    const [dados]=await Promise.all([contactApi('?'+p),loadChoices(silencioso)]);
    if(carga!==_contactsCarga)return;
    if(!dados.contacts.length&&_contactFilter.page>1){_contactFilter.page=1;loadContacts(silencioso);return;}
    _contactList=dados;
    renderContacts();
    loadContactCompanies();
  }catch(e){
    if(carga!==_contactsCarga||e.message==='not_authenticated')return;
    body.innerHTML=_dealErro(e.message,'loadContacts()');
  }
}

async function loadContactCompanies(){
  try{
    const resp=await authFetch('/api/leads?per_page=100');
    if(!resp.ok)return;
    _contactCompanies=(await resp.json()).map(l=>({id:String(l.id),name:l.company_name||l.domain}));
  }catch(_){return;/* o filtro continua com "todas" e "sem empresa" */}
  const sel=document.querySelector('#contatos-body select[name=company]');
  if(sel)sel.innerHTML=contactCompanyOptions();
}

function contactCompanyOptions(){
  const atual=_contactFilter.company,lista=[{id:'',name:'Todas'},{id:'none',name:'Sem empresa'},...(_contactCompanies||[])];
  if(atual&&!lista.some(e=>e.id===atual))lista.push({id:atual,name:'Empresa escolhida'});
  return lista.map(e=>`<option value="${esc(e.id)}" ${e.id===atual?'selected':''}>${esc(e.name)}</option>`).join('');
}

function renderContacts(){
  const {contacts,total,page,per_page}=_contactList;
  const f=_contactFilter,ativos=contactActive(),paginas=Math.ceil(total/per_page),n=_contactSel.size;
  const sel=(nome,rotulo,opcoes)=>`<label>${rotulo}<select name="${nome}">${opcoes.map(([v,t])=>
    `<option value="${v}" ${f[nome]===v?'selected':''}>${t}</option>`).join('')}</select></label>`;
  const temOuNao=[['','Tanto faz'],['true','Com'],['false','Sem']];
  const vazio=ativos
    ?'<div class="panel"><div class="muted-box">Ninguém encontrado com esses filtros. <button type="button" class="empty-cta" onclick="clearContactFilter()">Limpar filtros</button></div></div>'
    :`<div class="panel"><div class="muted-box">Cadastre as pessoas com quem você negocia e ligue cada uma a uma empresa.
      <div class="contact-empty"><button type="button" class="empty-cta" onclick="openContactForm()">Cadastrar pessoa</button>
      <button type="button" class="btn-outline" onclick="openContactImport()">Importar planilha</button></div></div></div>`;
  const lote=n?`<div class="deal-bar deal-bulk" role="group" aria-label="Ações nas pessoas marcadas"><strong>${n} selecionada${n>1?'s':''}</strong>
      <button type="button" class="btn-outline" onclick="openContactBulk('set_company')">Ligar a uma empresa</button>
      <button type="button" class="btn-outline" onclick="openContactBulk('clear_company')">Tirar da empresa</button>
      <button type="button" class="btn-outline" onclick="openContactBulk('set_source')">Mudar origem</button>
      <button type="button" class="btn-outline" onclick="openContactBulk('set_owner')">Trocar responsável</button>
      <button type="button" class="btn-outline" onclick="openContactBulk('add_tags')">Adicionar etiquetas</button>
      <button type="button" class="btn-outline" onclick="openContactBulk('remove_tags')">Tirar etiquetas</button>
      <button type="button" class="btn-outline" onclick="openContactBulk('opt_out')">Não quer contato</button>
      <button type="button" class="btn-outline deal-danger" onclick="openContactBulk('delete')">Excluir</button></div>`:'';
  document.getElementById('contatos-body').innerHTML=`
    <form class="contact-filters" role="search" onsubmit="event.preventDefault();applyContactFilter(this)">
      <div class="deal-bar">
        <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Nome, e-mail, cargo, telefone ou CPF"></label>
        ${sel('opted_out','Situação',[['','Todas'],['false','Pode contatar'],['true','Não quer contato']])}
        ${sel('sort','Ordenar por',[['name','Nome'],['recent','Mais recentes']])}
        <button type="submit" class="btn-outline">Buscar</button>
      </div>
      <details class="contact-more" ${_contactMore?'open':''} ontoggle="_contactMore=this.open"><summary>Mais filtros</summary>
        <div class="deal-bar">
          <label>Empresa<select name="company">${contactCompanyOptions()}</select></label>
          <label>Responsável<select name="owner">${ownerFilterOptions(f.owner)}</select></label>
          <label>Etiqueta<select name="tag">${tagFilterOptions(f.tag)}</select></label>
          ${sel('has_email','E-mail',temOuNao)}
          ${sel('has_phone','Telefone',temOuNao)}
          ${sel('legal_basis','Motivo do contato',[['','Todos'],...Object.entries(CONTACT_BASIS)])}
          <label>Origem<input name="source" maxlength="60" value="${esc(f.source)}" placeholder="Ex.: feira"></label>
          <button type="submit" class="btn-outline">Aplicar</button>
        </div>
      </details>
    </form>
    ${filterBar({adv:f.adv,entity:'contact',warnings:_contactList.filter_warnings,abrir:'openContactAdvanced()',tirar:'setContactAdvanced(null)'})}
    <div class="deal-bar contact-tools">
      <span role="status">${ativos?`${ativos} filtro${ativos>1?'s':''} ativo${ativos>1?'s':''}`:''}</span>
      ${ativos?'<button type="button" class="btn-link" onclick="clearContactFilter()">Limpar</button>':''}
      <button type="button" class="btn-outline contact-first-tool" onclick="openContactImport()">Importar</button>
      <button type="button" class="btn-outline" ${total?'':'disabled'} onclick="openContactExport()">Exportar</button>
    </div>
    ${lote}
    ${contacts.length?`<div class="panel tbl-scroll" tabindex="0" role="region" aria-label="Lista de contatos"><table class="lead-tbl contact-tbl">
      <thead><tr><th class="contact-pick"><label><input type="checkbox" aria-label="Selecionar página" ${n===contacts.length?'checked':''} onchange="toggleContact(null,this.checked)"></label></th>
        <th>Nome</th><th>Empresa</th><th>E-mail</th><th>Telefone</th><th>Responsável</th></tr></thead>
      <tbody>${contacts.map(c=>`<tr><td class="contact-pick"><label><input type="checkbox" data-sel="${c.id}" aria-label="Selecionar ${esc(c.name)}" ${_contactSel.has(c.id)?'checked':''} onchange="toggleContact(${c.id},this.checked)"></label></td>
        <td><a class="btn-link" href="#contato-${c.id}">${esc(c.name)}</a>
          ${c.job_title?`<br><small>${esc(c.job_title)}</small>`:''}${c.opted_out_at?'<br><span class="deal-flag alerta">Não quer contato</span>':''}${tagChips(c.tags)}</td>
        <td>${esc(c.lead?.name||'')}</td><td>${esc(c.email||'')}</td><td class="contact-tel">${esc(contactPhone(c.phone))}</td><td>${ownerName(c)}</td></tr>`).join('')}</tbody></table></div>
      <div class="deal-bar contact-pages"><span>${total} ${total===1?'pessoa':'pessoas'}</span>${paginas>1?`
        <button type="button" class="btn-outline" ${page>1?'':'disabled'} onclick="contactPage(${page-1})">Anterior</button>
        <span>Página ${page} de ${paginas}</span>
        <button type="button" class="btn-outline" ${page<paginas?'':'disabled'} onclick="contactPage(${page+1})">Próxima</button>`:''}</div>`:vazio}`;
}

function applyContactFilter(form){
  const novo={...CONTACT_NOFILTER};
  for(const k of Object.keys(novo))if(form.elements[k])novo[k]=form.elements[k].value.trim();
  novo.adv=_contactFilter.adv;
  _contactFilter=novo;
  loadContacts();
}
function setContactAdvanced(definition,saved){
  Object.assign(_contactFilter,{adv:definition?{definition,saved}:null,page:1});
  return loadContacts();
}
const openContactAdvanced=()=>openFilterBuilder({entity:'contact',...(_contactFilter.adv||{}),onApply:setContactAdvanced});
function clearContactFilter(){_contactFilter={...CONTACT_NOFILTER,sort:_contactFilter.sort};loadContacts();}
function contactPage(n){_contactFilter.page=n;loadContacts();window.scrollTo({top:0});}

/* ══════ LOTE ══════ */
function toggleContact(id,marcado){
  const ids=id===null?_contactList.contacts.map(c=>c.id):[id];
  ids.forEach(i=>marcado?_contactSel.add(i):_contactSel.delete(i));
  renderContacts();
  document.querySelector(id===null?'.contact-tbl thead input':`.contact-tbl [data-sel="${id}"]`)?.focus();
}

const CONTACT_BULK={
  set_company:['Ligar a uma empresa','Ligar'],clear_company:['Tirar da empresa','Tirar'],
  set_source:['Mudar origem','Salvar'],opt_out:['Registrar que não quer contato','Registrar'],delete:['Excluir','Excluir'],
  set_owner:['Trocar responsável','Trocar'],add_tags:['Adicionar etiquetas','Adicionar'],remove_tags:['Tirar etiquetas','Tirar'],
};

function openContactBulk(action){
  const ids=[..._contactSel],n=ids.length,[titulo,acao]=CONTACT_BULK[action];
  const alvo=`${n} pessoa${n>1?'s':''}`,marcados=_contactList.contacts.filter(c=>_contactSel.has(c.id));
  const campos={
    set_company:companyField(null),
    set_source:action==='set_source'?catalogField('source',{name:'source',label:'Nova origem',placeholder:'Ex.: indicação, feira, site',foco:true}):'',
    delete:`<p>Os dados de ${alvo} serão apagados. Os negócios continuam, sem a pessoa. Não dá para desfazer.</p>`,
    opt_out:'<p>Os botões de ligar, WhatsApp e e-mail somem da ficha. O cadastro e os negócios continuam.</p>',
    set_owner:ownerField(),add_tags:tagPicks(action,marcados),remove_tags:tagPicks(action,marcados),
  }[action]||`<p>A ação vale para ${alvo}.</p>`;
  dealDialog({
    titulo:`${titulo}: ${alvo}`,acao,campos:campos+bulkConfirmField(n),perigo:action==='delete',
    enviar:async form=>{
      const corpo={ids,action};
      if(action==='set_company'){
        corpo.lead_id=Number(form.elements.lead.value)||null;
        if(!corpo.lead_id)throw _campoInvalido('lead','Escolha a empresa.');
      }
      if(action==='set_source'){
        corpo.source=form.elements.source.value.trim();
        if(!corpo.source)throw _campoInvalido('source','Informe a origem.');
      }
      if(action==='set_owner')corpo.owner_id=readOwner(form);
      if(action.endsWith('_tags'))corpo.tag_ids=readTagPicks(form);
      checkBulkConfirm(form,n);
      const r=await contactApi('/bulk','POST',corpo);
      await loadContacts(true);
      dealNotice(`${r.done} pessoa(s) alterada(s).`+(r.skipped?` ${r.skipped} ficaram como estavam: só o responsável pode mudar.`:''),r.skipped>0);
    },
  });
  if(action==='set_company')loadCompanies();
}

/* ══════ EXPORTAR ══════ */
function openContactExport(){
  const total=_contactList.total;
  dealDialog({
    titulo:'Exportar contatos',acao:'Baixar planilha',
    campos:`<p>${contactActive()?'Vão as pessoas dos filtros atuais':'Vão todas as pessoas'} (${total}).${total>5000?' O arquivo leva as primeiras 5000.':''}</p>
      <label class="deal-check"><input type="checkbox" name="cpf">Incluir CPF</label>
      <p class="contact-warn">CPF é dado pessoal. Só inclua se precisar, e guarde o arquivo com cuidado.</p>`,
    enviar:async form=>{
      const p=contactParams();
      if(form.elements.cpf.checked)p.set('include_cpf','true');
      const resp=await authFetch('/api/contacts/export.csv?'+p);
      if(!resp.ok)throw new Error(resp.status===429?'Muitas ações seguidas. Espere um minuto.':'Não foi possível exportar. Tente de novo.');
      const url=URL.createObjectURL(await resp.blob()),a=document.createElement('a');
      a.href=url;a.download='contatos.csv';
      document.body.append(a);a.click();a.remove();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    },
  });
}

/* ══════ IMPORTAR ══════ */
/* FormData precisa definir o próprio Content-Type, e o authFetch impõe o de JSON. */
async function contactUpload(passo,corpo){
  const token=await getToken();
  if(!token){openAuthModal();throw new Error('not_authenticated');}
  let resp;
  try{
    resp=await fetch('/api/contacts/import/'+passo,{method:'POST',headers:{Authorization:`Bearer ${token}`},body:corpo});
  }catch(_){throw new Error('Sem conexão. Tente de novo.');}
  const j=await resp.json().catch(()=>null);
  if(resp.ok&&j)return j;
  throw new Error(typeof j?.detail==='string'?j.detail
    :resp.status===429?'Muitas ações seguidas. Espere um minuto.'
    :resp.status===413?'Arquivo grande demais. Divida em partes menores.'
    :'Não foi possível importar. Tente de novo.');
}

/* O dialog fecha depois de cada envio, então o passo seguinte abre no próximo ciclo. */
const contactNextStep=passo=>{
  const dlg=document.getElementById('deal-dialog');
  if(dlg.open)setTimeout(passo);
};

function openContactImport(){
  dealDialog({
    titulo:'Importar contatos: arquivo',acao:'Ler arquivo',largo:true,
    campos:`<p>Envie um arquivo .csv ou .xlsx com até 5000 linhas e uma linha de títulos. O arquivo não fica guardado.</p>
      <label>Arquivo<input name="file" type="file" accept=".csv,.xlsx,.xlsm,.tsv,.txt" autofocus></label>`,
    enviar:async form=>{
      const arquivo=form.elements.file.files[0];
      if(!arquivo)throw _campoInvalido('file','Escolha um arquivo.');
      const corpo=new FormData();
      corpo.append('file',arquivo,arquivo.name);
      const previa=await contactUpload('preview',corpo);
      contactNextStep(()=>openContactMapping(arquivo,previa));
    },
  });
}

function openContactMapping(arquivo,previa){
  const {columns,mapping,rows,total,custom_fields}=previa;
  const destinos=[...Object.entries(CONTACT_FIELDS),...custom_fields.map(f=>[`custom.${f.id}`,esc(f.label)])];
  const campo=([chave,rotulo])=>`<label>${rotulo}<select name="${chave}"><option value="">${chave==='name'?'Escolha a coluna':'Não importar'}</option>${
    columns.map((c,i)=>`<option value="${i}" ${mapping[chave]===i?'selected':''}>${esc(c)}</option>`).join('')}</select></label>`;
  dealDialog({
    titulo:'Importar contatos: conferir colunas',acao:'Importar',largo:true,
    campos:`<p>${total} linha(s) em ${esc(arquivo.name)}. Confira de onde vem cada dado.</p>
      <div class="contact-map">${destinos.map(campo).join('')}</div>
      <div class="contact-preview tbl-scroll" tabindex="0" role="region" aria-label="Primeiras linhas do arquivo"><table class="lead-tbl">
        <thead><tr>${columns.map(c=>`<th>${esc(c)}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(r=>`<tr>${r.map(v=>`<td>${esc(v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
      <div class="contact-map">
        <label>Motivo do contato (LGPD)<select name="legal_basis">${Object.entries(CONTACT_BASIS).map(([k,t])=>`<option value="${k}">${t}</option>`).join('')}</select></label>
        <label>Pessoas repetidas<select name="duplicates"><option value="skip">Pular</option><option value="create">Cadastrar mesmo assim</option></select></label>
      </div>`,
    enviar:async form=>{
      const escolhas={};
      for(const [chave] of destinos)if(form.elements[chave].value!=='')escolhas[chave]=Number(form.elements[chave].value);
      if(!('name' in escolhas))throw _campoInvalido('name','Escolha a coluna do nome.');
      const corpo=new FormData();
      corpo.append('file',arquivo,arquivo.name);
      corpo.append('mapping',JSON.stringify(escolhas));
      corpo.append('legal_basis',form.elements.legal_basis.value);
      corpo.append('duplicates',form.elements.duplicates.value);
      const r=await contactUpload('commit',corpo);
      _contactFilter={...CONTACT_NOFILTER,sort:'recent'};
      loadContacts(true);
      contactNextStep(()=>openContactResult(r));
    },
  });
}

function openContactResult({created,skipped,errors,company_not_found}){
  dealDialog({
    titulo:'Importar contatos: resultado',acao:'Concluir',largo:true,
    campos:`<p><strong>${created}</strong> cadastrada(s), <strong>${skipped}</strong> repetida(s) pulada(s), <strong>${errors.length}</strong> com erro.</p>
      ${company_not_found?`<p>${company_not_found} pessoa(s) ficaram sem empresa, porque a empresa da planilha ainda não está cadastrada.</p>`:''}
      ${errors.length?`<p>Corrija estas linhas e importe de novo. As repetidas serão puladas.</p>
      <ul class="contact-errors" tabindex="0" aria-label="Linhas com erro">${errors.map(e=>`<li><strong>Linha ${Number(e.row)}</strong> ${esc(e.message)}</li>`).join('')}</ul>`:''}`,
    enviar:async()=>{},
  });
  document.querySelector('#deal-dialog [data-cancelar]').hidden=true;
}

/* ══════ FICHA ══════ */
async function loadContact(id,silencioso=false){
  const carga=++_contactsCarga,body=document.getElementById('contatos-body');
  if(!silencioso){dealNotice('');body.innerHTML=_contactSkeleton;}
  try{
    const [dados]=await Promise.all([contactApi('/'+id),loadChoices(silencioso)]);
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

/* Número sem WhatsApp abre um convite por SMS: só celular, e só se ninguém disse que não tem. */
function zapDe(p){
  const n=(p?.phone||'').replace(/\D/g,'');
  return p?.whatsapp!==false&&(n.startsWith('55')?/^55\d{2}9\d{8}$/.test(n):n.length>7)?'https://wa.me/'+n:'';
}
function contactZap(){
  const caixa=document.getElementById('contact-zap');
  if(caixa&&_contact.can_edit&&_contact.whatsapp==null)caixa.hidden=false;
}
async function contactZapResposta(valor){
  const id=_contact.id;
  try{await contactApi('/'+id,'PATCH',{whatsapp:valor});await loadContact(id,true);dealNotice(valor===null?'Resposta apagada.':valor?'WhatsApp confirmado.':'O botão de WhatsApp saiu.');}
  catch(e){if(e.message!=='not_authenticated')dealNotice(e.message,true);}
}

function renderContact(){
  const c=_contact,livre=!c.opted_out_at;
  const linha=(rotulo,valor)=>valor?`<div><dt>${rotulo}</dt><dd>${valor}</dd></div>`:'';
  const canais=!livre?'':[
    c.phone&&`<a class="btn-outline" href="tel:${esc(c.phone)}">Ligar</a>`,
    zapDe(c)&&`<a class="btn-outline" href="${esc(zapDe(c))}" target="_blank" rel="noopener" onclick="contactZap()">WhatsApp</a>`,
    c.email&&`<a class="btn-outline" href="mailto:${encodeURIComponent(c.email)}">E-mail</a>`,
  ].filter(Boolean).join('');
  document.getElementById('contatos-body').innerHTML=`
    <a class="btn-link" href="#contatos">Voltar aos contatos</a>
    <article class="panel deal-detail">
      <header><h2>${esc(c.name)}</h2>${c.job_title?`<p>${esc(c.job_title)}</p>`:''}</header>
      ${livre?'':`<p class="deal-result perdido">Pediu para não receber contato em ${dealWhen(c.opted_out_at)}.</p>`}
      <div class="deal-actions"><button type="button" class="btn-primary" onclick="openDealForm({contact:_contact})">Criar negócio</button>${canais}${livre?'<button type="button" class="btn-outline" onclick="usarModelo({contactId:_contact.id},_contact)">Usar modelo</button>':''}</div>
      ${c.phone&&c.whatsapp===false?`<p class="muted">Este número não tem WhatsApp.${c.can_edit?' <button type="button" class="btn-link" onclick="contactZapResposta(null)">Corrigir</button>':''}</p>`:''}
      <div id="contact-zap" class="deal-actions" role="group" aria-label="Este número tinha WhatsApp?" hidden><span>Tinha WhatsApp?</span>
        <button type="button" class="btn-outline" onclick="contactZapResposta(true)">Sim</button><button type="button" class="btn-outline" onclick="contactZapResposta(false)">Não</button></div>
      ${ownerAndTags('contact')}
      <dl class="contact-data">
        ${linha('Empresa',c.lead&&`<button type="button" class="btn-link" onclick="loadLeadIntoView(${c.lead.id})">${esc(c.lead.name)}</button>`)}
        ${linha('E-mail',esc(c.email||''))}
        ${linha('Telefone',esc(contactPhone(c.phone)))}
        ${linha('CPF',esc(contactCpf(c.cpf)))}
        ${linha('Origem',c.source==='manual'?'Cadastro manual':esc(c.source))}
        ${linha('Motivo do contato (LGPD)',CONTACT_BASIS[c.legal_basis])}
      </dl>
      ${customFieldsView(c.custom_fields)}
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
        ${catalogField('source',{name:'source',label:'De onde veio o contato',placeholder:'Ex.: indicação, feira, site',vazio:'Não informado',value:c&&c.source!=='manual'?c.source:''})}
        <label>Motivo do contato (LGPD)<select name="legal_basis">${Object.entries(CONTACT_BASIS).map(([k,t])=>
          `<option value="${k}" ${c?.legal_basis===k?'selected':''}>${t}</option>`).join('')}</select></label>
      </details>
      ${c?customFieldsHtml(c.custom_fields):customFieldsSlot('contact')}`,
    enviar:async form=>{
      const e=form.elements,dados={};
      for(const campo of ['name','email','phone','job_title','cpf','source','legal_basis'])dados[campo]=e[campo].value.trim();
      if(!dados.name)throw _campoInvalido('name','Informe o nome.');
      dados.source=dados.source||'manual';
      dados.lead_id=Number(e.lead.value)||null;
      dados.custom=readCustomFields(form);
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

/* Caixa "cadastrar novo": troca o campo de escolher existente pelos de criar. */
const newRecord=(grupo,rotulo,substitui,campos)=>`<label class="deal-check"><input type="checkbox" name="${grupo}"
    onchange="toggleNewRecord(this,'${substitui}')">${rotulo}</label>
  <fieldset class="new-record" hidden disabled><legend class="sr-only">${rotulo}</legend>${campos.map(([nome,texto,extra])=>
    `<label>${texto}<input name="${grupo}.${nome}" autocomplete="off" ${extra}></label>`).join('')}</fieldset>`;

function toggleNewRecord(caixa,substitui){
  const novos=caixa.closest('div').querySelector('.new-record'),atual=caixa.form.elements[substitui];
  novos.hidden=novos.disabled=!caixa.checked;
  atual.disabled=caixa.checked;
  atual.closest('label').hidden=caixa.checked;
  if(caixa.checked)novos.querySelector('input').focus();
}

function readNewRecord(form,grupo){
  if(!form.elements[grupo]?.checked)return null;
  const dados={};
  form.querySelectorAll(`[name^="${grupo}."]`).forEach(c=>{dados[c.name.split('.')[1]]=c.value.trim();});
  if(!dados.name)throw _campoInvalido(grupo+'.name','Informe o nome.');
  return dados;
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

/* ══════ MODELO DE MENSAGEM ══════ */
/* Abre o e-mail ou o WhatsApp da própria pessoa com o texto; quem envia é ela. */
function usarModelo(alvo,pessoa){
  messageTemplatePicker({...alvo,aoEscolher:m=>{
    const e=encodeURIComponent;
    if(m.channel==='email'&&pessoa?.email)location.href=`mailto:${e(pessoa.email)}?subject=${e(m.subject)}&body=${e(m.body)}`;
    else if(m.channel==='whatsapp'&&zapDe(pessoa))window.open(`${zapDe(pessoa)}?text=${e(m.body)}`,'_blank','noopener');
    else dealNotice('Esta pessoa não tem esse meio de contato.',true);
  }});
}
