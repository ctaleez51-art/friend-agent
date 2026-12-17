"""크레딧 결제: 상품표는 서버에, 금액은 저장한 주문과 비교, 승인 성공 뒤에만 크레딧, 같은 주문은 한 번만.

토스페이먼츠 승인 API(payments.confirm)는 실제로 부르지 않고 가짜로 바꿔 끼운다.
"""
import uuid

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
    uid = f"pay-test-{uuid.uuid4().hex[:8]}"
    login_as(uid)
    yield uid
    app.dependency_overrides.clear()


@pytest.fixture
def toss(monkeypatch):
    """승인 API 대신 부르는 가짜. 부른 기록을 calls 에 남기고 승인 성공을 돌려준다."""
    calls = []

    def fake_confirm(secret_key, payment_key, order_id, amount, idempotency_key):
        calls.append({"order_id": order_id, "amount": amount, "idempotency_key": idempotency_key})
        return {"status": "DONE", "orderId": order_id, "totalAmount": amount, "approvedAt": "2026-12-15T15:00:00+09:00"}

    monkeypatch.setattr(payments, "confirm", fake_confirm)
    return calls


def balance():
    return client.get("/api/credits").json()["balance"]


def order(product_id="credits_100", **extra):
    return client.post("/api/orders", json={"product_id": product_id, **extra}).json()


def test_products_come_from_server_table():
    assert [(p["id"], p["amount"], p["credits"]) for p in client.get("/api/products").json()] == [
        ("credits_100", 1000, 100), ("credits_550", 5000, 550), ("credits_1200", 10000, 1200)]


def test_order_uses_server_price_not_browser_amount(uid):
    o = order("credits_100", amount=1, credits=999999)  # 화면이 금액을 보내도 쓰지 않는다
    assert (o["amount"], o["credits"], o["status"]) == (1000, 100, "pending")
    assert o["order_id"] != order()["order_id"]


def test_amount_mismatch_is_rejected_without_calling_toss(uid, toss):
    before = balance()
    o = order()
    r = client.post("/api/payments/confirm", json={"paymentKey": "pk", "orderId": o["order_id"], "amount": 100})
    assert r.status_code == 400 and r.json()["error"] == "amount_mismatch"
    assert toss == []
    assert balance() == before
    assert store.get_order(uid, o["order_id"])["status"] == "pending"


def test_other_users_order_is_not_found(uid, toss):
    o = order()
    login_as(f"other-{uid}")
    r = client.post("/api/payments/confirm", json={"paymentKey": "pk", "orderId": o["order_id"], "amount": 1000})
    assert r.status_code == 404
    assert toss == []


def test_confirm_gives_credits_once(uid, toss):
    before = balance()
    o = order()
    body = {"paymentKey": "pk", "orderId": o["order_id"], "amount": 1000}
    first = client.post("/api/payments/confirm", json=body).json()
    second = client.post("/api/payments/confirm", json=body).json()  # 새로고침으로 한 번 더 온 경우
    assert first["ok"] and not first["already"] and second["already"]
    assert balance() == before + 100
    assert len(toss) == 1 and toss[0]["amount"] == 1000  # 승인은 저장한 금액으로 한 번만
    saved = store.get_order(uid, o["order_id"])
    assert saved["status"] == "paid" and saved["payment_key"] == "pk" and saved["approved_at"] is not None
    assert [h["reason"] for h in client.get("/api/credits").json()["history"]].count("결제 충전") == 1


def test_fail_changes_only_pending_orders(uid, toss):
    pending = order()
    assert client.post(f"/api/orders/{pending['order_id']}/fail").json()["changed"] is True
    assert store.get_order(uid, pending["order_id"])["status"] == "failed"

    paid = order()
    client.post("/api/payments/confirm", json={"paymentKey": "pk", "orderId": paid["order_id"], "amount": 1000})
    assert client.post(f"/api/orders/{paid['order_id']}/fail").json()["changed"] is False
    assert store.get_order(uid, paid["order_id"])["status"] == "paid"


def test_secret_key_is_not_in_config():
    cfg = client.get("/api/config").json()
    assert cfg["payments_enabled"] is True
    assert "test_gsk" not in str(cfg)


def test_payment_page_query_is_not_in_access_log():
    import logging
    from app.main import HidePaymentQuery
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:1", "GET", "/payments/success?orderId=o&paymentKey=tgen_secret&amount=1000", "1.1", 200), None)
    HidePaymentQuery().filter(record)
    assert "tgen_secret" not in record.getMessage()
    assert "/payments/success" in record.getMessage()


def test_confirm_failure_gives_no_credits_and_retry_uses_same_key(uid, monkeypatch):
    """승인 실패(카드사 거절)면 502, 크레딧 그대로, 주문은 대기. 다시 요청해도 멱등키는 같다."""
    keys = []

    def rejecting_confirm(secret_key, payment_key, order_id, amount, idempotency_key):
        keys.append(idempotency_key)
        raise payments.TossError(403, "REJECT_CARD_COMPANY", "결제 승인이 거절되었습니다")

    monkeypatch.setattr(payments, "confirm", rejecting_confirm)
    before = balance()
    o = order()
    body = {"paymentKey": "pk", "orderId": o["order_id"], "amount": 1000}
    r = client.post("/api/payments/confirm", json=body)
    assert r.status_code == 502 and r.json()["code"] == "REJECT_CARD_COMPANY"
    assert balance() == before
    assert store.get_order(uid, o["order_id"])["status"] == "pending"
    client.post("/api/payments/confirm", json=body)
    assert keys == [f"confirm-{o['order_id']}"] * 2


def test_two_requests_both_reading_pending_give_credits_once(uid, toss, monkeypatch):
    """거의 동시에 온 두 요청이 모두 '대기'를 읽어도, 크레딧은 한 번만 들어간다."""
    before = balance()
    o = order()
    snapshot = dict(store.get_order(uid, o["order_id"]))
    monkeypatch.setattr(store, "get_order", lambda user_id, order_id: dict(snapshot))  # 둘 다 대기 상태를 읽음
    body = {"paymentKey": "pk", "orderId": o["order_id"], "amount": 1000}
    client.post("/api/payments/confirm", json=body)
    client.post("/api/payments/confirm", json=body)
    assert len(toss) == 2 and toss[0]["idempotency_key"] == toss[1]["idempotency_key"]
    assert balance() == before + 100
