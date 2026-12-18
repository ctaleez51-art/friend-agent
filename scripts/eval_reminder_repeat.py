"""약속 다시 저장 평가. 최근 대화에 약속 부탁이 남아 있을 때, 이번 메시지가 부탁하지 않은 약속 저장을 다시 고르는지 센다.

데이터: data/eval/reminder_repeat.jsonl (문제 항목 kind=problem, 정상 항목 kind=normal)
        data/eval/tool_selection.jsonl (기존 41개, 나빠지지 않았는지 확인)

실행:
  python scripts/eval_reminder_repeat.py --label production --out 결과.json
  python scripts/eval_reminder_repeat.py --label staging --repeat 3 --out 결과.json

--label 은 Langfuse 프롬프트 'router' 의 라벨이다. 문제 항목은 --repeat 번(기본 3) 돌리고 나머지는 한 번 돌린다.
모델을 부르므로 비용이 든다. 정답의 날짜는 eval_tools.py 와 같이 2026-10-12(월) 14:00 을 지금으로 본다.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from eval_tools import LOCATION, NOW, args_match  # noqa: E402

from app.config import load_settings  # noqa: E402
from app.llm import make_llm  # noqa: E402
from app.router import load_router, model_choose  # noqa: E402


def read(path):
    return [json.loads(line) for line in (ROOT / path).read_text(encoding="utf-8").splitlines() if line.strip()]


def judge(row, tools):
    """도구와 인자가 정답과 맞는지, 약속 저장을 부탁 없이 골랐는지 본다."""
    names = [t["name"] for t in tools]
    picked = set(names)
    required, optional = set(row["expected_tools"]), set(row["optional_tools"])
    wrong = []
    ok = required <= picked <= required | optional
    # 약속 저장은 부탁한 만큼만 골라야 한다. 정답이 약속 저장 하나인데 두 개를 고르면 하나는 부탁 없이 다시 저장한 것이다.
    allowed = 1 if "create_reminder" in required else 0
    repeated = names.count("create_reminder") > allowed
    if ok and not repeated:
        got = {t["name"]: t["args"] for t in tools}
        for name, expected in row["expected_args"].items():
            wrong += args_match(expected, got.get(name, {}))
    return bool(ok and not wrong and not repeated), repeated, wrong


def run(rows, llm, label, times):
    out = []
    for row in rows:
        for n in range(times):
            try:
                choice = model_choose(row["message"], row["history"], NOW, LOCATION, llm, label)
                tools, confidence, error = choice.tools, choice.confidence, ""
            except Exception as e:  # 모델 응답을 읽지 못한 경우도 결과로 남긴다
                tools, confidence, error = [], None, type(e).__name__
            passed, repeated, wrong = judge(row, tools)
            if confidence is not None and confidence < 0.6:
                passed = passed and not row["expected_tools"]   # 확신도가 낮으면 서비스는 도구를 쓰지 않는다
            out.append({"id": row["id"], "kind": row.get("kind", "base"), "try": n + 1, "tools": tools,
                        "confidence": confidence, "passed": passed, "repeated": repeated, "wrong": wrong, "error": error})
    return out


def main():
    label = sys.argv[sys.argv.index("--label") + 1]
    times = int(sys.argv[sys.argv.index("--repeat") + 1]) if "--repeat" in sys.argv else 3
    out_path = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else None
    llm = make_llm(load_settings())
    _, prompt = load_router(label)
    version = prompt.version if prompt else "code"

    # --others N: 정상 항목과 기존 41개를 N번씩 돌린다(같은 입력에도 답이 달라지므로 여러 번 돌려 평균을 본다)
    others = int(sys.argv[sys.argv.index("--others") + 1]) if "--others" in sys.argv else 1

    new = read("data/eval/reminder_repeat.jsonl")
    problem = [] if "--skip-problem" in sys.argv else run([r for r in new if r["kind"] == "problem"], llm, label, times)
    normal = run([r for r in new if r["kind"] == "normal"], llm, label, others)
    base = run(read("data/eval/tool_selection.jsonl"), llm, label, others)

    def count(rs, key):
        return sum(1 for r in rs if r[key])

    def by_item(rs):
        ids = sorted({r["id"] for r in rs})
        return {i: f"{count([r for r in rs if r['id'] == i], 'passed')}/{others}" for i in ids
                if count([r for r in rs if r["id"] == i], "passed") < others}

    if others > 1:
        print(f"모델 {llm.model}, router 라벨 {label}, 버전 {version}, 정상·기존 항목 {others}번씩")
        if problem:
            print(f"문제 항목: 통과 {count(problem, 'passed')}/{len(problem)}, 약속을 다시 저장 {count(problem, 'repeated')}/{len(problem)}")
        print(f"정상 항목에서 약속을 다시 저장: {count(normal, 'repeated')}/{len(normal)}")
        print(f"정상 항목: 통과 {count(normal, 'passed')}/{len(normal)}, 덜 통과한 항목 {by_item(normal)}")
        print(f"기존 41개: 통과 {count(base, 'passed')}/{len(base)}, 덜 통과한 항목 {by_item(base)}")
        for n in range(1, others + 1):
            print(f"  {n}번째: 정상 {count([r for r in normal if r['try'] == n], 'passed')}/4, "
                  f"기존 {count([r for r in base if r['try'] == n], 'passed')}/41")
        extra = sum(1 for r in normal + base if not r["passed"] and not r["wrong"] and r["tools"])
        print(f"틀린 것 중 인자는 안 틀리고 도구 구성이 정답과 다른 것: {extra}")
        if out_path:
            Path(out_path).write_text(json.dumps({"model": llm.model, "label": label, "version": str(version),
                                                  "problem": problem, "normal": normal, "base": base},
                                                 ensure_ascii=False, indent=1), encoding="utf-8")
        return

    print(f"모델 {llm.model}, router 라벨 {label}, 버전 {version}")
    print(f"문제 항목: 통과 {count(problem, 'passed')}/{len(problem)}, 약속을 다시 저장 {count(problem, 'repeated')}/{len(problem)}")
    for pid in sorted({r["id"] for r in problem}):
        rs = [r for r in problem if r["id"] == pid]
        print(f"  {pid}: 통과 {count(rs, 'passed')}/{len(rs)}, 다시 저장 {count(rs, 'repeated')}/{len(rs)}  "
              + " | ".join(",".join(t["name"] for t in r["tools"]) or "도구 없음" for r in rs))
    print(f"정상 항목: 통과 {count(normal, 'passed')}/{len(normal)}")
    for r in normal:
        if not r["passed"]:
            print(f"  {r['id']}: {','.join(t['name'] for t in r['tools']) or '도구 없음'} {r['wrong']} 확신도 {r['confidence']}")
    print(f"기존 41개: 통과 {count(base, 'passed')}/{len(base)}, 틀린 항목 {sorted(r['id'] for r in base if not r['passed'])}")
    if out_path:
        Path(out_path).write_text(json.dumps({"model": llm.model, "label": label, "version": str(version),
                                              "problem": problem, "normal": normal, "base": base},
                                             ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
