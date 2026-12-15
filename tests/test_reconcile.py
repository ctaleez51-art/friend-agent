"""오래된 대기 주문 정리(12노드 더 해 보기 2). 토스페이먼츠 결제 조회(payments.get_payment)는 가짜로 바꿔 끼운다."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import payments
from app.reconcile import reconcile
from app.store.memory_store import MemoryStore

NOW = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def toss(monkeypatch):
    """paymentKey → 돌려줄 결과(dict 면 Payment 객체, TossError 면 오류). 부른 paymentKey 를 calls 에 남긴다."""
    answers, calls = {}, []

    def fake_get_payment(secret_key, payment_key):
        calls.append(payment_key)
        answer = answers[payment_key]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(payments, "get_payment", fake_get_payment)
    return answers, calls


def pending(store, minutes_ago, payment_key=None, uid="u1"):
    oid = f"order_{uuid.uuid4().hex}"
    store.add_order(uid, oid, "credits_100", 1000, 100)
    store.orders[oid]["created_at"] = NOW - timedelta(minutes=minutes_ago)
    if payment_key:
        store.attach_payment_key(uid, oid, payment_key)
    return oid


def done(oid, amount=1000):
    return {"status": "DONE", "orderId": oid, "totalAmount": amount, "approvedAt": "2026-12-16T12:00:00+09:00"}


def test_recent_pending_orders_are_left_alone(store, toss):
    """만든 지 30분이 안 된 대기 주문은 건드리지 않는다."""
    oid = pending(store, 10, payment_key="pk1")
    assert reconcile(store, "sk", NOW)["checked"] == 0
    assert store.get_order("u1", oid)["status"] == "pending" and toss[1] == []


def test_pending_without_payment_key_expires_without_lookup(store, toss):
    """paymentKey 가 없으면(인증까지 안 감) 조회 없이 만료."""
    oid = pending(store, 40)
    assert reconcile(store, "sk", NOW)["expired"] == 1
    assert store.get_order("u1", oid)["status"] == "expired" and toss[1] == []


def test_approved_but_unrecorded_order_gets_credits_once(store, toss):
    """토스는 승인했는데 기록이 없던 주문 → 완료 + 크레딧. 다시 돌려도 크레딧은 한 번."""
    answers, _ = toss
    oid = pending(store, 40, payment_key="pk2")
    answers["pk2"] = done(oid)
    assert reconcile(store, "sk", NOW)["paid"] == 1
    assert reconcile(store, "sk", NOW)["checked"] == 0  # 이제 대기가 아니다
    o = store.get_order("u1", oid)
    assert o["status"] == "paid" and o["approved_at"] is not None
    assert store.credit_balance("u1") == 100


def test_not_approved_payment_expires(store, toss):
    """조회 결과가 승인(DONE)이 아니면(예: EXPIRED) 만료, 크레딧 없음."""
    answers, _ = toss
    oid = pending(store, 40, payment_key="pk3")
    answers["pk3"] = {"status": "EXPIRED", "orderId": oid, "totalAmount": 1000}
    assert reconcile(store, "sk", NOW)["expired"] == 1
    assert store.get_order("u1", oid)["status"] == "expired" and store.credit_balance("u1") == 0


def test_payment_not_found_expires(store, toss):
    answers, _ = toss
    oid = pending(store, 40, payment_key="pk4")
    answers["pk4"] = payments.TossError(404, "NOT_FOUND_PAYMENT", "존재하지 않는 결제 정보 입니다.")
    assert reconcile(store, "sk", NOW)["expired"] == 1
    assert store.get_order("u1", oid)["status"] == "expired"


def test_lookup_error_is_skipped_and_retried_later(store, toss):
    """조회가 404 가 아닌 이유로 실패하면 대기 그대로 두고 다음 실행에 다시 본다."""
    answers, _ = toss
    oid = pending(store, 40, payment_key="pk5")
    answers["pk5"] = payments.TossError(500, "FAILED_INTERNAL_SYSTEM_PROCESSING", "")
    assert reconcile(store, "sk", NOW)["skipped"] == 1
    assert store.get_order("u1", oid)["status"] == "pending"


def test_done_with_wrong_amount_is_not_credited(store, toss):
    """승인됐어도 주문번호·금액이 주문과 다르면 크레딧을 주지 않고 건너뛴다."""
    answers, _ = toss
    oid = pending(store, 40, payment_key="pk6")
    answers["pk6"] = done(oid, amount=100)
    assert reconcile(store, "sk", NOW)["skipped"] == 1
    assert store.credit_balance("u1") == 0 and store.get_order("u1", oid)["status"] == "pending"


def test_confirm_saves_payment_key_before_calling_toss(monkeypatch):
    """승인 API를 부르는 순간 주문에는 이미 paymentKey 가 적혀 있다."""
    from fastapi.testclient import TestClient
    from app.auth import User
    from app.main import app, current_user, store as app_store

    uid = f"rec-{uuid.uuid4().hex[:8]}"
    app.dependency_overrides[current_user] = lambda: User(uid, anonymous=True)
    client = TestClient(app)
    seen = {}

    def fake_confirm(secret_key, payment_key, order_id, amount, idempotency_key):
        seen["saved"] = app_store.get_order(uid, order_id)["payment_key"]
        raise payments.TossError(500, "FAILED_INTERNAL_SYSTEM_PROCESSING", "")

    monkeypatch.setattr(payments, "confirm", fake_confirm)
    try:
        o = client.post("/api/orders", json={"product_id": "credits_100"}).json()
        client.post("/api/payments/confirm", json={"paymentKey": "pk-saved", "orderId": o["order_id"], "amount": 1000})
        assert seen["saved"] == "pk-saved"
    finally:
        app.dependency_overrides.clear()
