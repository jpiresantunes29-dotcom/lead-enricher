/* Negócios por planilha e o histórico de todas as importações, com o desfazer.
   Usa de app.js: esc, getToken e openAuthModal; de deals.js: funnelApi, dealDialog, dealMoney,
   dealWhen, _dealErro e _campoInvalido; de contacts.js: CONTACT_BASIS e contactNextStep. */

const DEAL_IMPORT={title:'Título',value:'Valor',pipeline:'Funil',stage:'Etapa',company:'Empresa (nome ou site)',contact:'Pessoa',contact_email:'E-mail da pessoa',contact_phone:'Telefone da pessoa',owner:'Responsável (nome ou e-mail)',expected_close:'Previsão de fechamento',source:'Origem',tags:'Etiquetas'};
const IMPORT_TIPO={deal:['negócio','negócios'],contact:['pessoa','pessoas'],company:['empresa','empresas']};
let _impEl=null;
let _impPagina=1;
let _impCarga=0;

const _impQtd=(n,tipo)=>`${n} ${IMPORT_TIPO[tipo][n===1?0:1]}`;
const _impLista=contagens=>Object.keys(IMPORT_TIPO).filter(t=>contagens?.[t]).map(t=>_impQtd(contagens[t],t)).join(', ');
const _impErros=errors=>errors.length?`<ul class="contact-errors" tabindex="0" aria-label="Linhas com erro">${errors.map(e=>
  `<li><strong>Linha ${Number(e.row)}</strong> ${esc(e.message)}</li>`).join('')}</ul>`:'';

/* ══════ ENVIO ══════ */
/* FormData define o próprio Content-Type, e o authFetch impõe o de JSON. */
async function _impEnviar(passo,arquivo,dados={}){
  const token=await getToken();
  if(!token){openAuthModal();throw new Error('not_authenticated');}
  const corpo=new FormData();
  corpo.append('file',arquivo,arquivo.name);
  Object.entries(dados).forEach(([k,v])=>corpo.append(k,v));
  let resp;
  try{
    resp=await fetch('/api/deals/import/'+passo,{method:'POST',headers:{Authorization:`Bearer ${token}`},body:corpo});
  }catch(_){throw new Error('Sem conexão. Tente de novo.');}
  const j=await resp.json().catch(()=>null);
  if(resp.ok&&j)return j;
  throw new Error(typeof j?.detail==='string'?j.detail
    :resp.status===429?'Muitas ações seguidas. Espere um minuto.'
    :resp.status===413?'Arquivo grande demais. Divida em partes menores.'
    :'Não foi possível importar. Tente de novo.');
}

async function downloadDealTemplate(formato,botao){
  botao.disabled=true;
  const erro=botao.closest('form').querySelector('.deal-error');
  erro.hidden=true;
  try{
    const resp=await authFetch('/api/deals/import/template?format='+formato);
    if(!resp.ok)throw new Error();
    const url=URL.createObjectURL(await resp.blob()),a=document.createElement('a');
    a.href=url;a.download='modelo_negocios.'+formato;
    document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }catch(e){
    if(e.message==='not_authenticated')return;
    erro.textContent='Não foi possível baixar o modelo. Tente de novo.';erro.hidden=false;
  }finally{botao.disabled=false;}
}

/* ══════ PASSOS ══════ */
function openDealImport(){
  dealDialog({
    titulo:'Importar negócios: arquivo',acao:'Ler arquivo',largo:true,
    campos:`<p>Envie um arquivo .csv ou .xlsx com até 5000 linhas, uma por negócio, e os títulos das colunas no começo. O arquivo não fica guardado.</p>
      <div class="deal-actions"><button type="button" class="btn-outline" onclick="downloadDealTemplate('xlsx',this)">Baixar modelo Excel</button>
        <button type="button" class="btn-outline" onclick="downloadDealTemplate('csv',this)">Baixar modelo CSV</button></div>
      <label>Arquivo<input name="file" type="file" accept=".csv,.xlsx,.xlsm,.tsv,.txt" autofocus></label>`,
    enviar:async form=>{
      const arquivo=form.elements.file.files[0];
      if(!arquivo)throw _campoInvalido('file','Escolha um arquivo.');
      const previa=await _impEnviar('preview',arquivo);
      contactNextStep(()=>_impColunas(arquivo,previa));
    },
  });
}

function _impColunas(arquivo,previa,antes=null){
  const {columns,rows,total,custom_fields,pipelines}=previa,mapa=antes?JSON.parse(antes.mapping):previa.mapping;
  const base=antes?.legal_basis||previa.default_legal_basis;
  const etapa=Number(antes?.stage_id)||(pipelines.find(p=>p.id===_dealPipe)||pipelines[0]).stages[0].id;
  const destinos=[...Object.entries(DEAL_IMPORT),...custom_fields.map(f=>[`custom.${f.id}`,esc(f.label)])];
  const campo=([chave,rotulo])=>`<label>${rotulo}<select name="${chave}"><option value="">${chave==='title'?'Escolha a coluna':'Não importar'}</option>${
    columns.map((c,i)=>`<option value="${i}"${mapa[chave]===i?' selected':''}>${esc(c)}</option>`).join('')}</select></label>`;
  dealDialog({
    titulo:'Importar negócios: conferir colunas',acao:'Conferir linhas',largo:true,
    campos:`<p>${total} linha(s) em ${esc(arquivo.name)}. Confira de onde vem cada dado.</p>
      <div class="contact-map">${destinos.map(campo).join('')}</div>
      <div class="contact-preview" tabindex="0" role="region" aria-label="Primeiras linhas do arquivo"><table class="lead-tbl">
        <thead><tr>${columns.map(c=>`<th>${esc(c)}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(r=>`<tr>${r.map(v=>`<td>${esc(v.length>60?v.slice(0,60)+'…':v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
      <div class="contact-map">
        <label>Etapa de quem vier sem etapa<select name="stage_id">${pipelines.map(p=>`<optgroup label="${esc(p.name)}">${p.stages.map(s=>
          `<option value="${s.id}"${s.id===etapa?' selected':''}>${esc(s.name)}</option>`).join('')}</optgroup>`).join('')}</select></label>
        <label>Motivo do contato com pessoas novas (LGPD)<select name="legal_basis">${Object.entries(CONTACT_BASIS).map(([k,t])=>
          `<option value="${k}"${k===base?' selected':''}>${t}</option>`).join('')}</select></label>
        <label>Negócios repetidos<select name="duplicates"><option value="skip">Pular</option>
          <option value="create"${antes?.duplicates==='create'?' selected':''}>Cadastrar mesmo assim</option></select></label>
      </div>
      <p class="deal-muted">Repetido é o negócio aberto com o mesmo título e a mesma empresa. As tarefas automáticas da etapa não são criadas na importação.</p>`,
    enviar:async form=>{
      const escolhas={};
      for(const [chave] of destinos)if(form.elements[chave].value!=='')escolhas[chave]=Number(form.elements[chave].value);
      if(!('title' in escolhas))throw _campoInvalido('title','Escolha a coluna do título.');
      const dados={mapping:JSON.stringify(escolhas)};
      for(const k of ['stage_id','legal_basis','duplicates'])dados[k]=form.elements[k].value;
      const plano=await _impEnviar('check',arquivo,dados);
      contactNextStep(()=>_impConferir(arquivo,previa,dados,plano));
    },
  });
}

function _impConferir(arquivo,previa,dados,plano){
  const {ready,skipped,errors,rows,value_cents,new_companies,new_contacts}=plano;
  const voltar=()=>_impColunas(arquivo,previa,dados),novo='<span class="deal-flag">novo cadastro</span>';
  dealDialog({
    titulo:'Importar negócios: conferir linhas',acao:ready?`Importar ${_impQtd(ready,'deal')}`:'Voltar às colunas',largo:true,
    campos:`<p><strong>${ready}</strong> pronta(s) para importar, somando ${dealMoney(value_cents)}. <strong>${skipped}</strong> repetida(s) pulada(s), <strong>${errors.length}</strong> com erro.</p>
      ${new_companies||new_contacts?`<p>Também serão cadastradas: ${_impLista({company:new_companies,contact:new_contacts})}.</p>`:''}
      ${errors.length?`<p>As linhas com erro ficam de fora. Corrija o arquivo e envie de novo quando quiser.</p>${_impErros(errors)}`:''}
      ${rows.length?`<div class="contact-preview" tabindex="0" role="region" aria-label="Como os negócios vão ficar"><table class="lead-tbl">
        <thead><tr><th>Linha</th><th>Negócio</th><th>Valor</th><th>Etapa</th><th>Empresa</th><th>Pessoa</th><th>Responsável</th></tr></thead>
        <tbody>${rows.map(r=>`<tr><td>${Number(r.row)}</td><td class="imp-nome" title="${esc(r.title)}">${esc(r.title)}</td><td>${dealMoney(r.value_cents)}</td>
          <td>${esc(r.pipeline)}: ${esc(r.stage)}</td><td>${r.company?`${esc(r.company)} ${r.company_new?novo:''}`:''}</td>
          <td>${r.contact?`${esc(r.contact)} ${r.contact_new?novo:''}`:''}</td><td>${esc(r.owner)}</td></tr>`).join('')}</tbody></table></div>`:''}
      ${ready?'<div><button type="button" class="btn-link" data-imp-voltar>Voltar às colunas</button></div>':''}`,
    enviar:async()=>{
      if(!ready){contactNextStep(voltar);return;}
      const r=await _impEnviar('commit',arquivo,dados);
      if(document.getElementById('view-negocios')?.classList.contains('active'))loadDeals(true);
      if(_impEl?.isConnected)_impCarregar(true);
      contactNextStep(()=>_impResultado(r));
    },
  });
  const link=document.querySelector('#deal-dialog [data-imp-voltar]');
  if(link)link.onclick=()=>{document.getElementById('deal-dialog').close();voltar();};
}

function _impResultado({created,skipped,errors,new_companies,new_contacts}){
  dealDialog({
    titulo:'Importar negócios: resultado',acao:'Concluir',largo:true,
    campos:`<p><strong>${created}</strong> cadastrado(s), <strong>${skipped}</strong> repetido(s) pulado(s), <strong>${errors.length}</strong> com erro.</p>
      ${new_companies||new_contacts?`<p>Cadastros novos: ${_impLista({company:new_companies,contact:new_contacts})}.</p>`:''}
      ${created?'<p>Dá para desfazer no histórico de importações.</p>':''}
      ${errors.length?`<p>Corrija estas linhas e importe de novo. Os repetidos serão pulados.</p>${_impErros(errors)}`:''}`,
    enviar:async()=>{},
  });
  document.querySelector('#deal-dialog [data-cancelar]').hidden=true;
}

/* ══════ HISTÓRICO ══════ */
function loadImportHistory(el){
  if(!el)return;
  _impEl=el;_impPagina=1;
  el.innerHTML='<div class="imp-hist"><p class="deal-notice" role="status" hidden></p><div data-imp-corpo></div></div>';
  return _impCarregar();
}

function _impAviso(txt,erro=false){
  const el=_impEl.querySelector('.deal-notice');
  el.textContent=txt;el.classList.toggle('erro',erro);el.hidden=!txt;
}

async function _impCarregar(silencioso=false){
  const carga=++_impCarga,corpo=_impEl.querySelector('[data-imp-corpo]');
  if(!silencioso)corpo.innerHTML='<div aria-hidden="true"><div class="deal-skel curto"></div><div class="deal-skel"></div></div><p class="sr-only" role="status">Carregando importações…</p>';
  try{
    const dados=await funnelApi('/api/import/history?page='+_impPagina);
    if(carga!==_impCarga)return;
    corpo.innerHTML=_impHtml(dados);
  }catch(e){
    if(carga!==_impCarga||e.message==='not_authenticated')return;
    corpo.innerHTML=_dealErro(e.message,'_impCarregar()');
  }
}

function _impHtml({batches,total,page,per_page}){
  const paginas=Math.ceil(total/per_page);
  if(!batches.length)return `<div class="panel"><div class="muted-box">${page>1?'Não há mais importações.':'Nenhuma planilha importada ainda.'}
    ${page>1?'<button type="button" class="empty-cta" onclick="importHistoryPage(1)">Voltar ao começo</button>':''}</div></div>`;
  return `<div class="panel"><ul class="imp-lista">${batches.map(_impLinha).join('')}</ul></div>
    ${paginas>1?`<div class="deal-bar contact-pages"><button type="button" class="btn-outline" onclick="importHistoryPage(${page-1})"${page<=1?' disabled':''}>Anterior</button>
      <span>Página ${page} de ${paginas}</span>
      <button type="button" class="btn-outline" onclick="importHistoryPage(${page+1})"${page>=paginas?' disabled':''}>Próxima</button></div>`:''}`;
}

function _impLinha(b){
  const nome=esc(b.filename||'Planilha'),r=b.result;
  const desfeita=b.reverted_at?`<p>Desfeita em ${dealWhen(b.reverted_at)}. Saíram: ${_impLista(r?.removed)||'nenhum'}.${r?.kept?` Ficaram ${r.kept}, por terem mudado depois.`:''}</p>`:'';
  return `<li><div class="imp-info"><strong title="${nome}">${nome}</strong>
      <p>Criou ${_impLista(b.created)||'nenhum registro novo'}. ${dealWhen(b.imported_at)}, por ${esc(b.by)}.</p>
      ${desfeita}${b.note?`<p>${esc(b.note)}</p>`:''}</div>
    ${b.can_undo?`<button type="button" class="btn-outline" aria-label="Desfazer a importação de ${nome}" onclick="openImportUndo('${esc(b.id)}',this)">Desfazer</button>`:''}</li>`;
}

function importHistoryPage(n){_impPagina=n;return _impCarregar();}

/* ══════ DESFAZER ══════ */
async function openImportUndo(id,botao){
  _impAviso('');
  botao.disabled=true;
  const url=`/api/import/history/${encodeURIComponent(id)}/undo`;
  try{
    const {remove,keeps,keeps_total,missing}=await funnelApi(url);
    const saem=_impLista(remove);
    dealDialog({
      titulo:saem?'Desfazer esta importação?':'Nada para desfazer',acao:saem?'Desfazer':'Entendi',perigo:!!saem,largo:keeps_total>0,
      campos:`${saem?`<p>Serão excluídos: <strong>${saem}</strong>. Só sai o que a planilha criou. Não dá para voltar atrás, e só pode ser feito uma vez.</p>`
          :'<p>Tudo o que veio desta planilha já mudou, foi ligado a outro cadastro ou foi excluído.</p>'}
        ${keeps_total?`<p><strong>${keeps_total}</strong> cadastro(s) ficam, porque alguém mexeu neles depois:</p>
          <ul class="contact-errors" tabindex="0" aria-label="Cadastros que ficam">${keeps.map(k=>
            `<li>${IMPORT_TIPO[k.kind][0]} <strong>${esc(k.name)}</strong>: ${esc(k.reason)}</li>`).join('')}${
            keeps_total>keeps.length?`<li>e mais ${keeps_total-keeps.length}</li>`:''}</ul>`:''}
        ${missing?`<p>${missing} já tinha(m) sido excluído(s) antes.</p>`:''}`,
      enviar:async()=>{
        if(!saem)return;
        const r=await funnelApi(url,'POST');
        await _impCarregar(true);
        _impAviso(`Importação desfeita. Saíram: ${_impLista(r.remove)}.${r.keeps_total?` Ficaram ${r.keeps_total}.`:''}`);
      },
    });
    if(!saem)document.querySelector('#deal-dialog [data-cancelar]').hidden=true;
  }catch(e){
    if(e.message==='not_authenticated')return;
    if(e.status===404||e.status===409)await _impCarregar(true);
    _impAviso(e.message,true);
  }finally{botao.disabled=false;}
}
