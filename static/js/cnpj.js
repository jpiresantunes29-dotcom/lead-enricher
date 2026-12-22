/* Cartão CNPJ na ficha da empresa.
   Usa esc e loadLeadIntoView (app.js) e funnelApi (deals.js). */

const _cnpjData=d=>d?d.split('-').reverse().join('/'):'';
const _cnpjTitulo=s=>s?s.toLocaleLowerCase('pt-BR').replace(/(^|[\s-])(\p{L})/gu,(m,a,b)=>a+b.toLocaleUpperCase('pt-BR')):'';
const _cnpjUrl=n=>'/api/cnpj/'+encodeURIComponent(n.replace(/[.\-\/\s]/g,''));
const _CNPJ_ORIGEM={analise:'Encontrado na análise do site. Confira se é esta empresa.',
  dominio:'É o CNPJ do titular do domínio. Confira se é esta empresa.'};

/* ══════ CARTÃO CNPJ ══════ */
function cnpjCard(el,opts={}){
  if(!el)return;
  const estado={el,leadId:opts.leadId||null,cnpj:opts.cnpj||'',nome:opts.companyName||'',origem:'',carga:0,dados:null};
  el._cnpj=estado;
  el.classList.add('cnpj-card');
  _cnpjCarregar(estado);
}

/* Resposta atrasada, ou de outra ficha no mesmo lugar, é descartada. */
const _cnpjVale=(s,carga)=>s.el._cnpj===s&&s.carga===carga;

function _cnpjMostrar(s,html){
  s.el.innerHTML=`<section class="panel cnpj-box" aria-label="Cartão CNPJ"><h3 tabindex="-1">Cartão CNPJ</h3>${html}</section>`;
}

async function _cnpjCarregar(s,focar){
  const carga=++s.carga;
  _cnpjMostrar(s,'<p class="cnpj-nota" role="status">Consultando o CNPJ…</p>');
  try{
    if(!s.cnpj&&s.leadId){
      const ficha=await funnelApi('/api/cnpj/lead/'+s.leadId);
      if(!_cnpjVale(s,carga))return;
      s.cnpj=ficha.cnpj||'';s.origem=ficha.origem||'';
    }
    if(!s.cnpj){_cnpjFormulario(s,focar);return;}
    const dados=await funnelApi(_cnpjUrl(s.cnpj));
    if(!_cnpjVale(s,carga))return;
    s.dados=dados;
    _cnpjResumo(s,focar);
  }catch(e){
    if(!_cnpjVale(s,carga)||e.message==='not_authenticated')return;
    _cnpjMostrar(s,`<p class="cnpj-erro" role="alert">${esc(e.message)}</p>
      <div class="cnpj-acoes">${e.status===403?'':'<button type="button" class="btn-outline" data-acao="repetir">Tentar de novo</button>'}
      <button type="button" class="btn-link" data-acao="trocar">Digitar outro CNPJ</button></div>`);
    _cnpjAcao(s,'repetir',()=>_cnpjCarregar(s,true));
    _cnpjAcao(s,'trocar',()=>_cnpjFormulario(s,true));
  }
}

function _cnpjAcao(s,nome,fazer){
  const b=s.el.querySelector(`[data-acao="${nome}"]`);
  if(b)b.onclick=()=>fazer(b);
}

function _cnpjFormulario(s,focar){
  const texto=!s.leadId?'Digite o CNPJ para ver o cartão da empresa.'
    :s.nome?`Ligue o CNPJ de ${s.nome} para ver situação, porte e sócios.`
    :'Ligue o CNPJ da empresa para ver situação, porte e sócios.';
  _cnpjMostrar(s,`<p class="cnpj-nota">${esc(texto)}</p>
    <form class="cnpj-form" novalidate>
      <label>CNPJ<input name="cnpj" maxlength="18" autocomplete="off" spellcheck="false" autocapitalize="characters" placeholder="00.000.000/0000-00"></label>
      <button type="submit" class="btn-primary">${s.leadId?'Buscar e ligar':'Buscar'}</button>
      ${s.dados?'<button type="button" class="btn-link" data-acao="voltar">Cancelar</button>':''}
    </form><p class="cnpj-erro" role="alert"></p>`);
  const form=s.el.querySelector('form'),campo=form.elements.cnpj,erro=s.el.querySelector('.cnpj-erro');
  if(focar)campo.focus();
  _cnpjAcao(s,'voltar',()=>_cnpjResumo(s,true));
  const falhar=msg=>{erro.textContent=msg;campo.setAttribute('aria-invalid','true');campo.focus();};
  form.onsubmit=async ev=>{
    ev.preventDefault();
    const valor=campo.value.trim(),botao=form.querySelector('[type=submit]');
    if(!valor){falhar('Digite o CNPJ.');return;}
    const carga=++s.carga;
    botao.disabled=true;botao.textContent='Consultando…';erro.textContent='';campo.removeAttribute('aria-invalid');
    try{
      const dados=s.leadId?await funnelApi('/api/cnpj/lead/'+s.leadId,'PUT',{cnpj:valor})
        :await funnelApi(_cnpjUrl(valor));
      if(!_cnpjVale(s,carga))return;
      s.dados=dados;s.cnpj=dados.cnpj;s.origem=s.leadId?'vinculo':'';
      _cnpjResumo(s,true);
    }catch(e){
      if(!_cnpjVale(s,carga)||e.message==='not_authenticated')return;
      botao.disabled=false;botao.textContent=s.leadId?'Buscar e ligar':'Buscar';
      falhar(e.message);
    }
  };
}

function _cnpjSituacao(d){
  if(!d.situacao)return '';
  const ativa=/^ativa$/i.test(d.situacao.trim());
  return `<span class="deal-flag ${ativa?'ok':'atraso'}">${esc(_cnpjTitulo(d.situacao))}</span>`;
}

const _cnpjCampos=pares=>`<dl class="cnpj-dl">${pares.filter(p=>p[1]).map(([r,v])=>
  `<div><dt>${r}</dt><dd>${v}</dd></div>`).join('')}</dl>`;

function _cnpjTudo(d){
  const e=d.endereco,cidade=[_cnpjTitulo(e.municipio),e.uf].filter(Boolean).join('/');
  const rua=[e.logradouro,e.numero,e.complemento,e.bairro,cidade,e.cep&&'CEP '+e.cep].filter(Boolean).join(', ');
  const atividade=a=>esc(a.codigo?`${a.codigo} · ${a.descricao}`:a.descricao);
  const secundarias=d.atividades_secundarias;
  return `${_cnpjCampos([
      ['Nome fantasia',esc(d.nome_fantasia)],
      ['CNPJ',esc(d.cnpj_formatado)],
      ['Situação desde',_cnpjData(d.situacao_data)],
      ['Abertura',_cnpjData(d.abertura)],
      ['Natureza jurídica',esc(d.natureza)],
      ['Capital social',d.capital_social==null?'':d.capital_social.toLocaleString('pt-BR',{style:'currency',currency:'BRL'})],
      ['Atividade principal',d.atividade_principal?atividade(d.atividade_principal):''],
      ['Endereço',esc(rua)],
      ['Telefones',d.telefones.map(esc).join('<br>')],
      ['E-mail',esc(d.email)]])}
    ${secundarias.length?`<h4>Atividades secundárias (${secundarias.length})</h4>
      <ul class="cnpj-lista">${secundarias.map(a=>`<li>${atividade(a)}</li>`).join('')}</ul>`:''}
    <h4>Sócios (${d.socios.length})</h4>
    ${d.socios.length?`<ul class="cnpj-lista">${d.socios.map(p=>`<li><strong>${esc(p.nome)}</strong>
        <span>${esc([p.qualificacao,p.entrada&&'desde '+_cnpjData(p.entrada),p.documento].filter(Boolean).join(' · '))}</span></li>`).join('')}</ul>`
      :'<p class="cnpj-nota">A Receita não lista sócios para este CNPJ.</p>'}`;
}

function _cnpjResumo(s,focar){
  const d=s.dados,e=d.endereco;
  const cidade=[_cnpjTitulo(e.municipio),e.uf].filter(Boolean).join('/');
  _cnpjMostrar(s,`<p class="cnpj-nome">${esc(d.razao_social)} ${_cnpjSituacao(d)}</p>
    ${_cnpjCampos([['Porte',esc(_cnpjTitulo(d.porte))],['Cidade',esc(cidade)]])}
    ${_CNPJ_ORIGEM[s.origem]?`<p class="cnpj-nota">${_CNPJ_ORIGEM[s.origem]}</p>`:''}
    ${d.desatualizado?'<p class="cnpj-nota">A Receita está fora do ar. Estes dados podem estar desatualizados.</p>':''}
    <details class="cnpj-mais"><summary>Ver tudo</summary>${_cnpjTudo(d)}</details>
    <div class="cnpj-acoes">
      ${s.leadId?'<button type="button" class="btn-link" data-acao="trocar">Trocar CNPJ</button>'
        :`<button type="button" class="btn-primary" data-acao="criar">Adicionar ao CRM</button>
          <button type="button" class="btn-link" data-acao="trocar">Buscar outro CNPJ</button>`}
    </div><p class="cnpj-erro" role="alert"></p>`);
  if(focar)s.el.querySelector('h3').focus();
  _cnpjAcao(s,'trocar',()=>_cnpjFormulario(s,true));
  _cnpjAcao(s,'criar',async botao=>{
    botao.disabled=true;botao.textContent='Adicionando…';
    try{
      const r=await funnelApi(_cnpjUrl(s.cnpj)+'/company','POST');
      if(s.el._cnpj===s)loadLeadIntoView(r.id);
    }catch(e){
      if(s.el._cnpj!==s||e.message==='not_authenticated')return;
      botao.disabled=false;botao.textContent='Adicionar ao CRM';
      s.el.querySelector('.cnpj-erro').textContent=e.message;
    }
  });
}
