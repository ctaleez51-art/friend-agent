"""크레딧 상품표와 토스페이먼츠 결제 승인.

- 상품표는 이 파일 한 곳에만 둔다. 화면은 GET /api/products 로 받아서 보여 주고, 금액을 따로 적어 두지 않는다.
- 결제 승인은 서버만 시크릿 키로 부른다. 시크릿 키는 TOSS_SECRET_KEY 환경변수에서만 읽고, 로그에 남기지 않는다.

근거 문서(토스페이먼츠, 주문서형 결제 v2):
- 연동 흐름: https://docs.tosspayments.com/guides/v2/payment-widget/integration
- 승인 API와 인증 헤더 Basic base64(시크릿키:): https://docs.tosspayments.com/reference/using-api/authorization
- 멱등키(Idempotency-Key, 무작위 고유값 300자 이하): 같은 문서의 "멱등키 헤더"
"""
import base64

import httpx

CONFIRM_URL = "https://api.tosspayments.com/v1/payments/confirm"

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
