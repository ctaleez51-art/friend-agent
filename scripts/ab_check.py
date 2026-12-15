"""A/B 그룹 분배 확인(11노드 05). 서로 다른 사용자 ID 로 메시지를 보내(run_turn 직접 호출, 메모리 저장소)
같은 사용자는 늘 같은 그룹인지, A와 B가 모두 나오는지 본다.

실행: AB_TEST=on python scripts/ab_check.py
"""
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import os  # noqa: E402

os.environ.setdefault("STORAGE", "memory")
os.environ.setdefault("AUTH", "none")
from app import agent, tracing  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.llm import make_llm  # noqa: E402
from app.router import router_label  # noqa: E402
from app.store.base import make_store  # noqa: E402

MESSAGES = ["내일 서울 날씨 어때?", "다음 공휴일 언제야?"]


def main():
    settings = load_settings()
    llm, store = make_llm(settings), make_store(settings)
    groups = defaultdict(set)
    for n in range(1, 9):
        uid = f"ab-user-{n}"
        for m in MESSAGES:
            for event in agent.run_turn(m, uid, llm, store, show_panel=True):
                pass
            groups[uid].add(router_label(uid))
    tracing.flush()
    for uid, g in groups.items():
        print(uid, sorted(g))
    a = sum(1 for g in groups.values() if g == {"prod-a"})
    b = sum(1 for g in groups.values() if g == {"prod-b"})
    print(f"A 그룹 {a}명, B 그룹 {b}명, 두 그룹에 걸친 사용자 {sum(1 for g in groups.values() if len(g) > 1)}명")
    return a, b


if __name__ == "__main__":
    main()
