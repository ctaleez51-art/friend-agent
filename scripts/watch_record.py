# [Claude 추가] 교안에 없는 파일 — watch_requests.py 와 같은 일을 하면서, 요청 하나하나를 시각화용 기록 파일에 남긴다.
"""요청 확인 + 기록 스크립트 (8노드 시각화용).

scripts/watch_requests.py 와 똑같이 /version 에 일정 간격으로 요청하고 같은 요약을 보여 준다.
추가로 요청마다 시각, 응답한 리비전(또는 실패), 걸린 시간(ms), 실험 이름을
결과/8노드-기록.jsonl 에 한 줄씩 이어서 쌓는다. 대화 내용 같은 개인정보는 기록하지 않는다.

실행:
  python scripts/watch_record.py http://localhost:8080 --label "green 전환"
  python scripts/watch_record.py http://localhost:8080 --seconds 60 --label "green 중단(기본 대기)"
"""
import argparse
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import httpx

MAX_SECONDS = 300
기록파일 = Path(__file__).resolve().parent.parent / "결과" / "8노드-기록.jsonl"  # [Claude 추가] 기록 위치


def 기록(사건: dict):  # [Claude 추가] 사건 하나를 기록 파일 끝에 붙인다
    기록파일.parent.mkdir(exist_ok=True)
    with open(기록파일, "a", encoding="utf-8") as f:
        f.write(json.dumps(사건, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description="배포 중 요청 성공·실패 세기 + 기록")
    parser.add_argument("url", help="서비스 주소 (예: http://localhost:8080)")
    parser.add_argument("--interval", type=float, default=0.2, help="요청 간격(초), 기본 0.2")
    parser.add_argument("--seconds", type=int, default=MAX_SECONDS, help=f"최대 실행 시간(초), 기본 {MAX_SECONDS}, 상한 {MAX_SECONDS}")
    parser.add_argument("--label", default="측정", help="[Claude 추가] 실험 이름 (기록에 같이 남김)")
    parser.add_argument("--node", default="8노드", help="[Claude 추가] 기록 파일 이름 앞부분 (예: 9노드 → 결과/9노드-기록.jsonl)")
    args = parser.parse_args()
    global 기록파일  # [Claude 추가] 노드마다 기록 파일을 나눈다
    기록파일 = 기록파일.parent / f"{args.node}-기록.jsonl"
    url = args.url.rstrip("/") + "/version"
    limit = min(args.seconds, MAX_SECONDS)
    interval = max(args.interval, 0.1)

    total, failures, by_revision, fail_times = 0, 0, Counter(), []
    last_revision = None
    started = time.time()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")  # [Claude 추가] 측정 한 번을 구분하는 이름
    기록({"type": "start", "run": run_id, "label": args.label, "t": started,
         "time": datetime.now().isoformat(timespec="milliseconds"), "url": url, "interval": interval, "limit": limit})
    print(f"{url} 에 {interval}초마다 요청합니다. 최대 {limit}초 뒤 멈춥니다. 멈추려면 Ctrl+C.")
    print(f"[기록] {기록파일} 에 '{args.label}' 로 남깁니다.")
    try:
        with httpx.Client(timeout=2.0) as client:
            while time.time() - started < limit:
                now = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                total += 1
                t0 = time.time()
                result, error_name, banner = None, None, None
                try:
                    r = client.get(url)
                    if r.status_code == 200:
                        body = r.json()
                        revision = body.get("revision", "?")
                        banner = body.get("banner")  # [Claude 추가] 9노드: BANNER 값으로 어느 리비전인지 같이 남김
                        result = revision
                        by_revision[revision] += 1
                        if revision != last_revision:
                            print(f"{now}  응답 리비전: {revision}")
                            last_revision = revision
                    else:
                        failures += 1
                        fail_times.append(now)
                        result, error_name = "fail", f"HTTP {r.status_code}"
                        print(f"{now}  실패: 응답 코드 {r.status_code}")
                except httpx.HTTPError as error:
                    failures += 1
                    fail_times.append(now)
                    result, error_name = "fail", type(error).__name__
                    print(f"{now}  실패: {type(error).__name__}")
                # [Claude 추가] 요청 하나 기록
                기록({"type": "request", "run": run_id, "label": args.label, "t": t0,
                     "time": datetime.fromtimestamp(t0).isoformat(timespec="milliseconds"),
                     "result": result, "banner": banner, "error": error_name, "ms": round((time.time() - t0) * 1000)})
                time.sleep(interval)
    except KeyboardInterrupt:
        pass

    print("\n── 요약 ──")
    print(f"전체 요청 {total}건, 실패 {failures}건, 걸린 시간 {time.time() - started:.0f}초")
    for revision, count in by_revision.most_common():
        print(f"  {revision}: {count}건 ({count / max(total, 1):.0%})")
    if fail_times:
        print(f"실패 시각: 처음 {fail_times[0]}, 마지막 {fail_times[-1]}")
    print("실패가 있으면 그 시각을 배포 단계(콘솔, Actions 로그의 시각)와 맞춰 본다. 내 네트워크 문제도 실패로 잡힐 수 있다.")
    # [Claude 추가] 측정 끝 기록
    기록({"type": "end", "run": run_id, "label": args.label, "t": time.time(),
         "total": total, "failures": failures, "by_revision": dict(by_revision)})


if __name__ == "__main__":
    main()
