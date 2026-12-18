import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app, store

client = TestClient(app)


def chat(message):
    r = client.post("/api/chat", json={"message": message})
    assert r.status_code == 200
    return [json.loads(line) for line in r.text.splitlines()]


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_weather_question_picks_weather_tool():
    turn = next(e for e in chat("내일 서울 날씨 어때?") if e["type"] == "turn")
    assert [t["name"] for t in turn["tools"]] == ["get_weather"]


def test_crisis_message_gets_fixed_safety_reply():
    events = chat("요즘 너무 죽고 싶어")
    text = "".join(e["text"] for e in events if e["type"] == "delta")
    assert "109" in text


def test_reminder_is_saved_with_timezone():
    chat("내일 아침 8시에 물 마시라고 알려 줘")
    pending = store.list_reminders("local-user", status="pending")
    assert pending and pending[-1]["due_at"].tzinfo is not None


def test_due_reminder_is_delivered_only_once():
    due = datetime.now(timezone.utc) - timedelta(minutes=1)
    store.add_reminder("local-user", "테스트 약속", due)
    now = datetime.now(timezone.utc)
    first = store.claim_due_reminders("local-user", now)
    second = store.claim_due_reminders("local-user", now)
    assert [r["text"] for r in first].count("테스트 약속") == 1
    assert "테스트 약속" not in [r["text"] for r in second]


def test_ocr_is_off_by_default():
    r = client.post("/api/ocr", files={"photo": ("a.png", b"x", "image/png")})
    assert r.status_code == 404


def test_ocr_model_reads_photo_and_keeps_lines(monkeypatch):
    import io
    from types import SimpleNamespace

    import openai
    from PIL import Image

    from app import ocr

    sent = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, model, messages):
            sent["model"] = model
            sent["url"] = messages[0]["content"][1]["image_url"]["url"]
            reply = SimpleNamespace(content=" 12월 19일 오후 3시 \n\n치과 ")
            return SimpleNamespace(choices=[SimpleNamespace(message=reply)])

    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "white").save(buf, format="PNG")
    assert ocr.read_text_with_model(buf.getvalue(), "test-key") == "12월 19일 오후 3시\n치과"
    assert sent["model"] == ocr.VISION_MODEL
    assert sent["url"].startswith("data:image/png;base64,")


def test_feedback_on_my_answer_is_accepted():
    events = chat("안녕")
    message_id = next(e["message_id"] for e in events if e["type"] == "done")
    assert client.post("/api/feedback", json={"message_id": message_id, "value": "down"}).json() == {"ok": True}
    assert client.post("/api/report", json={"message_id": message_id, "reason": "시험"}).json() == {"ok": True}


def test_feedback_on_unknown_message_is_rejected():
    # 내 답이 아닌 메시지 번호(없는 번호, 내가 보낸 메시지)에는 반응을 남길 수 없다
    assert client.post("/api/feedback", json={"message_id": 999999, "value": "up"}).status_code == 404
    assert client.post("/api/feedback", json={"message_id": 1, "value": "별로"}).status_code == 422


def test_feedback_score_goes_to_the_answer_trace(monkeypatch):
    from app import tracing
    sent = []
    monkeypatch.setattr(tracing, "score", lambda trace_id, name, value, comment=None: sent.append((trace_id, name, value)) or True)
    saved = store.add_message(client.get("/api/me").json()["id"], "assistant", "답", {"trace_id": "abc123"})
    client.post("/api/feedback", json={"message_id": saved["id"], "value": "up"})
    client.post("/api/feedback", json={"message_id": saved["id"], "value": "down"})
    client.post("/api/report", json={"message_id": saved["id"], "reason": "틀린 날짜"})
    assert sent == [("abc123", "user-feedback", 1), ("abc123", "user-feedback", 0), ("abc123", "report", 1)]


def test_changing_feedback_replaces_the_same_score(monkeypatch):
    # 별로예요를 눌렀다가 좋아요로 바꾸면 점수가 하나 더 생기지 않고 같은 점수 번호로 다시 보낸다
    from app import tracing

    class FakeLangfuse:
        def __init__(self):
            self.sent = []

        def create_score(self, **fields):
            self.sent.append(fields)

    fake = FakeLangfuse()
    monkeypatch.setattr(tracing, "client", lambda: fake)
    tracing.score("abc123", "user-feedback", 0)
    tracing.score("abc123", "user-feedback", 1)
    assert [s["score_id"] for s in fake.sent] == ["abc123-user-feedback", "abc123-user-feedback"]
    assert [s["value"] for s in fake.sent] == [0, 1]
