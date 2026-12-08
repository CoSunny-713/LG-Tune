"""두 취향을 합친 ZONE (D105, engine/zone_mix.py) + ZONE 이 어제 본 것을 따라가기 (D104, engine/zone_recent.py).

가상 어르신(시뮬레이터 기록) + 실제 편성표 스냅샷으로 실제 엔진 경로를 돈다.
"""

from datetime import datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.engine import config, zone_core, zone_mix, zone_recent
from app.engine import zone_eval as Z
from app.engine.sim import FIRST_DAY, schedule_for
from app.engine.zone import ZoneTopic, build_zone_plan, side_shares
from app.models.db import WatchLog

DAY = FIRST_DAY + timedelta(days=13)
AT = datetime.combine(DAY, time(6))


@pytest.fixture(scope="module")
def world():
    schedule = schedule_for("real")
    people = {
        name: Z.make_person(name, taste, None, 0, schedule)
        for name, taste, _ in Z.MIX_SCENARIOS
        if name in ("요리+여행", "트로트+클래식", "트로트+여행")
    }
    return Z.build(list(people.values()), schedule, (14,), "real"), people


def _suggest(session, person, **kw):
    sid = f"{person.senior.id}@14"
    i = zone_core.load(session, sid, DAY)
    logs = list(session.scalars(select(WatchLog).where(WatchLog.senior_id == sid)))
    return i, zone_mix.suggest(i, logs, kw.get("have", set()), kw.get("rejected", {}), AT)


def test_pairs_and_topic():
    t = zone_mix.topic_of("travel+cooking")
    assert zone_mix.pair_of("travel+cooking") == ("cooking", "travel")
    assert t.name == "맛 따라 떠나는 ZONE" and len(t.parts) == 2
    assert set(t.parts[0].genres) | set(t.parts[1].genres) == set(t.genres)
    assert zone_mix.pair_of("memory+music") is None  # 옛가요가 양쪽에 다 들어 안 합침
    assert zone_mix.pair_of("cooking+sports") is None


def test_two_tastes_get_mixed_zone_with_both_sides(world):
    session, people = world
    i, s = _suggest(session, people["요리+여행"])
    assert s is not None and s.key == "cooking+travel" and s.items >= config.MIX_MIN_ITEMS
    topic = zone_mix.topic_of(s.key)
    plan = build_zone_plan(i, topic, AT)
    for side in (0, 1):  # 두 쪽 다 편성 분의 MIX_SIDE_MIN 이상
        assert side_shares(topic, plan, side)[1] >= config.MIX_SIDE_MIN


def test_same_zone_tastes_are_not_mixed(world):
    session, people = world
    assert _suggest(session, people["트로트+클래식"])[1] is None  # 둘 다 음악 ZONE 안 → ZONE 자체가 섞어 줌


def test_no_suggestion_when_have_or_rejected_or_thin(world, monkeypatch):
    session, people = world
    p = people["요리+여행"]
    assert _suggest(session, p, have={"cooking+travel"})[1] is None
    assert _suggest(session, p, rejected={"cooking+travel": DAY - timedelta(days=1)})[1] is None
    assert _suggest(session, p, rejected={"cooking+travel": DAY - timedelta(days=30)})[1] is not None
    monkeypatch.setattr(config, "MIX_MIN_ITEMS", 999)  # 콘텐츠 부족 → 지어내지 않고 제안 안 함
    assert _suggest(session, p)[1] is None


def test_bridge_program_goes_first(world):
    """두 주제에 다 드는 방송은 같은 점수면 한쪽만 드는 방송보다 앞 (MIX_BRIDGE_BOOST)."""
    session, people = world
    i, s = _suggest(session, people["요리+여행"])
    assert s.bridge >= 1
    topic = zone_mix.topic_of(s.key)
    plan = build_zone_plan(i, topic, AT)
    both = [e for e in plan.entries if all(t.matches(e.source) for t in topic.parts)]
    assert both


def test_v2_engine_also_mixes(world, monkeypatch):
    from app.settings import settings

    monkeypatch.setattr(settings, "engine_version", "v2")
    session, people = world
    i, s = _suggest(session, people["요리+여행"])
    assert i.v2 is not None and s is not None and s.key == "cooking+travel"


# ── API ──


@pytest.fixture
def client(tmp_path):
    from app.api.schedules import get_session, open_session
    from app.main import app

    def session_on_tmp_db():
        yield from open_session(tmp_path / "t.db")

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def test_api_accept_list_schedule_delete(client):
    body = {"key": "travel+cooking", "date": "2026-12-01"}
    r = client.post("/api/schedules/s1/zones/mix", json=body)
    assert r.status_code == 201, r.text
    z = r.json()
    assert z["origin"] == "mix" and z["mix"] == ["cooking", "travel"] and z["name"] == "맛 따라 떠나는 ZONE"
    assert client.post("/api/schedules/s1/zones/mix", json=body).status_code == 409
    listed = client.get("/api/schedules/s1/zones", params={"date": "2026-12-01"}).json()
    assert any(x["id"] == z["id"] and x["origin"] == "mix" for x in listed["zones"])
    assert "mix_suggestion" in listed
    sch = client.get(f"/api/schedules/s1/zones/{z['id']}/schedule", params={"at": "2026-12-01T09:00:00"})
    assert sch.status_code == 200
    assert (
        client.delete(f"/api/schedules/s1/zones/{z['id']}", params={"date": "2026-12-01"}).status_code == 204
    )


def test_api_named_and_bad_pair_and_reject(client):
    r = client.post(
        "/api/schedules/s1/zones/mix",
        json={"key": "cooking+travel", "name": "맛집 여행", "date": "2026-12-01"},
    )
    assert r.status_code == 201 and r.json()["name"] == "맛집 여행"
    assert (
        client.post(
            "/api/schedules/s1/zones/mix", json={"key": "memory+music", "date": "2026-12-01"}
        ).status_code
        == 404
    )
    r = client.post("/api/schedules/s1/zones/mix/reject", json={"key": "music+travel", "date": "2026-12-01"})
    assert r.status_code == 200 and (r.json()["mix_suggestion"] or {}).get("key") != "music+travel"


# ── 어제 본 것 따라가기 (D104) ──


def _log(day_ago: int, genre: str, minutes: float = 40, series: str = "x"):
    return WatchLog(
        senior_id="t",
        channel_id="c",
        series_key=f"title:{series}",
        genre=genre,
        genres=[genre],
        cast=[],
        started_at=datetime.combine(DAY - timedelta(days=day_ago), time(20)),
        watched_min=minutes,
    )


MUSIC = ZoneTopic(name="음악", genres=("트로트", "클래식"))


def test_recent_only_pushes_newly_watched():
    usual = [_log(d, "클래식") for d in range(4, 20)]
    assert (
        zone_recent.shares(usual + [_log(1, "클래식"), _log(2, "클래식")], MUSIC, DAY) == {}
    )  # 늘 보던 것 → 0
    new = zone_recent.shares(
        usual + [_log(1, "트로트"), _log(1, "트로트"), _log(2, "트로트"), _log(2, "트로트")], MUSIC, DAY
    )
    assert new.get("트로트", 0) > 0.9 and "클래식" not in new


def test_recent_ignores_one_short_glance():
    assert zone_recent.shares([_log(1, "트로트", minutes=20)], MUSIC, DAY) == {}  # 최근 ZONE 기록 30분 미만
    one = zone_recent.shares([_log(1, "트로트", minutes=60)], MUSIC, DAY)  # 한 편뿐이면 1/3 만
    assert abs(one["트로트"] - 1 / 3) < 1e-9
    assert zone_recent.shares([_log(1, "트로트", minutes=4), _log(1, "트로트", minutes=4)], MUSIC, DAY) == {}


def test_zone_follows_new_taste_next_day():
    """클래식→트로트로 바뀐 다음 날(16일째) ZONE 의 트로트가 기대값 수준까지 (이전엔 1%)."""
    schedule = schedule_for("real")
    name, a, b = next(s for s in Z.SCENARIOS if s[0] == "클래식→트로트")
    p = Z.make_person(name, a, b, 0, schedule)
    session = Z.build([p], schedule, (16,), "real")
    s = Z.score_day(session, f"{p.senior.id}@16", p, 16)
    assert s.target == "트로트" and s.zone_share >= 0.4
