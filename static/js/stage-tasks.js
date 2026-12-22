/* Tarefas automáticas por etapa (Configurações).
   Usa de app.js: esc; de deals.js: funnelApi, dealDialog e _campoInvalido;
   de custom-fields.js: cfFocus, cfMoved, cfNotice, cfSkeleton e cfLoadError. */

const ST_TIPO={call:'Ligação',email:'E-mail',meeting:'Reunião',task:'Tarefa'};
let _stRaiz=null;
let _stDados=null;
let _stFunil=null;
/* Cada carga recebe um número: resposta atrasada é descartada. */
let _stCarga=0;
let _stOcupado=false;

const _stApi=(path='',method,body)=>funnelApi('/api/stage-tasks'+path,method,body);
const _stPrazo=d=>d===0?'no mesmo dia':d===1?'em 1 dia útil':`em ${d} dias úteis`;

/* ══════ LISTA ══════ */
function renderStageTasks(el){
  if(!el)return;
  _stRaiz=el;
  el.innerHTML='<div class="st-tela"><p class="deal-notice" role="status" hidden></p><div data-st-corpo></div></div>';
  return loadStageTasks();
}

async function loadStageTasks(silencioso=false){
  const carga=++_stCarga,corpo=_stRaiz.querySelector('[data-st-corpo]');
  if(!silencioso)corpo.innerHTML=cfSkeleton('Carregando tarefas…');
  try{
    const dados=await _stApi(_stFunil?'?pipeline_id='+_stFunil:'');
    if(carga!==_stCarga)return false;
    _stDados=dados;_stFunil=dados.pipeline_id;
    corpo.innerHTML=_stHtml();
    return true;
  }catch(e){
    if(carga!==_stCarga||e.message==='not_authenticated')return false;
    /* O funil escolhido foi excluído: volta ao primeiro. */
    if(e.status===404&&_stFunil){_stFunil=null;return loadStageTasks(silencioso);}
    corpo.innerHTML=cfLoadError(e,'loadStageTasks()');
    return false;
  }
}

function _stHtml(){
  const {pipelines,pipeline_id,stages,can_manage,limit}=_stDados;
  return `<div class="deal-bar"><label>Funil<select data-cf-foco="funil" onchange="stageTaskPipeline(this.value)">${pipelines.map(p=>
      `<option value="${p.id}"${p.id===pipeline_id?' selected':''}>${esc(p.name)}</option>`).join('')}</select></label></div>
    <p class="st-aviso">As tarefas valem para as próximas vezes que um negócio entrar na etapa. Os negócios que já estão nela não mudam. O prazo vence às 18h e não conta sábado nem domingo.${can_manage?'':' Só um administrador pode alterar.'}</p>
    ${stages.map(s=>{
      const cheia=s.tasks.length>=limit;
      return `<section class="panel st-etapa" aria-labelledby="st-etapa-${s.id}">
        <div class="st-topo"><h3 id="st-etapa-${s.id}">${esc(s.name)}</h3>
          ${can_manage?`<button type="button" class="btn-outline" data-cf-foco="nova-${s.id}" aria-label="Adicionar tarefa em ${esc(s.name)}" onclick="stageTaskForm(${s.id})"${cheia?' disabled':''}>Adicionar tarefa</button>`:''}</div>
        ${s.tasks.length?`<ol class="st-lista">${s.tasks.map((t,n)=>_stLinha(s,t,n,can_manage)).join('')}</ol>`
          :'<p class="st-vazio">Nenhuma tarefa nesta etapa.</p>'}
        ${can_manage&&cheia?`<p class="st-vazio">Limite de ${limit} tarefas por etapa.</p>`:''}
      </section>`;
    }).join('')}`;
}

function _stLinha(s,t,n,podeEditar){
  const nome=esc(t.notes);
  const mover=(passo,texto,seta,para)=>`<button type="button" class="btn-outline" data-cf-foco="${para}-${t.id}" aria-label="${texto} ${nome}"${
    s.tasks[n+passo]?'':' disabled'} onclick="stageTaskMove(${s.id},${t.id},${passo})"><span aria-hidden="true">${seta}</span></button>`;
  return `<li><div class="st-info"><strong>${nome}</strong><small>${ST_TIPO[t.type]}, ${_stPrazo(t.due_days)}</small></div>
    ${podeEditar?`<div class="deal-row-act">${mover(-1,'Subir','↑','subir')}${mover(1,'Descer','↓','descer')}
      <button type="button" class="btn-link" data-cf-foco="editar-${t.id}" aria-label="Editar ${nome}" onclick="stageTaskForm(${s.id},${t.id})">Editar</button>
      <button type="button" class="btn-link deal-danger" aria-label="Excluir ${nome}" onclick="stageTaskDelete(${s.id},${t.id})">Excluir</button></div>`:''}</li>`;
}

async function stageTaskPipeline(id){
  _stFunil=Number(id);
  cfNotice(_stRaiz,'');
  if(await loadStageTasks())cfFocus(_stRaiz,'funil');
}

/* ══════ MUDANÇAS ══════ */
const _stEtapa=id=>_stDados.stages.find(s=>s.id===id);

/* Recarrega, avisa e devolve o foco depois que a janela fecha. */
async function _stPronto(aviso,...foco){
  if(!await loadStageTasks(true))return;
  cfNotice(_stRaiz,aviso);
  setTimeout(()=>cfFocus(_stRaiz,...foco));
}

/* Uma mudança por vez: dois cliques rápidos não disputam a mesma ordem. */
async function stageTaskMove(stageId,id,passo){
  const ids=cfMoved(_stEtapa(stageId).tasks,id,passo);
  if(!ids||_stOcupado)return;
  _stOcupado=true;
  const [a,b]=passo<0?['subir','descer']:['descer','subir'];
  try{
    await _stApi(`/stages/${stageId}/order`,'PUT',{ids});
    await _stPronto('Ordem salva.',`${a}-${id}`,`${b}-${id}`);
  }catch(e){
    if(e.message==='not_authenticated')return;
    await loadStageTasks(true);
    cfNotice(_stRaiz,e.message,true);
  }finally{_stOcupado=false;}
}

function stageTaskForm(stageId,id){
  const etapa=_stEtapa(stageId),t=id?etapa.tasks.find(x=>x.id===id):null;
  dealDialog({
    titulo:t?'Editar tarefa':`Nova tarefa em ${etapa.name}`,acao:t?'Salvar':'Adicionar',
    campos:`<label>Tipo<select name="type">${Object.entries(ST_TIPO).map(([k,v])=>
        `<option value="${k}"${t?.type===k?' selected':''}>${v}</option>`).join('')}</select></label>
      <label>O que fazer<input name="notes" maxlength="500" required autofocus autocomplete="off" value="${esc(t?.notes||'')}" placeholder="Ex.: ligar para confirmar o interesse"></label>
      <label>Prazo em dias úteis (0 = hoje)<input name="due_days" type="number" inputmode="numeric" min="0" max="365" step="1" required value="${t?t.due_days:0}"></label>`,
    enviar:async form=>{
      const e=form.elements,notes=e.notes.value.trim(),dias=Number(e.due_days.value);
      if(!notes)throw _campoInvalido('notes','Escreva o que fazer.');
      if(e.due_days.value===''||!Number.isInteger(dias)||dias<0||dias>365)
        throw _campoInvalido('due_days','Use um número inteiro de 0 a 365.');
      const salva=await _stApi(t?'/'+t.id:'/stages/'+stageId,t?'PUT':'POST',{type:e.type.value,notes,due_days:dias});
      await _stPronto(t?'Tarefa salva.':'Tarefa adicionada.',t?`editar-${salva.id}`:`nova-${stageId}`,`editar-${salva.id}`);
    },
  });
}

function stageTaskDelete(stageId,id){
  const t=_stEtapa(stageId).tasks.find(x=>x.id===id);
  dealDialog({
    titulo:'Excluir esta tarefa automática?',acao:'Excluir',perigo:true,
    campos:`<p class="st-quebra">“${esc(t.notes)}” deixa de ser criada. As tarefas que os negócios já têm continuam.</p>`,
    enviar:async()=>{
      await _stApi('/'+id,'DELETE');
      await _stPronto('Tarefa excluída.',`nova-${stageId}`);
    },
  });
}
