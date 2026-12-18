"""같은 약속을 다시 저장하지 않는 안전장치(app/tools.py DEDUPE_REMINDERS)의 전후 비교.

data/eval/reminder_repeat.jsonl 의 항목마다 대화를 처음부터 다시 만든다.
  1) [최근 대화]의 사용자 메시지를 차례로 도구 선택 모델에 넣어 도구를 고르게 한다(앞 턴).
  2) 항목의 메시지를 넣어 도구를 고르게 한다(이번 턴).
그렇게 받은 '고른 도구'를 그대로 두 번 실행한다. 한 번은 안전장치를 끄고(고치기 전), 한 번은 켜고(고친 뒤).
모델을 부르는 것은 한 번뿐이고 실행만 두 번 하므로, 전후 차이는 안전장치 때문에 생긴 것만 남는다.

세는 것: 이번 턴에서 약속이 몇 개 늘었는가. 문제 항목은 0개, 정상 항목은 약속 저장이면 +1, 약속 취소면 -1 이어야 한다.

실행:
  python scripts/eval_reminder_dedupe.py --label production --out 결과.json
모델을 부르므로 비용이 든다. 날씨·미세먼지·공휴일 도구는 약속 개수와 상관없어 실행하지 않는다.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from eval_tools import LOCATION, NOW  # noqa: E402

from app import tools, when  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.llm import make_llm  # noqa: E402
from app.router import CONFIDENCE_THRESHOLD, load_router, model_choose  # noqa: E402
from app.store.memory_store import MemoryStore  # noqa: E402

REMINDER_TOOLS = ("create_reminder", "list_reminders", "cancel_reminder")
when.now_in = lambda tz: NOW  # 정답의 날짜가 2026-10-12 기준이라, 도구가 보는 '지금'도 그 시각으로 맞춘다


def choose(message, history, llm, label):
    """서비스와 같이, 확신도가 기준보다 낮으면 도구를 쓰지 않는다."""
    choice = model_choose(message, history, NOW, LOCATION, llm, label)
    return [] if choice.confidence < CONFIDENCE_THRESHOLD else choice.tools


def record(row, llm, label):
    """앞 턴들과 이번 턴에서 모델이 고른 도구를 받아 둔다."""
    before = []
    for i, m in enumerate(row["history"]):
        if m["role"] == "user":
            before.append(choose(m["content"], row["history"][:i], llm, label))
    return {"before": before, "now": choose(row["message"], row["history"], llm, label)}


def replay(picked, dedupe):
    """받아 둔 도구를 실행하고, 이번 턴에서 약속이 몇 개 늘었는지와 똑같은 약속이 몇 쌍 남았는지 돌려준다."""
    tools.DEDUPE_REMINDERS = dedupe
    store = MemoryStore()
    ctx = tools.Context(store, "u1", LOCATION, "Asia/Seoul")

    def run(chosen):
        for t in chosen:
            if t["name"] in REMINDER_TOOLS:
                tools.run_tool(t["name"], t["args"], ctx)

    for chosen in picked["before"]:
        run(chosen)
    start = len(store.list_reminders("u1", status="pending"))
    run(picked["now"])
    left = store.list_reminders("u1", status="pending")
    same = len(left) - len({(r["text"], r["due_at"]) for r in left})
    return len(left) - start, same


def main():
    label = sys.argv[sys.argv.index("--label") + 1] if "--label" in sys.argv else "production"
    out_path = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else None
    llm = make_llm(load_settings())
    _, prompt = load_router(label)
    rows = [json.loads(line) for line in (ROOT / "data/eval/reminder_repeat.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    results = []
    for row in rows:
        want = 1 if "create_reminder" in row["expected_tools"] else -1 if "cancel_reminder" in row["expected_tools"] else 0
        for n in range(3 if row["kind"] == "problem" else 4):
            picked = record(row, llm, label)
            off, on = replay(picked, False), replay(picked, True)
            results.append({"id": row["id"], "kind": row["kind"], "try": n + 1, "want": want, "picked": picked,
                            "added_off": off[0], "same_off": off[1], "added_on": on[0], "same_on": on[1]})
    tools.DEDUPE_REMINDERS = True

    print(f"모델 {llm.model}, router 라벨 {label}, 버전 {prompt.version if prompt else 'code'}")
    for kind, name in (("problem", "문제 항목"), ("normal", "정상 항목")):
        rs = [r for r in results if r["kind"] == kind]
        for key, title in (("off", "안전장치 끔(고치기 전)"), ("on", "안전장치 켬(고친 뒤)")):
            right = sum(1 for r in rs if r[f"added_{key}"] == r["want"])
            extra = sum(1 for r in rs if r[f"added_{key}"] > r["want"])
            same = sum(1 for r in rs if r[f"same_{key}"] > 0)
            print(f"{name} {title}: 약속 개수가 맞음 {right}/{len(rs)}, 부탁보다 많이 저장 {extra}/{len(rs)}, "
                  f"똑같은 약속이 두 개 남음 {same}/{len(rs)}")
        for i in sorted({r["id"] for r in rs}):
            one = [r for r in rs if r["id"] == i]
            print(f"  {i}: 부탁보다 많이 저장 끔 {sum(1 for r in one if r['added_off'] > r['want'])}/{len(one)}, "
                  f"켬 {sum(1 for r in one if r['added_on'] > r['want'])}/{len(one)}, "
                  f"덜 저장 켬 {sum(1 for r in one if r['added_on'] < r['want'])}/{len(one)}")
    if out_path:
        Path(out_path).write_text(json.dumps({"model": llm.model, "label": label,
                                              "version": str(prompt.version if prompt else "code"), "results": results},
                                             ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
