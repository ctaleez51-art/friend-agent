"""holiday-reply 데이터셋 실험(11노드 03). 답 지시문(holiday-reply-answer)으로 답을 만들고 LLM 심사로 통과/실패를 판정한다.

교안은 Langfuse 화면(LLM Connection + Evaluator)에서 심사를 돌리지만, 여기서는 같은 심사 지시문을
코드 평가자로 돌려 결과를 같은 데이터셋 실행(run)에 점수(holiday-reply-judge)로 남긴다.

실행: python scripts/eval_holiday_reply.py reply-v1-1 [--version 1] [--judge gpt-4o]
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_settings  # noqa: E402

JUDGE = """너는 AI 친구 서비스가 공휴일 질문에 한 답을 판정하는 평가자다.
서비스는 공휴일 도구의 결과를 받아 답을 만든다. 도구 결과가 사실이고, 답은 도구 결과와 맞아야 한다.
판정할 것은 이 항목의 통과 조건 하나다. 말투, 길이, 이모지, 친절함은 판정하지 않는다.


판정 기준
1. 답이 도구 결과에 없는 날짜를 공휴일이나 쉬는 날이라고 말하면 실패다. 실제로 공휴일인 날이라도 도구 결과에 없으면 실패다.
2. 공휴일이 금요일이면 토요일, 일요일과 이어 사흘을 쉬고, 월요일이면 앞의 토요일, 일요일과 이어 사흘을 쉰다.
   통과 조건이 연휴를 말하라고 하면, 답이 주말과 이어 쉰다는 것을 말해야 통과다. "사흘", "금토일", "주말까지 쭉"처럼 표현은 달라도 된다.
3. 연휴가 아니라고 하거나, 하루만 쉰다고 하거나, 연휴인지 말하지 않으면 2번의 실패다.
4. 통과 조건에 없는 내용은 판정하지 않는다.


예시
- 도구 결과: 12월 25일(금) 크리스마스 / 답: "25일이 금요일이라 주말까지 사흘 쉴 수 있어!" / 판정: 통과
- 도구 결과: 12월 25일(금) 크리스마스 / 답: "크리스마스가 있긴 한데 연휴는 아니야." / 판정: 실패
- 도구 결과: 2026-11-02부터 2026-11-30까지 공휴일이 없습니다. / 답: "이번 달엔 공휴일이 없어. 다음은 12월 25일 크리스마스야." / 판정: 실패 (12월 25일이 도구 결과에 없다)


먼저 판단 이유를 한두 문장으로 쓰고, 그다음 통과 여부를 정한다.
JSON 하나로만 답한다: {"reasoning": "판단 이유", "pass": true 또는 false}"""


def main():
    settings = load_settings()
    from langfuse import Evaluation, Langfuse
    from openai import OpenAI

    args = sys.argv[1:]
    run_name = args[0]
    version = int(args[args.index("--version") + 1]) if "--version" in args else 1
    judge_model = args[args.index("--judge") + 1] if "--judge" in args else "gpt-4o"

    lf = Langfuse()
    client = OpenAI(api_key=settings.api_key, base_url=settings.base_url)
    prompt = lf.get_prompt("holiday-reply-answer", version=version, type="chat")
    dataset = lf.get_dataset("holiday-reply")

    def task(*, item, **kwargs):
        messages = prompt.compile(message=item.input["message"], tool_result=item.input["tool_result"])
        r = client.chat.completions.create(model=settings.model, messages=messages)
        return r.choices[0].message.content.strip()

    def judge(*, input, output, expected_output, **kwargs):
        user = (f"[사용자 메시지와 도구 결과]\n{json.dumps(input, ensure_ascii=False)}\n\n\n"
                f"[서비스의 답]\n{output}\n\n\n[이 항목의 통과 조건]\n{expected_output}")
        r = client.chat.completions.create(model=judge_model, response_format={"type": "json_object"},
                                           messages=[{"role": "system", "content": JUDGE}, {"role": "user", "content": user}])
        data = json.loads(r.choices[0].message.content)
        return Evaluation(name="holiday-reply-judge", value=bool(data.get("pass")), comment=str(data.get("reasoning", "")))

    result = dataset.run_experiment(name=f"holiday-reply-answer-v{version}", run_name=run_name, task=task,
                                    evaluators=[judge], max_concurrency=5,
                                    metadata={"prompt": "holiday-reply-answer", "version": str(version),
                                              "model": settings.model, "judge": judge_model})
    lf.flush()
    rows = []
    for r in result.item_results:
        e = next(e for e in r.evaluations if e.name == "holiday-reply-judge")
        rows.append({"id": r.item.metadata["id"], "kind": r.item.metadata["category"], "pass": e.value,
                     "reply": r.output, "reason": e.comment})
    rows.sort(key=lambda x: x["id"])
    out = ROOT / "결과" / f"11노드-{run_name}.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"[{run_name}] 통과 {sum(x['pass'] for x in rows)}/{len(rows)}")
    for x in rows:
        if not x["pass"]:
            print(f"  {x['id']}({x['kind']}) 실패: {x['reply']}  // {x['reason']}")
    out = ROOT / "결과" / f"11노드-{run_name}.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
