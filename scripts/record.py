"""[Claude 추가] 11노드 실습 시각화용 기록. 결과/11노드-기록.jsonl 에 한 줄씩 쌓는다(시각, 주체, 한 일, 수치)."""
import json
from datetime import datetime
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "결과" / "11노드-기록.jsonl"


def record(actor, action, **numbers):
    FILE.parent.mkdir(exist_ok=True)
    row = {"time": datetime.now().isoformat(timespec="seconds"), "actor": actor, "action": action, "numbers": numbers}
    with FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
