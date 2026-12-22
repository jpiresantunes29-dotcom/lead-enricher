/* Só mostra avisos e abre o sistema ao clicar. Sem "fetch": não intercepta o site. */
self.addEventListener('install',()=>self.skipWaiting());
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));

const rotaSegura=r=>typeof r==='string'&&/^[A-Za-z0-9_-]{1,100}$/.test(r)?r:'';

self.addEventListener('push',e=>{
  let d={};
  try{d=e.data.json()||{};}catch(_){}
  // O navegador exige mostrar alguma coisa a cada envio recebido.
  e.waitUntil(self.registration.showNotification(String(d.title||'Você tem um novo aviso'),{
    body:String(d.body||''),tag:String(d.tag||'aviso'),data:{link:rotaSegura(d.link)},
  }));
});

self.addEventListener('notificationclick',e=>{
  e.notification.close();
  const link=rotaSegura(e.notification.data?.link);
  e.waitUntil((async()=>{
    const abertas=await self.clients.matchAll({type:'window',includeUncontrolled:true});
    const app=abertas.find(c=>new URL(c.url).pathname==='/app');
    if(app){
      app.postMessage({tipo:'aviso-abrir',link});
      return app.focus();
    }
    return self.clients.openWindow('/app'+(link?'#'+link:''));
  })());
});
