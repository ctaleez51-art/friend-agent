"""사용자가 직접 하는 환불(12노드 더 해 보기 1).

규칙: 무료 크레딧 먼저, 유료는 먼저 산 주문부터 쓴다. 7일 안이고 그 주문을 하나도 안 썼으면 전액,
일부를 썼거나 7일이 지났으면 남은 크레딧 × 1개 가격에서 10%를 뗀 금액. 무료 크레딧은 환불하지 않는다.
토스페이먼츠 승인·취소 API(payments.confirm, payments.cancel)는 실제로 부르지 않고 가짜로 바꿔 끼운다.
테스트 환경의 가입 무료 크레딧은 conftest 의 FREE_CREDITS(1000개)다.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import payments
from app.auth import User
from app.main import app, current_user, store

client = TestClient(app)


def login_as(uid):
    app.dependency_overrides[current_user] = lambda: User(uid, anonymous=True)


@pytest.fixture
def uid():
    uid = f"refund-test-{uuid.uuid4().hex[:8]}"
    login_as(uid)
    client.get("/api/credits")  # 가입 무료 크레딧을 받아 둔다
    yield uid
    app.dependency_overrides.clear()


@pytest.fixture
def toss(monkeypatch):
    """승인·취소 API 대신 부르는 가짜. 취소는 토스페이먼츠 Payment 객체처럼 cancels 목록을 돌려준다."""
    cancels = []

    def fake_confirm(secret_key, payment_key, order_id, amount, idempotency_key):
        return {"status": "DONE", "orderId": order_id, "totalAmount": amount, "approvedAt": datetime.now(timezone.utc).isoformat()}

    def fake_cancel(secret_key, payment_key, reason, cancel_amount, idempotency_key):
        cancels.append({"payment_key": payment_key, "cancel_amount": cancel_amount, "idempotency_key": idempotency_key})
        return {"status": "CANCELED" if cancel_amount is None else "PARTIAL_CANCELED",
                "cancels": [{"cancelAmount": cancel_amount or 1000, "canceledAt": datetime.now(timezone.utc).isoformat()}]}

    monkeypatch.setattr(payments, "confirm", fake_confirm)
    monkeypatch.setattr(payments, "cancel", fake_cancel)
    return cancels


def buy(product_id="credits_100"):
    o = client.post("/api/orders", json={"product_id": product_id}).json()
    client.post("/api/payments/confirm", json={"paymentKey": f"pk-{o['order_id']}", "orderId": o["order_id"], "amount": o["amount"]})
    return o["order_id"]


def spend(uid, n):
    store.add_credit(uid, -n, "메시지", f"test-spend:{uuid.uuid4().hex}")


def balance():
    return client.get("/api/credits").json()["balance"]


def quote(order_id):
    return next(o["quote"] for o in client.get("/api/orders").json() if o["order_id"] == order_id)


def refund(order_id):
    return client.post(f"/api/orders/{order_id}/refund")


def refund_rows(uid, order_id):
    return [r for r in store.ledger_rows(uid) if r["ref"] == f"refund:{order_id}"]


def test_unused_within_7_days_is_full_refund_without_fee(uid, toss):
    """7일 안·안 씀 → 전액 취소(cancelAmount 없이), 원장 -100, 주문 환불됨."""
    oid = buy()
    before = balance()
    assert quote(oid) == {"refundable": True, "amount": 1000, "fee": 0, "full": True, "remaining": 100, "reason": ""}
    r = refund(oid).json()
    assert r["refund_amount"] == 1000 and r["balance"] == before - 100
    assert toss == [{"payment_key": f"pk-{oid}", "cancel_amount": None, "idempotency_key": f"refund-{oid}"}]
    assert store.get_order(uid, oid)["status"] == "refunded"


def test_refunding_twice_cancels_once_and_leaves_one_ledger_row(uid, toss):
    """같은 주문을 두 번 환불해도 취소 API는 한 번, 원장 - 줄도 하나."""
    oid = buy()
    before = balance()
    first, second = refund(oid).json(), refund(oid).json()
    assert not first["already"] and second["already"]
    assert len(toss) == 1
    assert [r["delta"] for r in refund_rows(uid, oid)] == [-100]
    assert balance() == before - 100


def test_free_credits_are_used_first(uid, toss):
    """무료 1000개 중 일부만 썼으면 산 크레딧은 그대로라 전액 환불."""
    oid = buy()
    spend(uid, 500)
    assert quote(oid)["full"] is True and quote(oid)["remaining"] == 100


def test_partly_used_refunds_rest_minus_10_percent(uid, toss):
    """무료 1000개를 다 쓰고 산 것 중 20개를 썼으면 남은 80개 × 10원 = 800원에서 10% 뗀 720원."""
    oid = buy()
    spend(uid, 1020)
    assert quote(oid) == {"refundable": True, "amount": 720, "fee": 80, "full": False, "remaining": 80, "reason": ""}
    before = balance()
    r = refund(oid).json()
    assert toss[0]["cancel_amount"] == 720
    assert r["credits"] == 80 and r["balance"] == before - 80


def test_unused_after_7_days_takes_10_percent(uid, toss):
    """안 썼어도 7일이 지났으면 10%를 뗀다."""
    oid = buy()
    store.orders[oid]["approved_at"] = datetime.now(timezone.utc) - timedelta(days=8)
    assert quote(oid)["amount"] == 900 and quote(oid)["fee"] == 100 and quote(oid)["full"] is False


def test_older_order_is_used_first(uid, toss):
    """두 번 샀으면 먼저 산 주문부터 쓴다."""
    first, second = buy(), buy()
    spend(uid, 1000 + 30)
    assert quote(first)["remaining"] == 70 and quote(second)["remaining"] == 100


def test_fully_used_order_is_not_refundable(uid, toss):
    """산 크레딧을 다 썼으면 환불 불가, 취소 API를 부르지 않는다."""
    oid = buy()
    spend(uid, 1100)
    r = refund(oid)
    assert r.status_code == 400 and r.json()["error"] == "not_refundable"
    assert toss == [] and refund_rows(uid, oid) == []


def test_other_users_order_cannot_be_refunded(uid, toss):
    oid = buy()
    login_as(f"other-{uid}")
    assert refund(oid).status_code == 404
    assert toss == []


def test_cancel_failure_keeps_credits_and_order(uid, toss, monkeypatch):
    """취소 API가 실패하면 원장도 주문도 그대로 두고 502."""
    oid = buy()
    before = balance()

    def failing_cancel(*args, **kwargs):
        raise payments.TossError(403, "NOT_CANCELABLE_PAYMENT", "취소 할 수 없는 결제 입니다.")

    monkeypatch.setattr(payments, "cancel", failing_cancel)
    r = refund(oid)
    assert r.status_code == 502 and r.json()["code"] == "NOT_CANCELABLE_PAYMENT"
    assert balance() == before and refund_rows(uid, oid) == []
    assert store.get_order(uid, oid)["status"] == "paid"
