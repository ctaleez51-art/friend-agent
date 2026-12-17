-- 사용자가 직접 하는 환불. 0003_orders.sql 다음에 실행한다.
-- Supabase 대시보드의 SQL Editor에 붙여 넣어 실행하거나, supabase CLI로 적용한다.
--
-- 주문 상태에 '환불됨(refunded)'과, 결제창을 닫고 떠난 대기 주문을 정리할 때 쓸 '만료(expired)'를 더한다.
-- 환불한 금액과 시각을 주문에 남긴다. 환불로 빠진 크레딧은 credit_ledger 에 refund:주문번호 참조의 - 줄로 남는다.

alter table public.orders drop constraint if exists orders_status_check;
alter table public.orders add constraint orders_status_check
  check (status in ('pending', 'paid', 'failed', 'refunded', 'expired'));

alter table public.orders add column if not exists refund_amount integer check (refund_amount >= 0);  -- 돌려준 금액(원)
alter table public.orders add column if not exists refunded_at timestamptz;                           -- 토스페이먼츠가 취소한 시각
