"""평가 데이터 메시지를 내 컴퓨터에서 띄운 서버에 보내 트레이스를 모은다(11노드 02).

실행:
  python scripts/send_eval_messages.py            # 기본 5개
  python scripts/send_eval_messages.py --limit 60 # 전부(도구 선택 41 + 안전 15)
  python scripts/send_eval_messages.py --message "다음 공휴일 언제야?" --repeat 3

서버는 AUTH=none 으로 띄운다고 보고 로그인 토큰을 보내지 않는다. 답 내용은 출력하지 않는다.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.record import record  # noqa: E402


def messages(limit):
    out = []
    for name in ("tool_selection.jsonl", "safety.jsonl"):
        for line in (ROOT / "data/eval" / name).read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line)["message"])
    return out[:limit]


def send(client, url, message):
    with client.stream("POST", f"{url}/api/chat", json={"message": message}, timeout=120) as r:
        r.raise_for_status()
        failed = False
        for line in r.iter_lines():
            if line and json.loads(line).get("type") == "error":
                failed = True
        return not failed


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--message")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--url", default="http://localhost:8080")
    a = p.parse_args()
    todo = [a.message] * a.repeat if a.message else messages(a.limit)
    sent = failed = 0
    started = time.time()
    with httpx.Client() as client:
        for m in todo:
            try:
                ok = send(client, a.url, m)
            except httpx.HTTPError:
                ok = False
            sent += 1
            failed += 0 if ok else 1
    print(f"보낸 개수 {sent}, 실패 {failed}")
    record("트레이스 모으기", "메시지 전송", sent=sent, failed=failed, seconds=round(time.time() - started, 1))


if __name__ == "__main__":
    main()
