"""오래된 대기 주문 정리(대사). Cloud Run Job 이 하루 한 번 `python -m app.reconcile` 로 실행한다.

만든 지 30분이 지난 대기(pending) 주문만 본다.
- paymentKey 가 있으면(승인 API를 부르기 직전에 적어 둔 값) 토스페이먼츠 paymentKey 결제 조회로 확인한다.
  승인(DONE)이고 주문번호·금액이 맞으면 주문을 완료로 바꾸고 크레딧을 지급한다(order:주문번호 참조라 두 번 안 쌓인다).
  그 밖의 상태나 없는 결제(404)는 만료로 바꾼다. 조회가 다른 이유로 실패하면 건너뛰고 다음 실행에 다시 본다.
- paymentKey 가 없으면 사용자가 결제 인증까지 가지 않은 주문이다. 우리 서버가 승인하지 않으면 결제가 될 수 없으므로
  조회 없이 만료로 바꾼다.
토스페이먼츠는 인증 후 30분 안에 승인하지 않은 결제를 자동 만료(EXPIRED)한다.
근거: https://docs.tosspayments.com/reference#paymentkey로-결제-조회, Payment 객체의 status 설명.

로그에는 개수와 주문번호만 남긴다. paymentKey 전체와 시크릿 키는 남기지 않는다.
필요한 환경변수: SUPABASE_URL, SUPABASE_SECRET_KEY, TOSS_SECRET_KEY (시크릿 둘은 Secret Manager 에서 이름으로 연결)
"""
import os
import sys
from datetime import datetime, timedelta, timezone

from app import payments
from app.logs import log

STALE_AFTER = timedelta(minutes=30)


def reconcile(store, secret_key, now):
    counts = {"checked": 0, "paid": 0, "expired": 0, "skipped": 0}
    for o in store.stale_pending_orders(now - STALE_AFTER):
        counts["checked"] += 1
        uid, oid = o["user_id"], o["order_id"]
        if not o.get("payment_key"):
            counts["expired"] += store.finish_order(uid, oid, "expired")
            continue
        try:
            p = payments.get_payment(secret_key, o["payment_key"])
        except payments.TossError as error:
            if error.status == 404:  # 토스페이먼츠에 없는 결제
                counts["expired"] += store.finish_order(uid, oid, "expired")
            else:
                counts["skipped"] += 1
                log("WARNING", "대기 주문 조회 실패, 다음 실행에 다시 봄", order_id=oid, code=error.code, status=error.status)
            continue
        if p.get("status") == "DONE":
            if p.get("orderId") != oid or p.get("totalAmount") != o["amount"]:
                counts["skipped"] += 1
                log("WARNING", "승인된 결제가 주문과 맞지 않음", order_id=oid)
                continue
            approved_at = datetime.fromisoformat(p["approvedAt"]) if p.get("approvedAt") else now
            if store.finish_order(uid, oid, "paid", payment_key=o["payment_key"], approved_at=approved_at):
                store.add_credit(uid, o["credits"], "결제 충전", f"order:{oid}")
                counts["paid"] += 1
                log("INFO", "승인됐지만 기록이 없던 주문을 완료로 바꿈", order_id=oid)
        else:
            counts["expired"] += store.finish_order(uid, oid, "expired")
    log("INFO", "대기 주문 정리", **counts)
    return counts


def main():
    from app.store.supabase_store import SupabaseStore
    missing = [k for k in ("SUPABASE_URL", "SUPABASE_SECRET_KEY", "TOSS_SECRET_KEY") if not os.environ.get(k)]
    if missing:
        log("ERROR", "대기 주문 정리에 필요한 환경변수가 없습니다", missing=missing)
        sys.exit(1)
    store = SupabaseStore(os.environ["SUPABASE_URL"].rstrip("/"), os.environ["SUPABASE_SECRET_KEY"])
    reconcile(store, os.environ["TOSS_SECRET_KEY"], datetime.now(timezone.utc))


if __name__ == "__main__":
    main()
