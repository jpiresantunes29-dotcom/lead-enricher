/* Envio do formulário público (/f/...). Não usa nada do app. */
(function(){
  const form=document.getElementById('pub-form');
  if(!form)return;
  const erro=document.getElementById('pub-erro'),ok=document.getElementById('pub-ok');
  const botao=form.querySelector('[type=submit]'),texto=botao.textContent;

  function falhar(msg,nome){
    erro.textContent=msg;erro.hidden=false;
    const campo=nome&&form.elements[nome];
    if(campo){campo.setAttribute('aria-invalid','true');campo.setAttribute('aria-describedby','pub-erro');campo.focus();}
  }

  form.addEventListener('submit',async e=>{
    e.preventDefault();
    if(botao.disabled)return;
    erro.hidden=true;
    form.querySelectorAll('[aria-invalid]').forEach(c=>{c.removeAttribute('aria-invalid');c.removeAttribute('aria-describedby');});
    const values={},utm={};
    for(const [k,v] of new FormData(form))if(k!=='website')values[k]=v;
    for(const [k,v] of new URLSearchParams(location.search))if(k.startsWith('utm_'))utm[k]=v.slice(0,200);
    botao.disabled=true;botao.textContent='Enviando…';
    try{
      const resp=await fetch('/f/'+encodeURIComponent(form.dataset.slug),{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({values,utm,website:form.elements.website.value})});
      const j=await resp.json().catch(()=>null);
      if(resp.ok&&j){
        form.hidden=true;ok.textContent=j.message;ok.hidden=false;ok.focus();
        return;
      }
      if(resp.status===429)falhar('Muitos envios seguidos. Espere um pouco e tente de novo.');
      else if(resp.status===404)falhar('Este formulário não está mais disponível.');
      else falhar(typeof j?.detail==='string'?j.detail:'Não foi possível enviar. Tente de novo.',j?.field);
    }catch(_){falhar('Sem conexão. Tente de novo.');}
    botao.disabled=false;botao.textContent=texto;
  });
})();
