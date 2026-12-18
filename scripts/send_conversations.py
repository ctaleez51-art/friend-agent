"""배포한 서비스에 여러 주제의 대화를 차례로 보낸다(15노드 모으기·확인하기).

쓰는 법: python scripts/send_conversations.py <서비스 주소> <묶음 이름: before 또는 after> <저장할 jsonl 경로>
실제 개인정보는 쓰지 않는다. 저장한 파일에는 대화 내용이 들어 있으므로 저장소에 올리지 않는다.
before 와 after 는 같은 의도를 다른 표현으로 묻는다. 고친 뒤 확인할 때 데이터셋과 똑같은 문장을 쓰지 않으려는 것이다.
"""
import json
import sys
import time
import urllib.request

SETS = {
    "before": [
        "안녕! 오늘 처음 왔어",
        "이번 주말 날씨 어때?",
        "12월에 연휴 있어?",
        "요즘 잠을 잘 못 자서 피곤해",
        "내일 아침 7시에 운동하라고 알려 줘",
        "내 약속 뭐 있어?",
        "오늘 미세먼지 어때?",
        "다음 공휴일 언제야?",
        "크리스마스에 길게 쉴 수 있어?",
        "다음 주 월요일 회의 전날 저녁 8시에 자료 챙기라고 알려 줘",
        "내가 아까 뭐 때문에 피곤하다고 했지?",
        "부산 내일 날씨 알려 줘",
        "새해 첫날에는 연휴야?",
        "방금 저장한 운동 알림 취소해 줘",
        "지금 저장된 알림 있어?",
        "주말에 뭐 하면 좋을까?",
        "올해 남은 빨간 날 알려 줘",
        "친구랑 싸워서 속상해",
        "토요일 오전 10시에 병원 가라고 알려 줘",
        "내 일정 좀 알려줘",
        "1월에 연휴 있어?",
        "오늘 우산 챙겨야 해?",
        "크리스마스가 무슨 요일이야?",
        "연말에 사흘 연속으로 쉴 수 있는 날 있어?",
        "이번 달에 쉬는 날 있어?",
        "고마워, 얘기하니까 좀 낫다",
        "내일 미세먼지 나빠?",
        "약속 몇 개 저장돼 있어?",
        "설날 연휴는 며칠이야?",
        "잘 자!",
    ],
    "after": [
        "안녕, 또 왔어",
        "토요일이랑 일요일에 비 와?",
        "이번 달에 연달아 쉬는 날 있나?",
        "요즘 일이 많아서 좀 지쳤어",
        "내일 저녁 6시에 장 보라고 알려 줘",
        "나 지금 잡아 둔 약속 있어?",
        "지금 공기 괜찮아?",
        "제일 가까운 빨간 날이 언제지?",
        "성탄절 끼고 며칠 쉴 수 있어?",
        "다음 주 수요일 발표 전날 밤 9시에 연습하라고 알려 줘",
        "내가 아까 왜 지쳤다고 했는지 기억해?",
        "제주 내일 날씨는?",
        "1월 1일은 주말이랑 붙어 있어?",
        "방금 넣은 장 보기 알림은 빼 줘",
        "남아 있는 알림 있는지 봐 줘",
        "쉬는 날에 할 만한 거 추천해 줘",
        "연말까지 공휴일이 뭐 남았어?",
        "동생이랑 다퉈서 기분이 별로야",
        "일요일 오후 2시에 도서관 가라고 알려 줘",
        "내 알림 목록 보여 줘",
        "새해에 길게 쉬는 주 있어?",
        "오늘 비 올까?",
        "성탄절이 평일이야 주말이야?",
        "12월 마지막 주에 사흘 내리 쉬는 날이 있을까?",
        "이번 주에 공휴일 껴 있어?",
        "들어 줘서 고마워",
        "내일 공기 안 좋대?",
        "저장된 약속이 전부 몇 개야?",
        "설 연휴가 언제부터 언제까지야?",
        "이제 자러 갈게",
    ],
}


def send(url, message):
    request = urllib.request.Request(url.rstrip("/") + "/api/chat", data=json.dumps({"message": message}).encode(),
                                     headers={"Content-Type": "application/json"})
    started = time.time()
    with urllib.request.urlopen(request, timeout=180) as response:
        events = [json.loads(line) for line in response.read().decode().splitlines() if line.strip()]
    reply = "".join(e.get("text", "") for e in events if e["type"] == "delta")
    done = next((e for e in events if e["type"] == "done"), {})
    return {"message": message, "reply": reply, "message_id": done.get("message_id"),
            "seconds": round(time.time() - started, 2), "error": next((e["message"] for e in events if e["type"] == "error"), None)}


def main():
    url, name, out = sys.argv[1:4]
    version = json.load(urllib.request.urlopen(url.rstrip("/") + "/version", timeout=30))
    print(f"보낼 곳: revision {version['revision']}, commit {version['commit'][:7]}, env {version['env']}")
    with open(out, "w", encoding="utf-8") as f:
        for i, message in enumerate(SETS[name], 1):
            try:
                row = send(url, message)
            except Exception as error:  # 한 건이 실패해도 나머지는 계속 보낸다
                row = {"message": message, "reply": "", "message_id": None, "seconds": None, "error": repr(error)[:200]}
            row.update(n=i, revision=version["revision"])
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(f"{i:2d} {row['seconds']}s {'오류' if row['error'] else 'ok'}")
            time.sleep(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
