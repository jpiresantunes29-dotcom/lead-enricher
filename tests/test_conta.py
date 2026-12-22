"""Conta por e-mail e senha: a lógica de static/js/auth.js com um Supabase falso."""
import shutil
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]

ROTEIRO = r"""
const assert=require('assert');
const C=require('./static/js/auth.js');
const chamadas=[];
const sb=resposta=>({auth:new Proxy({},{get:(_,nome)=>async(...a)=>{chamadas.push([nome,a]);return resposta;}})});
const ok={data:{},error:null};
const falha=(code,status=400)=>({data:null,error:{code,status,message:code}});
const rede={data:null,error:{name:'AuthRetryableFetchError',status:0}};
const d={nome:'Ana',email:'ana@exemplo.test',senha:'x'.repeat(8)};
const volta='https://app.test/app';
(async()=>{
  assert(C.validar('criar',{...d,senha:'1234567'}));
  assert(C.validar('criar',{...d,nome:''}));
  assert(C.validar('esqueci',{...d,email:'ana'}));
  assert.strictEqual(C.validar('criar',d),'');
  assert.strictEqual(C.validar('nova',{...d,email:''}),'');
  assert.deepStrictEqual(await C.criar(sb(ok),d,volta),{tela:'confirme'});
  assert.strictEqual(chamadas.at(-1)[1][0].options.emailRedirectTo,volta);
  assert.deepStrictEqual(await C.criar(sb(falha('user_already_exists')),d,volta),{tela:'confirme'});
  assert.deepStrictEqual(await C.criar(sb({data:{session:{}},error:null}),d,volta),{ok:true});
  assert((await C.criar(sb(falha('weak_password')),d,volta)).erro);
  for(const r of [ok,falha('user_not_found'),falha('over_email_send_rate_limit',429)]){
    assert.deepStrictEqual(await C.recuperar(sb(r),d.email,volta),{aviso:C.RESPOSTA_ENVIO});
  }
  assert((await C.recuperar(sb(rede),d.email,volta)).erro);
  assert((await C.reenviar(sb(ok),d.email,volta)).aviso);
  assert.deepStrictEqual(await C.entrar(sb(ok),d),{ok:true});
  assert.strictEqual((await C.entrar(sb(falha('invalid_credentials')),d)).erro,'E-mail ou senha incorretos.');
  assert.deepStrictEqual(await C.entrar(sb(falha('email_not_confirmed')),d),{tela:'confirme'});
  assert.deepStrictEqual(await C.definirSenha(sb(ok),d.senha),{tela:'pronto'});
  assert((await C.definirSenha(sb(falha('same_password')),d.senha)).erro);
  assert(C.linkVencido(C.lerRetorno('','#error=access_denied&error_code=otp_expired')));
  assert(!C.linkVencido(C.lerRetorno('?error=access_denied','')));
  assert.strictEqual(C.lerRetorno('','#access_token=a&type=recovery').tipo,'recovery');
  assert.strictEqual(C.lerRetorno('','#convite-abc').tipo,'');
  C.marcarRecuperacao();assert(C.recuperando());C.fechou();assert(!C.recuperando());
  console.log('ok');
})().catch(e=>{console.error(e);process.exit(1);});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="precisa do Node")
def test_logica_de_conta():
    r = subprocess.run(["node", "-e", ROTEIRO], cwd=RAIZ, capture_output=True,
                       text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr


def test_janela_de_login_tem_os_campos():
    html = (RAIZ / "templates" / "index.html").read_text(encoding="utf-8")
    assert html.index("/static/js/auth.js") < html.index("/static/js/app.js")
    for trecho in ('autocomplete="email"', 'autocomplete="current-password"', 'id="auth-ver"'):
        assert trecho in html
