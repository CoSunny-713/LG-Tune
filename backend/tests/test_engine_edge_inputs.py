# ruff: noqa: C408
"""이상 입력 버티기 시험 (11/29): 깨진·극단 입력에도 하루표가 에러 없이 나오고 반드시(M1~M9) 위반이 0인가.

- 판정은 quality.check_plan (엔진 함수 안 쓰는 독립 채점) 그대로. 입력만 일부러 망가뜨림
- 고친 것: 깨진 기상·취침 → 기본 06:00·22:00 / 깨진 '아침엔 뉴스'·'그만 볼래' 시각 → 그 규칙만 무시 /
  자정 넘는 식사·약 비움(23:30-00:30) 지원 (6시간 넘으면 입력 실수로 보고 무시)
"""

from datetime import datetime, time, timedelta

import pytest

from app.engine import config
from app.engine.preference import build_profile
from app.engine.quality import check_plan
from app.models.db import LgContent, Program, Senior, UserRule, WatchLog
from tests.test_engine_random import DAY, GENRES, NUMBERED, SERIES, failed_must, make_rules


def at(h, m=0, d=0):
    return datetime(DAY.year, DAY.month, DAY.day) + timedelta(days=d, hours=h, minutes=m)


def prog(i, ch, h, length, genre="드라마", series=None, **kw):
    s = at(0) + timedelta(minutes=int(h * 60))
    return Program(
        id=f"P{i}",
        channel_id=ch,
        title=f"t{i}",
        series_key=series or f"s{i % 8}",
        genre=genre,
        genres=kw.pop("genres", [genre]),
        start=s,
        end=s + timedelta(minutes=length),
        cast=kw.pop("cast", []),
        cast_roles={},
        episode=None,
        is_new=kw.pop("is_new", False),
        is_live=False,
        **kw,
    )


def full_day(chs=("KBS1", "MBC", "SBS"), step=60):
    out = []
    for c in chs:
        t = 5 * 60
        while t < 26 * 60:
            g = GENRES[(t // step + len(out)) % len(GENRES)]
            out.append(prog(len(out), c, t / 60, step, g, series=f"s{len(out) % 8}"))
            t += step
    return out


def senior(**kw):
    d = dict(
        id="r",
        name="x",
        age=75,
        wake_time="06:00",
        sleep_time="22:00",
        pref_source="child",
        seed_prefs={"series": [], "cast": [], "genres": ["드라마"]},
        family_picks=[],
        fixed_breaks=[],
    )
    d.update(kw)
    return Senior(**d)


def log(days_ago, h, genre="드라마", series="s1", mins=60, ch="KBS1", how="chosen", **kw):
    return WatchLog(
        senior_id="r",
        channel_id=ch,
        series_key=series,
        genre=genre,
        genres=kw.pop("genres", [genre]),
        cast=kw.pop("cast", []),
        started_at=at(h, d=-days_ago),
        watched_min=mins,
        feedback=kw.pop("feedback", "none"),
        how_started=how,
        cancelled=kw.pop("cancelled", False),
        end_reason=kw.pop("end_reason", None),
    )


def habit(days=21, hours=(8, 13, 19, 21), genre_of=lambda h: GENRES[h % len(GENRES)]):
    return [log(d, h, genre_of(h), f"s{h % 8}") for d in range(1, days + 1) for h in hours]


def rule(kind, target="", tt="series", **kw):
    return UserRule(senior_id="r", kind=kind, target_type=tt, target=target, active=True, **kw)


LGS = [
    LgContent(
        id=f"L{i}", title=f"L{i}", genre=GENRES[i % len(GENRES)], cast=[], duration_min=30, source="LG채널"
    )
    for i in range(6)
]


def _check(programs=None, lgs=LGS, sen=None, logs=None, rules=(), nums=frozenset(NUMBERED)):
    programs = full_day() if programs is None else programs
    sen, logs, rules = sen or senior(), habit() if logs is None else logs, list(rules)
    prof = build_profile(logs, sen, DAY, rules)
    return check_plan(programs, lgs, sen, prof, make_rules(rules, sen), DAY, set(nums))


def _overlapping():
    p = full_day()
    return p + [prog(900 + i, "KBS1", 5 + i * 0.25, 90, "뉴스") for i in range(60)]


def _bad_lengths():
    p = full_day()
    return p + [prog(990, "KBS1", 10, -30), prog(991, "MBC", 11, 0)]


def _blank_programs(**attrs):
    p = full_day()
    for x in p[:20]:
        for k, v in attrs.items():
            setattr(x, k, v)
    return p


TODAY = DAY.isoformat()
REST = lambda t: rule("rest_day", tt="none", date=TODAY, from_time=t)
NEWS_AM = rule("prefer", "뉴스", "genre", from_time="07:00", to_time="09:00")
BIG = [
    log(
        i % 28 + 1,
        (i * 7) % 24,
        GENRES[i % len(GENRES)],
        f"s{i % 8}",
        mins=(i % 170) + 1,
        how=sorted(config.SIGNAL)[i % len(config.SIGNAL)],
    )
    for i in range(10000)
]

CASES = {
    "편성 0개": dict(programs=[]),
    "편성 0개+LG 0개": dict(programs=[], lgs=[]),
    "채널 번호 0개": dict(nums=frozenset()),
    "번호 없는 채널만": dict(programs=full_day(("NEW",))),
    "같은 채널 겹치는 방송 60개": dict(programs=_overlapping()),
    "끝<시작·0분 방송": dict(programs=_bad_lengths()),
    "중복 id": dict(programs=full_day() + [prog(5, "SBS", 7, 60)]),
    "장르·시리즈·출연 비어 있음": dict(
        programs=_blank_programs(genre="", genres=[], series_key=None, cast=None)
    ),
    "genres=None": dict(programs=_blank_programs(genres=None)),
    "모르는 장르": dict(programs=_blank_programs(genre="미지장르", genres=["미지장르"])),
    "하루 전부 식사·약": dict(sen=senior(fixed_breaks=["06:00-12:00", "12:00-18:00", "18:00-22:00"])),
    "깨진 비움 값": dict(sen=senior(fixed_breaks=["abc", "12:00-11:00", "25:00-26:00", "", "12:00", None])),
    "자정 넘는 비움": dict(sen=senior(sleep_time="01:30", fixed_breaks=["23:30-00:30"])),
    "비움 None": dict(sen=senior(fixed_breaks=None)),
    "기상=취침": dict(sen=senior(wake_time="06:00", sleep_time="06:00")),
    "취침 02:00": dict(sen=senior(sleep_time="02:00")),
    "취침 24:00": dict(sen=senior(sleep_time="24:00")),
    "기상 05:00 취침 04:59": dict(sen=senior(wake_time="05:00", sleep_time="04:59")),
    "깨진 기상 25:00": dict(sen=senior(wake_time="25:00")),
    "빈 기상·취침": dict(sen=senior(wake_time="", sleep_time="")),
    "기상 None": dict(sen=senior(wake_time=None)),
    "기상 6:00(한 자리)": dict(sen=senior(wake_time="6:00")),
    "기록 0개": dict(logs=[]),
    "기록 0개+관심사 없음": dict(logs=[], sen=senior(pref_source="none", seed_prefs={})),
    "seed_prefs None": dict(logs=[], sen=senior(seed_prefs=None, family_picks=None)),
    "관심사 전부": dict(logs=[], sen=senior(seed_prefs={"series": SERIES, "cast": [], "genres": GENRES})),
    "기록 1만 개": dict(logs=BIG),
    "기록 이상값": dict(logs=habit() + [log(1, 9, mins=0), log(2, 9, mins=-30), log(3, 9, mins=100000)]),
    "미래 기록": dict(logs=habit() + [log(-3, 9)]),
    "모르는 how_started·end_reason": dict(logs=habit() + [log(1, 9, how="unknown", end_reason="weird")]),
    "기록 장르 None": dict(logs=habit() + [log(1, 9, genre=None, genres=None, series=None)]),
    "장르 전부 안 볼래": dict(rules=[rule("exclude", g, "genre") for g in GENRES]),
    "시리즈 전부 안 볼래": dict(rules=[rule("exclude", s) for s in SERIES]),
    "그만 볼래 = 기상": dict(rules=[REST("06:00")]),
    "그만 볼래 00:00": dict(rules=[REST("00:00")]),
    "그만 볼래 깨진 시각": dict(rules=[REST("25:61")]),
    "아침뉴스+그만볼래 같은 시각": dict(rules=[NEWS_AM, REST("07:00")]),
    "아침뉴스+뉴스 안 볼래": dict(rules=[NEWS_AM, rule("exclude", "뉴스", "genre")]),
    "아침뉴스+식사 겹침": dict(rules=[NEWS_AM], sen=senior(fixed_breaks=["07:00-09:00"])),
    "아침뉴스 뉴스 방송 없음": dict(rules=[NEWS_AM], programs=[x for x in full_day() if x.genre != "뉴스"]),
    "아침뉴스 깨진 시각": dict(rules=[rule("prefer", "뉴스", "genre", from_time="99:00", to_time="xx")]),
    "아침뉴스 자정 넘김": dict(
        rules=[rule("prefer", "뉴스", "genre", from_time="23:00", to_time="01:00")],
        sen=senior(sleep_time="02:00"),
    ),
    "핀 전부": dict(rules=[rule("pin", s) for s in SERIES]),
    "핀+같은 시리즈 안 볼래": dict(rules=[rule("pin", "s1"), rule("exclude", "s1")]),
    "모르는 규칙·빈 target": dict(rules=[rule("weird"), rule("exclude", None), rule("pin", None)]),
    "충돌 전부 동시": dict(
        sen=senior(
            sleep_time="01:00", fixed_breaks=["07:00-08:00", "12:00-13:00", "18:00-19:00", "23:30-00:30"]
        ),
        rules=[
            NEWS_AM,
            REST("20:00"),
            rule("exclude", "드라마", "genre"),
            rule("pin", "s2"),
            rule("skip_today", "s3", date=TODAY),
        ],
        logs=BIG[:2000],
    ),
}


@pytest.mark.parametrize("name", list(CASES))
def test_edge_input_keeps_every_must_rule(name):
    _, report = _check(**CASES[name])
    assert not failed_must(report), name


def test_midnight_break_is_kept():
    """23:30-00:30 밤 약: 그 사이에 시작하는 칸이 없다 (전에는 끝<시작이라 통째로 무시됐음)."""
    plan, _ = _check(
        sen=senior(sleep_time="01:30", fixed_breaks=["23:30-00:30"]), logs=habit(hours=(22, 23, 0))
    )
    a, b = at(23, 30), at(0, 30, d=1)
    assert not [e for e in plan.entries if a <= e.start < b]


def test_typo_break_is_ignored_not_whole_day():
    """12:00-11:00 같은 입력 실수(23시간)는 비움으로 안 봄 → 하루표가 비지 않음."""
    plan, _ = _check(sen=senior(fixed_breaks=["12:00-11:00"]))
    assert plan.entries


def test_broken_wake_sleep_use_defaults():
    from app.engine.planner import wake_and_sleep

    assert wake_and_sleep(senior(wake_time="25:00", sleep_time=""), DAY) == (at(6), at(22))
    assert wake_and_sleep(senior(wake_time="6:30", sleep_time="24:00"), DAY) == (at(6, 30), at(0, d=1))


def test_parse_hhmm():
    from app.engine.breaks import parse_hhmm

    ok = {"06:00": time(6), "6:05": time(6, 5), "23:59:30": time(23, 59, 30), "24:00": time(0)}
    assert all(parse_hhmm(k) == v for k, v in ok.items())
    assert all(parse_hhmm(x) is None for x in ["", "25:00", "12:60", "ab:cd", "12", None, 12, "-1:00"])


def test_judge_sees_midnight_break():
    """채점(quality.Facts)도 자정 넘는 비움을 따로 읽어 잡는다 (엔진 함수 안 씀)."""
    from app.engine.quality import Facts

    f = Facts.of(
        senior(sleep_time="01:30", fixed_breaks=["23:30-00:30"]),
        make_rules([], senior()),
        build_profile([], senior(), DAY, []),
        DAY,
    )
    assert f.in_break(at(23, 45)) and f.in_break(at(0, 10, d=1)) and not f.in_break(at(0, 30, d=1))
    assert f.after_breaks(at(23, 45)) == at(0, 30, d=1)
