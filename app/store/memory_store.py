"""서버 메모리에 저장하는 저장소(STORAGE=memory).

노트북에서 바로 실행해 볼 수 있지만, Cloud Run에서는 문제가 생긴다.
- 새 리비전을 배포하거나 인스턴스가 꺼지면 저장한 것이 모두 사라진다.
- 인스턴스가 두 개 이상이면 요청마다 다른 인스턴스로 갈 수 있어 기억이 갈라진다.
그래서 여러 사람이 쓰기 전에는 STORAGE=supabase 로 바꾼다. 두 저장소는 같은 함수 이름을 쓴다.
"""
import itertools
import threading
from datetime import datetime, timezone

from app.store.base import DEFAULT_SETTINGS


def utcnow():
    return datetime.now(timezone.utc)


class MemoryStore:
    def __init__(self):
        self.lock = threading.Lock()
        self.ids = itertools.count(1)
        self.users = {}
        # 크레딧 원장은 사용자 데이터(users)와 따로 둔다. 내 데이터 전체 삭제를 해도 남아야 한다.
        self.ledger = []
        self.ledger_refs = set()
        self.orders = {}  # 주문 번호 → 주문. 원장처럼 내 데이터 전체 삭제와 따로 둔다(결제 기록)

    def _user(self, uid):
        return self.users.setdefault(uid, {
            "character": None, "settings": dict(DEFAULT_SETTINGS), "messages": [],
            "summary": None, "memories": [], "reminders": []})

    # 캐릭터와 사용자 설정
    def get_character(self, uid):
        return self._user(uid)["character"]

    def save_character(self, uid, character):
        self._user(uid)["character"] = dict(character)

    def get_settings(self, uid):
        return dict(self._user(uid)["settings"])

    def save_settings(self, uid, settings):
        self._user(uid)["settings"].update(settings)

    # 대화
    def add_message(self, uid, role, content, meta=None):
        with self.lock:
            m = {"id": next(self.ids), "role": role, "content": content, "meta": meta or {}, "created_at": utcnow()}
            self._user(uid)["messages"].append(m)
        return m

    def recent_messages(self, uid, limit):
        return list(self._user(uid)["messages"][-limit:])

    def messages_after(self, uid, after_id):
        return [m for m in self._user(uid)["messages"] if m["id"] > (after_id or 0)]

    def get_summary(self, uid):
        return self._user(uid)["summary"]

    def save_summary(self, uid, text, covers_until):
        self._user(uid)["summary"] = {"text": text, "covers_until": covers_until}

    # 기억 메모
    def list_memories(self, uid):
        return [dict(m) for m in self._user(uid)["memories"]]

    def add_memory(self, uid, kind, text):
        with self.lock:
            m = {"id": next(self.ids), "kind": kind, "text": text, "created_at": utcnow(), "updated_at": utcnow()}
            self._user(uid)["memories"].append(m)
        return m

    def update_memory(self, uid, memory_id, text):
        for m in self._user(uid)["memories"]:
            if m["id"] == memory_id:
                m.update(text=text, updated_at=utcnow())

    def delete_memory(self, uid, memory_id):
        u = self._user(uid)
        u["memories"] = [m for m in u["memories"] if m["id"] != memory_id]

    def clear_memories(self, uid):
        self._user(uid)["memories"] = []

    # 약속
    def add_reminder(self, uid, text, due_at):
        with self.lock:
            r = {"id": next(self.ids), "text": text, "due_at": due_at.astimezone(timezone.utc),
                 "status": "pending", "delivered_at": None, "created_at": utcnow()}
            self._user(uid)["reminders"].append(r)
        return dict(r)

    def list_reminders(self, uid, status=None):
        items = [dict(r) for r in self._user(uid)["reminders"] if status in (None, r["status"])]
        return sorted(items, key=lambda r: r["due_at"])

    def cancel_reminder(self, uid, reminder_id):
        for r in self._user(uid)["reminders"]:
            if r["id"] == reminder_id and r["status"] == "pending":
                r["status"] = "cancelled"

    def claim_due_reminders(self, uid, now):
        """때가 된 약속을 '전달됨'으로 바꾸고, 이번에 바꾼 것만 돌려준다(같은 약속을 두 번 전하지 않게)."""
        claimed = []
        with self.lock:
            for r in self._user(uid)["reminders"]:
                if r["status"] == "pending" and r["due_at"] <= now:
                    r.update(status="delivered", delivered_at=utcnow())
                    claimed.append(dict(r))
        return claimed

    # 크레딧 원장
    def credit_balance(self, uid):
        return sum(row["delta"] for row in self.ledger if row["user_id"] == uid)

    def add_credit(self, uid, delta, reason, ref):
        """원장에 한 줄 쌓는다. 같은 ref 가 이미 있으면 쌓지 않고 False 를 돌려준다."""
        with self.lock:
            if ref in self.ledger_refs:
                return False
            self.ledger_refs.add(ref)
            self.ledger.append({"id": next(self.ids), "user_id": uid, "delta": delta, "reason": reason,
                                "ref": ref, "created_at": utcnow()})
        return True

    def spend_credit(self, uid, ref, reason="메시지"):
        """잔액 확인과 -1 기록을 잠금 안에서 한 번에 한다. 남은 잔액, 모자라면 -1 을 돌려준다."""
        with self.lock:
            balance = sum(row["delta"] for row in self.ledger if row["user_id"] == uid)
            if balance < 1 or ref in self.ledger_refs:
                return -1
            self.ledger_refs.add(ref)
            self.ledger.append({"id": next(self.ids), "user_id": uid, "delta": -1, "reason": reason,
                                "ref": ref, "created_at": utcnow()})
        return balance - 1

    def credit_history(self, uid, limit=10):
        rows = [r for r in self.ledger if r["user_id"] == uid][-limit:]
        return [{"delta": r["delta"], "reason": r["reason"], "created_at": r["created_at"]} for r in reversed(rows)]

    # 결제 주문
    def add_order(self, uid, order_id, product_id, amount, credits):
        with self.lock:
            o = {"order_id": order_id, "user_id": uid, "product_id": product_id, "amount": amount, "credits": credits,
                 "status": "pending", "payment_key": None, "approved_at": None, "created_at": utcnow(),
                 "refund_amount": None, "refunded_at": None}
            self.orders[order_id] = o
        return dict(o)

    def get_order(self, uid, order_id):
        o = self.orders.get(order_id)
        return dict(o) if o and o["user_id"] == uid else None

    def finish_order(self, uid, order_id, status, payment_key=None, approved_at=None):
        """대기(pending) 주문만 바꾼다. 바꿨으면 True. 이미 완료·실패한 주문은 그대로 둔다."""
        with self.lock:
            o = self.orders.get(order_id)
            if not o or o["user_id"] != uid or o["status"] != "pending":
                return False
            o.update(status=status, payment_key=payment_key, approved_at=approved_at)
        return True

    def attach_payment_key(self, uid, order_id, payment_key):
        """승인 API를 부르기 직전에 대기 주문에 paymentKey 를 적어 둔다(대사 작업이 조회할 수 있게)."""
        with self.lock:
            o = self.orders.get(order_id)
            if o and o["user_id"] == uid and o["status"] == "pending":
                o["payment_key"] = payment_key

    def stale_pending_orders(self, before):
        """대사 작업용: before 보다 먼저 만든 대기 주문(모든 사용자). 각 주문의 user_id 로 다시 바꾼다."""
        return [dict(o) for o in self.orders.values() if o["status"] == "pending" and o["created_at"] < before]

    def ledger_rows(self, uid):
        """환불 계산용: 이 사용자의 원장 전체(오래된 순)."""
        return [{"delta": r["delta"], "ref": r["ref"], "created_at": r["created_at"]} for r in self.ledger if r["user_id"] == uid]

    def paid_orders(self, uid):
        """결제가 끝난(완료·환불) 주문, 승인 시각 순."""
        rows = [dict(o) for o in self.orders.values() if o["user_id"] == uid and o["status"] in ("paid", "refunded")]
        return sorted(rows, key=lambda o: o["approved_at"])

    def mark_refunded(self, uid, order_id, refund_amount, refunded_at):
        """완료(paid) 주문만 환불됨으로 바꾼다. 바꿨으면 True."""
        with self.lock:
            o = self.orders.get(order_id)
            if not o or o["user_id"] != uid or o["status"] != "paid":
                return False
            o.update(status="refunded", refund_amount=refund_amount, refunded_at=refunded_at)
        return True

    def delete_all(self, uid):
        self.users.pop(uid, None)  # 크레딧 원장(self.ledger)과 결제 주문(self.orders)은 지우지 않는다
