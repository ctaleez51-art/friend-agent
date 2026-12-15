-- 크레딧 원장. 0001_init.sql 다음에 실행한다.
-- Supabase 대시보드의 SQL Editor에 붙여 넣어 실행하거나, supabase CLI로 적용한다.
--
-- 원장은 크레딧이 늘고 준 기록을 한 줄씩 쌓기만 한다. 잔액은 그 사용자의 delta 합계다.
-- 잘못 차감했으면 줄을 지우지 않고 되돌리는 줄(+1)을 새로 쌓는다.
-- ref 를 유일하게 두어 같은 일(가입 무료 크레딧, 같은 메시지 차감, 같은 결제 충전)이 두 번 기록되지 않게 한다.
-- 내 데이터 전체 삭제(DELETE /api/data)는 이 테이블을 지우지 않는다. 지우면 가입 무료 크레딧을 다시 받을 수 있다.

create table if not exists public.credit_ledger (
  id bigint generated always as identity primary key,
  user_id uuid not null references auth.users (id) on delete cascade,
  delta integer not null check (delta <> 0),   -- +면 늘어남, -면 줄어듦
  reason text not null,                        -- 가입 무료 크레딧, 메시지, 답 실패 되돌림, 결제 충전 등
  ref text not null unique,                    -- signup:사용자ID, chat:요청ID, refund:요청ID, order:주문번호
  created_at timestamptz not null default now()
);
create index if not exists credit_ledger_user_id_idx on public.credit_ledger (user_id, id);

-- RLS 를 켜고 정책은 만들지 않는다. 서버(secret key)만 읽고 쓴다.
alter table public.credit_ledger enable row level security;

-- 잔액: 원장의 delta 합계
create or replace function public.credit_balance(p_user_id uuid)
returns integer
language sql
stable
as $$
  select coalesce(sum(delta), 0)::integer from public.credit_ledger where user_id = p_user_id;
$$;

-- 차감: 잔액 확인과 -1 기록을 한 번에 한다. 성공하면 남은 잔액, 잔액이 모자라면 -1 을 돌려준다.
-- 같은 사용자의 요청 두 개가 동시에 와도, 사용자별 잠금(pg_advisory_xact_lock) 때문에
-- 뒤의 요청은 앞의 차감이 끝난 뒤의 잔액을 본다. 잠금은 이 호출(트랜잭션)이 끝나면 풀린다.
create or replace function public.spend_credit(p_user_id uuid, p_ref text, p_reason text default '메시지')
returns integer
language plpgsql
as $$
declare
  v_balance integer;
begin
  perform pg_advisory_xact_lock(hashtextextended('credit:' || p_user_id::text, 0));
  select coalesce(sum(delta), 0) into v_balance from public.credit_ledger where user_id = p_user_id;
  if v_balance < 1 then
    return -1;
  end if;
  insert into public.credit_ledger (user_id, delta, reason, ref) values (p_user_id, -1, p_reason, p_ref);
  return v_balance - 1;
end;
$$;

-- public 스키마의 함수는 기본으로 누구나(anon, authenticated 포함) /rest/v1/rpc/ 로 부를 수 있다.
-- 브라우저가 남의 잔액을 읽거나 크레딧을 빼지 못하게, 서버가 쓰는 service_role 만 실행할 수 있게 한다.
revoke execute on function public.credit_balance(uuid) from public, anon, authenticated;
revoke execute on function public.spend_credit(uuid, text, text) from public, anon, authenticated;
grant execute on function public.credit_balance(uuid) to service_role;
grant execute on function public.spend_credit(uuid, text, text) to service_role;
