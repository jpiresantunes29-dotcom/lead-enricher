/* Formulários e caixa de leads (#captacao).
   Usa de app.js: esc; de deals.js: funnelApi, dealDialog, dealNotice, dealFail,
   _campoInvalido e _dealErro; de products.js: _paginas e _prodSkeleton. */

const LF_STATUS={new:'Novos',accepted:'Aceitos',discarded:'Descartados'};
const LF_TIPOS={name:'Nome',email:'E-mail',phone:'Telefone',company:'Empresa',job_title:'Cargo',
  message:'Mensagem',text:'Pergunta de texto',choice:'Pergunta de escolha',yesno:'Pergunta de sim ou não'};
const LF_PERGUNTAS=['text','choice','yesno'];
let _lfAba='caixa';
let _lfFiltro={status:'new',q:'',form_id:'',page:1};
let _lfBase=null;   // formulários, equipe e etapas
let _lfCaixa=null;
let _lfCarga=0;
let _lfCampos=[];   // campos do formulário em edição

const lfApi=(path='',method,body)=>funnelApi('/api/lead-forms'+path,method,body);

/* ══════ TELA ══════ */
async function loadLeadForms(el,silencioso=false){
  if(!el)return;
  const carga=++_lfCarga;
  if(!silencioso){dealNotice('');el.innerHTML=_prodSkeleton('Carregando captação…');}
  const f=_lfFiltro,p=new URLSearchParams({status:f.status,page:f.page});
  if(f.q)p.set('q',f.q);
  if(f.form_id)p.set('form_id',f.form_id);
  try{
    const [base,caixa]=await Promise.all([lfApi(),lfApi('/inbox?'+p)]);
    if(carga!==_lfCarga)return;
    if(!caixa.items.length&&f.page>1){f.page=1;loadLeadForms(el,silencioso);return;}
    _lfBase=base;_lfCaixa=caixa;
    lfDesenhar(el);
  }catch(e){
    if(carga!==_lfCarga||e.message==='not_authenticated')return;
    el.innerHTML=_dealErro(e.message,"lfRecarregar()");
  }
}

const lfCorpo=()=>document.getElementById('captacao-body');
const lfRecarregar=silencioso=>loadLeadForms(lfCorpo(),silencioso);

function lfDesenhar(el){
  const aba=(id,nome)=>`<button type="button" role="tab" id="lf-aba-${id}" aria-controls="lf-painel"
    aria-selected="${_lfAba===id}" tabindex="${_lfAba===id?0:-1}" onclick="lfAba('${id}')">${nome}</button>`;
  el.innerHTML=`<div class="lf-abas" role="tablist" aria-label="Captação" onkeydown="lfTeclas(event)">
      ${aba('caixa','Caixa de leads'+(_lfBase.new_total?` (${_lfBase.new_total})`:''))}${aba('forms','Formulários')}
    </div>
    <div id="lf-painel" role="tabpanel" aria-labelledby="lf-aba-${_lfAba}">${_lfAba==='caixa'?lfHtmlCaixa():lfHtmlForms()}</div>`;
}

function lfAba(aba){
  _lfAba=aba;
  dealNotice('');
  lfDesenhar(lfCorpo());
  document.getElementById('lf-aba-'+aba).focus();
}

function lfTeclas(ev){
  if(!['ArrowRight','ArrowLeft','Home','End'].includes(ev.key))return;
  ev.preventDefault();
  lfAba(ev.key==='Home'?'caixa':ev.key==='End'?'forms':_lfAba==='caixa'?'forms':'caixa');
}

/* ══════ CAIXA DE LEADS ══════ */
function lfHtmlCaixa(){
  const f=_lfFiltro,{items,total,page,per_page}=_lfCaixa;
  const op=(v,t,atual)=>`<option value="${v}"${String(atual)===String(v)?' selected':''}>${t}</option>`;
  const filtros=`<form class="deal-bar" role="search" onsubmit="event.preventDefault();lfFiltrar(this)">
      <label>Situação<select name="status" onchange="this.form.requestSubmit()">${Object.entries(LF_STATUS).map(([v,t])=>op(v,t,f.status)).join('')}</select></label>
      <label>Formulário<select name="form_id" onchange="this.form.requestSubmit()"><option value="">Todos</option>${_lfBase.forms.map(x=>op(x.id,esc(x.name),f.form_id)).join('')}</select></label>
      <label class="deal-q">Buscar<input name="q" type="search" maxlength="200" value="${esc(f.q)}" placeholder="Nome, e-mail, empresa"></label>
      <button type="submit" class="btn-outline">Buscar</button>
    </form>`;
  if(!items.length){
    const msg=f.q||f.form_id?'Nenhum lead com esses filtros. <button type="button" class="empty-cta" onclick="lfLimpar()">Limpar filtros</button>'
      :f.status!=='new'?`Nenhum lead em ${LF_STATUS[f.status].toLowerCase()}.`
      :_lfBase.forms.length?'Nenhum lead novo. Divulgue o link de um formulário para receber respostas.'
      :_lfBase.can_manage?'Crie um formulário para começar a receber leads. <button type="button" class="empty-cta" onclick="lfAba(\'forms\')">Ir para Formulários</button>'
      :'Ainda não há formulários. Peça a um administrador para criar.';
    return filtros+`<div class="panel"><div class="muted-box">${msg}</div></div>`;
  }
  const podeLote=f.status!=='accepted'&&items.some(i=>i.can_act);
  const lote=!podeLote?'':`<div class="deal-bar lf-lote">
      <label class="deal-check"><input type="checkbox" onchange="lfMarcarTodos(this.checked)">Marcar todos</label>
      ${f.status==='new'?`<button type="button" class="btn-outline" onclick="lfAceitar()">Aceitar marcados</button>
        <button type="button" class="btn-outline" onclick="lfLote('discard')">Descartar marcados</button>`
        :`<button type="button" class="btn-outline" onclick="lfLote('restore')">Restaurar marcados</button>`}
    </div>`;
  return filtros+lote+`<ul class="lf-lista">${items.map(lfCartao).join('')}</ul>`
    +_paginas(total,page,per_page,'lfPagina','lead','leads');
}

function lfCartao(i){
  const d=i.data,nome=esc(d.name);
  const extras=[...(d.message?[['Mensagem',d.message]]:[]),...(d.answers||[]).map(a=>[a.label,a.value]),
    ...Object.entries(i.utm||{})];
  const quando=new Date(i.created_at).toLocaleString('pt-BR',{dateStyle:'short',timeStyle:'short'});
  const botao=(classe,acao,texto)=>`<button type="button" class="${classe}" aria-label="${texto} ${nome}" onclick="${acao}">${texto}</button>`;
  const acoes=[];
  if(i.can_act&&i.status==='new')acoes.push(botao('btn-primary',`lfAceitar(${i.id})`,'Aceitar'),botao('btn-outline',`lfUm(${i.id},'discard')`,'Descartar'));
  if(i.can_act&&i.status==='discarded')acoes.push(botao('btn-outline',`lfUm(${i.id},'restore')`,'Restaurar'));
  if(i.deal_id)acoes.push(`<a class="btn-link" href="#negocio-${Number(i.deal_id)}">Ver negócio</a>`);
  const contato=i.contact_id||i.known_contact_id;
  if(contato)acoes.push(`<a class="btn-link" href="#contato-${Number(contato)}">Ver contato</a>`);
  return `<li class="panel lf-item">
    <div class="lf-topo">
      ${i.can_act&&i.status!=='accepted'?`<input type="checkbox" class="lf-marca" value="${i.id}" aria-label="Marcar ${nome}">`:''}
      <div class="lf-quem"><strong>${nome}</strong>
        <span>${[d.email,d.phone,d.company,d.job_title].filter(Boolean).map(esc).join(' · ')}</span>
        <small>${esc(i.form_name)} · ${quando}</small></div>
    </div>
    ${i.opted_out?'<p class="deal-flags"><span class="deal-flag atraso">Pediu para não ser contatado</span></p>'
      :i.status==='new'&&i.known_contact_id?'<p class="deal-flags"><span class="deal-flag alerta">Já está nos contatos</span></p>':''}
    ${extras.length?`<details><summary>Ver respostas</summary><dl>${extras.map(([k,v])=>`<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl></details>`:''}
    ${acoes.length?`<div class="deal-actions">${acoes.join('')}</div>`:''}
  </li>`;
}

function lfFiltrar(form){
  const e=form.elements;
  _lfFiltro={status:e.status.value,form_id:e.form_id.value,q:e.q.value.trim(),page:1};
  lfRecarregar(true);
}
function lfLimpar(){_lfFiltro={..._lfFiltro,q:'',form_id:'',page:1};lfRecarregar();}
function lfPagina(n){_lfFiltro.page=n;lfRecarregar();window.scrollTo({top:0});}
function lfMarcarTodos(sim){document.querySelectorAll('#captacao-body .lf-marca').forEach(c=>c.checked=sim);}
const lfMarcados=()=>[...document.querySelectorAll('#captacao-body .lf-marca:checked')].map(c=>Number(c.value));

/* Sem id, aceita os marcados. */
function lfAceitar(id){
  const ids=id?[id]:lfMarcados();
  if(!ids.length){dealNotice('Marque ao menos um lead.',true);return;}
  dealDialog({
    titulo:id?'Aceitar lead':`Aceitar ${ids.length} ${ids.length===1?'lead':'leads'}`,acao:'Aceitar',
    campos:`<p>A pessoa entra nos contatos. Se já estiver lá, o cadastro não muda.</p>
      <label>Criar negócio na etapa<select name="stage"><option value="">Não criar negócio</option>${_lfBase.stages.map(e=>
        `<option value="${e.id}">${esc(e.name)}</option>`).join('')}</select></label>`,
    enviar:async form=>{
      const stage_id=Number(form.elements.stage.value)||null;
      if(id){
        await lfApi(`/inbox/${id}/accept`,'POST',{stage_id});
        await lfRecarregar(true);
        dealNotice('Lead aceito.');
      }else await lfEnviarLote(ids,'accept',stage_id);
    },
  });
}

async function lfEnviarLote(ids,action,stage_id=null){
  const r=await lfApi('/inbox/bulk','POST',{ids,action,stage_id});
  await lfRecarregar(true);
  const feito={accept:'aceitos',discard:'descartados',restore:'restaurados'}[action];
  dealNotice(`${r.done.length} ${feito}.`+(r.skipped.length?` ${r.skipped.length} não mudaram: ${r.skipped[0].reason}`:''),
    !!r.skipped.length,action==='discard'&&r.done.length?()=>lfLote('restore',r.done):null);
}

function lfLote(action,ids=lfMarcados()){
  if(!ids.length){dealNotice('Marque ao menos um lead.',true);return;}
  lfEnviarLote(ids,action).catch(dealFail);
}

async function lfUm(id,action){
  try{
    await lfApi(`/inbox/${id}/${action}`,'POST');
    await lfRecarregar(true);
    if(action==='discard')dealNotice('Lead descartado.',false,()=>lfUm(id,'restore'));
    else dealNotice('Lead restaurado.');
  }catch(e){dealFail(e);}
}

/* ══════ FORMULÁRIOS ══════ */
const lfLink=f=>`${location.origin}/f/${f.slug}`;
function lfCodigo(f){
  const id='form-'+f.slug;
  return `<iframe id="${id}" src="${lfLink(f)}" title="${esc(f.title)}" style="width:100%;height:760px;border:0" loading="lazy"></iframe>
<script>(function(f){var u=new URLSearchParams();new URLSearchParams(location.search).forEach(function(v,k){if(k.indexOf("utm_")===0)u.append(k,v)});if(String(u))f.src+="?"+u})(document.getElementById("${id}"))<\/script>`;
}

function lfHtmlForms(){
  const {forms,can_manage,members,stages}=_lfBase;
  const novo=can_manage?'<div class="deal-bar"><button type="button" class="btn-primary" onclick="lfEditar()">Novo formulário</button></div>'
    :'<p class="deal-muted">Só um administrador cria e edita formulários.</p>';
  if(!forms.length)return novo+'<div class="panel"><div class="muted-box">Nenhum formulário ainda.</div></div>';
  return novo+`<ul class="lf-lista">${forms.map(f=>{
    const dono=members.find(m=>m.user_id===f.owner_id),etapa=stages.find(e=>e.id===f.stage_id);
    const nome=esc(f.name);
    return `<li class="panel lf-item"><div class="lf-quem"><strong>${nome}</strong><span>${esc(f.title)}</span>
        <small>Responsável: ${esc(dono?dono.name:f.owner_id?'desativado':'nenhum')} · ${etapa?'Cria negócio em '+esc(etapa.name):'Só entra na caixa'}</small></div>
      <p class="deal-flags">${f.active?'<span class="deal-flag ok">Ligado</span>':'<span class="deal-flag">Desligado</span>'}${f.new_count?`<span class="deal-flag alerta">${f.new_count} novos</span>`:''}</p>
      <div class="deal-actions">
        <button type="button" class="btn-outline" aria-label="Copiar link de ${nome}" onclick="lfCopiar(${f.id},'link')">Copiar link</button>
        <button type="button" class="btn-outline" aria-label="Copiar código para incorporar ${nome}" onclick="lfCopiar(${f.id},'codigo')">Copiar código</button>
        ${f.active?`<a class="btn-link" href="${esc(lfLink(f))}" target="_blank" rel="noopener" aria-label="Abrir ${nome} em outra aba">Abrir</a>`:''}
        ${can_manage?`<button type="button" class="btn-link" aria-label="Editar ${nome}" onclick="lfEditar(${f.id})">Editar</button>`:''}
      </div></li>`;
  }).join('')}</ul>`;
}

async function lfCopiar(id,o){
  const f=_lfBase.forms.find(x=>x.id===id),txt=o==='link'?lfLink(f):lfCodigo(f);
  try{
    await navigator.clipboard.writeText(txt);
    dealNotice(o==='link'?'Link copiado.':'Código copiado. Cole na página do seu site.');
  }catch(_){
    // Sem acesso à área de transferência: mostra o texto para copiar à mão.
    dealDialog({titulo:'Copie o texto',acao:'Pronto',enviar:async()=>{},
      campos:`<label>${o==='link'?'Link':'Código'}<textarea rows="6" readonly autofocus onfocus="this.select()">${esc(txt)}</textarea></label>`});
  }
}

/* ══════ EDITOR ══════ */
function lfEditar(id){
  const f=id?_lfBase.forms.find(x=>x.id===id):null;
  _lfCampos=(f?f.fields:['name','email','phone','message'].map(t=>(
    {key:t,type:t,label:LF_TIPOS[t],required:t==='name'||t==='email'}))).map(c=>({...c,options:[...(c.options||[])]}));
  const v=(c,padrao='')=>esc(f?f[c]??'':padrao);
  const op=(v,t,atual)=>`<option value="${esc(v)}"${String(atual??'')===String(v)?' selected':''}>${esc(t)}</option>`;
  const donos=_lfBase.members.map(m=>op(m.user_id,m.name,f?.owner_id)).join('')
    +(f?.owner_id&&!_lfBase.members.some(m=>m.user_id===f.owner_id)?op(f.owner_id,'Pessoa desativada',f.owner_id):'');
  dealDialog({
    titulo:f?'Editar formulário':'Novo formulário',acao:f?'Salvar':'Criar',largo:true,
    campos:`<label>Nome interno (só a equipe vê)<input name="name" maxlength="120" required autofocus autocomplete="off" value="${v('name')}"></label>
      <label>Título<input name="title" maxlength="200" required autocomplete="off" value="${v('title')}"></label>
      <label>Descrição (opcional)<textarea name="description" rows="2" maxlength="1000">${v('description')}</textarea></label>
      <fieldset class="lf-campos"><legend>Campos</legend>
        <ol id="lf-campos">${lfHtmlCampos()}</ol>
        <label>Adicionar campo<select id="lf-novo" onchange="lfNovoCampo(this)">${lfOpcoesNovas()}</select></label>
      </fieldset>
      <label>Texto do botão<input name="button_text" maxlength="60" required value="${v('button_text','Enviar')}"></label>
      <label>Mensagem depois do envio<textarea name="success_text" rows="2" maxlength="500" required>${v('success_text','Recebemos seus dados. Obrigado!')}</textarea></label>
      <label>Responsável<select name="owner_id"><option value="">Nenhum (avisa os administradores)</option>${donos}</select></label>
      <label>Cada envio vira negócio na etapa<select name="stage_id"><option value="">Não criar: só entra na caixa</option>${_lfBase.stages.map(e=>op(e.id,e.name,f?.stage_id)).join('')}</select></label>
      <label class="deal-check"><input type="checkbox" name="active"${!f||f.active?' checked':''}>Ligado (aceita respostas)</label>`,
    enviar:async form=>{
      const e=form.elements,txt=n=>e[n].value.trim();
      for(const [n,msg] of [['name','Informe o nome interno.'],['title','Informe o título.'],
        ['button_text','Informe o texto do botão.'],['success_text','Informe a mensagem depois do envio.']])
        if(!txt(n))throw _campoInvalido(n,msg);
      const stage_id=Number(e.stage_id.value)||null;
      if(stage_id&&!e.owner_id.value)throw _campoInvalido('owner_id','Para criar o negócio, escolha o responsável.');
      await lfApi(f?'/'+f.id:'',f?'PUT':'POST',{name:txt('name'),title:txt('title'),description:txt('description'),
        fields:_lfCampos,button_text:txt('button_text'),success_text:txt('success_text'),
        owner_id:e.owner_id.value||null,stage_id,active:e.active.checked});
      await lfRecarregar(true);
      dealNotice(f?'Formulário salvo.':'Formulário criado.');
    },
  });
}

function lfOpcoesNovas(){
  const usados=new Set(_lfCampos.map(c=>c.type));
  return '<option value="">Escolha o que incluir</option>'+Object.entries(LF_TIPOS)
    .filter(([t])=>LF_PERGUNTAS.includes(t)||!usados.has(t)).map(([t,n])=>`<option value="${t}">${n}</option>`).join('');
}

function lfHtmlCampos(){
  return _lfCampos.map((c,i)=>{
    const fixo=c.type==='name'||c.type==='email',tipo=LF_TIPOS[c.type];
    const mover=(passo,texto,parado)=>`<button type="button" class="btn-link" data-mover="${passo}" aria-label="${texto} o campo ${i+1}" ${parado?'disabled':''} onclick="lfMover(${i},${passo})">${texto}</button>`;
    return `<li class="lf-campo">
      <label>${tipo}<input maxlength="120" value="${esc(c.label)}" placeholder="${LF_PERGUNTAS.includes(c.type)?'Escreva a pergunta':tipo}" oninput="_lfCampos[${i}].label=this.value"></label>
      ${c.type==='choice'?`<label>Opções (uma por linha)<textarea rows="3" oninput="_lfCampos[${i}].options=this.value.split('\\n')">${esc(c.options.join('\n'))}</textarea></label>`:''}
      <div class="lf-campo-acoes">
        <label class="deal-check"><input type="checkbox" ${c.required||fixo?'checked':''} ${fixo?'disabled':''} onchange="_lfCampos[${i}].required=this.checked">Obrigatório</label>
        ${mover(-1,'Subir',i===0)}${mover(1,'Descer',i===_lfCampos.length-1)}
        ${fixo?'':`<button type="button" class="btn-link deal-danger" aria-label="Remover o campo ${i+1}" onclick="lfRemover(${i})">Remover</button>`}
      </div></li>`;
  }).join('');
}

function lfRedesenharCampos(){
  document.getElementById('lf-campos').innerHTML=lfHtmlCampos();
  document.getElementById('lf-novo').innerHTML=lfOpcoesNovas();
}

function lfNovoCampo(sel){
  const type=sel.value;
  if(!type)return;
  if(_lfCampos.length>=20){sel.value='';dealNotice('Use no máximo 20 campos.',true);return;}
  _lfCampos.push({type,label:LF_PERGUNTAS.includes(type)?'':LF_TIPOS[type],required:false,options:[]});
  lfRedesenharCampos();
  document.querySelector('#lf-campos li:last-child input').focus();
}

function lfMover(i,passo){
  const j=i+passo;
  [_lfCampos[i],_lfCampos[j]]=[_lfCampos[j],_lfCampos[i]];
  lfRedesenharCampos();
  const li=document.querySelectorAll('#lf-campos li')[j];
  (li.querySelector(`[data-mover="${passo}"]:not(:disabled)`)||li.querySelector('input')).focus();
}

function lfRemover(i){
  _lfCampos.splice(i,1);
  lfRedesenharCampos();
  document.getElementById('lf-novo').focus();
}
