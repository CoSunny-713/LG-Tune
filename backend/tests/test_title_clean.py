"""제목 정리(titles.py): 실제 편성표에서 본 표기 모양을 가상 제목으로 시험. 네트워크 없음."""

import pytest

from app.data.titles import clean_title, is_not_on_air


@pytest.mark.parametrize(
    ("raw", "title", "extra"),
    [
        # 끝 부제
        ("가상 다큐 아시아 [바다 마을]", "가상 다큐 아시아", {"subtitle": "바다 마을"}),
        ("가상 기행 [산골 여행] (3회)", "가상 기행", {"subtitle": "산골 여행"}),
        # 앞 꼬리표: 목록에 있으면 떼어 표시로
        ("[자막] 가상 드라마 (12회)", "가상 드라마", {"labels": ["자막"]}),
        ("[tvN시네마] 가상 영웅: 마지막 전쟁", "가상 영웅: 마지막 전쟁", {"labels": ["tvN시네마"]}),
        ("[음성다중][자막] 가상 영화", "가상 영화", {"labels": ["음성다중", "자막"]}),
        # 앞 꼬리표: 목록에 없으면 떼지 않고 '모름'
        (
            "[가상트롯3] 가상가수의 위대한 여정",
            "[가상트롯3] 가상가수의 위대한 여정",
            {"label": "가상트롯3", "label_role": "모름"},
        ),
        # 최종회·첫회
        ("가상 버스 [최종회]", "가상 버스", {"final": True}),
        ("가상 독서 클럽 [첫회]", "가상 독서 클럽", {"first": True}),
        # 언어·지역
        ("Virtual Art Village S1 (원어)", "Virtual Art Village S1", {"lang": "원어"}),
        ("가상 강아지 S1(영어)", "가상 강아지 S1", {"lang": "영어"}),
        ("가상 X파일 (한국어 더빙)", "가상 X파일", {"lang": "한국어 더빙"}),
        ("가상 뉴스광장(청주)", "가상 뉴스광장", {"region": "청주"}),
        ("가상 뉴스7 (안동 참여)", "가상 뉴스7", {"region": "안동 참여"}),
        ("가상 투데이 (광주 수중계)", "가상 투데이", {"region": "광주 수중계"}),
        # 부·회 범위
        (
            "[가상숏드] 가상 다음 생 [2부(16~38회)]",
            "[가상숏드] 가상 다음 생",
            {"part": 2, "episode_range": "16-38"},
        ),
        ("가상 마왕 [1회-3회]", "가상 마왕", {"episode_range": "1-3"}),
        (
            "가상 북콘서트 [가상대편 2부-동북아 이야기]",
            "가상 북콘서트",
            {"part": 2, "subtitle": "가상대편 - 동북아 이야기"},
        ),
        ("가상 전쟁 2부 : 최후의 결전", "가상 전쟁", {"part": 2, "subtitle": "최후의 결전"}),
        # 그 밖의 <…> 표시
        ("가상 쇼 <생>", "가상 쇼", {"tags": ["생"]}),
        # 긴 제목이 잘려 닫는 ] 가 없음
        (
            "가상 비즈니스 리뷰 [가상의 매너 - 2부 시간을 아껴주는 디지털..",
            "가상 비즈니스 리뷰",
            {"subtitle": "가상의 매너 - 2부 시간을 아껴주는 디지털.."},
        ),
        (
            "가상 소맥 만화 [가상 이야기/핼러윈] (7회..",
            "가상 소맥 만화",
            {"subtitle": "가상 이야기/핼러윈 / 7회.."},
        ),
        # 겹대괄호 부제, 부 범위, 앞 (생)
        (
            "가상배 9회 장기최강전 [[A조 32강 가VS나]]",
            "가상배 9회 장기최강전",
            {"subtitle": "A조 32강 가VS나"},
        ),
        ("보는 라디오 가상 라디오 1~2부", "보는 라디오 가상 라디오", {"part_range": "1-2"}),
        ("(생) 가상 바둑최강전", "가상 바둑최강전", {"tags": ["생"]}),
        # 제목 속 '제N회'(행사 이름)는 남김
        ("제28회 가상배 바둑최강전", "제28회 가상배 바둑최강전", {}),
        # 제목 전체가 [ ] 로 감싸짐
        ("[가상장보기]", "가상장보기", {}),
    ],
)
def test_clean_title_patterns(raw, title, extra):
    ct = clean_title(raw)
    assert ct.title == title
    for k, v in extra.items():
        assert ct.extra()[k] == v, k


def test_flag_label_is_removed_before_tail_brackets():
    # 앞 꼬리표를 나중에 떼면 '[가상장보기]' 가 부제로 떼여 핵심 제목이 '자막' 이 되어 버림
    ct = clean_title("[자막] [가상장보기]")
    assert (ct.title, ct.labels, ct.subtitle) == ("가상장보기", ["자막"], "")
    assert clean_title("[자막] [가상요리]").title != ct.title


def test_lead_paren_tag_is_removed_before_tail_brackets():
    ct = clean_title("(생) [자막] [가상장보기]")
    assert (ct.title, ct.tags, ct.labels) == ("가상장보기", ["생"], ["자막"])


def test_unknown_label_with_bracketed_rest_is_kept_whole():
    # 뜻 모를 꼬리표 뒤 제목이 통째로 괄호면, 떼지 않고 그대로 (서로 다른 방송이 '가상트롯3' 으로 묶이지 않게)
    a = clean_title("[가상트롯3] [가수의 여정]")
    b = clean_title("[가상트롯3] [다른 무대]")
    assert (a.title, a.label, a.extra()["label_role"]) == ("[가상트롯3] [가수의 여정]", "가상트롯3", "모름")
    assert a.title != b.title
    assert a.subtitle == ""


def test_number_in_brackets_is_episode():
    ct = clean_title("가상쓰리랑 [3]")
    assert (ct.title, ct.episode) == ("가상쓰리랑", 3)


def test_numbers_that_belong_to_title_are_kept():
    assert clean_title("가상 노래 경연 2 [2부]").title == "가상 노래 경연 2"
    assert clean_title("가상 8 뉴스").title == "가상 8 뉴스"
    assert clean_title("가상 인생 2막<재>").title == "가상 인생 2막"


def test_not_on_air_includes_adult_placeholder():
    assert is_not_on_air("성인 유료 채널")
    assert is_not_on_air("방송 시간이 아닙니다(5시부터 방송 예정)")
    assert not is_not_on_air("가상 성인 건강 교실")


def test_episode_after_bracketed_title_is_removed():
    # #32 Minor: '[제목] (3회)' 의 회차가 제목에 남아 회차마다 다른 시리즈가 되던 문제
    a, b = clean_title("[가상장보기] (3회)"), clean_title("[가상장보기] (4회)")
    assert (a.title, a.episode) == ("가상장보기", 3)
    assert a.title == b.title
    assert clean_title("[가상트롯3] [2부]").part == 2
    # 부제는 지금처럼 보호
    assert clean_title("[가상트롯3] [가수의 여정]").title == "[가상트롯3] [가수의 여정]"


def test_next_program_notice_is_not_on_air():
    assert is_not_on_air("다음 방송을 준비 중입니다")


@pytest.mark.parametrize(
    ("raw", "title", "slot"),
    [
        ("일일드라마 가상의 덫", "가상의 덫", "일일드라마"),
        ("주말드라마 가상이 온다 (12회)", "가상이 온다", "주말드라마"),
        ("대하드라마 가상왕", "가상왕", "대하드라마"),
        ("[자막] 월화드라마 가상 이야기", "가상 이야기", "월화드라마"),
        ("일일드라마", "일일드라마", ""),  # 꼬리표만 있으면 그대로
        ("가상 일일드라마 이야기", "가상 일일드라마 이야기", ""),  # 앞이 아니면 그대로
    ],
)
def test_slot_prefix_is_removed(raw, title, slot):
    ct = clean_title(raw)
    assert (ct.title, ct.slot) == (title, slot)
