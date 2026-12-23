"""
Contato pago no Lusha: revelar, guardar e salvar no CRM.

O dado fica em `Reveal.contacts`, que é só de quem pagou. Nunca entra na base
comum de pessoas: a linha de `Person` criada aqui não leva nome nem empresa. A
equipe passa a ver quando a pessoa salva o contato no CRM.
"""
import hashlib
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional

from sqlalchemy import String, cast, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.database import CreditEntry, Member, Person, Reveal
from services import creditos
from services.creditos import Compra, Recusa
from services.people import optout
from services.people.identity import dedupe_key, linkedin_slug
from services.providers import lusha, lusha_prospecting

CAMPOS = ("emails", "phones")
OPERACAO = {"emails": "email", "phones": "phone"}
PRECO = {"emails": lusha_prospecting.PRICING["revealEmail"]["credits"],
         "phones": lusha_prospecting.PRICING["revealPhone"]["credits"]}
REMOVIDO = "Este contato pediu para sair da base e não pode ser exibido."
NADA_ENCONTRADO = "A Lusha não tinha e-mail nem telefone para este contato."


@dataclass
class Pedido:
    id: str
    linkedin_url: Optional[str] = None
    description: Optional[str] = None
    lead_id: Optional[int] = None
    #: O que dá para revelar e por quanto.
    costs: Dict[str, int] = field(default_factory=lambda: dict(PRECO))


@dataclass
class Revelacao:
    pessoas: Dict[str, dict]
    credits: int = 0
    warning: Optional[str] = None
    #: Contatos que o Lusha não encontrou agora. Os que faltam sem estar aqui foram removidos.
    nao_achados: set = field(default_factory=set)


def custos(can_reveal: Optional[list]) -> Dict[str, int]:
    """`canReveal` do Lusha → {campo: créditos}. Sem a lista, vale a tabela de preços."""
    if not can_reveal:
        return dict(PRECO)
    saida: Dict[str, int] = {}
    for item in can_reveal:
        campo = item.get("field") if isinstance(item, dict) else None
        if campo in CAMPOS:
            valor = item.get("credits")
            saida[campo] = max(saida.get(campo, 0), PRECO[campo] if valor is None else valor)
    return saida


# ── Guardar e ler ────────────────────────────────────────────────────────────
def _marca(user_id: str, identidade: str) -> str:
    return hashlib.sha256(f"{user_id}:{identidade}".encode()).hexdigest()[:40]


def _campos(dados: Optional[dict]) -> set:
    if not dados:
        return set()
    return set(dados.get("fields") or [c for c in CAMPOS if dados.get(c)])


def _slug(url: Optional[str]) -> Optional[str]:
    return linkedin_slug(url) if url and "linkedin.com/in/" in url.lower() else None


def _tem_slug(slug: str):
    return cast(Reveal.contacts, String).contains(f'"linkedin_slug": "{slug}"', autoescape=True)


def guardados(db: Session, user_id: str, pedidos: Iterable[Pedido]) -> Dict[str, dict]:
    """O que esta pessoa já pagou, inclusive pela extensão. Uma consulta para a lista toda."""
    marcas = {f"lusha:{_marca(user_id, p.id)}": p.id for p in pedidos}
    slugs = {s: p.id for p in pedidos if (s := _slug(p.linkedin_url))}
    if not marcas:
        return {}
    linhas = (db.query(Person.dedupe_key, Person.linkedin_slug, Reveal.contacts)
              .join(Reveal, Reveal.person_id == Person.id)
              .filter(Reveal.user_id == user_id, Reveal.contacts.isnot(None),
                      or_(Person.dedupe_key.in_(list(marcas)), Person.linkedin_slug.in_(list(slugs)),
                          *(_tem_slug(s) for s in slugs)))
              .order_by(Reveal.id).all())
    achados: Dict[str, dict] = {}
    for chave, slug, contatos in linhas:
        if contatos:
            alvo = (marcas.get(chave) or slugs.get(slug)
                    # Comprado pela busca, o LinkedIn só fica junto do dado pago.
                    or slugs.get(contatos.get("linkedin_slug")))
            achados[alvo] = _juntar(achados.get(alvo), contatos)
    return achados


def por_linkedin(db: Session, user_id: str, slug: Optional[str]) -> Optional[dict]:
    """O que esta pessoa pagou pela busca ou pela ficha, para a extensão não cobrar de novo."""
    if not slug:
        return None
    return next((c for (c,) in db.query(Reveal.contacts).filter(
        Reveal.user_id == user_id, _tem_slug(slug)).order_by(Reveal.id.desc()) if c), None)


def _juntar(antes: Optional[dict], novo: dict) -> dict:
    if not antes:
        return dict(novo)
    junto = {**antes, **{k: v for k, v in novo.items() if v and k not in (*CAMPOS, "fields")}}
    for campo, chave in (("emails", "email"), ("phones", "e164")):
        vistos = {i.get(chave) for i in antes.get(campo) or []}
        junto[campo] = (antes.get(campo) or []) + [
            i for i in novo.get(campo) or [] if i.get(chave) not in vistos]
    junto["fields"] = sorted(_campos(antes) | _campos(novo))
    return junto


def _pessoa(db: Session, marca: str) -> Person:
    chave = f"lusha:{marca}"
    pessoa = db.query(Person).filter(Person.dedupe_key == chave).first()
    if pessoa is None:
        try:
            with db.begin_nested():
                pessoa = Person(dedupe_key=chave, source="lusha")
                db.add(pessoa)
        except IntegrityError:
            pessoa = db.query(Person).filter(Person.dedupe_key == chave).one()
    return pessoa


def guardar(db: Session, user_id: str, identidade: str, dados: dict, campos: Iterable[str]) -> None:
    """Não faz commit: entra na mesma transação que fecha o extrato."""
    pessoa = _pessoa(db, _marca(user_id, identidade))
    dados = {**dados, "fields": sorted(campos), "linkedin_slug": _slug(dados.get("linkedin_url"))}
    linha = (db.query(Reveal).filter(Reveal.user_id == user_id, Reveal.person_id == pessoa.id)
             .with_for_update().populate_existing().first())
    if linha is None:
        linha = Reveal(user_id=user_id, person_id=pessoa.id, provider_chain=["lusha"])
        db.add(linha)
    linha.contacts = _juntar(linha.contacts, dados)
    linha.found_email = bool(linha.contacts.get("emails"))
    linha.found_phone = bool(linha.contacts.get("phones"))
    linha.kind = "both" if len(linha.contacts["fields"]) == 2 else (
        "email" if "emails" in linha.contacts["fields"] else "phone")


def sem_bloqueados(db: Session, itens: Dict[str, dict]) -> Dict[str, dict]:
    """Tira o que foi removido por pedido. Pessoa bloqueada pelo LinkedIn sai inteira."""
    pares = []
    for d in itens.values():
        pares += [("email", e["email"]) for e in d.get("emails") or []]
        pares += [("phone", p["e164"]) for p in d.get("phones") or []]
        if slug := d.get("linkedin_slug") or _slug(d.get("linkedin_url")):
            pares.append(("linkedin", slug))
    fora = optout.blocked_hashes(db, pares) if pares else set()

    def livre(tipo, valor):
        return optout.hash_value(tipo, valor) not in fora

    return {i: {**d, "emails": [e for e in d.get("emails") or [] if livre("email", e["email"])],
                "phones": [p for p in d.get("phones") or [] if livre("phone", p["e164"])]}
            for i, d in itens.items()
            if not (s := d.get("linkedin_slug") or _slug(d.get("linkedin_url")))
            or livre("linkedin", s)}


def que_falta(pedido: Pedido, pago: Optional[dict]) -> Pedido:
    """
    O pedido só com o que ainda não foi pago. Comprado em parte pela busca, o
    resto sai pelo código do Lusha, que cobra um campo de cada vez.
    """
    if not pago:
        return pedido
    codigo = pago.get("lusha_id")
    tem = _campos(pago) if codigo or not pedido.id.startswith(("li:", "nm:")) else set(CAMPOS)
    return replace(pedido, id=codigo or pedido.id,
                   costs={c: v for c, v in pedido.costs.items() if c not in tem})


def ja_pagos(db: Session, user_id: str, pedidos: List[Pedido]) -> Dict[str, dict]:
    return sem_bloqueados(db, guardados(db, user_id, pedidos))


# ── Revelar ──────────────────────────────────────────────────────────────────
def _chave(user_id: str, identidade: str, campo: str) -> str:
    return f"reveal:{_marca(user_id, identidade)}:{campo}"


def _identidades(pedido: Pedido, dados: Optional[dict]) -> set:
    """A compra pode ter sido feita pelo código do Lusha ou pelo LinkedIn."""
    nomes = {pedido.id, (dados or {}).get("lusha_id")}
    if slug := _slug(pedido.linkedin_url):
        nomes.add(dedupe_key(slug, None, None))
    return nomes - {None}


def no_crm(db: Session, membro: Member, pedidos: Iterable[Pedido],
           pagos: Dict[str, dict]) -> Dict[str, int]:
    """Quais contatos pagos esta pessoa já salvou: {pedido: contato do CRM}."""
    chaves = {_chave(membro.user_id, i, c): p.id for p in pedidos
              for i in _identidades(p, pagos.get(p.id)) for c in CAMPOS}
    if not chaves:
        return {}
    return {chaves[k]: contato for k, contato in db.query(CreditEntry.key, CreditEntry.contact_id)
            .filter(CreditEntry.org_id == membro.org_id, CreditEntry.key.in_(list(chaves)),
                    CreditEntry.contact_id.isnot(None))}


def anotar_no_extrato(db: Session, membro: Member, pedido: Pedido, dados: dict, contact_id: int,
                      lead_id: Optional[int]) -> None:
    db.query(CreditEntry).filter(
        CreditEntry.org_id == membro.org_id,
        CreditEntry.key.in_([_chave(membro.user_id, i, c)
                             for i in _identidades(pedido, dados) for c in CAMPOS]),
    ).update({CreditEntry.contact_id: contact_id, CreditEntry.lead_id: lead_id},
             synchronize_session=False)


def _repartir(contato: dict, campos: Iterable[str], preco: Dict[str, int]) -> Dict[str, int]:
    return {c: preco.get(c, PRECO[c]) if contato.get(c) else 0 for c in campos}


def _descricao(contato: dict) -> str:
    return " · ".join(t for t in (contato.get("name"), contato.get("company_name")) if t)[:200] or "Contato"


def revelar(db: Session, membro: Member, api_key: Optional[str], pedidos: List[Pedido],
            campos: Iterable[str] = CAMPOS, confirmado: Optional[int] = None) -> Revelacao:
    """
    Compra o que falta e devolve tudo o que a pessoa tem direito a ver. Com mais
    de um contato, `confirmado` é obrigatório e precisa cobrir o total daqui.
    """
    user_id = membro.user_id
    por_id = {p.id: p for p in pedidos}
    tem = guardados(db, user_id, pedidos)
    liberados = sem_bloqueados(db, {p.id: {"linkedin_url": p.linkedin_url} for p in pedidos})
    compras = {}
    for p in pedidos:
        if p.id in liberados:
            for campo in campos:
                if campo in p.costs and campo not in _campos(tem.get(p.id)):
                    compras[_chave(user_id, p.id, campo)] = (p, campo)

    total = sum(p.costs[campo] for p, campo in compras.values())
    if total > (confirmado if confirmado is not None else total if len(por_id) == 1 else 0):
        raise Recusa(409, f"O total é de {total} créditos. Confirme para continuar.", credits=total)
    if compras and not api_key:
        raise Recusa(422, creditos.SEM_CHAVE)

    linhas, _ = creditos.reservar(db, membro, [
        Compra(chave, OPERACAO[campo], p.costs[campo], p.description, p.lead_id)
        for chave, (p, campo) in compras.items()])

    # Quem precisa dos mesmos campos vai na mesma chamada.
    faltam: Dict[str, List[str]] = {}
    for chave in linhas:
        p, campo = compras[chave]
        faltam.setdefault(p.id, []).append(campo)
    grupos: Dict[tuple, List[str]] = {}
    for i, lista in faltam.items():
        grupos.setdefault(tuple(sorted(lista)), []).append(i)

    gastos, aviso, chegaram, nao_achados = 0, None, 0, set()
    for pedidos_campos, ids in grupos.items():
        entradas = {(i, c): linhas[_chave(user_id, i, c)] for i in ids for c in pedidos_campos}
        erro: dict = {}
        resposta = lusha_prospecting.enrich_contacts(
            # Fornecedor de fora cobraria por fora do custo que a tela mostrou.
            api_key, ids, reveal=list(pedidos_campos), waterfall_enabled=False, erro_out=erro)
        if resposta is None:
            if "status" in erro and erro["status"] is None:
                aviso = creditos.SEM_RESPOSTA
            else:
                creditos.falhar(db, entradas.values())
                aviso = erro.get("mensagem") or lusha_prospecting.erro_legivel(None)
            continue

        vieram = {c["lusha_contact_id"]: c for c in resposta.get("contacts") or []
                  if c.get("lusha_contact_id") in por_id and not c.get("error")}
        parte = {i: _repartir(c, pedidos_campos, por_id[i].costs) for i, c in vieram.items()}
        calculado = sum(sum(v.values()) for v in parte.values())
        cobrado = resposta.get("credits")
        if parte and cobrado is not None and cobrado != calculado:
            # O extrato fecha com o que o Lusha disse ter cobrado.
            sobra = cobrado - calculado
            for v in reversed(parte.values()):
                for c in v:
                    novo = max(0, v[c] + sobra)
                    sobra -= novo - v[c]
                    v[c] = novo
        livres = sem_bloqueados(db, {i: {
            "lusha_id": i, "name": c.get("name"), "title": c.get("title"),
            "company_name": c.get("company_name"), "company_domain": c.get("company_domain"),
            "location": c.get("location"),
            "linkedin_url": c.get("linkedin_url") or por_id[i].linkedin_url,
            "emails": c.get("emails") or [], "phones": c.get("phones") or [],
        } for i, c in vieram.items()})
        for i, contato in vieram.items():
            if i in livres:
                guardar(db, user_id, i, livres[i], pedidos_campos)
            for c in pedidos_campos:
                creditos.concluir(db, entradas[i, c], parte[i][c],
                                  _descricao(contato) if i in livres else "Contato removido")
        db.commit()
        gasto = sum(sum(v.values()) for v in parte.values())
        creditos.descontar(api_key, gasto)
        gastos, chegaram = gastos + gasto, chegaram + len(vieram)
        if perdidas := [linha for (i, _), linha in entradas.items() if i not in vieram]:
            creditos.falhar(db, perdidas)
            nao_achados |= set(ids) - set(vieram)

    pessoas = ja_pagos(db, user_id, pedidos)
    if aviso and not chegaram and not pessoas:
        raise Recusa(502, aviso)
    return Revelacao(pessoas, gastos, aviso, nao_achados)


# ── Procurar pelo nome (extensão e ficha) ────────────────────────────────────
def identidade_do_nome(full_name: Optional[str], domain: Optional[str],
                       company_name: Optional[str], linkedin_url: Optional[str]) -> str:
    return dedupe_key(_slug(linkedin_url), full_name, domain) or f"nm:{full_name}@{company_name}"


def procurar(db: Session, membro: Member, api_key: str, *, lead_id: Optional[int] = None,
             **pessoa) -> Optional[dict]:
    """
    Consulta o Lusha por nome ou LinkedIn. Fecha o extrato sem commit: quem
    chama guarda o dado e grava os dois juntos. None quando não achou ou quando
    a compra já foi feita antes. Levanta Recusa sem gastar.
    """
    identidade = identidade_do_nome(pessoa.get("full_name"), pessoa.get("domain"),
                                    pessoa.get("company_name"), pessoa.get("linkedin_url"))
    chaves = {c: _chave(membro.user_id, identidade, c) for c in CAMPOS}
    linhas, prontas = creditos.reservar(db, membro, [
        Compra(chaves[c], OPERACAO[c], PRECO[c], pessoa.get("full_name"), lead_id)
        for c in CAMPOS])
    if prontas:
        creditos.falhar(db, linhas.values())
        return None
    erro: dict = {}
    achado = lusha.find_contacts(**pessoa, api_key=api_key, erro_out=erro)
    if achado is None:
        if erro.get("sem_resposta"):
            raise Recusa(502, creditos.SEM_RESPOSTA)
        creditos.falhar(db, linhas.values())
        if erro.get("status") not in (None, 200, 404):
            raise Recusa(502, lusha_prospecting.erro_legivel(erro["status"]))
        return None
    parte = {c: PRECO[c] * len(achado.get(c) or []) for c in CAMPOS}
    if achado.get("credits") is not None:
        parte["emails"] = min(parte["emails"], achado["credits"])
        parte["phones"] = achado["credits"] - parte["emails"]
    for c in CAMPOS:
        creditos.concluir(db, linhas[chaves[c]], parte[c])
    creditos.descontar(api_key, sum(parte.values()))
    return {**achado, "credits": sum(parte.values())}
