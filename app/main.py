"""AI 친구 에이전트 서비스.

화면(/)과 API를 FastAPI 하나가 함께 제공한다.
- /health, /version: 서비스 상태와 배포 버전
- /api/config: 화면이 쓰는 설정(로그인 방식, 개발용 패널 표시 여부)
- /api/character, /api/settings: 캐릭터와 사용자 설정
- /api/chat: 메시지 한 턴. 결과를 이벤트(JSON 한 줄씩)로 스트리밍한다
- /api/greeting: 앱을 열 때 먼저 말 걸기
- /api/ocr: 사진 속 글자 읽기(OCR_ENABLED=true 일 때)
- /api/memories, /api/reminders, /api/data: 기억, 약속, 내 데이터 관리
"""
import html
import json
import logging
import os
import time
import uuid
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from datetime import datetime, timezone

from app import agent, ocr, payments, tracing, when
from app.auth import Auth, User
from app.config import ROOT, load_settings
from app.llm import make_llm
from app.logs import log
from app.persona import DEFAULT_CHARACTER, OPTIONS, build_persona, clean_character
from app.store.base import make_store
from app.tools import CITIES

class HidePaymentQuery(logging.Filter):
    """결제 성공·실패 페이지 주소의 쿼리(paymentKey, orderId, amount 등)를 접속 기록에서 지운다.

    uvicorn 접속 기록은 주소를 쿼리까지 그대로 남기므로, 그대로 두면 paymentKey 전체가 로그에 남는다.
    """
    def filter(self, record):
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and str(args[2]).startswith("/payments/") and "?" in str(args[2]):
            record.args = (*args[:2], str(args[2]).split("?", 1)[0] + "?(생략)", *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(HidePaymentQuery())

settings = load_settings()  # 꼭 필요한 값이 없으면 여기서 종료한다
llm = make_llm(settings)
store = make_store(settings)
current_user = Auth(settings)

# FastAPI 가 스스로 만드는 OpenTelemetry 기록은 끈다. 트레이스는 app/tracing.py 가 남긴다.
app = FastAPI(title="AI 친구 에이전트", telemetry={"tracing": False})

# 시작 지연 스위치(배포 실습용). 포트는 바로 열지만 정한 시간 동안은 준비 중이라 모든 요청에 503을 돌려준다.
# AI 서비스가 시작할 때 모델 설정이나 색인을 불러오느라 늦게 준비되는 상황을 흉내 낸다. 기본값 0(끔).
SLOW_START_SECONDS = float(os.environ.get("SLOW_START_SECONDS", "0") or 0)
READY_AT = time.time() + SLOW_START_SECONDS
if SLOW_START_SECONDS:
    log("WARNING", f"시작 지연 스위치가 켜져 있습니다. {SLOW_START_SECONDS:.0f}초 동안 준비 중으로 응답합니다.")


@app.middleware("http")
async def not_ready_yet(request, call_next):
    if time.time() < READY_AT:
        return JSONResponse({"status": "starting"}, status_code=503)
    return await call_next(request)


def get_llm():
    """테스트에서는 이 함수를 가짜 LLM을 돌려주는 함수로 바꿔 끼운다."""
    return llm


class ChatRequest(BaseModel):
    message: str


class SettingsRequest(BaseModel):
    location: str | None = None
    timezone: str | None = None


class ReportRequest(BaseModel):
    message_id: int
    reason: str = ""


class FeedbackRequest(BaseModel):
    message_id: int
    value: Literal["up", "down"]  # up = 좋아요, down = 별로예요


class OrderRequest(BaseModel):
    product_id: str  # 금액과 크레딧 수는 받지 않는다. 서버가 상품표에서 찾는다


class ConfirmRequest(BaseModel):
    paymentKey: str
    orderId: str
    amount: int


@app.get("/", response_class=HTMLResponse)
def home():
    page = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    banner = "" if settings.env in ("production", "local") else f'<div class="banner">테스트 환경 ({settings.env})</div>'
    if os.environ.get("BANNER"):  # 이미지를 새로 만들지 않고 환경변수만 바꿔 새 리비전을 만들 때 쓰는 화면 문구
        banner += f'<div class="banner">{html.escape(os.environ["BANNER"][:80])}</div>'
    return page.replace("<!--ENV_BANNER-->", banner)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/version")
def version():
    return {"commit": settings.commit, "revision": settings.revision, "env": settings.env,
            "llm": settings.provider, "model": settings.model, "storage": settings.storage, "auth": settings.auth,
            "banner": os.environ.get("BANNER", "")}


@app.get("/api/config")
def config():
    # publishable key 는 브라우저에 공개해도 되는 키다. secret key 는 절대 여기에 넣지 않는다.
    return {"env": settings.env, "auth": settings.auth, "storage": settings.storage,
            "supabase_url": settings.supabase_url if settings.auth == "supabase" else "",
            "supabase_publishable_key": settings.supabase_publishable_key if settings.auth == "supabase" else "",
            "google_login": settings.google_login, "show_turn_panel": settings.show_turn_panel,
            "ocr_enabled": settings.ocr_enabled,
            # 토스페이먼츠 클라이언트 키는 화면에 보내도 되는 키다. 시크릿 키는 절대 여기에 넣지 않는다.
            "payments_enabled": payments_enabled(), "toss_client_key": settings.toss_client_key if payments_enabled() else "",
            "options": OPTIONS, "cities": list(CITIES)}


# ── 크레딧 ─────────────────────────────────────────────────────────
# 원장(credit_ledger)에 늘고 준 기록을 한 줄씩 쌓고, 잔액은 그 합계다. 차감은 서버의 /api/chat 에서만 한다.

NO_CREDITS = {"error": "insufficient_credits", "message": "크레딧을 다 썼어요. 충전하면 계속 이야기할 수 있어요.", "balance": 0}
_signup_done = set()  # 이 서버가 이미 가입 무료 크레딧을 확인한 사용자(매 요청 DB를 부르지 않으려고)


def ensure_signup_credits(uid):
    """처음 온 사용자에게 무료 크레딧을 한 번 준다. 참조 signup:사용자ID 가 유일해서 여러 번 불러도 한 번만 쌓인다."""
    if uid in _signup_done:
        return
    if settings.free_credits > 0:
        store.add_credit(uid, settings.free_credits, "가입 무료 크레딧", f"signup:{uid}")
    _signup_done.add(uid)


@app.get("/api/credits")
def credits(user: User = Depends(current_user)):
    ensure_signup_credits(user.id)
    return {"balance": store.credit_balance(user.id),
            "history": [{"delta": h["delta"], "reason": h["reason"], "created_at": h["created_at"].isoformat()}
                        for h in store.credit_history(user.id, 10)]}


# ── 결제(토스페이먼츠 주문서형 결제 v2) ────────────────────────────
# 주문 저장 → 브라우저가 결제위젯으로 결제 요청·인증 → 성공 페이지가 값을 서버로 보냄
# → 서버가 내 주문·대기 상태·금액을 확인한 뒤에만 승인 API 호출 → 승인 성공 뒤에만 주문 완료와 원장 +크레딧

def payments_enabled():
    return bool(settings.toss_client_key and settings.toss_secret_key)


def _order_view(o):
    return {"order_id": o["order_id"], "product_id": o["product_id"], "amount": o["amount"],
            "credits": o["credits"], "status": o["status"]}


@app.get("/api/products")
def products():
    return payments.product_list()


@app.post("/api/orders")
def create_order(req: OrderRequest, user: User = Depends(current_user)):
    if not payments_enabled():
        raise HTTPException(503, "결제가 아직 준비되지 않았습니다")
    product = payments.PRODUCTS.get(req.product_id)
    if not product:
        raise HTTPException(404, "없는 상품입니다")
    order_id = f"order_{uuid.uuid4().hex}"  # 추측할 수 없는 무작위 주문 번호(토스 규칙: 6~64자, 영문·숫자·-_=)
    o = store.add_order(user.id, order_id, req.product_id, product["amount"], product["credits"])
    log("INFO", "주문 저장", product_id=req.product_id, amount=product["amount"])
    return {**_order_view(o), "order_name": f"크레딧 {product['credits']:,}개"}


@app.post("/api/payments/confirm")
def confirm_payment(req: ConfirmRequest, user: User = Depends(current_user)):
    if not payments_enabled():
        raise HTTPException(503, "결제가 아직 준비되지 않았습니다")
    # ① 요청한 사용자의 주문인지(get_order 가 user_id 조건으로만 찾는다)
    order = store.get_order(user.id, req.orderId)
    if not order:
        return JSONResponse({"error": "order_not_found", "message": "주문을 찾을 수 없어요."}, status_code=404)
    # 이미 완료된 주문: 승인 API를 다시 부르지 않는다. 원장 +줄은 참조가 유일해서 빠졌을 때만 채워진다
    if order["status"] == "paid":
        log("INFO", "이미 완료된 주문, 승인 API 다시 부르지 않음", order_id=order["order_id"])
        store.add_credit(user.id, order["credits"], "결제 충전", f"order:{order['order_id']}")
        return {"ok": True, "already": True, "order": _order_view(order), "balance": store.credit_balance(user.id)}
    # ② 대기 상태인지
    if order["status"] != "pending":
        return JSONResponse({"error": "order_not_pending", "message": "이미 끝난 주문이에요."}, status_code=409)
    # ③ 받은 금액이 저장해 둔 주문 금액과 같은지. 다르면 승인 API를 부르지 않는다
    if req.amount != order["amount"]:
        log("WARNING", "결제 금액 불일치로 승인 거절", stored=order["amount"], received=req.amount)
        return JSONResponse({"error": "amount_mismatch", "message": "결제 금액이 주문과 달라 승인하지 않았어요."},
                            status_code=400)

    # 같은 주문의 승인 요청에는 몇 번을 다시 보내도 같은 멱등키가 간다(주문번호가 추측할 수 없는 무작위 값)
    idempotency_key = f"confirm-{order['order_id']}"
    # 승인 API를 부르기 직전에 paymentKey 를 적어 둔다. 승인 뒤 기록이 실패해도 대사 작업이 토스에 조회해 바로잡는다
    store.attach_payment_key(user.id, order["order_id"], req.paymentKey)
    log("INFO", "결제 승인 요청", order_id=order["order_id"], idempotency_key=idempotency_key)
    try:
        # 승인 금액도 받은 값이 아니라 저장해 둔 주문 금액을 쓴다
        paid = payments.confirm(settings.toss_secret_key, req.paymentKey, order["order_id"], order["amount"],
                                idempotency_key=idempotency_key)
    except payments.TossError as error:
        # 승인 실패는 주문을 바로 실패로 바꾸지 않는다(이미 승인된 결제일 수도 있다). 다시 요청하면 같은 멱등키로 첫 응답을 받는다
        log("WARNING", "결제 승인 실패", order_id=order["order_id"], idempotency_key=idempotency_key, code=error.code, status=error.status)
        return JSONResponse({"error": "confirm_failed", "code": error.code, "message": error.message}, status_code=502)

    approved_at = datetime.fromisoformat(paid["approvedAt"]) if paid.get("approvedAt") else datetime.now(timezone.utc)
    if store.finish_order(user.id, order["order_id"], "paid", payment_key=req.paymentKey, approved_at=approved_at):
        store.add_credit(user.id, order["credits"], "결제 충전", f"order:{order['order_id']}")
        log("INFO", "결제 승인, 크레딧 충전", amount=order["amount"], credits=order["credits"])
    return {"ok": True, "already": False, "order": {**_order_view(order), "status": "paid"},
            "balance": store.credit_balance(user.id)}


@app.post("/api/orders/{order_id}/fail")
def fail_order(order_id: str, user: User = Depends(current_user)):
    """실패 페이지가 부른다. 내 주문이 대기 상태일 때만 실패로 바꾸고, 완료된 주문은 그대로 둔다."""
    changed = store.finish_order(user.id, order_id, "failed")
    return {"ok": True, "changed": changed}


def _refund_list(uid):
    """내 결제 내역(완료·환불)과 주문마다의 환불 예상."""
    orders = store.paid_orders(uid)
    left = payments.remaining_by_order(store.ledger_rows(uid), orders)
    now = datetime.now(timezone.utc)
    return [(o, payments.refund_quote(o, left.get(o["order_id"], 0), now)) for o in orders]


@app.get("/api/orders")
def my_orders(user: User = Depends(current_user)):
    """팝업의 결제 내역. 최근 순으로 보여 준다."""
    items = [{**_order_view(o), "order_name": f"크레딧 {o['credits']:,}개",
              "approved_at": o["approved_at"].isoformat() if o.get("approved_at") else None,
              "refund_amount": o.get("refund_amount"), "quote": q} for o, q in _refund_list(user.id)]
    return list(reversed(items))


@app.post("/api/orders/{order_id}/refund")
def refund_order(order_id: str, user: User = Depends(current_user)):
    """환불 조건과 금액은 서버가 계산한다. 토스 결제 취소 → 원장 - 줄(refund:주문번호, 유일) → 주문 환불됨."""
    if not payments_enabled():
        raise HTTPException(503, "결제가 아직 준비되지 않았습니다")
    found = [(o, q) for o, q in _refund_list(user.id) if o["order_id"] == order_id]  # 내 주문만 찾는다
    if not found:
        return JSONResponse({"error": "order_not_found", "message": "주문을 찾을 수 없어요."}, status_code=404)
    order, quote = found[0]
    if order["status"] == "refunded":
        return {"ok": True, "already": True, "refund_amount": order.get("refund_amount"),
                "balance": store.credit_balance(user.id)}
    if not quote["refundable"]:
        return JSONResponse({"error": "not_refundable", "message": quote["reason"]}, status_code=400)

    idempotency_key = f"refund-{order_id}"  # 같은 주문의 환불 요청은 몇 번을 보내도 같은 값
    log("INFO", "결제 취소 요청", order_id=order_id, idempotency_key=idempotency_key,
        full=quote["full"], amount=quote["amount"])
    try:
        canceled = payments.cancel(settings.toss_secret_key, order["payment_key"], "사용자 환불 요청",
                                   None if quote["full"] else quote["amount"], idempotency_key)
    except payments.TossError as error:
        log("WARNING", "결제 취소 실패", order_id=order_id, code=error.code, status=error.status)
        return JSONResponse({"error": "cancel_failed", "code": error.code, "message": error.message}, status_code=502)

    last = (canceled.get("cancels") or [{}])[-1]
    refunded_at = datetime.fromisoformat(last["canceledAt"]) if last.get("canceledAt") else datetime.now(timezone.utc)
    refund_amount = last.get("cancelAmount", quote["amount"])
    store.add_credit(user.id, -quote["remaining"], "결제 환불", f"refund:{order_id}")
    store.mark_refunded(user.id, order_id, refund_amount, refunded_at)
    log("INFO", "결제 환불, 크레딧 회수", amount=refund_amount, credits=quote["remaining"])
    return {"ok": True, "already": False, "refund_amount": refund_amount, "credits": quote["remaining"],
            "balance": store.credit_balance(user.id)}


@app.get("/payments/success", response_class=HTMLResponse)
def payment_success_page():
    return (ROOT / "static" / "payment-success.html").read_text(encoding="utf-8")


@app.get("/payments/fail", response_class=HTMLResponse)
def payment_fail_page():
    return (ROOT / "static" / "payment-fail.html").read_text(encoding="utf-8")


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    ensure_signup_credits(user.id)
    return {"id": user.id, "anonymous": user.anonymous, "email": user.email,
            "has_character": store.get_character(user.id) is not None}


# ── 캐릭터와 설정 ──────────────────────────────────────────────────

@app.get("/api/character")
def get_character(user: User = Depends(current_user)):
    c = store.get_character(user.id)
    return {"character": c or DEFAULT_CHARACTER, "saved": c is not None}


@app.put("/api/character")
def put_character(data: dict, user: User = Depends(current_user)):
    c = clean_character(data)
    store.save_character(user.id, c)
    log("INFO", "캐릭터 저장")
    return {"character": c}


@app.post("/api/character/preview")
def preview_character(data: dict):
    return {"prompt": build_persona(clean_character(data))}


@app.get("/api/settings")
def get_settings(user: User = Depends(current_user)):
    return store.get_settings(user.id)


@app.put("/api/settings")
def put_settings(req: SettingsRequest, user: User = Depends(current_user)):
    changes = {}
    if req.location in CITIES:
        changes["location"] = req.location
    if req.timezone:
        changes["timezone"] = req.timezone if req.timezone == "Asia/Seoul" else "Asia/Seoul"  # 지금은 한국 시간만
    store.save_settings(user.id, changes)
    return store.get_settings(user.id)


# ── 대화 ───────────────────────────────────────────────────────────

@app.get("/api/messages")
def messages(user: User = Depends(current_user)):
    show = settings.show_turn_panel
    return [{"id": m["id"], "role": m["role"], "content": m["content"],
             "meta": m["meta"] if show else {}, "created_at": m["created_at"].isoformat()}
            for m in store.recent_messages(user.id, 50)]


@app.post("/api/chat")
def chat(req: ChatRequest, user: User = Depends(current_user), model=Depends(get_llm)):
    message = req.message.strip()[:1000]
    if not message:
        raise HTTPException(400, "메시지가 비어 있습니다")

    # 로그인 확인 직후, LLM 을 부르기 전에 크레딧 1개를 뺀다. 잔액 확인과 차감은 저장소 함수 하나로 한다.
    ensure_signup_credits(user.id)
    request_id = uuid.uuid4().hex
    if store.spend_credit(user.id, f"chat:{request_id}") < 0:
        log("INFO", "크레딧 부족으로 메시지 거절")
        return JSONResponse(NO_CREDITS, status_code=402)

    def events():
        answered = False  # 사용자가 답을 다 받았는지. 받은 뒤(기억 정리)에 실패하면 크레딧을 돌려주지 않는다
        try:
            for event in agent.run_turn(message, user.id, model, store, settings.show_turn_panel):
                if event.get("type") in ("memory_start", "done"):
                    answered = True
                yield json.dumps(event, ensure_ascii=False, default=str) + "\n"
        except Exception as error:
            log("ERROR", "대화 처리 실패", error=type(error).__name__)
            if not answered:
                # 차감한 줄은 지우지 않고 되돌리는 줄(+1)을 쌓는다
                store.add_credit(user.id, 1, "답 실패 되돌림", f"refund:{request_id}")
            yield json.dumps({"type": "error", "message": "답을 만들지 못했어요. 잠시 뒤 다시 보내 주세요."}, ensure_ascii=False) + "\n"
        finally:
            # 트레이스가 끝난 뒤 응답을 닫기 전에 보낸다(Cloud Run 은 응답 뒤 CPU 를 거의 주지 않는다)
            tracing.flush()

    return StreamingResponse(events(), media_type="application/x-ndjson")


@app.post("/api/greeting")
def greeting(user: User = Depends(current_user), model=Depends(get_llm)):
    return {"greeting": agent.greet(user.id, model, store)}


@app.post("/api/ocr")
async def read_photo(photo: UploadFile, user: User = Depends(current_user)):
    if not settings.ocr_enabled:
        raise HTTPException(404, "사진 글자 읽기가 꺼져 있습니다")
    try:
        data = await photo.read()
        # OpenAI 키가 있으면 사진을 받는 AI 모델로 읽고, 아니면 서버의 tesseract 로 읽는다
        if settings.provider == "openai":
            return {"text": ocr.read_text_with_model(data, settings.api_key)}
        return {"text": ocr.read_text(data)}
    except ocr.OcrError as error:
        raise HTTPException(500, str(error)) from error


def _my_answer(uid, message_id):
    """반응을 남길 답 메시지. 로그인한 사용자의 최근 답이 아니면 404 (남의 메시지에 점수를 매길 수 없다)."""
    for m in store.recent_messages(uid, 50):
        if m["id"] == message_id and m["role"] == "assistant":
            return m
    raise HTTPException(404, "메시지를 찾을 수 없습니다")


@app.post("/api/feedback")
def feedback(req: FeedbackRequest, user: User = Depends(current_user)):
    # 좋아요 1, 별로예요 0 을 그 답의 트레이스에 user-feedback 점수로 붙인다. Langfuse 키가 없으면 건너뛴다.
    answer = _my_answer(user.id, req.message_id)
    scored = tracing.score(answer["meta"].get("trace_id"), "user-feedback", 1 if req.value == "up" else 0)
    tracing.flush()  # 응답을 돌려주기 전에 보낸다(Cloud Run 은 응답 뒤 CPU 를 거의 주지 않는다)
    log("INFO", "답변 반응", message_id=req.message_id, value=req.value, scored=scored)
    return {"ok": True}


@app.post("/api/report")
def report(req: ReportRequest, user: User = Depends(current_user)):
    answer = _my_answer(user.id, req.message_id)
    scored = tracing.score(answer["meta"].get("trace_id"), "report", 1, comment=req.reason[:500])
    tracing.flush()
    log("WARNING", "부적절한 답변 신고", message_id=req.message_id, reason_length=len(req.reason), scored=scored)
    return {"ok": True}


# ── 기억, 약속, 내 데이터 ───────────────────────────────────────────

@app.get("/api/memories")
def list_memories(user: User = Depends(current_user)):
    return [{"id": m["id"], "kind": m["kind"], "text": m["text"]} for m in store.list_memories(user.id)]


@app.delete("/api/memories/{memory_id}")
def delete_memory(memory_id: int, user: User = Depends(current_user)):
    store.delete_memory(user.id, memory_id)
    return {"ok": True}


@app.delete("/api/memories")
def clear_memories(user: User = Depends(current_user)):
    store.clear_memories(user.id)
    return {"ok": True}


@app.get("/api/reminders")
def list_reminders(user: User = Depends(current_user)):
    tz = when.now_in(store.get_settings(user.id)["timezone"]).tzinfo
    return [{"id": r["id"], "text": r["text"], "status": r["status"],
             "due_label": when.label(r["due_at"].astimezone(tz))} for r in store.list_reminders(user.id)]


@app.delete("/api/reminders/{reminder_id}")
def cancel_reminder(reminder_id: int, user: User = Depends(current_user)):
    store.cancel_reminder(user.id, reminder_id)
    return {"ok": True}


@app.delete("/api/data")
def delete_data(user: User = Depends(current_user)):
    store.delete_all(user.id)
    log("INFO", "사용자 데이터 전체 삭제")
    return {"ok": True}
