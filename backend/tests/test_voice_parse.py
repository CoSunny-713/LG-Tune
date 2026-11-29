"""음성 명령 규칙 해석 (D73). 말 → kind·대상. 네트워크 없음."""

import pytest

from app.engine.voice_parse import Intent, llm_classify, mask, parse
from app.llm import FakeLLM


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("방금 거 취소", "undo"),
        ("아까 그거 취소해 줘", "undo"),
        ("오늘은 그만 볼래", "rest_day"),
        ("이제 잘래", "rest_day"),
        ("다른 거 틀어 줘", "skip_today"),
        ("이거 이제 안 볼래", "exclude"),
        ("이거 매일 챙겨 줘", "pin"),
        ("KBS 틀어 줘", "change_channel"),
        ("9번 틀어줘", "change_channel"),
        ("지금 뭐 해?", "question"),
        ("우리 딸 이름이 뭐였지", "question"),
        ("아침엔 뉴스 보고 싶어", "prefer"),
        ("저녁에 트로트 틀어 줘", "prefer"),
        ("나 요리 좋아해", "memo"),
        ("12시 반에 약 먹어", "memo"),
        ("딸 이름은 지은이야", "memo"),
        ("오늘 날씨 좋네", "chat"),
        ("", "chat"),
    ],
)
def test_kinds(text, kind):
    assert parse(text).kind == kind


def test_exclude_genre_vs_this():
    assert parse("트로트 이제 안 볼래") == Intent("exclude", genre="트로트", this=False)
    assert parse("이거 안 볼래").this is True


def test_prefer_windows():
    i = parse("아침엔 뉴스 보고 싶어")
    assert (i.genre, i.from_time, i.to_time) == ("뉴스", "06:00", "09:00")
    i = parse("밤에는 드라마 볼래")
    assert (i.genre, i.from_time, i.to_time) == ("드라마", "21:00", "00:00")
    i = parse("저녁 7시엔 뉴스 보고 싶어")
    assert (i.from_time, i.to_time) == ("19:00", "20:00")


def test_synonym_maps_to_standard_genre():
    assert parse("나 성인가요 좋아해").genre == "트로트"
    assert parse("아침엔 종합뉴스 보고 싶어").genre == "뉴스"


def test_channel_targets():
    assert parse("KBS2 틀어 줘").channel_id == "KBS2"
    assert parse("엠비씨 틀어 줘").channel_id == "MBC"
    assert parse("11번 틀어 줘").channel_number == 11


def test_memo_slots():
    assert parse("12시 반에 약 먹어").slots == {"time": "12:30", "what": "약"}
    assert parse("저녁 6시에 밥 먹어").slots == {"time": "18:00", "what": "식사"}
    assert parse("딸 이름은 지은이야").slots == {"relation": "딸", "name": "지은"}
    assert parse("10시에 자").slots == {"time": "22:00", "what": "잠"}
    assert parse("뉴스는 싫어").slots == {"genre": "뉴스", "like": False}
    assert parse("송미란 노래 좋아해").slots == {"cast": "송미란", "like": True}


def test_genre_pin_without_time_is_only_a_memo():
    """장르 '매일 챙겨'는 시리즈 규칙이 아님 → 시간대가 없으면 메모(취향)만."""
    assert parse("트로트 매일 챙겨 줘").kind == "memo"
    assert parse("저녁엔 트로트 매일 챙겨 줘").kind == "prefer"


def test_mask_hides_health_and_phone():
    out, masked = mask("혈압약 12시 반에 먹고 010-1234-5678 로 전화해")
    assert masked and "혈압" not in out and "1234" not in out and "[건강]" in out and "[번호]" in out
    assert mask("나 요리 좋아해") == ("나 요리 좋아해", False)


def test_llm_helper_falls_back_on_bad_answer_and_error():
    assert llm_classify("아무 말", FakeLLM(), 1.0) is None, "가짜 LLM 은 JSON 이 아님 → 규칙 결과 그대로"
    assert llm_classify("아무 말", FakeLLM(fail=True), 1.0) is None
    assert llm_classify("아무 말", FakeLLM(delay_s=0.5), 0.01) is None


class _JsonLLM:
    def __init__(self, raw):
        self.raw = raw

    async def reply(self, system, messages):
        return self.raw


def test_llm_helper_accepts_only_safe_kinds():
    got = llm_classify(
        "x", _JsonLLM('{"kind":"prefer","genre":"뉴스","from_time":"06:00","to_time":"09:00"}'), 1
    )
    assert got == Intent("prefer", genre="뉴스", from_time="06:00", to_time="09:00")
    assert llm_classify("x", _JsonLLM('{"kind":"memo"}'), 1) is None, "기억은 LLM 결과로 안 만듦"
    assert llm_classify("x", _JsonLLM('{"kind":"prefer","genre":"뉴스","from_time":"6시"}'), 1) is None
