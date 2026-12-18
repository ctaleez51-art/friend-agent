"""Langfuse 트레이스 기록을 한곳에 모은다.

.env 에 LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY 가 있을 때만 기록하고, 없으면 아무것도 하지 않는다.
메시지 한 턴이 트레이스 하나이고, 그 안에 단계(안전장치, 도구 선택, 도구 실행, 답 생성, 기억 정리)를 관찰 단위로 남긴다.

답을 스트리밍하는 동안 요청을 처리하는 스레드가 바뀔 수 있어서 '지금 열린 관찰 단위'(OpenTelemetry 컨텍스트)에 기대지 않는다.
부모를 직접 넘겨 자식 관찰 단위를 만들고, user_id·session_id 는 만들 때마다 붙인다.
"""
import os

_client = None
_ready = False


def client():
    """키가 있으면 Langfuse 클라이언트, 없으면 None."""
    global _client, _ready
    if _ready:
        return _client
    _ready = True
    if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
        return None
    from langfuse import Langfuse, is_langfuse_span

    _client = Langfuse(
        public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
        secret_key=os.environ["LANGFUSE_SECRET_KEY"],
        base_url=os.environ.get("LANGFUSE_BASE_URL") or None,
        environment=os.environ.get("ENV") or None,
        # Anthropic SDK 처럼 라이브러리가 스스로 만드는 OpenTelemetry 기록은 보내지 않는다(같은 호출이 두 번 기록되지 않게).
        should_export_span=is_langfuse_span,
    )
    return _client


class _Nothing:
    """키가 없을 때 쓰는 빈 관찰 단위. 무엇을 불러도 아무 일도 하지 않는다."""

    trace_id = None

    def start(self, *args, **kwargs):
        return self

    def update(self, **kwargs):
        return self

    def end(self, **kwargs):
        return self


NOTHING = _Nothing()


class Observation:
    """부모를 직접 들고 다니는 관찰 단위. 자식을 만들 때 user_id·session_id 를 다시 붙인다."""

    def __init__(self, raw, attrs):
        self.raw = raw
        self.attrs = attrs

    @property
    def trace_id(self):
        """이 턴의 트레이스 ID. 답 메시지에 함께 저장해 두었다가 사용자 반응(점수)을 붙일 때 쓴다."""
        return self.raw.trace_id

    def start(self, name, as_type="span", **fields):
        from langfuse import propagate_attributes

        with propagate_attributes(**self.attrs):
            return Observation(self.raw.start_observation(name=name, as_type=as_type, **fields), self.attrs)

    def update(self, **fields):
        self.raw.update(**fields)
        return self

    def end(self, **fields):
        if fields:
            self.raw.update(**fields)
        self.raw.end()
        return self


def start_turn(user_id, session_id, message):
    """메시지 한 턴의 트레이스를 연다. 키가 없으면 빈 관찰 단위를 돌려준다."""
    lf = client()
    if lf is None:
        return NOTHING
    from langfuse import propagate_attributes

    # version 은 Cloud Run 이 넣어 주는 리비전 이름이다. 배포 앞뒤의 트레이스를 버전으로 나눠 비교할 때 쓴다.
    attrs = {"user_id": str(user_id)[:200], "session_id": str(session_id)[:200], "trace_name": "chat-turn",
             "version": os.environ.get("K_REVISION", "local")[:200],
             "metadata": {"commit": os.environ.get("COMMIT_SHA", "local").strip()[:200]}}
    with propagate_attributes(**attrs):
        root = lf.start_observation(name="chat-turn", as_type="span", input={"message": message})
    return Observation(root, attrs)


def begin(parent, name, input=None, generation=False):
    """단계를 시작할 때 연다. 끝날 때 finish() 로 닫아야 그 사이 걸린 시간이 남는다."""
    return parent.start(name, as_type="generation" if generation else "span", input=input)


def finish(obs, output=None, llm=None, prompt=None, first_token_at=None):
    """단계가 끝나면 닫는다. llm 을 주면 모델과 토큰 수(llm.last_usage)를, prompt 를 주면 프롬프트 이름과 버전을 남긴다."""
    fields = {"output": output}
    if llm is not None:
        fields["model"] = getattr(llm, "model", None)
        usage = getattr(llm, "last_usage", None)
        if usage:
            fields["usage_details"] = usage
    if prompt is not None:
        fields["prompt"] = prompt
    if first_token_at is not None:
        fields["completion_start_time"] = first_token_at
    return obs.end(**fields)


def score(trace_id, name, value, comment=None):
    """사용자 반응을 트레이스의 점수로 보낸다. 키가 없거나 트레이스 ID 가 없으면 건너뛰고 False 를 돌려준다.

    점수 번호를 '트레이스 ID-점수 이름' 으로 고정한다. 같은 답에 다시 보내면 점수가 하나 더 생기지 않고 기존 점수가 바뀐다
    (좋아요를 눌렀다가 별로예요로 바꾸는 경우).
    """
    lf = client()
    if lf is None or not trace_id:
        return False
    lf.create_score(score_id=f"{trace_id}-{name}", trace_id=trace_id, name=name, value=value, data_type="BOOLEAN",
                    comment=comment or None)
    return True


def flush():
    lf = client()
    if lf is not None:
        lf.flush()
