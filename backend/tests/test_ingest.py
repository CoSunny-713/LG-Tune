"""실제 데이터 넣는 통로 (engine/ingest): 편성표·셋톱 모양 시청 기록 → DB → 바로 하루표.

- 끝에서 끝: 채널·시각만 있는 셋톱 로그 + 지난 편성표 → 시리즈·장르 붙고, how_started 추정, 하루표가 그 취향으로 나옴
- 깨진 입력: 예외 없이 이유를 돌려줌 (빈 파일·칸 누락·cp949·시간대·중복·겹침·모르는 값)
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.schedules import get_session, open_session
from app.engine.ingest import import_and_plan, import_epg, import_watch_logs
from app.engine.ingest.table import KST, parse_minutes, parse_time
from app.main import app
from app.models.db import Channel, PlanItem, Program, Senior, WatchLog

SAMPLE = Path(__file__).resolve().parents[2] / "data" / "sample"
EXAMPLES = Path(__file__).resolve().parents[1] / "app" / "engine" / "ingest" / "examples"
DAY = date(2026, 12, 1)


@pytest.fixture
def session(tmp_path):
    gen = open_session(tmp_path / "t.db")
    s = next(gen)
    yield s
    gen.close()


def past_epg(days: int = 7, encoding: str = "utf-8") -> bytes:
    """샘플 12/1 편성을 앞 days 일로 옮긴 '지난 편성표' CSV (시리즈 키 없음 → 제목에서 만듦)."""
    progs = json.loads((SAMPLE / "programs.json").read_text(encoding="utf-8"))
    lines = ["채널,프로그램명,방송시작,방송종료,장르"]
    for d in range(1, days + 1):
        for p in progs:
            s = datetime.fromisoformat(p["start"]) - timedelta(days=d)
            e = datetime.fromisoformat(p["end"]) - timedelta(days=d)
            lines.append(f"{p['channel_id']},{p['title']},{s:%Y-%m-%d %H:%M},{e:%Y-%m-%d %H:%M},{p['genre']}")
    return "\n".join(lines).encode(encoding)


def today_epg() -> bytes:
    """하루표 날(12/1) 편성도 같은 이름 규칙(제목→시리즈)으로 다시 넣음 → 기록과 이름이 맞음."""
    progs = json.loads((SAMPLE / "programs.json").read_text(encoding="utf-8"))
    lines = ["channel,title,start,end,genre"] + [
        f"{p['channel_id']},{p['title']},{p['start']},{p['end']},{p['genre']}" for p in progs
    ]
    return "\n".join(lines).encode()


def settop(rows: list[str], header: str = "가구ID,채널번호,시작일시,시청초") -> bytes:
    return "\n".join([header, *rows]).encode()


# ---------- 끝에서 끝 ----------


def test_settop_logs_end_to_end_plan_follows_imported_taste(session):
    """채널·시각만 있는 기록으로 새 어르신이 매일 KBS2 저녁(20시) 방송을 끝까지 봤다 → 하루표에 그 방송이 들어감."""
    kbs2_8pm = next(
        p
        for p in json.loads((SAMPLE / "programs.json").read_text(encoding="utf-8"))
        if p["channel_id"] == "KBS2" and p["start"].endswith("20:00:00")
    )
    rows = [
        f"newbie,7,{(DAY - timedelta(days=d)):%Y%m%d}2000,5400" for d in range(1, 8)
    ]  # 20:00~21:30 끝까지
    out = import_and_plan(
        session,
        epg=past_epg() + b"\n" + b"\n".join(today_epg().splitlines()[1:]),
        watch=settop(rows),
        plan_date=DAY,
        create_missing_seniors=True,
    )
    w = out["watch_logs"]
    assert w.error is None and w.written == 7 and w.skipped_rows == 0
    assert w.inferred["how_started=chosen"] == 7  # 앞 기록이 없거나 다른 날 → 직접 돌림
    logs = list(session.scalars(select(WatchLog).where(WatchLog.senior_id == "newbie")))
    assert {lg.genre for lg in logs} == {kbs2_8pm["genre"]}
    assert all(lg.started_at.hour == 20 and lg.watched_min == 90 for lg in logs)
    assert all(lg.end_reason == "completed" for lg in logs)
    titles = [i.title for i in out["schedules"]["newbie"].items]
    assert kbs2_8pm["title"] in titles, titles
    assert (
        session.scalar(select(func.count()).select_from(PlanItem).where(PlanItem.senior_id == "newbie")) > 0
    )


def test_one_long_tune_is_split_per_program_continued(session):
    """06:30~09:00 KBS1 한 줄 → 방송 단위로 쪼개짐. 두 번째부터 continued, 마지막 끝 이유 추정."""
    import_epg(session, past_epg(1))
    session.commit()
    rep = import_watch_logs(session, settop(["t1,KBS1,2026-11-30 06:30,9000"]), create_missing_seniors=True)
    session.commit()
    logs = list(
        session.scalars(select(WatchLog).where(WatchLog.senior_id == "t1").order_by(WatchLog.started_at))
    )
    assert rep.written == len(logs) >= 2
    assert logs[0].how_started == "chosen" and all(lg.how_started == "continued" for lg in logs[1:])
    assert all(lg.end_reason == "completed" for lg in logs[:-1])
    assert abs(sum(lg.watched_min for lg in logs) - 150) < 1


def test_zap_and_power_cycle_inference(session):
    import_epg(session, past_epg(1))
    rows = [
        "t1,9,2026-11-30 06:10,600",  # KBS1 10분 → 1분 안에 MBC 로 돌림
        "t1,11,2026-11-30 06:21,600",  # MBC 10분 → 끄고 한참 뒤
        "t1,11,2026-11-30 10:00,600",  # 다시 켜니 MBC 그대로 → continued
    ]
    import_watch_logs(session, settop(rows), create_missing_seniors=True)
    logs = list(
        session.scalars(select(WatchLog).where(WatchLog.senior_id == "t1").order_by(WatchLog.started_at))
    )
    assert [lg.how_started for lg in logs] == ["chosen", "chosen", "continued"]
    assert logs[0].end_reason == "channel_change"
    assert logs[1].end_reason == "power_off"


def test_reimport_is_idempotent(session):
    import_epg(session, past_epg(2))
    session.commit()
    again = import_epg(session, past_epg(2))
    assert again.written == 0 and again.already_there == again.received_rows
    rows = settop(["s1,9,2026-11-30 06:30,3600"])
    first = import_watch_logs(session, rows)
    session.commit()
    second = import_watch_logs(session, rows)
    assert first.written >= 1 and second.written == 0 and second.already_there == first.written


def test_dry_run_changes_nothing_but_previews(session):
    before = session.scalar(select(func.count()).select_from(WatchLog))
    out = import_and_plan(
        session, epg=past_epg(1), watch=settop(["s1,9,2026-11-30 06:30,3600"]), plan_date=DAY, dry_run=True
    )
    assert out["watch_logs"].written >= 1 and out["schedules"]["s1"].items
    assert session.scalar(select(func.count()).select_from(WatchLog)) == before
    assert session.get(Program, "KBS1-20261130-0600") is None


def test_rows_with_titles_need_no_epg(session):
    data = settop(
        ["s1,KBS1,2026-11-20 21:00,60,가요무대,트로트,chosen"],
        header="senior_id,channel,start,watched_min,title,genre,how_started",
    )
    rep = import_watch_logs(session, data)
    assert rep.written == 1 and "how_started=chosen" not in rep.inferred
    lg = session.scalars(select(WatchLog).where(WatchLog.started_at == datetime(2026, 11, 20, 21))).one()
    assert (lg.series_key, lg.genre, lg.how_started) == ("가요무대", "트로트", "chosen")


def test_example_files_work(session):
    out = import_and_plan(
        session,
        epg=(EXAMPLES / "epg_example.csv").read_bytes(),
        watch=(EXAMPLES / "settop_logs_example.csv").read_bytes(),
        plan_date=DAY,
    )
    assert out["epg"].error is None and out["epg"].skipped_rows == 0
    assert out["watch_logs"].skipped_rows == 0 and out["watch_logs"].written >= 3
    assert out["schedules"]["s1"].items


def test_epg_fills_missing_end_and_new_channel(session):
    data = "채널,채널번호,제목,시작\n새채널,301,아침 체조,2026-11-30 07:00\n새채널,301,건강 상식,2026-11-30 07:30".encode()
    rep = import_epg(session, data)
    assert rep.written == 2 and rep.inferred["끝 시각(다음 방송 시작)"] == 1
    assert session.get(Channel, "새채널").number == 301
    p = session.get(Program, "새채널-20261130-0700")
    assert p.end == datetime(2026, 11, 30, 7, 30) and p.cast == []


def test_epg_reimport_replaces_window_and_drops_stale_plan(session):
    # 하루표를 한 번 만든 뒤 그날 편성표를 다시 넣으면 저장된 하루표는 버려짐 (옛 방송 id 를 가리키지 않게)
    import_and_plan(session, watch=None, epg=None, plan_date=DAY, seniors=["s1"])
    assert session.scalar(select(func.count()).select_from(PlanItem).where(PlanItem.date == DAY.isoformat()))
    rep = import_epg(session, today_epg())
    session.commit()
    assert rep.replaced > 0  # 샘플 방송(시리즈 키 다름)을 새 이름으로 바꿈
    assert not session.scalar(
        select(func.count()).select_from(PlanItem).where(PlanItem.date == DAY.isoformat())
    )


# ---------- 깨진 입력: 예외 없이 이유 ----------


@pytest.mark.parametrize(
    ("data", "word"),
    [
        (b"", "빈 파일"),
        (b"   \n  ", "빈 파일"),
        ("가구ID,채널번호,시작일시,시청초\n".encode(), "내용 줄이 없"),
        (b"[{bad json", "JSON"),
        (b'{"x": 1}', "줄 목록"),
        ("가구ID,시작일시,시청초\ns1,2026-11-30 06:00,60".encode(), "채널"),
        ("가구ID,채널,시작일시\ns1,KBS1,2026-11-30 06:00".encode(), "끝 시각 또는 본 시간"),
    ],
)
def test_broken_files_report_reason(session, data, word):
    rep = import_watch_logs(session, data)
    assert rep.error and word in rep.error and rep.written == 0


def test_cp949_and_bom(session):
    import_epg(session, past_epg(1, "cp949"))
    for enc in ("cp949", "utf-8-sig"):
        rep = import_watch_logs(
            session, "가구ID,채널,시작일시,시청분\ns1,KBS1,2026-11-30 06:30,30".encode(enc)
        )
        assert rep.error is None and rep.columns["가구ID"] == "senior_id"
    assert import_epg(session, past_epg(1, "cp949")).encoding == "cp949"


def test_bad_rows_are_counted_not_silently_dropped(session):
    import_epg(session, past_epg(1))
    rows = [
        "s1,9,2026-11-30 06:30,600",  # 정상
        "s1,9,2026-11-30 06:30,600",  # 똑같은 줄
        "s9,9,2026-11-30 06:30,600",  # 모르는 어르신
        "s1,999,2026-11-30 06:30,600",  # 모르는 채널
        "s1,9,어제 아침,600",  # 시각 깨짐
        "s1,9,2026-11-30 07:00,-5",  # 음수
        "s1,9,2026-11-30 07:00,",  # 빈 값
        ",9,2026-11-30 07:00,60",  # 어르신 빈칸
        "s1,9,2026-11-30 03:00,600",  # 편성표 없는 시각 (샘플은 05시부터)
    ]
    rep = import_watch_logs(session, settop(rows))
    assert rep.received_rows == 9
    assert rep.used_rows == 1 and rep.skipped_rows == 8
    assert rep.used_rows + rep.skipped_rows == rep.received_rows
    reasons = " ".join(rep.skip_reasons)
    for word in ("중복", "모르는 어르신", "모르는 채널", "시작 시각", "본 시간", "어르신 칸", "편성표"):
        assert word in reasons, (word, rep.skip_reasons)
    assert len(rep.examples) == 8


def test_unknown_how_started_is_inferred_not_lost(session):
    """예전엔 how_started 가 chosen/continued/plan 이 아니면 엔진이 조용히 무시(기록 0 취급) → 이제 추정으로 바꿈."""
    import_epg(session, past_epg(1))
    rep = import_watch_logs(
        session,
        settop(
            ["t1,9,2026-11-30 06:30,600,AUTO_TUNE", "t1,11,2026-11-30 06:45,600,리모컨"],
            header="가구ID,채널번호,시작일시,시청초,시작방식",
        ),
        create_missing_seniors=True,
    )
    assert rep.written == 2 and any("how_started 값을 모름" in w for w in rep.warnings)
    hows = [
        lg.how_started
        for lg in session.scalars(
            select(WatchLog).where(WatchLog.senior_id == "t1").order_by(WatchLog.started_at)
        )
    ]
    assert hows == ["chosen", "chosen"]  # 모르는 값 → 추정(처음), 리모컨 → chosen


def test_overlapping_rows_are_clipped(session):
    import_epg(session, past_epg(1))
    rep = import_watch_logs(
        session,
        settop(["t1,9,2026-11-30 06:00,3600", "t1,11,2026-11-30 06:30,1800"]),
        create_missing_seniors=True,
    )
    assert any("겹쳐서" in w for w in rep.warnings)
    total = sum(session.scalars(select(WatchLog.watched_min).where(WatchLog.senior_id == "t1")))
    assert abs(total - 60) < 1  # 30(KBS1, 잘림) + 30(MBC)


def test_timezone_handling(session):
    assert parse_time("2026-11-30T10:00:00Z") == datetime(2026, 11, 30, 19, 0)
    assert parse_time("2026-11-30T19:00:00+09:00") == datetime(2026, 11, 30, 19, 0)
    assert parse_time(str(int(datetime(2026, 12, 1, tzinfo=KST).timestamp()))) == datetime(
        2026, 12, 1
    )  # 유닉스 초
    assert parse_time("202611301930") == datetime(2026, 11, 30, 19, 30)
    assert parse_time("1999-01-01 00:00") is None and parse_time("abc") is None
    assert parse_minutes("1:30") == 90 and parse_minutes("-3") is None
    import_epg(session, past_epg(1))
    rep = import_watch_logs(
        session, settop(["s1,9,2026-11-29 21:30,600"]), tz="UTC"
    )  # UTC 21:30 = 한국 06:30
    assert rep.written == 1
    assert session.scalars(select(WatchLog).where(WatchLog.started_at == datetime(2026, 11, 30, 6, 30))).one()
    assert import_watch_logs(session, settop([]), tz="Mars/Base").error


def test_mapping_for_unusual_column_names(session):
    import_epg(session, past_epg(1))
    data = b"hh,svc,t0,dur_s\ns1,9,2026-11-30 06:30,600"
    assert import_watch_logs(session, data).error  # 이름을 못 알아들음 → 어떤 칸이 없는지 알려 줌
    rep = import_watch_logs(
        session,
        data,
        mapping={"hh": "senior_id", "svc": "channel_number", "t0": "start", "dur_s": "watched_sec"},
    )
    assert rep.written == 1
    assert import_watch_logs(session, data, mapping={"hh": "누구"}).error  # 표준칸 오타


def test_missing_senior_not_created_by_default(session):
    import_epg(session, past_epg(1))
    rep = import_watch_logs(session, settop(["family7,9,2026-11-30 06:30,600"]))
    assert rep.written == 0 and session.get(Senior, "family7") is None


# ---------- API ----------


@pytest.fixture
def client(tmp_path):
    def session_on_tmp_db():
        yield from open_session(tmp_path / "api.db")

    app.dependency_overrides[get_session] = session_on_tmp_db
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def test_api_epg_then_watch_logs_then_schedule(client):
    r = client.post("/api/schedules/import/epg", content=past_epg(3), headers={"Content-Type": "text/csv"})
    assert r.status_code == 200 and r.json()["epg"]["written"] > 0
    r = client.post(
        "/api/schedules/import/watch-logs",
        params={"plan_date": "2026-12-01"},
        content=settop(["s1,9,2026-11-30 06:30,3600"]),
        headers={"Content-Type": "text/csv"},
    )
    body = r.json()
    assert r.status_code == 200 and body["watch_logs"]["written"] >= 1
    assert body["schedules"]["s1"]["items"]


def test_api_json_rows_and_errors(client):
    rows = {
        "rows": [
            {
                "senior_id": "s1",
                "channel": "KBS1",
                "start": "2026-11-20T21:00:00",
                "watched_min": 60,
                "title": "가요무대",
                "genre": "트로트",
            }
        ]
    }
    r = client.post("/api/schedules/import/watch-logs", json=rows)
    assert r.status_code == 200 and r.json()["watch_logs"]["written"] == 1
    r = client.post("/api/schedules/import/watch-logs", content=b"")
    assert r.status_code == 200 and r.json()["watch_logs"]["error"]
    assert (
        client.post("/api/schedules/import/watch-logs", params={"mapping": "[1]"}, content=b"a").status_code
        == 422
    )
    assert client.post("/api/schedules/import/epg", params={"format": "xml"}, content=b"a").status_code == 422


def test_zapping_rows_are_named_and_still_shape_next_guess(session):
    import_epg(session, past_epg(1))
    rows = ["t1,9,2026-11-30 06:30,1800", "t1,11,2026-11-30 07:00,20", "t1,9,2026-11-30 07:00:30,1800"]
    rep = import_watch_logs(session, settop(rows), create_missing_seniors=True)
    assert any("1분 미만 시청" in r for r in rep.skip_reasons)
    hows = [
        lg.how_started
        for lg in session.scalars(
            select(WatchLog).where(WatchLog.senior_id == "t1").order_by(WatchLog.started_at)
        )
    ]
    assert hows[-1] == "chosen"  # MBC 를 잠깐 거쳐 KBS1 로 돌아옴 = 직접 고름
