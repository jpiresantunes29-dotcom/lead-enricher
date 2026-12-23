/* Arquivos do negócio (rota /api/deals/{id}/files).
   renderDealFiles(el,{dealId,onChange}) desenha dentro de `el`; `onChange` roda depois de
   enviar ou excluir. Usa de deals.js: funnelApi, dealDialog, dealNotice, dealFail e dealWhen. */

const DEAL_FILE_TIPOS='.pdf,.png,.jpg,.jpeg,.gif,.webp,.docx,.xlsx,.pptx,.odt,.ods,.odp,.txt,.csv';
let _dealFiles={el:null,dealId:null,onChange:null,dados:null,enviando:false};
let _dealFilesCarga=0;

const dealFileSize=n=>n<1024?`${n} bytes`
  :n<1048576?`${Math.round(n/1024)} KB`
  :`${(n/1048576).toLocaleString('pt-BR',{maximumFractionDigits:1})} MB`;

function renderDealFiles(el,{dealId,onChange}={}){
  if(!el)return;
  const mesmo=_dealFiles.dealId===dealId;
  _dealFiles={el,dealId,onChange,dados:mesmo?_dealFiles.dados:null,enviando:mesmo&&_dealFiles.enviando};
  _dealFilesDesenhar();
  return loadDealFiles();
}

async function loadDealFiles(){
  const carga=++_dealFilesCarga,estado=_dealFiles;
  try{
    const dados=await funnelApi(`/api/deals/${Number(estado.dealId)}/files`);
    if(carga!==_dealFilesCarga||estado!==_dealFiles)return;
    estado.dados=dados;
    _dealFilesDesenhar();
  }catch(e){
    if(carga!==_dealFilesCarga||estado!==_dealFiles||e.message==='not_authenticated')return;
    estado.el.innerHTML=`<h3>Arquivos</h3><p class="deal-muted" role="alert">${esc(e.message)}
      <button type="button" class="btn-link" onclick="loadDealFiles()">Tentar de novo</button></p>`;
  }
}

function _dealFilesDesenhar(){
  const {el,dados,enviando}=_dealFiles;
  if(!dados){
    el.innerHTML='<h3>Arquivos</h3><div class="deal-skel curto" aria-hidden="true"></div><p class="sr-only" role="status">Carregando arquivos…</p>';
    return;
  }
  const {files,can_edit,max_files,max_bytes}=dados,cheio=files.length>=max_files;
  el.innerHTML=`<h3>Arquivos${files.length?` <small class="deal-muted">${files.length} de ${max_files}</small>`:''}</h3>
    ${files.length?`<ul class="deal-events">${files.map(a=>`<li><span><strong>${esc(a.name)}</strong><br>
        <span class="deal-muted">${dealFileSize(a.size)}, por ${esc(a.author.name)}, ${dealWhen(a.created_at)}</span></span>
      <span class="deal-row-act"><button type="button" class="btn-link" data-nome="${esc(a.name)}" aria-label="Baixar ${esc(a.name)}"
          onclick="downloadDealFile(${Number(_dealFiles.dealId)},${Number(a.id)},this.dataset.nome,this)">Baixar</button>
        ${can_edit?`<button type="button" class="btn-link deal-danger" aria-label="Excluir ${esc(a.name)}" onclick="openDealFileDelete(${Number(a.id)})">Excluir</button>`:''}</span></li>`).join('')}</ul>`
      :'<p class="deal-muted">Nenhum arquivo. Guarde aqui proposta, contrato e fotos.</p>'}
    ${!can_edit?'':cheio?'<p class="deal-muted">Limite de arquivos deste negócio atingido. Exclua algum para enviar outro.</p>'
      :`<div class="deal-solta" ondragover="dealFilesDrag(event,true)" ondragleave="dealFilesDrag(event,false)" ondrop="dealFilesDrop(event)">
        <label class="btn-outline deal-arquivo">${enviando?'Enviando…':'Escolher arquivos'}
          <input type="file" class="sr-only" multiple accept="${DEAL_FILE_TIPOS}" ${enviando?'disabled':''} onchange="uploadDealFiles([...this.files])"></label>
        <span class="deal-muted">ou solte aqui. Até ${dealFileSize(max_bytes)} cada: PDF, imagem, Word, Excel, PowerPoint, texto ou CSV.</span></div>`}
    <div class="deal-arquivo-aviso" role="status"></div>`;
}

function dealFilesDrag(ev,dentro){
  ev.preventDefault();
  ev.currentTarget.classList.toggle('sobre',dentro);
}

function dealFilesDrop(ev){
  dealFilesDrag(ev,false);
  if(!_dealFiles.enviando)uploadDealFiles([...ev.dataTransfer.files]);
}

async function _dealFileEnviar(dealId,arquivo){
  const token=await getToken();
  if(!token){openAuthModal();throw new Error('not_authenticated');}
  const corpo=new FormData();
  corpo.append('file',arquivo);
  let resp;
  try{
    resp=await fetch(`/api/deals/${Number(dealId)}/files`,{method:'POST',headers:{Authorization:`Bearer ${token}`},body:corpo});
  }catch(_){throw new Error('sem conexão. Tente de novo.');}
  if(resp.ok)return;
  const j=await resp.json().catch(()=>null);
  throw new Error(typeof j?.detail==='string'?j.detail
    :resp.status===429?'muitos envios seguidos. Espere um minuto.'
    :resp.status===413?'arquivo grande demais.'
    :'não foi possível enviar. Tente de novo.');
}

/* Um de cada vez: cada envio tem o próprio limite, e um recusado não derruba os outros. */
async function uploadDealFiles(arquivos){
  const estado=_dealFiles,{dealId,onChange}=estado;
  if(!arquivos.length||estado.enviando||!estado.dados)return;
  const maximo=estado.dados.max_bytes,falhas=[];
  const atual=()=>_dealFiles.dealId===dealId;
  const avisar=t=>{if(atual())_dealFiles.el.querySelector('.deal-arquivo-aviso')?.replaceChildren(t);};
  estado.enviando=true;
  _dealFilesDesenhar();
  let feitos=0;
  for(const [i,a] of arquivos.entries()){
    avisar(`Enviando ${i+1} de ${arquivos.length}: ${a.name}`);
    try{
      if(a.size>maximo)throw new Error(`passa de ${dealFileSize(maximo)}.`);
      await _dealFileEnviar(dealId,a);
      feitos++;
    }catch(e){
      if(e.message==='not_authenticated')break;
      falhas.push(`${a.name}: ${e.message}`);
    }
  }
  if(!atual())return;
  _dealFiles.enviando=false;
  await loadDealFiles();
  if(!atual())return;
  const lista=document.createElement('ul');
  lista.className='deal-error';
  falhas.forEach(t=>{const li=document.createElement('li');li.textContent=t;lista.append(li);});
  if(falhas.length)avisar(lista);
  else if(feitos)avisar(feitos===1?'Arquivo enviado.':`${feitos} arquivos enviados.`);
  if(feitos)onChange?.();
}

async function downloadDealFile(dealId,id,nome,botao){
  if(botao)botao.disabled=true;
  try{
    const resp=await authFetch(`/api/deals/${Number(dealId)}/files/${Number(id)}/download`);
    if(!resp.ok)throw new Error(resp.status===404?'Este arquivo não existe mais.':'Não foi possível baixar. Tente de novo.');
    const url=URL.createObjectURL(await resp.blob()),a=document.createElement('a');
    a.href=url;a.download=nome;
    document.body.appendChild(a);a.click();
    setTimeout(()=>{URL.revokeObjectURL(url);a.remove();},1000);
  }catch(e){dealFail(e);}
  finally{if(botao)botao.disabled=false;}
}

function openDealFileDelete(id){
  const a=_dealFiles.dados.files.find(x=>x.id===id),{dealId,onChange}=_dealFiles;
  if(!a)return;
  dealDialog({
    titulo:'Excluir arquivo?',acao:'Excluir',perigo:true,
    campos:`<p><strong>${esc(a.name)}</strong> será apagado para toda a equipe. Não dá para desfazer.</p>`,
    enviar:async()=>{
      await funnelApi(`/api/deals/${Number(dealId)}/files/${Number(id)}`,'DELETE');
      await loadDealFiles();
      onChange?.();
      dealNotice('Arquivo excluído.');
    },
  });
}
