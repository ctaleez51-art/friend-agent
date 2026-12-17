-- 크레딧 결제 주문. 0002_credits.sql 다음에 실행한다.
-- Supabase 대시보드의 SQL Editor에 붙여 넣어 실행하거나, supabase CLI로 적용한다.
--
-- 결제를 시작하기 전에 서버가 주문을 "대기(pending)"로 저장해 둔다.
-- 승인할 때 브라우저가 보낸 금액을 이 줄의 amount 와 비교하고, 같을 때만 토스페이먼츠 승인 API를 부른다.
-- 금액과 크레딧 수는 서버의 상품표에서 정한 값이고, 브라우저가 보낸 값을 쓰지 않는다.

create table if not exists public.orders (
  id bigint generated always as identity primary key,
  order_id text not null unique,               -- 토스페이먼츠에 보내는 주문 번호(무작위, 6~64자)
  user_id uuid not null references auth.users (id) on delete cascade,
  product_id text not null,
  amount integer not null check (amount > 0),  -- 원
  credits integer not null check (credits > 0),
  status text not null default 'pending' check (status in ('pending', 'paid', 'failed')),
  payment_key text,                            -- 승인에 성공한 결제의 paymentKey(토스페이먼츠가 준 값 그대로, 최대 200자)
  approved_at timestamptz,                     -- 토스페이먼츠가 승인한 시각
  created_at timestamptz not null default now()
);
create index if not exists orders_user_id_idx on public.orders (user_id, id);

-- RLS 를 켜고 정책은 만들지 않는다. 서버(secret key)만 읽고 쓴다.
alter table public.orders enable row level security;
