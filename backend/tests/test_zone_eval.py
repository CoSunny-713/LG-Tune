"""ZONE 이 가상 어르신 취향을 따라가나 (engine/zone_eval.py, 12/8 사용자).

실제 편성표 스냅샷 + 시뮬레이터 기록 → 실제 엔진 ZONE 편성. 한 사람씩만 (빠르게). 숫자 기준은 넉넉하게:
'취향을 안 볼 때(그 ZONE 에 들 수 있던 방송 전체)보다 확실히 많다' 와 '바뀐 취향을 2주 안에 따라간다'.
"""

import pytest

from app.engine import zone_eval as Z
from app.engine.sim import schedule_for


@pytest.fixture(scope="module")
def scores():
    schedule = schedule_for("real")
    people = [
        Z.make_person(name, a, b, 0, schedule)
        for name, a, b in Z.SCENARIOS
        if name in ("클래식 애호", "클래식→트로트")
    ]
    session = Z.build(people, schedule, (14, 28), "real")
    return {
        (s.senior.id, d): Z.score_day(session, f"{s.senior.id}@{d}", s, d) for s in people for d in (14, 28)
    }


def test_zone_leans_to_loved_subgenre(scores):
    s = scores[("zone-클래식 애호-0", 14)]
    assert s.target == "클래식"
    assert s.zone_share >= s.pool_share + 0.3
    assert s.top1 is True


def test_zone_follows_changed_taste(scores):
    before, after = scores[("zone-클래식→트로트-0", 14)], scores[("zone-클래식→트로트-0", 28)]
    assert before.target == "클래식" and before.zone_share > 0.5
    assert after.target == "트로트" and after.zone_share > 0.5 and after.zone_share > after.pool_share


def test_same_input_same_result():
    schedule = schedule_for("real")
    a = Z.make_person("배구 팬", *Z.SCENARIOS[2][1:], 3, schedule)
    b = Z.make_person("배구 팬", *Z.SCENARIOS[2][1:], 3, schedule)
    assert [(w.series_key, w.started_at) for w in a.logs] == [(w.series_key, w.started_at) for w in b.logs]
