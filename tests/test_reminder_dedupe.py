"""같은 약속을 다시 저장하지 않는 안전장치(15노드).

도구 선택 모델이 앞 턴의 약속 부탁을 다시 고르면 내용과 시각이 같은 약속이 한 번 더 저장됐다.
"""
from datetime import timedelta

from app import when
from app.store.memory_store import MemoryStore
from app.tools import Context, create_reminder

TZ = "Asia/Seoul"


def _ctx():
    return Context(MemoryStore(), "u1", "서울", TZ)


def _due(hours):
    return (when.now_in(TZ) + timedelta(hours=hours)).replace(minute=0, second=0, microsecond=0).isoformat()


def _pending(ctx):
    return ctx.store.list_reminders("u1", status="pending")


def test_same_text_and_time_is_not_saved_twice():
    ctx = _ctx()
    first = create_reminder({"text": "약 먹기", "due_at": _due(20)}, ctx)
    second = create_reminder({"text": "약 먹기", "due_at": _due(20)}, ctx)
    assert first.ok and second.ok
    assert len(_pending(ctx)) == 1
    assert second.data["duplicate"] is True and second.data["id"] == first.data["id"]
    assert "다시 저장하지 않았습니다" in second.summary


def test_same_text_at_another_time_is_saved():
    # "같은 걸 저녁 8시에도 알려 줘"처럼 시각이 다르면 새 약속이다
    ctx = _ctx()
    create_reminder({"text": "약 먹기", "due_at": _due(20)}, ctx)
    create_reminder({"text": "약 먹기", "due_at": _due(32)}, ctx)
    assert len(_pending(ctx)) == 2


def test_other_text_at_same_time_is_saved():
    ctx = _ctx()
    create_reminder({"text": "약 먹기", "due_at": _due(20)}, ctx)
    create_reminder({"text": "물 마시기", "due_at": _due(20)}, ctx)
    assert len(_pending(ctx)) == 2


def test_cancelled_reminder_can_be_saved_again():
    ctx = _ctx()
    first = create_reminder({"text": "약 먹기", "due_at": _due(20)}, ctx)
    ctx.store.cancel_reminder("u1", first.data["id"])
    again = create_reminder({"text": "약 먹기", "due_at": _due(20)}, ctx)
    assert "duplicate" not in again.data
    assert len(_pending(ctx)) == 1
