"""표준 장르(genres.py): U+ 코드 → 제목 키워드 → 채널 장르 → 기타. 가상 제목만."""

from app.data.genres import UPLUS_CODE, standard_genre, unify_by_series


def test_code_comes_first():
    assert standard_genre("가상 별빛 마을", "03", "여성/오락") == "드라마"  # 채널은 오락이어도 드라마
    assert standard_genre("가상 노래 무대", "09", "여성/오락") == "트로트"
    assert standard_genre("가상 결투", "00", "지상파/종편") == "영화"


def test_keyword_only_refines_within_code():
    assert standard_genre("가상 대하 사극 왕조", "03", "지상파/종편") == "사극"  # 드라마 안의 사극
    assert standard_genre("가상 조선 바둑 기왕전", "05", "스포츠/취미") == "스포츠"  # 사극 키워드여도 스포츠
    assert standard_genre("가상 9 뉴스", "12", "지상파/종편") == "뉴스"  # 교양·정보(12) 안의 뉴스
    assert standard_genre("가상 사극 이야기", "12", "지상파/종편") == "교양"  # 12 에선 사극으로 안 좁힘
    assert standard_genre("가상 트로트 무대", "08", "여성/오락") == "트로트"
    assert (
        standard_genre("가상 트로트 경연", "08", "여성/오락") == "예능"
    )  # '경연' 이 예능 키워드로 먼저 걸림


def test_unknown_code_falls_back_to_keyword_then_channel():
    assert standard_genre("가상 9 뉴스", "13", "여성/오락") == "뉴스"
    assert (
        standard_genre("가상 사극 왕조", "", "지상파/종편") == "기타"
    )  # 코드 없이 키워드만으론 사극 안 붙임
    assert standard_genre("가상 결투", "", "영화") == "영화"
    assert standard_genre("가상 결투", "31", "지상파/종편") == "기타"


def test_unify_by_series_majority_and_unknown_last():
    got = unify_by_series(
        [("a", "다큐"), ("a", "교양"), ("a", "다큐"), ("b", "기타"), ("b", "예능"), ("c", "기타")]
    )
    assert got == {"a": "다큐", "b": "예능", "c": "기타"}


def test_code_table_has_drama_and_music():
    assert UPLUS_CODE["03"][0] == "드라마" and "사극" in UPLUS_CODE["03"][1]
    assert UPLUS_CODE["09"][0] == "트로트"
