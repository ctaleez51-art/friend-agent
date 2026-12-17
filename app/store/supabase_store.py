"""Supabase(Postgres)에 저장하는 저장소(STORAGE=supabase).

서버가 Supabase Data API(PostgREST)를 secret key로 부른다.
- secret key는 RLS를 건너뛰므로, 모든 조회와 변경에 로그인으로 확인한 user_id 조건을 코드가 붙인다.
- 테이블에는 RLS를 켜고 공개 정책을 두지 않는다. 브라우저가 publishable key로 테이블을 직접 읽지 못하게 하기 위해서다.
- secret key는 Secret Manager에 두고 SUPABASE_SECRET_KEY 로 받는다. 코드, 로그, 화면에 남기지 않는다.
테이블 구조는 supabase/migrations/ 의 SQL 파일에 있다.
"""
from datetime import datetime, timezone

import httpx

from app.store.base import DEFAULT_SETTINGS


def parse_time(value):
    return datetime.fromisoformat(value) if value else None


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


class SupabaseStore:
    def __init__(self, url, secret_key):
        # secret key 는 JWT가 아니므로 Authorization 이 아니라 apikey 헤더로만 보낸다
        self.http = httpx.Client(base_url=f"{url}/rest/v1", timeout=10,
                                 headers={"apikey": secret_key, "Content-Type": "application/json"})

    def _get(self, table, **params):
        r = self.http.get(f"/{table}", params=params)
        r.raise_for_status()
        return r.json()

    def _insert(self, table, row, upsert_on=None):
        headers = {"Prefer": "return=representation"}
        params = {}
        if upsert_on:
            headers["Prefer"] += ",resolution=merge-duplicates"
            params["on_conflict"] = upsert_on
        r = self.http.post(f"/{table}", json=row, headers=headers, params=params)
        r.raise_for_status()
        return r.json()[0]

    def _update(self, table, values, **filters):
        r = self.http.patch(f"/{table}", json=values, params=filters, headers={"Prefer": "return=representation"})
        r.raise_for_status()
        return r.json()

    def _delete(self, table, **filters):
        self.http.delete(f"/{table}", params=filters).raise_for_status()

    # 캐릭터와 사용자 설정
    def get_character(self, uid):
        rows = self._get("characters", user_id=f"eq.{uid}", select="data")
        return rows[0]["data"] if rows else None

    def save_character(self, uid, character):
        self._insert("characters", {"user_id": uid, "data": character, "updated_at": iso(datetime.now(timezone.utc))},
                     upsert_on="user_id")

    def get_settings(self, uid):
        rows = self._get("user_settings", user_id=f"eq.{uid}", select="location,timezone,push_enabled")
        return {**DEFAULT_SETTINGS, **(rows[0] if rows else {})}

    def save_settings(self, uid, settings):
        self._insert("user_settings", {"user_id": uid, **self.get_settings(uid), **settings}, upsert_on="user_id")

    # 대화
    def _message(self, row):
        return {"id": row["id"], "role": row["role"], "content": row["content"],
                "meta": row.get("meta") or {}, "created_at": parse_time(row["created_at"])}

    def add_message(self, uid, role, content, meta=None):
        return self._message(self._insert("messages", {"user_id": uid, "role": role, "content": content, "meta": meta or {}}))

    def recent_messages(self, uid, limit):
        rows = self._get("messages", user_id=f"eq.{uid}", order="id.desc", limit=limit)
        return [self._message(r) for r in reversed(rows)]

    def messages_after(self, uid, after_id):
        rows = self._get("messages", user_id=f"eq.{uid}", id=f"gt.{after_id or 0}", order="id.asc")
        return [self._message(r) for r in rows]

    def get_summary(self, uid):
        rows = self._get("summaries", user_id=f"eq.{uid}", select="text,covers_until")
        return rows[0] if rows else None

    def save_summary(self, uid, text, covers_until):
        self._insert("summaries", {"user_id": uid, "text": text, "covers_until": covers_until}, upsert_on="user_id")

    # 기억 메모
    def _memory(self, row):
        return {"id": row["id"], "kind": row["kind"], "text": row["text"],
                "created_at": parse_time(row["created_at"]), "updated_at": parse_time(row["updated_at"])}

    def list_memories(self, uid):
        return [self._memory(r) for r in self._get("memories", user_id=f"eq.{uid}", order="id.asc")]

    def add_memory(self, uid, kind, text):
        return self._memory(self._insert("memories", {"user_id": uid, "kind": kind, "text": text}))

    def update_memory(self, uid, memory_id, text):
        self._update("memories", {"text": text, "updated_at": iso(datetime.now(timezone.utc))},
                     user_id=f"eq.{uid}", id=f"eq.{memory_id}")

    def delete_memory(self, uid, memory_id):
        self._delete("memories", user_id=f"eq.{uid}", id=f"eq.{memory_id}")

    def clear_memories(self, uid):
        self._delete("memories", user_id=f"eq.{uid}")

    # 약속
    def _reminder(self, row):
        return {"id": row["id"], "text": row["text"], "due_at": parse_time(row["due_at"]), "status": row["status"],
                "delivered_at": parse_time(row.get("delivered_at")), "created_at": parse_time(row["created_at"])}

    def add_reminder(self, uid, text, due_at):
        return self._reminder(self._insert("reminders", {"user_id": uid, "text": text, "due_at": iso(due_at)}))

    def list_reminders(self, uid, status=None):
        filters = {"user_id": f"eq.{uid}", "order": "due_at.asc"}
        if status:
            filters["status"] = f"eq.{status}"
        return [self._reminder(r) for r in self._get("reminders", **filters)]

    def cancel_reminder(self, uid, reminder_id):
        self._update("reminders", {"status": "cancelled"}, user_id=f"eq.{uid}", id=f"eq.{reminder_id}", status="eq.pending")

    def claim_due_reminders(self, uid, now):
        """status 가 pending 인 행만 바꾸는 조건부 업데이트. 요청 두 개가 동시에 와도 한쪽만 그 행을 돌려받는다."""
        rows = self._update("reminders", {"status": "delivered", "delivered_at": iso(datetime.now(timezone.utc))},
                            user_id=f"eq.{uid}", status="eq.pending", due_at=f"lte.{iso(now)}")
        return [self._reminder(r) for r in rows]

    # 크레딧 원장 (테이블과 함수는 supabase/migrations/0002_credits.sql)
    def _rpc(self, name, **args):
        r = self.http.post(f"/rpc/{name}", json=args)
        r.raise_for_status()
        return r.json()

    def credit_balance(self, uid):
        return int(self._rpc("credit_balance", p_user_id=uid))

    def add_credit(self, uid, delta, reason, ref):
        """원장에 한 줄 쌓는다. 같은 ref 가 이미 있으면 쌓지 않고 False 를 돌려준다(ref 는 유일)."""
        r = self.http.post("/credit_ledger", json={"user_id": uid, "delta": delta, "reason": reason, "ref": ref},
                           params={"on_conflict": "ref"},
                           headers={"Prefer": "return=representation,resolution=ignore-duplicates"})
        r.raise_for_status()
        return bool(r.json())

    def spend_credit(self, uid, ref, reason="메시지"):
        """잔액 확인과 -1 기록을 데이터베이스 함수 하나로 한다. 남은 잔액, 모자라면 -1 을 돌려준다."""
        return int(self._rpc("spend_credit", p_user_id=uid, p_ref=ref, p_reason=reason))

    def credit_history(self, uid, limit=10):
        rows = self._get("credit_ledger", user_id=f"eq.{uid}", select="delta,reason,created_at", order="id.desc", limit=limit)
        return [{"delta": r["delta"], "reason": r["reason"], "created_at": parse_time(r["created_at"])} for r in rows]

    # 결제 주문 (테이블은 supabase/migrations/0003_orders.sql)
    def _order(self, row):
        return {**row, "approved_at": parse_time(row.get("approved_at")), "created_at": parse_time(row["created_at"]),
                "refunded_at": parse_time(row.get("refunded_at"))}

    def add_order(self, uid, order_id, product_id, amount, credits):
        return self._order(self._insert("orders", {"user_id": uid, "order_id": order_id, "product_id": product_id,
                                                   "amount": amount, "credits": credits}))

    def get_order(self, uid, order_id):
        rows = self._get("orders", user_id=f"eq.{uid}", order_id=f"eq.{order_id}")
        return self._order(rows[0]) if rows else None

    def finish_order(self, uid, order_id, status, payment_key=None, approved_at=None):
        """status 가 pending 인 행만 바꾸는 조건부 업데이트. 바꿨으면 True. 완료·실패한 주문은 그대로 둔다."""
        values = {"status": status, "payment_key": payment_key, "approved_at": iso(approved_at) if approved_at else None}
        rows = self._update("orders", values, user_id=f"eq.{uid}", order_id=f"eq.{order_id}", status="eq.pending")
        return bool(rows)

    def attach_payment_key(self, uid, order_id, payment_key):
        """승인 API를 부르기 직전에 대기 주문에 paymentKey 를 적어 둔다(대사 작업이 조회할 수 있게)."""
        self._update("orders", {"payment_key": payment_key}, user_id=f"eq.{uid}", order_id=f"eq.{order_id}", status="eq.pending")

    def stale_pending_orders(self, before):
        """대사 작업용: before 보다 먼저 만든 대기 주문(모든 사용자). 각 주문의 user_id 로 다시 바꾼다."""
        rows = self._get("orders", status="eq.pending", created_at=f"lt.{iso(before)}", order="id.asc")
        return [self._order(r) for r in rows]

    def ledger_rows(self, uid):
        """환불 계산용: 이 사용자의 원장 전체(오래된 순)."""
        rows = self._get("credit_ledger", user_id=f"eq.{uid}", select="delta,ref,created_at", order="id.asc")
        return [{**r, "created_at": parse_time(r["created_at"])} for r in rows]

    def paid_orders(self, uid):
        """결제가 끝난(완료·환불) 주문, 승인 시각 순. 환불 상태는 supabase/migrations/0004_refunds.sql"""
        rows = self._get("orders", user_id=f"eq.{uid}", status="in.(paid,refunded)", order="approved_at.asc")
        return [self._order(r) for r in rows]

    def mark_refunded(self, uid, order_id, refund_amount, refunded_at):
        """status 가 paid 인 행만 바꾸는 조건부 업데이트. 바꿨으면 True."""
        rows = self._update("orders", {"status": "refunded", "refund_amount": refund_amount, "refunded_at": iso(refunded_at)},
                            user_id=f"eq.{uid}", order_id=f"eq.{order_id}", status="eq.paid")
        return bool(rows)

    def delete_all(self, uid):
        # 크레딧 원장(credit_ledger)과 결제 주문(orders)은 지우지 않는다. 지우면 가입 무료 크레딧을 다시 받을 수 있다.
        for table in ("messages", "summaries", "memories", "reminders", "characters", "user_settings"):
            self._delete(table, user_id=f"eq.{uid}")
