"""크레딧 원장: 메시지마다 1개 차감, 0이면 402, 답 실패면 되돌림, 가입 무료 크레딧은 한 번만.

기존 테스트(local-user)와 잔액이 섞이지 않게, 테스트마다 다른 사용자로 로그인한 것처럼 바꿔 끼운다.
"""
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth import User
from app.main import NO_CREDITS, app, current_user, get_llm, llm, settings, store

client = TestClient(app)


@pytest.fixture
def uid():
    uid = f"credit-test-{uuid.uuid4().hex[:8]}"
    app.dependency_overrides[current_user] = lambda: User(uid, anonymous=True)
    yield uid
    app.dependency_overrides.clear()


def balance():
    return client.get("/api/credits").json()["balance"]


def test_signup_credits_given_once(uid):
    client.get("/api/me")
    client.get("/api/me")
    data = client.get("/api/credits").json()
    assert data["balance"] == settings.free_credits
    assert [h["reason"] for h in data["history"]] == ["가입 무료 크레딧"]


def test_message_spends_one_credit(uid):
    before = balance()
    r = client.post("/api/chat", json={"message": "안녕"})
    assert r.status_code == 200
    assert balance() == before - 1


def test_zero_balance_is_rejected_with_402(uid):
    store.add_credit(uid, -balance(), "테스트로 잔액 비우기", f"test-drain:{uid}")
    r = client.post("/api/chat", json={"message": "안녕"})
    assert r.status_code == 402
    assert r.json() == NO_CREDITS
    assert balance() == 0


class BrokenReply:
    """도구 선택까지는 가짜 LLM 그대로, 답 생성에서만 실패하는 LLM."""

    def __getattr__(self, name):
        return getattr(llm, name)

    def chat_stream(self, prompt):
        raise RuntimeError("답 생성 실패")


def test_failed_reply_gives_credit_back(uid):
    before = balance()
    app.dependency_overrides[get_llm] = BrokenReply
    r = client.post("/api/chat", json={"message": "안녕"})
    events = [json.loads(line) for line in r.text.splitlines()]
    assert events[-1]["type"] == "error"
    assert balance() == before
    reasons = [h["reason"] for h in client.get("/api/credits").json()["history"]]
    assert reasons[:2] == ["답 실패 되돌림", "메시지"]


def test_delete_all_keeps_ledger(uid):
    client.post("/api/chat", json={"message": "안녕"})
    before = balance()
    client.delete("/api/data")
    client.get("/api/me")
    assert balance() == before
