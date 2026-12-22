"""
Leitura (só leitura) do CRM que o usuário conectou: HubSpot, Pipedrive e Dynamics 365.

Endereço oficial de cada provedor, tempo limite curto, sem seguir redirecionamento.
A chave vai no cabeçalho e nunca entra em log nem em mensagem de erro.
"""
import hashlib
import logging
import re
import time

import requests

logger = logging.getLogger(__name__)

TEMPO_LIMITE = 6
PROVEDORES = {"hubspot": "HubSpot", "pipedrive": "Pipedrive", "dynamics": "Dynamics 365"}

#: Como cada CRM costuma marcar cliente e revenda. A pessoa pode trocar.
#: No Pipedrive, campo vazio quer dizer "etiqueta da organização".
MAPA_PADRAO = {
    "hubspot": {"campo_cliente": "lifecyclestage", "valores_cliente": ["customer", "evangelist"],
                "campo_revenda": "type", "valores_revenda": ["RESELLER"], "campo_cnpj": ""},
    "pipedrive": {"campo_cliente": "", "valores_cliente": ["customer", "cliente"],
                  "campo_revenda": "", "valores_revenda": ["reseller", "revenda"], "campo_cnpj": ""},
    # customertypecode: 3 é Customer e 9 é Reseller. Vale o número ou o nome da opção.
    "dynamics": {"campo_cliente": "customertypecode", "valores_cliente": ["3"],
                 "campo_revenda": "customertypecode", "valores_revenda": ["9"], "campo_cnpj": ""},
}


class FalhaCRM(Exception):
    """Não deu para consultar. A mensagem pode ir para a tela."""

    def __init__(self, mensagem: str, status: int | None = None):
        super().__init__(mensagem)
        self.status = status


def _pedir(provedor: str, metodo: str, url: str, **kwargs) -> dict:
    nome = PROVEDORES[provedor]
    try:
        resp = requests.request(metodo, url, timeout=TEMPO_LIMITE, allow_redirects=False, **kwargs)
    except requests.RequestException as erro:
        logger.warning("Leitura %s sem resposta (%s)", provedor, type(erro).__name__)
        raise FalhaCRM(f"O {nome} não respondeu.") from None
    if resp.status_code != 200:
        logger.warning("Leitura %s respondeu %s", provedor, resp.status_code)
        codigo = resp.status_code
        if codigo in (401, 403):
            raise FalhaCRM(f"O {nome} recusou a chave ou falta permissão.", codigo)
        if codigo == 429:
            raise FalhaCRM(f"O {nome} pediu para esperar um pouco.", codigo)
        raise FalhaCRM(f"O {nome} respondeu com erro ({codigo}).", codigo)
    try:
        dados = resp.json()
    except ValueError:
        raise FalhaCRM(f"O {nome} mandou uma resposta que não entendi.") from None
    if not isinstance(dados, dict):
        raise FalhaCRM(f"O {nome} mandou uma resposta que não entendi.")
    return dados


def _textos(valor) -> list[str]:
    """Valor de um campo do CRM como lista de textos (opção, lista ou simples)."""
    if valor in (None, ""):
        return []
    if isinstance(valor, list):
        return [t for item in valor for t in _textos(item)]
    if isinstance(valor, dict):
        return [str(valor[c]) for c in ("label", "value", "id") if valor.get(c) not in (None, "")]
    return [str(valor)]


def _marcado(valores: list[str], esperados: list[str]) -> bool:
    alvo = {v.strip().lower() for v in esperados if v.strip()}
    return any(v.strip().lower() in alvo for v in valores)


def _numero(valor) -> int:
    try:
        return int(float(valor))
    except (TypeError, ValueError):
        return 0


def _formatar_cnpj(c: str) -> str:
    return f"{c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:]}"


def _termo(nome: str) -> str:
    """A palavra mais marcante do nome, para a busca do CRM."""
    comuns = {"ltda", "grupo", "empresa", "comercio", "comércio", "industria", "indústria",
              "servicos", "serviços", "brasil", "the"}
    palavras = [p for p in re.findall(r"\w+", nome or "") if len(p) >= 3 and p.lower() not in comuns]
    return max(palavras, key=len)[:60] if palavras else ""


class HubSpot:
    BASE = "https://api.hubapi.com"

    def __init__(self, chave: str, mapa: dict, conta: dict):
        self._cabecalho = {"Authorization": f"Bearer {chave}"}
        self.mapa = mapa
        portal, tela = str(conta.get("portal") or ""), str(conta.get("tela") or "")
        valida = portal.isdigit() and re.fullmatch(r"[a-z0-9.-]+\.hubspot\.com", tela)
        self.conta = {"portal": portal, "tela": tela} if valida else {}

    def _get(self, caminho: str, **params) -> dict:
        return _pedir("hubspot", "GET", self.BASE + caminho, headers=self._cabecalho, params=params)

    def testar(self) -> dict:
        self._get("/crm/v3/objects/companies", limit=1)
        # O endereço da conta só serve para montar o link; sem permissão, segue sem.
        try:
            d = self._get("/account-info/v3/details")
        except FalhaCRM:
            return {}
        portal, tela = str(d.get("portalId") or ""), str(d.get("uiDomain") or "")
        if portal.isdigit() and re.fullmatch(r"[a-z0-9.-]+\.hubspot\.com", tela):
            return {"portal": portal, "tela": tela}
        return {}

    def _buscar(self, grupos: list) -> list:
        campos = ["name", "domain", "website", "hubspot_owner_id", "lifecyclestage",
                  "hs_num_open_deals"]
        campos += [self.mapa[c] for c in ("campo_cliente", "campo_revenda", "campo_cnpj")
                   if self.mapa[c] and self.mapa[c] not in campos]
        d = _pedir("hubspot", "POST", self.BASE + "/crm/v3/objects/companies/search",
                   headers=self._cabecalho,
                   json={"filterGroups": grupos, "properties": campos, "limit": 50})
        return d.get("results") or []

    def buscar(self, alvo: dict) -> list[dict]:
        def grupo(campo, operador, **valor):
            return {"filters": [{"propertyName": campo, "operator": operador, **valor}]}

        fortes = []
        if alvo["dominio"]:
            d = alvo["dominio"]
            fortes += [grupo("domain", "EQ", value=d), grupo("domain", "EQ", value="www." + d),
                       grupo("website", "CONTAINS_TOKEN", value=d),
                       grupo("hs_additional_domains", "CONTAINS_TOKEN", value=d)]
        if alvo["cnpj"] and self.mapa["campo_cnpj"]:
            fortes.append(grupo(self.mapa["campo_cnpj"], "IN",
                                values=[alvo["cnpj"], _formatar_cnpj(alvo["cnpj"])]))
        linhas = self._buscar(fortes[:5]) if fortes else []
        termo = _termo(alvo["nome"])
        if termo:
            linhas += self._buscar([grupo("name", "CONTAINS_TOKEN", value=termo)])
        vistos, saida = set(), []
        for linha in linhas:
            ident = str(linha.get("id") or "")
            if not ident.isdigit() or ident in vistos:
                continue
            vistos.add(ident)
            saida.append(self._registro(ident, linha.get("properties") or {}))
        return saida

    def _registro(self, ident: str, p: dict) -> dict:
        m = self.mapa

        def valores(campo):
            return str(p.get(campo) or "").split(";") if campo and p.get(campo) else []

        if _marcado(valores(m["campo_revenda"]), m["valores_revenda"]):
            situacao = "revenda"
        elif _marcado(valores(m["campo_cliente"]), m["valores_cliente"]):
            situacao = "cliente"
        elif _numero(p.get("hs_num_open_deals")) > 0 or p.get("lifecyclestage") == "opportunity":
            situacao = "em_negociacao"
        else:
            situacao = "cadastrado"
        link = None
        if self.conta.get("portal") and self.conta.get("tela"):
            link = f"https://{self.conta['tela']}/contacts/{self.conta['portal']}/record/0-2/{ident}"
        return {"nome": p.get("name"), "sites": [p.get("domain"), p.get("website")],
                "cnpj": p.get(m["campo_cnpj"]) if m["campo_cnpj"] else None,
                "situacao": situacao, "dono": str(p.get("hubspot_owner_id") or ""), "link": link}

    def responsavel(self, dono: str) -> str | None:
        if not dono.isdigit():
            return None
        d = self._get(f"/crm/v3/owners/{dono}")
        nome = " ".join(x for x in (d.get("firstName"), d.get("lastName")) if x)
        return nome or d.get("email")


class Pipedrive:
    BASE = "https://api.pipedrive.com"
    MAX_DETALHES = 6

    def __init__(self, chave: str, mapa: dict, conta: dict):
        self._cabecalho = {"x-api-token": chave}
        self.mapa = mapa
        empresa = str(conta.get("empresa") or "")
        self.conta = {"empresa": empresa} if re.fullmatch(r"[a-zA-Z0-9-]{1,63}", empresa) else {}

    def _get(self, caminho: str, **params) -> dict:
        return _pedir("pipedrive", "GET", self.BASE + caminho, headers=self._cabecalho,
                      params=params)

    def testar(self) -> dict:
        eu = self._get("/v1/users/me").get("data") or {}
        self._get("/api/v2/organizations", limit=1)
        empresa = str(eu.get("company_domain") or "")
        if re.fullmatch(r"[a-zA-Z0-9-]{1,63}", empresa):
            return {"empresa": empresa}
        return {}

    def buscar(self, alvo: dict) -> list[dict]:
        buscas = []
        if alvo["cnpj"]:
            buscas += [(alvo["cnpj"], "custom_fields"),
                       (_formatar_cnpj(alvo["cnpj"]), "custom_fields")]
        if alvo["dominio"]:
            # O Pipedrive não pesquisa o campo de site; o nome do domínio costuma achar.
            buscas += [(alvo["dominio"], "custom_fields,notes"),
                       (alvo["dominio"].split(".")[0], "name")]
        if _termo(alvo["nome"]):
            buscas.append((_termo(alvo["nome"]), "name"))
        ids = []
        for termo, campos in buscas:
            if len(termo) < 2:
                continue
            d = self._get("/api/v2/organizations/search", term=termo[:100], fields=campos, limit=10)
            for achado in (d.get("data") or {}).get("items") or []:
                ident = (achado.get("item") or {}).get("id")
                if isinstance(ident, int) and ident not in ids:
                    ids.append(ident)
        return [r for r in (self._registro(i) for i in ids[:self.MAX_DETALHES]) if r]

    def _registro(self, ident: int) -> dict | None:
        o = self._get(f"/api/v2/organizations/{ident}",
                      include_fields="open_deals_count,won_deals_count",
                      include_labels="true", include_option_labels="true").get("data")
        if not isinstance(o, dict):
            return None
        m = self.mapa
        campos = o.get("custom_fields") or {}
        etiquetas = _textos(o.get("labels") or o.get("label_ids"))

        def valores(campo):
            return _textos(campos.get(campo)) if campo else etiquetas

        if _marcado(valores(m["campo_revenda"]), m["valores_revenda"]):
            situacao = "revenda"
        elif _numero(o.get("won_deals_count")) > 0 or \
                _marcado(valores(m["campo_cliente"]), m["valores_cliente"]):
            situacao = "cliente"
        elif _numero(o.get("open_deals_count")) > 0:
            situacao = "em_negociacao"
        else:
            situacao = "cadastrado"
        cnpj = _textos(campos.get(m["campo_cnpj"])) if m["campo_cnpj"] else []
        # Sem campo de CNPJ escolhido, qualquer campo com 14 dígitos serve.
        if not cnpj:
            cnpj = [t for v in campos.values() for t in _textos(v)
                    if len(re.sub(r"\D", "", t)) == 14]
        dono = o.get("owner_id")
        link = None
        if self.conta.get("empresa"):
            link = f"https://{self.conta['empresa']}.pipedrive.com/organization/{ident}"
        return {"nome": o.get("name"), "sites": [o.get("website")] + _textos(list(campos.values())),
                "cnpj": cnpj[0] if cnpj else None, "situacao": situacao,
                "dono": str(dono) if isinstance(dono, int) else "", "link": link}

    def responsavel(self, dono: str) -> str | None:
        if not dono.isdigit():
            return None
        d = self._get(f"/v1/users/{dono}").get("data") or {}
        return d.get("name") or d.get("email")


_AMBIENTE = re.compile(r"https://[a-z0-9][a-z0-9-]{0,62}\.crm[0-9]{0,2}\.dynamics\.com")
_GUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
_NOME_FORMATADO = "@OData.Community.Display.V1.FormattedValue"
#: (locatário, aplicativo, ambiente, resumo do segredo) → (token, vence em). Só em memória.
_TOKENS: dict[tuple, tuple[str, float]] = {}


def ambiente_valido(valor) -> str:
    """O endereço oficial do ambiente, sem nada a mais, ou texto vazio."""
    limpo = str(valor or "").strip().lower().removesuffix("/")
    return limpo if _AMBIENTE.fullmatch(limpo) else ""


def _aspas(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


class Dynamics:
    def __init__(self, chave: str, mapa: dict, conta: dict):
        self.ambiente = ambiente_valido(conta.get("ambiente"))
        self.locatario = str(conta.get("locatario") or "").strip().lower()
        self.aplicativo = str(conta.get("aplicativo") or "").strip().lower()
        if not (self.ambiente and _GUID.fullmatch(self.locatario)
                and _GUID.fullmatch(self.aplicativo)):
            raise FalhaCRM("Faltam dados do Dynamics. Grave a conexão de novo.")
        self._segredo = chave
        # Nome de campo entra na consulta: só letras, números e sublinhado.
        self.mapa = {k: (v if not k.startswith("campo_") or re.fullmatch(r"[A-Za-z0-9_]*", str(v))
                         else "") for k, v in mapa.items()}
        self.conta = {"ambiente": self.ambiente, "locatario": self.locatario,
                      "aplicativo": self.aplicativo}
        self._chave_do_token = (self.locatario, self.aplicativo, self.ambiente,
                                hashlib.sha256(chave.encode()).hexdigest())

    def _token(self) -> str:
        guardado = _TOKENS.get(self._chave_do_token)
        if guardado and guardado[1] > time.monotonic():
            return guardado[0]
        try:
            d = _pedir("dynamics", "POST",
                       f"https://login.microsoftonline.com/{self.locatario}/oauth2/v2.0/token",
                       data={"grant_type": "client_credentials", "client_id": self.aplicativo,
                             "client_secret": self._segredo,
                             "scope": f"{self.ambiente}/.default"})
        except FalhaCRM as erro:
            if erro.status in (400, 401, 403):
                raise FalhaCRM("A Microsoft recusou o acesso. Confira o ID do locatário, o ID do "
                               "aplicativo e o segredo (ele pode ter vencido).", 401) from None
            raise
        token = str(d.get("access_token") or "")
        if not token:
            raise FalhaCRM("A Microsoft não devolveu o acesso.")
        dura = max(_numero(d.get("expires_in")) - 120, 0)
        _TOKENS[self._chave_do_token] = (token, time.monotonic() + dura)
        return token

    def _get(self, tabela: str, de_novo: bool = True, **params) -> list[dict]:
        cabecalho = {"Authorization": f"Bearer {self._token()}", "Accept": "application/json",
                     "OData-Version": "4.0", "OData-MaxVersion": "4.0",
                     "Prefer": 'odata.include-annotations="OData.Community.Display.V1.FormattedValue"'}
        try:
            d = _pedir("dynamics", "GET", f"{self.ambiente}/api/data/v9.2/{tabela}",
                       headers=cabecalho, params={f"${k}": v for k, v in params.items()})
        except FalhaCRM as erro:
            if erro.status == 401 and de_novo:          # token vencido antes da hora
                _TOKENS.pop(self._chave_do_token, None)
                return self._get(tabela, de_novo=False, **params)
            if erro.status in (401, 403):
                raise FalhaCRM("O Dynamics não deixou ler. Confira se o usuário de aplicativo foi "
                               "criado com permissão de leitura de contas, contatos, "
                               "oportunidades e leads.", erro.status) from None
            if erro.status == 400:
                raise FalhaCRM("O Dynamics recusou a consulta. Confira os nomes dos campos.",
                               400) from None
            raise
        return d.get("value") or []

    def _opcional(self, tabela: str, **params) -> list[dict]:
        """Ambiente sem o aplicativo de vendas não tem todas as tabelas."""
        try:
            return self._get(tabela, **params)
        except FalhaCRM as erro:
            if erro.status == 404:
                return []
            raise

    def testar(self) -> dict:
        self._get("accounts", select="accountid", top=1)
        for tabela, coluna in (("contacts", "contactid"), ("opportunities", "opportunityid"),
                               ("leads", "leadid")):
            self._opcional(tabela, select=coluna, top=1)
        return self.conta

    def _contas(self, filtro: str) -> list[dict]:
        colunas = ["accountid", "name", "websiteurl", "emailaddress1", "_ownerid_value"]
        colunas += [self.mapa[c] for c in ("campo_cliente", "campo_revenda", "campo_cnpj")
                    if self.mapa[c] and self.mapa[c] not in colunas]
        return self._get("accounts", select=",".join(colunas), filter=filtro, top=25)

    def buscar(self, alvo: dict) -> list[dict]:
        dominio = alvo["dominio"]
        # % _ [ ] são curingas na busca do Dynamics.
        termo = re.sub(r"[%_\[\]]", "", _termo(alvo["nome"]))
        pelo_site = []
        if dominio:
            pelo_site = [f"contains(websiteurl,{_aspas(dominio)})",
                         f"endswith(emailaddress1,{_aspas('@' + dominio)})"]
        fortes = list(pelo_site)
        if alvo["cnpj"] and self.mapa["campo_cnpj"]:
            fortes += [f"{self.mapa['campo_cnpj']} eq {_aspas(v)}"
                       for v in (alvo["cnpj"], _formatar_cnpj(alvo["cnpj"]))]
        contas = self._contas(" or ".join(fortes)) if fortes else []
        if termo:
            contas += self._contas(f"contains(name,{_aspas(termo)})")

        contatos = []
        if dominio:
            contatos = self._opcional(
                "contacts", top=25, filter=f"endswith(emailaddress1,{_aspas('@' + dominio)})",
                select="contactid,fullname,emailaddress1,_parentcustomerid_value,_ownerid_value")
        por_id = {c["accountid"]: c for c in contas if _GUID.fullmatch(str(c.get("accountid")))}
        das_pessoas = {str(p.get("_parentcustomerid_value")) for p in contatos}
        faltam = sorted(i for i in das_pessoas if _GUID.fullmatch(i) and i not in por_id)[:10]
        achadas_por_pessoa = set()
        if faltam:
            for c in self._contas(" or ".join(f"accountid eq {i}" for i in faltam)):
                por_id[c["accountid"]] = c
                achadas_por_pessoa.add(c["accountid"])

        negocios = {}
        ids = list(por_id)[:25]
        if ids:
            filtro = " or ".join(f"_parentaccountid_value eq {i} or _customerid_value eq {i}"
                                 for i in ids)
            for o in self._opcional("opportunities", filter=filtro, top=200,
                                    select="statecode,_parentaccountid_value,_customerid_value"):
                for i in {o.get("_parentaccountid_value"), o.get("_customerid_value")}:
                    negocios.setdefault(i, set()).add(o.get("statecode"))

        saida = []
        for ident, c in por_id.items():
            r = self._registro("account", ident, c.get("name"), c,
                               self._situacao(c, negocios.get(ident, set())))
            if ident in achadas_por_pessoa:        # contato com e-mail do site da empresa
                r["sites"].append(dominio)
            if self.mapa["campo_cnpj"]:
                r["cnpj"] = c.get(self.mapa["campo_cnpj"])
            saida.append(r)
        for p in contatos:
            if str(p.get("_parentcustomerid_value")) not in por_id:
                r = self._registro("contact", p.get("contactid"), p.get("fullname"), p,
                                   "cadastrado")
                saida.append(r)
                break
        leads = list(pelo_site) + ([f"contains(companyname,{_aspas(termo)})"] if termo else [])
        if leads:
            for x in self._opcional(
                    "leads", top=25, filter=" or ".join(leads),
                    select="leadid,companyname,websiteurl,emailaddress1,_ownerid_value"):
                saida.append(self._registro("lead", x.get("leadid"), x.get("companyname"), x,
                                            "cadastrado"))
        return saida

    def _situacao(self, conta: dict, estados: set) -> str:
        def valores(campo):
            if not campo:
                return []
            return _textos(conta.get(campo)) + _textos(conta.get(campo + _NOME_FORMATADO))

        if _marcado(valores(self.mapa["campo_revenda"]), self.mapa["valores_revenda"]):
            return "revenda"
        if 1 in estados or _marcado(valores(self.mapa["campo_cliente"]),
                                    self.mapa["valores_cliente"]):
            return "cliente"                        # oportunidade ganha
        return "em_negociacao" if 0 in estados else "cadastrado"

    def _registro(self, tabela, ident, nome, linha, situacao) -> dict:
        email = str(linha.get("emailaddress1") or "")
        link = None
        if _GUID.fullmatch(str(ident)):
            link = f"{self.ambiente}/main.aspx?etn={tabela}&pagetype=entityrecord&id={ident}"
        return {"nome": nome, "sites": [linha.get("websiteurl"), email.rpartition("@")[2]],
                "cnpj": None, "situacao": situacao,
                "dono": str(linha.get("_ownerid_value" + _NOME_FORMATADO) or ""), "link": link}

    def responsavel(self, dono: str) -> str | None:
        return dono or None                         # o nome já vem na consulta


def conector(provedor: str, chave: str, mapa: dict, conta: dict):
    classe = {"hubspot": HubSpot, "pipedrive": Pipedrive, "dynamics": Dynamics}[provedor]
    return classe(chave, {**MAPA_PADRAO[provedor], **(mapa or {})}, conta or {})
