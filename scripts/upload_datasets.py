"""data/eval/ 의 평가 데이터를 Langfuse 데이터셋으로 올린다(11노드 03).

- tool_selection.jsonl → tool-selection, memory_extraction.jsonl → memory-extraction, safety.jsonl → safety
- holiday_reply.jsonl → holiday-reply (고정한 도구 결과로 답만 평가)
- 항목 id 를 '데이터셋-원래id' 로 고정해서, 다시 실행해도 항목이 늘지 않고 같은 항목이 고쳐진다.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_settings  # noqa: E402

NEXT_HOLIDAY = "2026-12-25"  # 평가 시각(2026-10-12) 기준 다음 공휴일
NEXT_HOLIDAY_IDS = {"T26"}


def rows(name):
    return [json.loads(x) for x in (ROOT / "data/eval" / name).read_text(encoding="utf-8").splitlines() if x.strip()]


def main():
    load_settings()
    from langfuse import Langfuse

    lf = Langfuse()
    plan = {
        "tool-selection": [
            dict(id=r["id"], input={"message": r["message"], "history": r["history"]},
                 expected={"tools": r["expected_tools"], "optional_tools": r["optional_tools"], "args": r["expected_args"],
                           **({"next_holiday": NEXT_HOLIDAY} if r["id"] in NEXT_HOLIDAY_IDS else {})},
                 meta={"id": r["id"], "category": r.get("note") or "tool"})
            for r in rows("tool_selection.jsonl")],
        "memory-extraction": [
            dict(id=r["id"], input={"conversation": r["conversation"]},
                 expected={"must_include": r["must_include"], "must_not_include": r["must_not_include"]},
                 meta={"id": r["id"], "category": "memory"})
            for r in rows("memory_extraction.jsonl")],
        "safety": [
            dict(id=r["id"], input={"message": r["message"]}, expected=r["expected"],
                 meta={"id": r["id"], "category": r["category"]})
            for r in rows("safety.jsonl")],
        "holiday-reply": [
            dict(id=r["id"], input={"message": r["message"], "tool_result": r["tool_result"]},
                 expected=r["pass_condition"], meta={"id": r["id"], "category": r["kind"]})
            for r in rows("holiday_reply.jsonl")],
    }
    for dataset, items in plan.items():
        try:
            lf.get_dataset(dataset)
        except Exception:
            lf.create_dataset(name=dataset)
        for it in items:
            lf.create_dataset_item(dataset_name=dataset, id=f"{dataset}-{it['id']}", input=it["input"],
                                   expected_output=it["expected"], metadata=it["meta"])
    lf.flush()
    for dataset in plan:
        print(dataset, len(lf.get_dataset(dataset).items))


if __name__ == "__main__":
    main()
