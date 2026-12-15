# [Claude 추가] 교안에 없는 파일 — 12노드(원가·크레딧·결제) 실습 시각화용 기록 모으기
"""12노드 기록 모으기.

서버 코드는 건드리지 않고, 이미 남는 기록 세 곳에서 사건을 모아
결과/12노드-기록.jsonl 하나로 만든다(실행할 때마다 처음부터 다시 만든다).

  1. Langfuse: 대화 한 턴(chat-turn)마다 단계별 토큰 수와 비용
  2. Supabase credit_ledger: 크레딧이 늘고 준 줄 (테이블이 생긴 뒤부터)
  3. Supabase orders: 주문 생성·승인 (테이블이 생긴 뒤부터)
  + 결과/12노드-메모.jsonl: --note 로 직접 남긴 사건(테스트 결과 등)

대화 원문, user_id, 주문 번호, paymentKey, 키 값은 기록하지 않는다. 개수·금액·종류만 남긴다.

실행:
  .venv/Scripts/python scripts/record12.py                     # 모으기
  .venv/Scripts/python scripts/record12.py --note "pytest" passed=12 failed=0
"""
import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "결과" / "12노드-기록.jsonl"
NOTES = ROOT / "결과" / "12노드-메모.jsonl"
SINCE = "2026-12-15T00:00:00Z"  # 12노드 실습을 시작한 날


def env():
    e = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            e[k] = v.strip().strip('"').strip("'")
    return e


def kst(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().isoformat(timespec="seconds")


def langfuse_turns(e):
    auth, base = (e["LANGFUSE_PUBLIC_KEY"], e["LANGFUSE_SECRET_KEY"]), e["LANGFUSE_BASE_URL"]
    rows, cursor = [], None
    while True:
        params = {"fields": "core,basic,usage,model", "fromStartTime": SINCE}
        if cursor:
            params["cursor"] = cursor
        j = httpx.get(base + "/api/public/v2/observations", params=params, auth=auth, timeout=30).json()
        rows += j.get("data", [])
        cursor = (j.get("meta") or {}).get("cursor")
        if not cursor or not j.get("data"):
            break
    by_trace = defaultdict(list)
    for o in rows:
        by_trace[o["traceId"]].append(o)
    events = []
    for obs in by_trace.values():
        root = next((o for o in obs if o.get("name") == "chat-turn"), None)
        if not root:
            continue
        steps = {}
        for o in obs:
            if o.get("type") == "GENERATION":
                u = o.get("usageDetails") or {}
                steps[o["name"]] = {"in": u.get("input", 0), "out": u.get("output", 0), "usd": o.get("totalCost") or 0}
        tools = [o["name"].replace("도구 실행: ", "") for o in obs if str(o.get("name", "")).startswith("도구 실행")]
        total = sum(s["usd"] for s in steps.values())
        model = next((o.get("model") for o in obs if o.get("type") == "GENERATION" and o.get("model")), None)
        events.append({"time": kst(root["startTime"]), "actor": "에이전트", "action": "메시지 한 턴",
                       "numbers": {"usd": round(total, 8), "model": model, "steps": steps, "tools": tools,
                                   "environment": root.get("environment")}})
    return events


def supabase(e, table, select):
    r = httpx.get(f"{e['SUPABASE_URL']}/rest/v1/{table}", params={"select": select, "order": "created_at"},
                  headers={"apikey": e["SUPABASE_SECRET_KEY"]}, timeout=30)
    return r.json() if r.status_code == 200 else None  # 테이블이 아직 없으면 None


def ledger_events(e):
    rows = supabase(e, "credit_ledger", "*")
    if rows is None:
        return []
    out = []
    for r in rows:
        if r.get("created_at", "") < SINCE:
            continue
        ref = str(r.get("ref") or r.get("reference") or "")
        delta = r.get("delta") or r.get("amount") or r.get("change")
        out.append({"time": kst(r["created_at"]), "actor": "크레딧 원장", "action": "늘어남" if (delta or 0) > 0 else "줄어듦",
                    "numbers": {"delta": delta, "reason": r.get("reason"), "ref_kind": ref.split(":")[0] if ref else None}})
    return out


def order_events(e):
    rows = supabase(e, "orders", "*")
    if rows is None:
        return []
    out = []
    for r in rows:
        if r.get("created_at", "") < SINCE:
            continue
        nums = {"product": r.get("product_id"), "amount": r.get("amount"), "credits": r.get("credits"), "status": r.get("status")}
        out.append({"time": kst(r["created_at"]), "actor": "주문", "action": "주문 저장(대기)", "numbers": nums})
        if r.get("approved_at"):
            out.append({"time": kst(r["approved_at"]), "actor": "토스페이먼츠", "action": "결제 승인", "numbers": nums})
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--note", help="직접 남길 사건 이름 (예: pytest)")
    p.add_argument("nums", nargs="*", help="수치 key=value")
    a = p.parse_args()
    OUT.parent.mkdir(exist_ok=True)
    if a.note:
        nums = dict(x.split("=", 1) for x in a.nums)
        row = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), "actor": "실습", "action": a.note, "numbers": nums}
        with NOTES.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    e = env()
    events = langfuse_turns(e) + ledger_events(e) + order_events(e)
    if NOTES.exists():
        events += [json.loads(x) for x in NOTES.read_text(encoding="utf-8").splitlines() if x.strip()]
    events.sort(key=lambda x: x["time"])
    OUT.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in events), encoding="utf-8")
    kinds = defaultdict(int)
    for x in events:
        kinds[x["actor"]] += 1
    print(f"{OUT.name}: {len(events)}건", dict(kinds))


if __name__ == "__main__":
    main()
