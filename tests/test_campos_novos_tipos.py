"""Tipos novos de campo (várias opções, e-mail, link e texto longo), no servidor e na tela."""
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from models.database import Contact, CustomField, Deal, Lead
from services.campos import (
    ErroDeCampo, texto_do_valor, valor_do_texto, valores_da_linha, validar_valores,
)
from services.filtros import MODELOS, _expressao, _personalizado
from tests.test_empresas_no_crm import ANA, BIA, _campo, _empresa, como, db, org  # noqa: F401
from tests.test_ficha import PAGINA, RAIZ


def _um(tipo, valor, atual=None, **campos):
    campo = CustomField(id=1, label="Campo", kind=tipo, required=False, active=True,
                        **{"options": ["Loja", "Site", "Feira"], **campos})
    atuais = {} if atual is None else {"1": atual}
    return validar_valores([campo], {"1": valor}, atuais).get("1")


# ── Servidor ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("tipo, valor, guardado", [
    ("multi", ["feira", "LOJA", "Loja"], ["Loja", "Feira"]), ("multi", [], None),
    ("email", " Ana@Sol.com.BR ", "ana@sol.com.br"),
    ("link", "sol.com.br/a?b=1#c", "https://sol.com.br/a?b=1#c"),
    ("link", "http://sol.com.br:8080", "http://sol.com.br:8080"),
    ("longtext", "  um\r\n\r\ndois  \n", "um\n\ndois"), ("longtext", " \n ", None)])
def test_valor_aceito_e_arrumado(tipo, valor, guardado):
    assert _um(tipo, valor) == guardado


@pytest.mark.parametrize("tipo, valor", [
    ("multi", ["Outra"]), ("multi", "Loja"), ("multi", [1]), ("choice", ["Loja"]),
    ("text", ["a"]), ("email", "ana@sol"), ("email", "a@b.com,c@d.com"), ("email", 3),
    ("link", "javascript:alert(1)"), ("link", "data:text/html,x"), ("link", "ftp://sol.com.br"),
    ("link", "https://"), ("link", "https://u:s@sol.com.br"), ("link", "https:\\\\sol.com.br"),
    ("link", "https://sol.com.br/" + "a" * 1000), ("longtext", "a" * 5001),
    ("longtext", "a\0b")])
def test_valor_errado_e_recusado_no_campo(tipo, valor):
    with pytest.raises(ErroDeCampo) as erro:
        _um(tipo, valor)
    assert erro.value.detail[0]["loc"] == ["body", "custom", "1"]


def test_opcao_retirada_fica_em_quem_ja_tinha():
    assert _um("multi", ["Antiga", "Site"], atual=["Antiga"]) == ["Site", "Antiga"]
    assert _um("multi", ["Site"], atual=["Antiga", "Site"]) == ["Site"]
    with pytest.raises(ErroDeCampo):
        _um("multi", ["Antiga"], atual=["Site"])


def test_planilha_le_de_volta_o_que_exportou():
    campo = CustomField(id=1, label="Canais", kind="multi", options=["Loja", "Site"], active=True,
                        required=False)
    assert texto_do_valor(campo, ["Loja", "Site"]) == "Loja; Site"
    assert valor_do_texto(campo, " ; ") == []
    assert valores_da_linha([campo], {"1": "site;Loja"}) == {"1": ["Loja", "Site"]}


@pytest.mark.parametrize("entidade", ["deal", "contact", "company"])
def test_gestao_nas_tres_entidades(db, org, como, entidade):  # noqa: F811
    for tipo in ("multi", "email", "link", "longtext"):
        opcoes = ["A", "B"] if tipo == "multi" else ["sobra"]
        r = como(ANA).post("/api/custom-fields", json={
            "entity": entidade, "label": tipo, "kind": tipo, "options": opcoes})
        assert r.status_code == 201, r.text
        assert r.json()["options"] == (["A", "B"] if tipo == "multi" else [])
    base = {"entity": entidade, "label": "x", "kind": "multi"}
    for opcoes in ([], ["A;B"], ["A", "a"]):
        r = como(ANA).post("/api/custom-fields", json={**base, "options": opcoes})
        assert r.status_code == 422
    assert como(BIA).post("/api/custom-fields", json={**base, "options": ["A"]}).status_code == 403
    # Os tipos novos não derrubam os campos do filtro.
    assert como(ANA).get("/api/filters/fields", params={"entity": entidade}).status_code == 200


def test_campo_de_empresa_em_uso_so_desativa(db, org, como):  # noqa: F811
    campo = _campo(db, org, "multi", options=["A", "B"])
    e = _empresa(db, custom={str(campo.id): ["A"]})
    cliente, url = como(ANA), f"/api/custom-fields/{campo.id}"
    lista = cliente.get("/api/custom-fields", params={"entity": "company", "all": True}).json()
    assert lista["fields"][0]["used_by"] == 1
    assert cliente.patch(url, json={"kind": "text"}).status_code == 409
    assert cliente.delete(url).json() == {"deleted": False}
    r = cliente.patch(f"/api/companies/{e.id}", json={"custom": {str(campo.id): ["B"]}})
    assert r.status_code == 422


@pytest.mark.parametrize("entidade, modelo", [("deal", Deal), ("contact", Contact),
                                              ("company", Lead)])
def test_filtro_dos_tipos_novos_compila_para_o_postgres(entidade, modelo):
    assert MODELOS[entidade] is modelo
    for tipo, op, valor in (("multi", "eq", "Café"), ("multi", "neq", "a%b"),
                            ("multi", "empty", None), ("link", "contains", "sol"),
                            ("longtext", "filled", None), ("email", "neq", "a@b.com")):
        campo = _personalizado(modelo, SimpleNamespace(id=1, label="x", kind=tipo, options=["Café"]))
        sql = str(_expressao(modelo, campo, op, valor).compile(dialect=postgresql.dialect()))
        assert "custom" in sql


# ── Tela ─────────────────────────────────────────────────────────────────────
def _tela(codigo: str) -> None:
    if not shutil.which("node"):
        pytest.skip("precisa do Node")
    roteiro = PAGINA + r"""
for(const f of ['deals','tags','contacts','filters','companies','custom-fields'])
  vm.runInContext(fs.readFileSync('static/js/'+f+'.js','utf8'),ctx);
""" + f"roda({json.dumps(codigo)}).then(()=>process.exit(0))" \
      ".catch(e=>{console.error(e);process.exit(1);});"
    r = subprocess.run(["node", "-"], input=roteiro, cwd=RAIZ, capture_output=True,
                       text=True, encoding="utf-8", timeout=40)
    assert r.returncode == 0, r.stderr


def test_desenho_e_leitura_dos_tipos_novos():
    _tela("""
      const mau='"><img src=x>';
      const campos=[{id:1,label:mau,kind:'multi',options:['A',mau],value:['A','Velha'],required:true},
        {id:2,label:'Longo',kind:'longtext',options:[],value:'</textarea>'+mau},
        {id:3,label:'E',kind:'email',options:[],value:'a@b.com'},{id:4,label:'L',kind:'link',options:[],value:mau}];
      const h=customFieldsHtml(campos);
      assert(!h.includes('<img')&&(h.match(/<\\/textarea>/g)||[]).length===1);
      assert.strictEqual((h.match(/ checked/g)||[]).length,2);
      assert(h.includes('Velha (fora da lista)')&&/<fieldset class="cf-varias" name="custom\\.1"/.test(h));
      const v=customFieldsView(campos);
      assert(!v.includes('<img')&&v.includes('A, Velha')&&v.includes('mailto:a%40b.com')&&!v.includes('target='));
      assert.strictEqual(customFieldsView([{id:1,label:'X',kind:'multi',options:[],value:[]}]),'');

      const caixas=marcadas=>({dataset:{cfId:'1',cfKind:'multi',cfLabel:'X'},closest:()=>null,
        querySelectorAll:()=>marcadas.map(value=>({value}))});
      const form=c=>({querySelector:()=>null,querySelectorAll:()=>[c]});
      assert.strictEqual(JSON.stringify(readCustomFields(form(caixas(['A','B'])))),'{"1":["A","B"]}');
      assert.strictEqual(JSON.stringify(readCustomFields(form(caixas([])))),'{"1":null}');
    """)


def test_janela_de_editar_empresa_so_manda_o_que_mudou():
    _tela("""
      let janela=null;dealDialog=j=>{janela=j;};
      const campo=value=>({value,addEventListener(){}});
      const elements={name:campo('Sol'),site:campo('sol.com.br'),cnpj:campo(''),phone:campo('ramal 1'),city:campo('Natal'),sector:campo('')};
      document.querySelector=()=>({elements});
      respostas={'/api/companies':responde(200,{id:7,name:'Sol'})};
      const form={elements,querySelector:()=>null,querySelectorAll:()=>[]};
      let salvou=0;
      const mau='<img src=x>';
      openCompanyForm({id:7,company:{name:'Sol',site:'sol.com.br',phone:'ramal 1',sector:mau},custom_fields:[]},()=>{salvou++;});
      assert(!janela.campos.includes('<img'));
      await janela.enviar(form);
      const [metodo,url,corpo]=chamadas.at(-1);
      assert.strictEqual(metodo+url,'PATCH/api/companies/7');
      assert.deepStrictEqual({...corpo},{city:'Natal',sector:'',allow_duplicate:false});
      assert.strictEqual(salvou,1);
      elements.name.value=' ';
      await assert.rejects(janela.enviar(form),/Informe o nome/);
    """)
