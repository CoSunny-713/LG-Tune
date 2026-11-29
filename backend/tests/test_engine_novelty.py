"""E4: 새로 추천(S5) '여유' = 새로 추천할 장르 콘텐츠 기준 (결정 D56, 사람 결정 11/28 #2).

- 새 장르 콘텐츠(방송·LG)가 아예 없거나, 가장 짧은 것도 남은 하루 시간·빈자리에 안 들어가면 해당 없음 (숫자 근거)
- 여유가 있었는데 다양성(S2·S4)·LG 조건 때문에 못 넣으면 실패 유지
판정 확인은 엔진 배치 함수를 쓰지 않고 기준표 결과·칸 목록을 본다.
"""

from app.engine import config
from app.engine.quality import check_plan
from app.engine.rules import RuleSet
from tests.test_engine_quality import DAY, lg, persona_plan, profile, prog, senior

NEAR = config.NEAR_GENRES["트로트"][0]  # 트로트를 좋아하는 분에게 새로 추천할 장르
EVERYWHERE = {"아침": 1.0, "낮": 1.0, "저녁": 1.0, "밤": 1.0}
EVENING_MID = {h: 1.0 for h in range(24)} | {
    h: 0.3 for h in range(17, 24)
}  # 17시 뒤는 '중간' → 20분까지만 채움


def three_trot_shows():
    return [
        prog("t1", "10:00", "11:00", key="t1", genre="트로트"),
        prog("t2", "13:00", "14:00", key="t2", genre="트로트", ch="MBC"),
        prog("t3", "16:00", "17:00", key="t3", genre="트로트", ch="SBS"),
    ]


def trot_lover(budget=600.0, on=None):
    return profile(
        on=on,
        series={"t1": 1.0, "t2": 1.0, "t3": 1.0},
        genre={"트로트": 1.0},
        seen={"트로트": 1.0},
        watch_share={"트로트": 1.0},
        timeslot=EVERYWHERE,
        budget=budget,
    )


def s5(programs, lgs, prof):
    plan, report = check_plan(programs, lgs, senior(), prof, RuleSet([], DAY), DAY)
    return plan, report.goals["S5"]


def test_no_new_genre_content_at_all_is_not_applicable():
    _, res = s5(three_trot_shows(), [lg("old", "트로트", 20)], trot_lover())
    assert res.ok is None and "없음" in res.detail, res.detail


def test_shortest_new_genre_content_longer_than_day_time_left_is_not_applicable():
    """새 장르 LG 45분, 남은 하루 20분 (다른 장르 LG 20분은 있음) → 해당 없음, 숫자 근거."""
    _, res = s5(three_trot_shows(), [lg("new", NEAR, 45), lg("old", "트로트", 20)], trot_lover(budget=200))
    assert res.ok is None, res.detail
    assert "45분" in res.detail and "20분" in res.detail, res.detail


def test_new_genre_lg_that_fits_is_placed():
    plan, res = s5(three_trot_shows(), [lg("new", NEAR, 20)], trot_lover())
    assert res.ok is True, res.detail
    assert [e.program_id for e in plan.entries if e.role == "novelty"] == ["new"]


def test_new_genre_show_blocked_by_genre_share_falls_back_to_lg():
    """새 장르 방송(4시간)은 넣으면 장르 비율(S2)을 넘김 → 새 장르 LG 로 ✔."""
    progs = three_trot_shows() + [prog("long-new", "18:00", "22:00", key="ln", genre=NEAR, ch="EBS1")]
    plan, res = s5(progs, [lg("new", NEAR, 20)], trot_lover(on=EVENING_MID))
    assert res.ok is True, res.detail
    assert [(e.program_id, e.kind) for e in plan.entries if e.role == "novelty"] == [("new", "lg")]


def test_room_but_diversity_and_lg_rules_block_both_stays_failure():
    """여유(자리·하루 시간·칸 수)는 있는데 방송은 장르 비율, LG 는 비율(S9) 때문에 못 넣음 → 실패 (판정이 느슨해지지 않게)."""
    progs = three_trot_shows() + [prog("long-new", "18:00", "22:00", key="ln", genre=NEAR, ch="EBS1")]
    _, res = s5(progs, [lg("new", NEAR, 90)], trot_lover(on=EVENING_MID))
    assert res.ok is False, res.detail


def test_persona_news_and_historical_is_not_failure():
    _, report = persona_plan("뉴스·사극 위주")
    assert report.goals["S5"].ok is not False, report.goals["S5"].detail


def test_novelty_does_not_switch_on_the_genre_share_rule():
    """실제 편성표 점검(11/29 D72): 고른 방송 2칸(트로트 60%만 보는 분)에 새로 추천 1칸을 더하면 '3칸 이상'이 되어
    S2 판정이 켜지고 트로트 비율 초과로 막혔음. 새로 추천은 비율을 낮추는 칸 → 3칸 셀 때는 빼고 셈."""
    progs = three_trot_shows()[:2] + [
        prog("new", "18:00", "19:00", key="new", genre=NEAR, ch="EBS1", cast=())
    ]
    prof = trot_lover()
    prof.timeslot = {}  # 새 장르 방송은 취향 점수 0 → 보통 칸이 아니라 새로 추천 후보로만
    prof.genre_watch_share = {"트로트": 0.6}
    prof.series = {"t1": 1.0, "t2": 1.0}
    plan, res = s5(progs, [], prof)
    assert res.ok is True, res.detail
    assert [e.program_id for e in plan.entries if e.role == "novelty"] == ["new"]
    _, report = check_plan(progs, [], senior(), prof, RuleSet([], DAY), DAY)
    assert report.goals["S2"].ok is None, report.goals["S2"].detail
