"""Tema claro, escuro e do computador: static/js/theme.js num navegador falso."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]

ROTEIRO = r"""
const assert=require('assert'),fs=require('fs');
const codigo=fs.readFileSync('./static/js/theme.js','utf8');

function pagina({salvo,escuro=false,bloqueado=false}={}){
  const dados=salvo===undefined?{}:{le_tema:salvo};
  const no=(tag)=>{
    const attrs={},ouvintes={},filhos=[];
    const el={tag,attrs,ouvintes,filhos,style:{},textContent:'',offsetWidth:200,offsetHeight:120,
      setAttribute:(k,v)=>{attrs[k]=String(v);},getAttribute:k=>k in attrs?attrs[k]:null,
      removeAttribute:k=>{delete attrs[k];},
      addEventListener:(t,f)=>{(ouvintes[t]=ouvintes[t]||[]).push(f);},
      dispara:(t,ev={})=>(ouvintes[t]||[]).forEach(f=>f(Object.assign(
        {target:el,preventDefault(){},stopPropagation(){}},ev))),
      appendChild:f=>{filhos.push(f);f.pai=el;},
      remove:()=>{el.pai.filhos.splice(el.pai.filhos.indexOf(el),1);},
      contains:o=>o===el||filhos.includes(o),
      focus:()=>{doc.activeElement=el;},
      getBoundingClientRect:()=>({right:380,top:10,bottom:44}),
      querySelectorAll:()=>filhos.filter(f=>'data-tema' in f.attrs),
      querySelector:()=>filhos.find(f=>f.attrs['aria-checked']==='true'),
    };
    return el;
  };
  const root=no('html');root.clientWidth=390;root.clientHeight=800;
  const botao=no('button'),body=no('body'),doc=no('document'),win=no('window');
  const media={matches:escuro,addEventListener:(t,f)=>{media.f=f;}};
  Object.assign(doc,{documentElement:root,body,createElement:no,querySelectorAll:()=>[botao]});
  const storage={
    getItem:k=>{if(bloqueado)throw 1;return k in dados?dados[k]:null;},
    setItem:(k,v)=>{if(bloqueado)throw 1;dados[k]=v;},
    removeItem:k=>{if(bloqueado)throw 1;delete dados[k];},
  };
  // Script do <head>, igual ao dos templates.
  if(!bloqueado&&(salvo==='light'||salvo==='dark'))root.setAttribute('data-theme',salvo);
  new Function('document','window','localStorage','matchMedia',codigo)(doc,win,storage,()=>media);
  const menu=()=>body.filhos[0];
  const escolher=v=>{if(!menu())botao.dispara('click');menu().filhos.find(i=>i.attrs['data-tema']===v).dispara('click');};
  return {root,botao,body,doc,win,media,dados,menu,escolher,tema:()=>root.getAttribute('data-theme')};
}

// Padrão: segue o computador, inclusive quando ele muda.
let p=pagina();
assert.strictEqual(p.tema(),null);
assert.strictEqual(p.botao.attrs['aria-label'],'Tema: Igual ao computador (claro agora). Mudar tema');
p.media.matches=true;p.media.f();
assert.strictEqual(p.tema(),null);
assert(p.botao.attrs['aria-label'].includes('escuro agora'));

// Quem já tinha escolhido continua igual.
p=pagina({salvo:'dark'});
assert.strictEqual(p.tema(),'dark');
assert(p.botao.attrs['aria-label'].startsWith('Tema: Escuro'));
p.media.f();
assert.strictEqual(p.tema(),'dark');

// Menu com três opções, a atual marcada e em foco.
p.botao.dispara('click');
assert.deepStrictEqual(p.menu().filhos.map(i=>i.textContent),['Claro','Escuro','Igual ao computador']);
assert.strictEqual(p.doc.activeElement.attrs['data-tema'],'dark');
assert.strictEqual(p.botao.attrs['aria-expanded'],'true');
p.menu().dispara('keydown',{key:'ArrowDown'});
assert.strictEqual(p.doc.activeElement.attrs['data-tema'],'system');
p.menu().dispara('keydown',{key:'Escape'});
assert.strictEqual(p.menu(),undefined);
assert.strictEqual(p.doc.activeElement,p.botao);
assert.strictEqual(p.botao.attrs['aria-expanded'],'false');

p.escolher('light');
assert.strictEqual(p.tema(),'light');assert.strictEqual(p.dados.le_tema,'light');assert.strictEqual(p.menu(),undefined);
p.escolher('system');
assert.strictEqual(p.tema(),null);assert(!('le_tema' in p.dados));

// Clique fora e segundo clique no botão fecham.
p.botao.dispara('click');p.doc.dispara('click',{target:{}});assert.strictEqual(p.menu(),undefined);
p.botao.dispara('click');p.botao.dispara('click');assert.strictEqual(p.menu(),undefined);

// Outra aba mudou a escolha.
p.dados.le_tema='dark';p.win.dispara('storage',{key:'le_tema'});
assert.strictEqual(p.tema(),'dark');
delete p.dados.le_tema;p.win.dispara('storage',{key:null});
assert.strictEqual(p.tema(),null);

// Armazenamento bloqueado: a escolha vale na página.
p=pagina({bloqueado:true});
p.escolher('dark');p.media.f();
assert.strictEqual(p.tema(),'dark');
console.log('ok');
"""


@pytest.mark.skipif(not shutil.which("node"), reason="precisa do Node")
def test_logica_do_tema():
    r = subprocess.run(["node", "-e", ROTEIRO], cwd=RAIZ, capture_output=True,
                       text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr


PAGINAS = sorted(p for p in (RAIZ / "templates").glob("*.html")
                 if "data-theme-toggle" in p.read_text(encoding="utf-8"))


def test_ha_paginas_com_o_botao():
    assert len(PAGINAS) >= 9


@pytest.mark.parametrize("pagina", PAGINAS, ids=lambda p: p.name)
def test_pagina_aplica_a_escolha_antes_de_aparecer(pagina):
    html = pagina.read_text(encoding="utf-8")
    cabeca = html.split("</head>")[0]
    assert "localStorage.getItem('le_tema')" in cabeca
    assert re.search(r"/static/js/theme\.js", html)


def test_escuro_do_sistema_e_escolhido_tem_as_mesmas_cores():
    css = (RAIZ / "static" / "css" / "tokens.css").read_text(encoding="utf-8")
    sistema = re.search(r':root:not\(\[data-theme="light"\]\)\{(.*?)\n  \}', css, re.S).group(1)
    escolhido = re.search(r'\n:root\[data-theme="dark"\]\{(.*?)\n\}', css, re.S).group(1)
    pares = lambda t: dict(re.findall(r"(--[\w-]+|color-scheme):\s*([^;]+);", t))
    assert pares(sistema) == pares(escolhido)
