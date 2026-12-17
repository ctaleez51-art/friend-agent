"""크레딧 상품표와 토스페이먼츠 결제 승인.

- 상품표는 이 파일 한 곳에만 둔다. 화면은 GET /api/products 로 받아서 보여 주고, 금액을 따로 적어 두지 않는다.
- 결제 승인은 서버만 시크릿 키로 부른다. 시크릿 키는 TOSS_SECRET_KEY 환경변수에서만 읽고, 로그에 남기지 않는다.

근거 문서(토스페이먼츠, 주문서형 결제 v2):
- 연동 흐름: https://docs.tosspayments.com/guides/v2/payment-widget/integration
- 승인 API와 인증 헤더 Basic base64(시크릿키:): https://docs.tosspayments.com/reference/using-api/authorization
- 멱등키(Idempotency-Key, 무작위 고유값 300자 이하): 같은 문서의 "멱등키 헤더"
- paymentKey 로 결제 조회: https://docs.tosspayments.com/reference#paymentkey로-결제-조회
  GET /v1/payments/{paymentKey}. Payment 객체의 status 가 DONE 이면 승인 완료, 없는 결제는 404 NOT_FOUND_PAYMENT.
  (orderId 로 결제 조회 GET /v1/payments/orders/{orderId} 는 결제위젯 키 test_gsk 로 부를 수 없어서 쓰지 않는다)
- 결제 취소 API: https://docs.tosspayments.com/reference#결제-취소
  POST /v1/payments/{paymentKey}/cancel, 본문 cancelReason(필수, 200자 이하), cancelAmount(빼면 전액, 넣으면 부분 취소).
  POST API 라서 Idempotency-Key 를 받는다. 이미 취소된 결제는 400 ALREADY_CANCELED_PAYMENT.

환불 규칙(12노드 더 해 보기 1, 사용자가 정함):
- 무료 크레딧을 먼저 쓰고, 유료 크레딧은 먼저 산 주문부터 쓴다.
- 결제 후 7일 안이고 그 주문의 크레딧을 하나도 안 썼으면 전액 취소, 수수료 없음.
- 일부를 썼거나 7일이 지났으면 그 주문에서 남은 크레딧 × 그 주문의 1개 가격에서 10%를 뗀 금액만 부분 취소(원 미만 버림).
- 무료 크레딧은 환불하지 않는다.
"""
import base64
from datetime import timedelta

import httpx

CONFIRM_URL = "https://api.tosspayments.com/v1/payments/confirm"
PAYMENT_URL = "https://api.tosspayments.com/v1/payments/{payment_key}"
CANCEL_URL = "https://api.tosspayments.com/v1/payments/{payment_key}/cancel"
FULL_REFUND_DAYS = 7
REFUND_FEE_PERCENT = 10

# 상품 ID → (금액 원, 지급할 크레딧). 3번 스텝에서 정한 상품표.
PRODUCTS = {
    "credits_100": {"amount": 1000, "credits": 100},
    "credits_550": {"amount": 5000, "credits": 550},
    "credits_1200": {"amount": 10000, "credits": 1200},
}


def product_list():
    return [{"id": pid, "amount": p["amount"], "credits": p["credits"], "name": f"크레딧 {p['credits']:,}개",
             "unit_price": round(p["amount"] / p["credits"], 1)} for pid, p in PRODUCTS.items()]


class TossError(Exception):
    def __init__(self, status, code, message):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


def confirm(secret_key, payment_key, order_id, amount, idempotency_key):
    """토스페이먼츠 결제 승인 API를 부른다. 성공하면 Payment 객체(dict), 실패하면 TossError."""
    auth = base64.b64encode(f"{secret_key}:".encode()).decode()  # 시크릿 키 뒤 콜론을 붙여 인코딩
    r = httpx.post(CONFIRM_URL, timeout=30,
                   headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json",
                            "Idempotency-Key": idempotency_key},
                   json={"paymentKey": payment_key, "orderId": order_id, "amount": amount})
    data = r.json() if r.content else {}
    if r.status_code != 200:
        raise TossError(r.status_code, data.get("code", "UNKNOWN"), data.get("message", ""))
    return data


def _auth(secret_key):
    return "Basic " + base64.b64encode(f"{secret_key}:".encode()).decode()


def get_payment(secret_key, payment_key):
    """paymentKey 로 결제를 조회한다. 성공하면 Payment 객체(dict), 실패하면 TossError."""
    r = httpx.get(PAYMENT_URL.format(payment_key=payment_key), timeout=30, headers={"Authorization": _auth(secret_key)})
    data = r.json() if r.content else {}
    if r.status_code != 200:
        raise TossError(r.status_code, data.get("code", "UNKNOWN"), data.get("message", ""))
    return data


def cancel(secret_key, payment_key, reason, cancel_amount, idempotency_key):
    """토스페이먼츠 결제 취소 API. cancel_amount 가 None 이면 전액, 숫자면 그 금액만 부분 취소."""
    auth = base64.b64encode(f"{secret_key}:".encode()).decode()
    body = {"cancelReason": reason}
    if cancel_amount is not None:
        body["cancelAmount"] = cancel_amount
    r = httpx.post(CANCEL_URL.format(payment_key=payment_key), timeout=30, json=body,
                   headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json",
                            "Idempotency-Key": idempotency_key})
    data = r.json() if r.content else {}
    if r.status_code != 200:
        raise TossError(r.status_code, data.get("code", "UNKNOWN"), data.get("message", ""))
    return data


def remaining_by_order(ledger, orders):
    """원장과 결제 주문으로 주문마다 남은 유료 크레딧을 계산한다. {order_id: 남은 개수}

    원장 참조 종류: order:주문번호(+ 결제 충전), refund:order_…(- 결제 환불), refund:<그 외>(+ 답 실패 되돌림),
    그 밖의 + 줄은 무료 크레딧(가입 등), - 줄은 사용.
    쓴 양 = 무료 + 주문별 유효 크레딧 - 잔액. 쓴 양을 무료 → 먼저 산 주문 순서로 나눠 뺀다.
    """
    balance = sum(r["delta"] for r in ledger)
    free = sum(r["delta"] for r in ledger if r["delta"] > 0 and not r["ref"].startswith(("order:", "refund:")))
    refunded = {}
    for r in ledger:
        if r["ref"].startswith("refund:order_"):
            oid = r["ref"].split(":", 1)[1]
            refunded[oid] = refunded.get(oid, 0) - r["delta"]
    effective = [(o["order_id"], o["credits"] - refunded.get(o["order_id"], 0)) for o in orders]
    used = max(0, free + sum(c for _, c in effective) - balance)
    used -= min(used, free)  # 무료 크레딧을 먼저 쓴다
    left = {}
    for oid, credits in effective:  # orders 는 승인 시각 순
        take = min(used, credits)
        used -= take
        left[oid] = credits - take
    return left


def refund_quote(order, remaining, now):
    """주문 하나의 환불 예상. refundable, amount(원), fee(원), full(전액 여부), remaining, reason"""
    q = {"refundable": False, "amount": 0, "fee": 0, "full": False, "remaining": remaining, "reason": ""}
    if order["status"] == "refunded":
        return {**q, "remaining": 0, "reason": "이미 환불한 주문이에요."}
    if order["status"] != "paid":
        return {**q, "reason": "결제가 끝난 주문이 아니에요."}
    if remaining <= 0:
        return {**q, "reason": "이 주문의 크레딧을 모두 써서 환불할 수 없어요."}
    if remaining == order["credits"] and now - order["approved_at"] <= timedelta(days=FULL_REFUND_DAYS):
        return {**q, "refundable": True, "amount": order["amount"], "full": True}
    value = remaining * order["amount"] // order["credits"]  # 남은 크레딧 × 1개 가격(원 미만 버림)
    amount = remaining * order["amount"] * (100 - REFUND_FEE_PERCENT) // (order["credits"] * 100)
    if amount <= 0:
        return {**q, "reason": "수수료를 빼면 돌려줄 금액이 없어요."}
    return {**q, "refundable": True, "amount": amount, "fee": value - amount}
