"""Verificação em duas etapas: a recusa no servidor e a lógica de static/js/mfa.js."""
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI, Security
from fastapi.testclient import TestClient
from jose import jwt

from middleware import auth as auth_mod
from services import mfa

RAIZ = Path(__file__).resolve().parents[1]
SEGREDO = "segredo-somente-de-teste-com-mais-de-32-caracteres"


@pytest.fixture(autouse=True)
def segredo_de_teste(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", SEGREDO)


def token(chave=SEGREDO, **claims):
    return jwt.encode({"sub": "u1", "exp": int(time.time()) + 60, **claims}, chave, algorithm="HS256")


def chamar(dependencia, tok):
    app = FastAPI()

    @app.get("/x")
    def x(usuario: dict = Depends(dependencia)):
        return {"sub": usuario["sub"]}

    return TestClient(app).get("/x", headers={"Authorization": f"Bearer {tok}"})


def com_a_recusa(credenciais=Security(auth_mod._security)):
    return mfa.exigir(auth_mod.decode_jwt(credenciais.credentials))


@pytest.mark.parametrize("claims", [{"aal": "aal1", "duas_etapas": True}, {"duas_etapas": True}])
def test_quem_ativou_e_entrou_so_com_senha_e_recusado(claims):
    r = chamar(com_a_recusa, token(**claims))
    assert r.status_code == 403
    assert r.headers[mfa.CABECALHO] == "1"


@pytest.mark.parametrize("claims", [
    {"aal": "aal2", "duas_etapas": True},
    {"aal": "aal1", "duas_etapas": False},
    {"aal": "aal1"},
    # user_metadata é editável pelo próprio usuário e não vale nada aqui.
    {"aal": "aal1", "user_metadata": {"duas_etapas": True}},
])
def test_quem_pode_entrar(claims):
    assert chamar(com_a_recusa, token(**claims)).status_code == 200


def test_assinatura_falsa_continua_401():
    falso = token("outro-segredo-de-teste-com-mais-de-32-caracteres", aal="aal2", duas_etapas=False)
    assert chamar(com_a_recusa, falso).status_code == 401


def test_get_current_user_recusa_quem_nao_digitou_o_codigo():
    """Guarda do trecho de middleware/auth.py: sem ele, a proteção é só de tela."""
    assert chamar(auth_mod.get_current_user, token(aal="aal1", duas_etapas=True)).status_code == 403


def test_gancho_so_conta_fator_confirmado():
    sql = mfa.SQL_DO_GANCHO
    assert "'{duas_etapas}'" in sql and "status = 'verified'" in sql
    assert "from authenticated, anon, public" in sql


ROTEIRO = r"""
const assert=require('assert');
const M=require('./static/js/mfa.js');
global.esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const chamadas=[];
const erro=(code,status=422)=>({data:null,error:{code,status,message:code}});
function falso({fatores=[],certo={},respostas={}}={}){
  const mfa=new Proxy({},{get:(_,nome)=>async a=>{
    chamadas.push([nome,a]);
    if(respostas[nome])return respostas[nome];
    if(nome==='listFactors')return {data:{all:fatores},error:null};
    if(nome==='challengeAndVerify')return certo[a.factorId]===a.code?{data:{},error:null}:erro('mfa_verification_failed');
    if(nome==='enroll')return {data:{id:'novo',totp:{qr_code:'data:image/svg+xml;utf-8,<svg onload="x()"><path fill="#000"/></svg>',secret:'ABC234'}},error:null};
    return {data:{},error:null};
  }});
  return {auth:{mfa,refreshSession:async()=>{chamadas.push(['refreshSession']);return {};}}};
}
const nomes=()=>chamadas.splice(0).map(c=>c[0]);
const f=(id,status='verified',tipo='totp')=>({id,status,factor_type:tipo,friendly_name:'Celular',created_at:'2026-01-02T03:04:05Z'});
const nivel=(currentLevel,nextLevel)=>({getAuthenticatorAssuranceLevel:{data:{currentLevel,nextLevel},error:null}});
(async()=>{
  assert.strictEqual(M.limparCodigo(' 123 456\n'),'123456');
  assert.strictEqual(M.limparCodigo('12a-34567'),'123456');

  for(const [a,b,precisa] of [['aal1','aal2',true],['aal2','aal2',false],['aal1','aal1',false]]){
    assert.deepStrictEqual(await M.precisaDoCodigo(falso({respostas:nivel(a,b)})),{precisa});
  }
  assert((await M.precisaDoCodigo(falso({respostas:{getAuthenticatorAssuranceLevel:erro('x')}}))).erro);
  // Sem certeza, não deixa entrar.
  assert.strictEqual(await M.conferirEntrada(falso({respostas:{getAuthenticatorAssuranceLevel:erro('x')}})),false);
  assert.strictEqual(await M.conferirEntrada(falso({respostas:nivel('aal1','aal2')})),false);
  assert.strictEqual(await M.conferirEntrada(falso({respostas:nivel('aal2','aal2')})),true);
  nomes();

  let sb=falso({certo:{b:'111111'}});
  assert((await M.confirmarCodigo(sb,['a','b'],'123')).erro);
  assert.deepStrictEqual(nomes(),[]);
  assert.deepStrictEqual(await M.confirmarCodigo(sb,['a','b'],'111 111'),{ok:true});
  assert.strictEqual(nomes().length,2);
  assert((await M.confirmarCodigo(sb,['a','b'],'222222')).erro.startsWith('Código incorreto'));
  nomes();
  // Limite do servidor: para de tentar nos outros aparelhos.
  assert((await M.confirmarCodigo(falso({respostas:{challengeAndVerify:erro('over_request_rate_limit',429)}}),['a','b'],'111111')).erro.startsWith('Muitas'));
  assert.strictEqual(nomes().length,1);

  const r=await M.iniciarAtivacao(falso({fatores:[f('velho','unverified'),f('a'),f('t','verified','phone')]}),'Aparelho');
  assert.deepStrictEqual(chamadas[1],['unenroll',{factorId:'velho'}]);
  assert.strictEqual(chamadas[2][1].factorType,'totp');
  assert.deepStrictEqual(nomes(),['listFactors','unenroll','enroll']);
  assert(r.qr.startsWith('data:image/svg+xml;charset=utf-8,%3Csvg'));
  assert(!r.qr.includes('<')&&!r.qr.includes('"')&&!r.qr.includes('#'));
  const tela=M.htmlAtivacao(r);
  assert(tela.includes('<img class="mfa-qr"')&&!tela.includes('<svg'));
  assert(tela.includes('autocomplete="one-time-code"')&&tela.includes('ABC234'));

  // Remover pede o código antes.
  sb=falso({certo:{a:'111111'}});
  assert((await M.remover(sb,'a',['a'],'000000')).erro);
  assert(!nomes().includes('unenroll'));
  assert.deepStrictEqual(await M.remover(sb,'a',['a'],'111111'),{ok:true});
  assert.deepStrictEqual(nomes(),['challengeAndVerify','unenroll','refreshSession']);

  const tok=c=>'x.'+Buffer.from(JSON.stringify(c)).toString('base64url')+'.y';
  assert(M.servidorExige(tok({duas_etapas:false})));
  assert(!M.servidorExige(tok({aal:'aal2'})));
  assert(!M.servidorExige('lixo'));

  const lista=M.htmlLista([{...f('a'),friendly_name:'<b>'}],false);
  assert(!lista.includes('<b>')&&lista.includes('Desativar')&&lista.includes('Falta uma configuração'));
  assert(!M.htmlLista([f('a')],true).includes('Falta uma configuração'));
  assert(M.htmlLista([],true).includes('Ativar'));
  console.log('ok');
})().catch(e=>{console.error(e);process.exit(1);});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="precisa do Node")
def test_logica_das_duas_etapas():
    r = subprocess.run(["node", "-e", ROTEIRO], cwd=RAIZ, capture_output=True,
                       text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr


def test_nada_vai_para_log_nem_armazenamento():
    js = (RAIZ / "static" / "js" / "mfa.js").read_text(encoding="utf-8")
    for proibido in ("console.", "localStorage", "sessionStorage"):
        assert proibido not in js
