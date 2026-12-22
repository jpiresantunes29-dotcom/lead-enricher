"""
Verificação em duas etapas: a recusa no servidor.

O token do Supabase diz como a pessoa entrou (`aal`), mas não se ela ativou as
duas etapas. Quem diz isso é o gancho de token do Supabase (`SQL_DO_GANCHO`),
que grava o claim `duas_etapas` dentro do próprio token assinado. Assim o
servidor decide sem consultar nada. Sem o gancho ligado no painel, o claim não
existe e o servidor não exige o código.
"""
from fastapi import HTTPException

CLAIM = "duas_etapas"
CABECALHO = "X-Duas-Etapas"
MENSAGEM = "Digite o código da verificação em duas etapas para continuar."

# Rodar no SQL Editor do Supabase e depois ligar em
# Authentication > Hooks > Customize Access Token (Postgres).
SQL_DO_GANCHO = """
create or replace function public.gancho_duas_etapas(event jsonb)
returns jsonb
language plpgsql
stable
set search_path = ''
as $$
begin
  return jsonb_build_object('claims', jsonb_set(
    event->'claims', '{duas_etapas}',
    to_jsonb(exists(
      select 1 from auth.mfa_factors f
      where f.user_id = (event->>'user_id')::uuid and f.status = 'verified'
    ))
  ));
end;
$$;

grant usage on schema public to supabase_auth_admin;
grant execute on function public.gancho_duas_etapas to supabase_auth_admin;
revoke execute on function public.gancho_duas_etapas from authenticated, anon, public;
"""


def falta_o_codigo(claims: dict) -> bool:
    return claims.get(CLAIM) is True and claims.get("aal") != "aal2"


def exigir(claims: dict) -> dict:
    """Recebe os claims já verificados e devolve os mesmos, ou recusa com 403."""
    if falta_o_codigo(claims):
        raise HTTPException(status_code=403, detail=MENSAGEM, headers={CABECALHO: "1"})
    return claims
