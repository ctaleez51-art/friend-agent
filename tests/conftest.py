"""테스트는 실제 AI를 부르지 않는다. 가짜 응답(fake)과 서버 메모리 저장소로 실행한다.

실제 AI 호출은 비용이 들고, 느리고, 같은 질문에도 답이 달라서 통과와 실패를 판정할 수 없다.
"""
import os

os.environ.update({"LLM_PROVIDER": "fake", "LLM_API_KEY": "", "STORAGE": "memory", "AUTH": "none",
                   "OCR_ENABLED": "false"})  # 내 PC .env 에 OCR 을 켜 두어도 테스트는 기본값(꺼짐)으로 돈다
os.environ.setdefault("ENV", "test")
# 기존 테스트는 같은 사용자로 /api/chat 을 여러 번 부른다. 서비스의 무료 크레딧 개수와 상관없이 통과하도록 넉넉히 준다.
os.environ["FREE_CREDITS"] = "1000"
# 결제 테스트는 토스페이먼츠 승인 API를 부르지 않고 가짜로 바꿔 끼운다. 키는 결제를 켜기 위한 자리표시 값이다.
os.environ["TOSS_CLIENT_KEY"] = "test_gck_placeholder"
os.environ["TOSS_SECRET_KEY"] = "test_gsk_placeholder"
