/* Privacidade (LGPD): regras da organização (Configurações) e, na ficha da pessoa, permissão
   por canal, cópia dos dados e anonimização.
   Usa de app.js: esc e authFetch; de deals.js: funnelApi, dealDialog, dealWhen, _dealErro e
   _campoInvalido; de contacts.js: CONTACT_BASIS. */

const PRIV_CANAL={email:'E-mail',whatsapp:'WhatsApp',phone:'Ligação',sms:'SMS'};
const PRIV_STATUS={in:'Autorizou',out:'Não autorizou'};
const PRIV_ORIGEM={manual:'Registro manual',email_link:'Link do e-mail'};
const PRIV_CONTAGEM={deals:'negócio(s) que continuam, sem os dados dela',bookings:'agendamento(s)',form_submissions:'envio(s) de formulário',emails:'e-mail(s)',conversations:'conversa(s) do seu WhatsApp',decision_makers:'registro(s) em quem decide'};
let _privEl=null;
let _privPessoa=null;
let _privCarga=0;
let _privPessoaCarga=0;

const _privEspera=txt=>`<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">${txt}</p>`;
function _privAviso(el,txt,erro=false){
  const p=el.querySelector('.deal-notice');
  if(!p)return;
  p.textContent=txt;p.classList.toggle('erro',erro);p.hidden=!txt;
}

/* ══════ CONFIGURAÇÃO ══════ */
async function loadPrivacySettings(el){
  if(!el)return;
  _privEl=el;
  const carga=++_privCarga;
  el.innerHTML=_privEspera('Carregando a privacidade…');
  try{
    const dados=await funnelApi('/api/privacy/settings');
    if(carga!==_privCarga)return;
    el.innerHTML=_privFormulario(dados);
  }catch(e){
    if(carga!==_privCarga||e.message==='not_authenticated')return;
    el.innerHTML=_dealErro(e.message,'loadPrivacySettings(_privEl)');
  }
}

function _privFormulario(c){
  const trava=c.can_manage?'':' disabled';
  return `<form class="priv-form" novalidate onsubmit="event.preventDefault();savePrivacySettings(this)">
    <p class="deal-notice" role="status" hidden></p>
    ${c.can_manage?'':'<p class="view-note">Só um administrador muda estas regras.</p>'}
    <label>Motivo padrão do contato com pessoas novas<select name="default_legal_basis"${trava}>${Object.entries(CONTACT_BASIS).map(([k,t])=>
      `<option value="${k}"${k===c.default_legal_basis?' selected':''}>${t}</option>`).join('')}</select></label>
    <label>Para que sua empresa usa os dados<textarea name="purpose" rows="4" maxlength="2000"${trava}>${esc(c.purpose)}</textarea></label>
    <div class="contact-map">
      <label>Quem responde pelos dados<input name="officer_name" maxlength="200" autocomplete="off" value="${esc(c.officer_name)}"${trava}></label>
      <label>E-mail dessa pessoa<input name="officer_email" type="email" maxlength="254" autocomplete="off" value="${esc(c.officer_email)}"${trava}></label></div>
    <p class="deal-muted">Estes três dados saem na cópia que você entrega a quem pedir.</p>
    <fieldset class="priv-canais"><legend>Só permitir contato depois do aceite da pessoa</legend>
      ${Object.entries(PRIV_CANAL).map(([k,t])=>`<label class="deal-check"><input type="checkbox" name="exigir_${k}"${c.require_consent[k]?' checked':''}${trava}>${t}</label>`).join('')}
      <p class="deal-muted">Canal marcado fica bloqueado para quem ainda não tem aceite registrado na ficha.</p></fieldset>
    ${c.can_manage?'<div class="deal-actions"><button type="submit" class="btn-primary">Salvar</button></div>':''}</form>`;
}

async function savePrivacySettings(form){
  const e=form.elements,botao=form.querySelector('[type=submit]');
  if(!botao||botao.disabled)return;
  form.querySelectorAll('[aria-invalid]').forEach(c=>c.removeAttribute('aria-invalid'));
  botao.disabled=true;
  try{
    await funnelApi('/api/privacy/settings','PUT',{
      default_legal_basis:e.default_legal_basis.value,purpose:e.purpose.value,
      officer_name:e.officer_name.value,officer_email:e.officer_email.value,
      require_consent:Object.fromEntries(Object.keys(PRIV_CANAL).map(k=>[k,e['exigir_'+k].checked]))});
    _privAviso(form,'Regras salvas.');
  }catch(ex){
    if(ex.message==='not_authenticated')return;
    _privAviso(form,ex.message,true);
    const campo=ex.campo&&e[ex.campo];
    if(campo){campo.setAttribute('aria-invalid','true');campo.focus();}
  }finally{botao.disabled=false;}
}

/* ══════ PERMISSÃO POR CANAL ══════ */
async function renderConsents(el,contactId,silencioso=false){
  if(!el)return;
  const carga=++_privPessoaCarga,id=Number(contactId);
  _privPessoa={el,id,dados:null};
  if(!silencioso)el.innerHTML=_privEspera('Carregando as permissões…');
  try{
    const dados=await funnelApi(`/api/privacy/contacts/${id}/consents`);
    if(carga!==_privPessoaCarga)return;
    _privPessoa.dados=dados;
    el.innerHTML=_privPermissoes(dados);
  }catch(e){
    if(carga!==_privPessoaCarga||e.message==='not_authenticated')return;
    el.innerHTML=_dealErro(e.message,'renderConsents(_privPessoa.el,_privPessoa.id)');
  }
}

function _privPermissoes({channels,can_edit,can_manage}){
  return `<section class="priv-pessoa" aria-label="Permissão de contato"><h3>Permissão de contato</h3>
    <p class="deal-notice" role="status" hidden></p>
    <ul class="priv-lista">${channels.map(c=>{
      const detalhe=c.status?[PRIV_ORIGEM[c.source]||c.source,dealWhen(c.updated_at),c.changed_by&&'por '+c.changed_by].filter(Boolean).join(', '):'';
      const pode=can_edit||c.status!=='out';
      return `<li><div class="priv-info"><strong>${PRIV_CANAL[c.channel]}</strong>
          <span class="tag-chip tag-${c.allowed?'green':'red'}">${c.allowed?'Pode falar':'Não falar'}</span>
          <p>${c.status?PRIV_STATUS[c.status]+'. ':''}${esc(c.reason)}</p>
          ${detalhe?`<p class="deal-muted">${esc(detalhe)}</p>`:''}${c.note?`<p class="deal-muted">${esc(c.note)}</p>`:''}</div>
        ${pode?`<button type="button" class="btn-outline" aria-label="${can_edit?'Alterar':'Registrar recusa de'} ${PRIV_CANAL[c.channel]}" onclick="openConsentForm('${c.channel}')">${can_edit?'Alterar':'Registrar recusa'}</button>`:''}</li>`;
    }).join('')}</ul>
    ${can_manage?`<h3>Pedidos da pessoa (LGPD)</h3><div class="deal-actions">
      <button type="button" class="btn-outline" onclick="exportPersonData(this)">Baixar os dados dela</button>
      <button type="button" class="btn-outline deal-danger" onclick="openAnonymize(this)">Anonimizar</button></div>`:''}</section>`;
}

function openConsentForm(canal){
  const {el,id,dados}=_privPessoa,c=dados.channels.find(x=>x.channel===canal);
  const opcoes=dados.can_edit?[['in','Autorizou'],['out','Não autorizou'],['','Sem registro (segue a regra geral)']]:[['out','Não autorizou']];
  dealDialog({
    titulo:`Permissão de contato: ${PRIV_CANAL[canal]}`,acao:'Salvar',
    campos:`<label>Resposta da pessoa<select name="status" autofocus>${opcoes.map(([v,t])=>`<option value="${v}"${v===(c.status||'')?' selected':''}>${t}</option>`).join('')}</select></label>
      <label>Como ela respondeu (opcional)<input name="source" maxlength="40" autocomplete="off" placeholder="Ex.: ligação, evento, formulário" value="${esc(c.source&&!PRIV_ORIGEM[c.source]?c.source:'')}"></label>
      <label>Observação (opcional)<input name="note" maxlength="300" autocomplete="off" value="${esc(c.note||'')}"></label>`,
    enviar:async form=>{
      const e=form.elements;
      const novo=await funnelApi(`/api/privacy/contacts/${id}/consents`,'PUT',{consents:[{channel:canal,status:e.status.value||null,source:e.source.value.trim()||null,note:e.note.value.trim()||null}]});
      if(_privPessoa.id!==id||!el.isConnected)return;
      // A ficha mostra ou esconde os botões de contato conforme a permissão.
      if(typeof _contact!=='undefined'&&_contact?.id===id){await loadContact(id,true);dealNotice('Permissão salva.');return;}
      _privPessoa.dados=novo;
      el.innerHTML=_privPermissoes(novo);
      _privAviso(el,'Permissão salva.');
    },
  });
}

/* ══════ PEDIDOS DA PESSOA ══════ */
async function exportPersonData(botao){
  const {el,id}=_privPessoa;
  _privAviso(el,'');
  botao.disabled=true;
  try{
    const resp=await authFetch(`/api/privacy/contacts/${id}/export`);
    if(!resp.ok)throw new Error(resp.status===429?'Muitas ações seguidas. Espere um minuto.':'Não foi possível baixar. Tente de novo.');
    const url=URL.createObjectURL(await resp.blob()),a=document.createElement('a');
    a.href=url;a.download=`dados-da-pessoa-${id}.json`;
    document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }catch(e){if(e.message!=='not_authenticated')_privAviso(el,e.message,true);}
  finally{botao.disabled=false;}
}

async function openAnonymize(botao){
  const {el,id}=_privPessoa,url=`/api/privacy/contacts/${id}/anonymize`;
  _privAviso(el,'');
  botao.disabled=true;
  try{
    const {name,already,counts}=await funnelApi(url);
    if(already){_privAviso(el,'Esta pessoa já foi anonimizada.');return;}
    const itens=Object.entries(PRIV_CONTAGEM).filter(([k])=>counts[k]);
    dealDialog({
      titulo:'Anonimizar esta pessoa?',acao:'Anonimizar',perigo:true,largo:true,
      campos:`<p>Nome, e-mail, telefone, CPF, cargo, empresa, etiquetas e campos de <strong>${esc(name)}</strong> serão apagados. Não dá para desfazer.</p>
        ${itens.length?`<p>Também muda em:</p><ul class="contact-errors">${itens.map(([k,t])=>`<li><strong>${Number(counts[k])}</strong> ${t}</li>`).join('')}</ul>`:''}
        <p>O nome, o e-mail e o telefone saem das notas e dos títulos dos negócios dela. Confira à mão as notas das empresas, os arquivos anexados e as conversas de WhatsApp dos colegas.</p>
        <label>Para confirmar, digite ANONIMIZAR<input name="confirm" autocomplete="off" autocapitalize="characters" autofocus></label>`,
      enviar:async form=>{
        if(form.elements.confirm.value.trim().toUpperCase()!=='ANONIMIZAR')throw _campoInvalido('confirm','Digite ANONIMIZAR para confirmar.');
        await funnelApi(url,'POST',{confirm:'ANONIMIZAR'});
        if(typeof _contact!=='undefined'&&_contact?.id===id){await loadContact(id,true);dealNotice('Pessoa anonimizada.');}
        else if(el.isConnected)await renderConsents(el,id,true);
      },
    });
  }catch(e){if(e.message!=='not_authenticated')_privAviso(el,e.message,true);}
  finally{botao.disabled=false;}
}
