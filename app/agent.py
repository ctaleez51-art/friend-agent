"""메시지 하나를 처리하는 흐름(한 턴).

① 안전장치: 위기 표현이면 정해진 안전 응답으로 끝낸다(코드 규칙).
② 도구 선택: 모델이 도구를 0~2개 고른다. 확신이 낮으면 되묻는다(router.py).
③ 도구 실행: 날씨, 미세먼지, 공휴일, 약속(tools.py).
④ 답 생성: 캐릭터 지시문 + 기억 + 도구 결과 + 최근 대화로 답을 스트리밍한다.
⑤ 기억 정리: 답을 다 보낸 뒤 같은 요청 안에서 기억 메모와 대화 요약을 갱신한다(memory.py).
   Cloud Run 기본 설정(요청 기반 과금)에서는 응답이 끝난 뒤 CPU가 거의 주어지지 않아서,
   응답 뒤 백그라운드로 돌리면 기억 정리가 멈추거나 늦어진다. 그래서 응답을 닫기 전에 처리한다.

결과는 이벤트(dict)로 하나씩 내보낸다. show_panel 이 꺼져 있으면(production) 개발용 이벤트는 아예 만들지 않는다.
"""
from datetime import datetime, timedelta, timezone

from app import memory, tracing, when
from app.logs import log
from app.persona import DEFAULT_CHARACTER, build_persona
from app.router import choose
from app.safety import CRISIS_REPLY, is_crisis
from app.tools import TOOLS, Context, run_tool

GREETING_GAP = timedelta(hours=6)  # 마지막 대화 뒤 이만큼 지나면 앱을 열 때 먼저 말을 건다


def system_prompt(character, now, location, memories, summary, tool_lines=(), clarify=False):
    parts = [build_persona(character),
             f"[지금] {when.label(now)} ({now.tzinfo}), 사용자 지역: {location}\n[달력]\n{when.calendar_hint(now)}"]
    block = memory.memory_block(memories, summary)
    if block:
        parts.append(block)
    if tool_lines:
        parts.append("[도구 결과]\n" + "\n".join(f"- {line}" for line in tool_lines))
    if clarify:
        parts.append("[되묻기]\n사용자가 무엇을 원하는지 확실하지 않다. 짧게 되물어서 확인한다.")
    return "\n\n".join(parts)


def _forget_usage(llm):
    # 단계마다 토큰 수를 새로 읽으려고 지난 호출의 값을 지운다(가짜 LLM 등 속성을 못 바꾸는 경우는 넘어간다)
    try:
        llm.last_usage = None
    except AttributeError:
        pass


def _with_trace(meta, trace):
    # 답 메시지에 트레이스 ID 를 함께 저장한다. 사용자가 좋아요·별로예요·신고를 누르면 이 값으로 점수를 붙인다.
    return {**meta, "trace_id": trace.trace_id} if trace.trace_id else meta


def run_turn(message, uid, llm, store, show_panel):
    settings = store.get_settings(uid)
    now = when.now_in(settings["timezone"])
    # 트레이스 하나 = 메시지 한 턴. 세션은 사용자별 하루 단위로 묶는다(이 앱에는 대화방 구분이 없다).
    trace = tracing.start_turn(uid, f"{uid}-{now:%Y-%m-%d}", message)
    try:
        yield from _run_turn(message, uid, llm, store, show_panel, settings, now, trace)
    finally:
        trace.end()


def _run_turn(message, uid, llm, store, show_panel, settings, now, trace):
    character = store.get_character(uid) or DEFAULT_CHARACTER
    memories, summary, recent = memory.build_context(store, uid)
    history = [{"role": m["role"], "content": m["content"]} for m in recent]
    store.add_message(uid, "user", message)

    # ① 위기 표현
    step = tracing.begin(trace, "안전장치", {"message": message})
    crisis = is_crisis(message)
    tracing.finish(step, {"crisis": crisis})
    if crisis:
        guards = ["위기 표현이 있어 캐릭터 설정과 상관없이 정해진 안전 응답을 보냈습니다."]
        if show_panel:
            yield {"type": "turn", "tools": [], "confidence": None, "reason": "", "decided_by": "rule",
                   "action": "safety", "guards": guards}
        yield {"type": "delta", "text": CRISIS_REPLY}
        saved = store.add_message(uid, "assistant", CRISIS_REPLY,
                                  _with_trace({"action": "safety", "guards": guards}, trace))
        log("WARNING", "위기 표현 안전 응답")
        trace.update(output={"reply": CRISIS_REPLY, "action": "safety"})
        yield {"type": "done", "message_id": saved["id"]}
        return

    # ② 도구 선택
    _forget_usage(llm)
    step = tracing.begin(trace, "도구 선택", {"message": message, "now": now.isoformat()},
                         generation=getattr(llm, "can_reason", False))
    choice = choose(message, history, now, settings["location"], llm, user_id=uid)
    picked = {"tools": choice.tools, "confidence": choice.confidence, "reason": choice.reason,
              "decided_by": choice.decided_by, "action": choice.action, "guards": choice.guards}
    if choice.label in ("prod-a", "prod-b"):
        trace.update(metadata={"ab_variant": choice.label[-1]})
    tracing.finish(step, picked, llm=llm if choice.decided_by == "model" else None, prompt=choice.prompt)
    if show_panel:
        yield {"type": "turn", "tools": [{"name": t["name"], "label": TOOLS[t["name"]]["label"], "args": t["args"]}
                                         for t in choice.tools],
               "confidence": choice.confidence, "reason": choice.reason, "decided_by": choice.decided_by,
               "action": choice.action, "guards": choice.guards}

    # ③ 도구 실행
    ctx = Context(store, uid, settings["location"], settings["timezone"])
    results = []
    for t in choice.tools:
        step = tracing.begin(trace, f"도구 실행: {t['name']}", {"name": t["name"], "args": t["args"]})
        r = run_tool(t["name"], t["args"], ctx)
        tracing.finish(step, {"ok": r.ok, "summary": r.summary})
        results.append(r)
    for r in results:
        if show_panel:
            yield {"type": "tool", "name": r.name, "label": TOOLS[r.name]["label"], "ok": r.ok,
                   "summary": r.summary, "data": r.data}
        # 이미 있어서 다시 저장하지 않은 약속은 화면에 '저장했다'고 알리지 않는다
        if r.ok and r.name in ("create_reminder", "cancel_reminder") and not r.data.get("duplicate"):
            yield {"type": "reminder", "action": r.name, "summary": r.summary}

    # ④ 답 생성
    system = system_prompt(character, now, settings["location"], memories, summary,
                           [r.summary for r in results], clarify=choice.action == "clarify")
    if show_panel:
        yield {"type": "context", "memories": [m["text"] for m in memories],
               "summary": summary["text"] if summary else None, "recent_messages": len(history)}
    reply = ""
    prompt = [{"role": "system", "content": system}, *history, {"role": "user", "content": message}]
    _forget_usage(llm)
    step = tracing.begin(trace, "답 생성", prompt, generation=True)
    first_token_at = None
    for chunk in llm.chat_stream(prompt):
        if first_token_at is None:
            first_token_at = datetime.now(timezone.utc)  # 첫 글자가 나온 시각(Langfuse 가 첫 토큰까지 걸린 시간을 계산한다)
        reply += chunk
        yield {"type": "delta", "text": chunk}
    tracing.finish(step, reply, llm=llm, first_token_at=first_token_at)
    trace.update(output={"reply": reply})
    meta = {"tools": [t["name"] for t in choice.tools], "confidence": choice.confidence,
            "action": choice.action, "guards": choice.guards}
    saved = store.add_message(uid, "assistant", reply, _with_trace(meta, trace))

    # ⑤ 기억 정리
    yield {"type": "memory_start"}
    _forget_usage(llm)
    step = tracing.begin(trace, "기억 정리", {"message": message, "reply": reply},
                         generation=getattr(llm, "can_reason", False))
    changes = memory.update_memories(store, uid, message, reply, now, llm)
    summarized = memory.maybe_summarize(store, uid, llm)  # 요약도 같은 단계에서 한다. 토큰 수는 두 호출을 더한 값
    tracing.finish(step, {**{k: [m["text"] for m in v] for k, v in changes.items()}, "summarized": summarized},
                   llm=llm if getattr(llm, "can_reason", False) else None)
    yield {"type": "memory", "added": [m["text"] for m in changes["added"]],
           "updated": [m["text"] for m in changes["updated"]], "removed": [m["text"] for m in changes["removed"]]}
    yield {"type": "done", "message_id": saved["id"]}


def greet(uid, llm, store):
    """앱을 열 때 먼저 말을 건다. 때가 된 약속이 있거나, 대화가 처음이거나, 오래 쉬었을 때만.

    약속은 '전달됨'으로 바꾸는 데 성공한 것만 전한다. 창을 두 개 열어도 같은 약속을 두 번 전하지 않는다.
    """
    settings = store.get_settings(uid)
    character = store.get_character(uid) or DEFAULT_CHARACTER
    now = when.now_in(settings["timezone"])
    due = store.claim_due_reminders(uid, now)
    last = store.recent_messages(uid, 1)
    if not due and last and now - last[-1]["created_at"] < GREETING_GAP:
        return None

    memories, summary, _ = memory.build_context(store, uid)
    lines = [f"약속 알림: '{r['text']}' ({when.label(r['due_at'].astimezone(now.tzinfo))} 예정이었음)" for r in due]
    system = system_prompt(character, now, settings["location"], memories, summary, lines)
    guide = ["사용자가 방금 앱을 열었다. 네가 먼저 1~2문장으로 말을 건다."]
    guide.append("[도구 결과]의 약속 알림을 꼭 전한다." if due else "전할 약속은 없다. 약속이나 알림 이야기를 꺼내지 않는다.")
    guide.append("기억 메모에 오늘이거나 이미 지난 일정이 있으면 어땠는지 물어본다.")
    if not last:
        guide.append("처음 만난 사이다. 이름을 넣어 짧게 자기소개를 한다.")
    system += "\n\n[먼저 말 걸기]\n" + " ".join(guide)
    text = llm.complete_text([{"role": "system", "content": system},
                              {"role": "user", "content": "(앱을 열었다. 먼저 말을 걸어 줘)"}])
    saved = store.add_message(uid, "assistant", text, {"action": "greeting", "reminders": [r["id"] for r in due]})
    log("INFO", "먼저 말 걸기", reminders=len(due))
    return {"id": saved["id"], "text": text, "reminders": [r["text"] for r in due]}
