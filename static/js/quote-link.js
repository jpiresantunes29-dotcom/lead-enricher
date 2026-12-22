/* Link do orçamento no editor. Usa esc (app.js), quoteApi e loadQuote (products.js),
   dealDialog e dealNotice (deals.js). */
const _quandoLink=d=>new Date(d).toLocaleString('pt-BR',{dateStyle:'short',timeStyle:'short'});

function _situacaoDoLink(o){
  const linhas=[];
  if(o.sent_at)linhas.push(`Enviado em ${_quandoLink(o.sent_at)}`);
  if(o.viewed_at)linhas.push(`Visto em ${_quandoLink(o.viewed_at)}`);
  else if(o.link_path&&o.status==='sent')linhas.push('Ainda não foi visto');
  if(o.answered_at)linhas.push(`${o.status==='approved'?'Aprovado':'Recusado'} por ${esc(o.answered_by)} em ${_quandoLink(o.answered_at)}`);
  if(o.answer_note)linhas.push(`Observação do cliente: ${esc(o.answer_note)}`);
  return linhas.length?`<ul class="ql-situacao">${linhas.map(l=>`<li>${l}</li>`).join('')}</ul>`:'';
}

function quoteLinkPanel(el,o){
  if(!el||!o)return;
  const enviavel=o.status==='draft'||o.status==='sent';
  let corpo='';
  if(o.link_path){
    const url=location.origin+o.link_path;
    const texto=`Olá! Segue o orçamento nº ${o.number}: ${url}`;
    // Sem celular com WhatsApp no contato, a pessoa escolhe para quem mandar.
    const zap=`${zapDe(o.contact)||'https://wa.me/'}?text=${encodeURIComponent(texto)}`;
    const email=`mailto:${encodeURIComponent(o.contact?.email||'').replace('%40','@')}?subject=${encodeURIComponent('Orçamento nº '+o.number)}&body=${encodeURIComponent(texto)}`;
    corpo=`<label>Link para o cliente<input type="text" readonly value="${esc(url)}" onfocus="this.select()"></label>
      <div class="deal-actions">
        <button type="button" class="btn-primary" data-ql="copiar">Copiar link</button>
        <a class="btn-outline" href="${esc(zap)}" target="_blank" rel="noopener noreferrer">Abrir WhatsApp</a>
        <a class="btn-outline" href="${esc(email)}">Abrir e-mail</a>
        <button type="button" class="btn-outline deal-danger" data-ql="desligar">Desligar link</button>
      </div>
      ${o.expired&&o.status==='sent'?'<p class="deal-muted">A validade passou: o cliente não consegue mais aprovar.</p>':''}
      <p class="deal-muted">Voltar para rascunho desliga este link. Se você abrir o link, conta como visto.</p>`;
  }else if(!o.can_edit){
    corpo='<p class="deal-muted">Só o responsável pelo negócio ou um administrador vê o link.</p>';
  }else if(enviavel){
    corpo=`<p class="deal-muted">O cliente vê o orçamento e responde sem precisar de senha. Criar o link marca como enviado.</p>
      <div class="deal-actions"><button type="button" class="btn-outline" data-ql="criar">Criar link</button></div>`;
  }else{
    corpo='<p class="deal-muted">Sem link. Para enviar de novo, volte o orçamento para rascunho.</p>';
  }
  el.classList.add('ql','panel');
  el.setAttribute('role','region');
  el.setAttribute('aria-label','Link para o cliente');
  el.innerHTML=`<h3>Link para o cliente</h3>${_situacaoDoLink(o)}${corpo}<p class="ql-erro" role="alert" hidden></p>`;

  const erro=el.querySelector('.ql-erro');
  const falhar=e=>{if(e.message!=='not_authenticated'){erro.textContent=e.message;erro.hidden=false;}};
  el.querySelector('[data-ql="copiar"]')?.addEventListener('click',async()=>{
    const campo=el.querySelector('input');
    try{
      await navigator.clipboard.writeText(campo.value);
      dealNotice('Link copiado.');
    }catch(_){
      campo.focus();campo.select();
      falhar(new Error('Não deu para copiar sozinho. Copie o link selecionado.'));
    }
  });
  el.querySelector('[data-ql="criar"]')?.addEventListener('click',async ev=>{
    const botao=ev.currentTarget;
    botao.disabled=true;botao.textContent='Criando…';erro.hidden=true;
    /* _quoteAcao salva antes o que ainda não foi salvo. */
    await _quoteAcao(async id=>{
      try{
        await quoteApi(`/${id}/link`,'POST');
        await loadQuote(id,true);
        dealNotice('Link criado. O envio é por sua conta: copie ou abra o WhatsApp ou o e-mail.');
      }catch(e){falhar(e);}
    });
    botao.disabled=false;botao.textContent='Criar link';
  });
  el.querySelector('[data-ql="desligar"]')?.addEventListener('click',()=>dealDialog({
    titulo:'Desligar o link?',acao:'Desligar',perigo:true,
    campos:'<p>Quem tem o link não consegue mais abrir o orçamento.</p>',
    enviar:async()=>{
      await quoteApi(`/${o.id}/link`,'DELETE');
      await loadQuote(o.id,true);
      dealNotice('Link desligado.');
    },
  }));
}
