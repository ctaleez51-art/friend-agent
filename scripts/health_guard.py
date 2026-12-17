# [Claude 추가] 교안에 없는 파일 — 8노드 추가과제3: 능동 헬스 체크(경비원)
"""green 경비원 스크립트.

2초마다 Nginx 컨테이너 안에서 green 의 /health 를 두드린다.
두 번 연속 대답이 없으면 Nginx 메모(default.conf)에서 green 줄을 주석으로 막고 reload 한 뒤 끝난다.
두드린 결과와 green 을 뺀 시각을 결과/8노드-기록.jsonl 에 남긴다.

실행:
  python scripts/health_guard.py
  python scripts/health_guard.py --conf C:/Users/ctale/bluegreen-lab/default.conf --target green
"""
import argparse
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

기록파일 = Path(__file__).resolve().parent.parent / "결과" / "8노드-기록.jsonl"


def 기록(사건: dict):
    기록파일.parent.mkdir(exist_ok=True)
    with open(기록파일, "a", encoding="utf-8") as f:
        f.write(json.dumps(사건, ensure_ascii=False) + "\n")


def 두드리기(nginx: str, target: str) -> bool:
    """Nginx 컨테이너 안에서 target:8080/health 에 1초 안에 대답하는지 본다."""
    try:
        r = subprocess.run(
            ["docker", "exec", nginx, "wget", "-q", "-O-", "-T", "1", f"http://{target}:8080/health"],
            capture_output=True, timeout=3,
        )
        return r.returncode == 0
    except subprocess.TimeoutExpired:
        return False


def 메모에서_빼기(conf: Path, target: str) -> bool:
    """default.conf 의 'server target:8080...' 줄을 주석으로 막는다. 바꿨으면 True."""
    text = conf.read_text(encoding="utf-8")
    pattern = re.compile(rf"^(\s*)(server\s+{re.escape(target)}:8080[^\n]*)$", re.MULTILINE)
    if not pattern.search(text):
        return False
    conf.write_text(pattern.sub(r"\1# [health_guard 제외] \2", text), encoding="utf-8")
    return True


def main():
    p = argparse.ArgumentParser(description="green 경비원: 연속 실패하면 upstream 에서 빼고 reload")
    p.add_argument("--conf", default="C:/Users/ctale/bluegreen-lab/default.conf", help="Nginx 메모 파일")
    p.add_argument("--target", default="green", help="지켜볼 컨테이너 이름")
    p.add_argument("--nginx", default="bg-nginx", help="Nginx 컨테이너 이름")
    p.add_argument("--interval", type=float, default=2.0, help="두드리는 간격(초)")
    p.add_argument("--fails", type=int, default=2, help="몇 번 연속 실패하면 뺄지")
    p.add_argument("--label", default="추가과제3 능동 헬스 체크", help="기록에 남길 실험 이름")
    args = p.parse_args()
    conf = Path(args.conf)

    print(f"{args.interval}초마다 {args.target} 을 두드립니다. {args.fails}번 연속 실패하면 메모에서 빼고 reload 합니다. 멈추려면 Ctrl+C.")
    연속실패 = 0
    try:
        while True:
            t = time.time()
            ok = 두드리기(args.nginx, args.target)
            now = datetime.fromtimestamp(t)
            기록({"type": "health", "label": args.label, "actor": args.target, "ok": ok,
                 "t": t, "time": now.isoformat(timespec="milliseconds")})
            연속실패 = 0 if ok else 연속실패 + 1
            print(f"{now.strftime('%H:%M:%S.%f')[:-3]}  {args.target}: {'정상' if ok else f'대답 없음 ({연속실패}번째)'}")

            if 연속실패 >= args.fails:
                if 메모에서_빼기(conf, args.target):
                    r = subprocess.run(["docker", "exec", args.nginx, "nginx", "-s", "reload"], capture_output=True, text=True)
                    t2 = time.time()
                    결과 = "reload 성공" if r.returncode == 0 else "reload 실패"
                    기록({"type": "action", "label": args.label, "actor": "health_guard",
                         "action": f"{args.target} 메모에서 뺌, {결과}", "t": t2,
                         "time": datetime.fromtimestamp(t2).isoformat(timespec="milliseconds")})
                    print(f"{datetime.fromtimestamp(t2).strftime('%H:%M:%S.%f')[:-3]}  {args.target} 를 메모에서 빼고 {결과}. 경비원 끝.")
                else:
                    print(f"메모에 {args.target} 줄이 없어 뺄 것이 없습니다. 경비원 끝.")
                break
            time.sleep(max(0, args.interval - (time.time() - t)))
    except KeyboardInterrupt:
        print("경비원을 멈췄습니다.")


if __name__ == "__main__":
    main()
