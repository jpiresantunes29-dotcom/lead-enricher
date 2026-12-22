/* Resposta do cliente na página do orçamento. */
(()=>{
  const form=document.getElementById('resposta');
  if(!form)return;
  const erro=form.querySelector('[role=alert]'),botoes=[...form.querySelectorAll('button')];
  const nome=form.elements.name;
  const falhar=texto=>{erro.textContent=texto;erro.hidden=false;};

  form.addEventListener('submit',async e=>{
    e.preventDefault();
    const botao=e.submitter;
    if(!botao||botoes[0].disabled)return;
    erro.hidden=true;nome.removeAttribute('aria-invalid');
    if(!nome.value.trim()){
      nome.setAttribute('aria-invalid','true');nome.focus();
      falhar('Escreva o seu nome.');return;
    }
    const aprovar=botao.value==='approve';
    if(!confirm(aprovar?'Aprovar este orçamento?':'Recusar este orçamento?'))return;
    botoes.forEach(b=>{b.disabled=true;});
    const rotulo=botao.textContent;
    botao.textContent='Enviando…';
    try{
      const r=await fetch(location.pathname.replace(/\/$/,'')+'/resposta',{
        method:'POST',referrerPolicy:'same-origin',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({decision:botao.value,name:nome.value,note:form.elements.note.value}),
      });
      if(r.ok){location.reload();return;}
      const j=await r.json().catch(()=>null);
      falhar(typeof j?.detail==='string'?j.detail
        :r.status===429?'Muitas tentativas. Espere um minuto.':'Não foi possível enviar. Tente de novo.');
    }catch(_){falhar('Sem conexão. Tente de novo.');}
    botoes.forEach(b=>{b.disabled=false;});
    botao.textContent=rotulo;
  });
})();
