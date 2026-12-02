"""빠진 방송 정보 채우기 (engine/enrich, D92): 싼 것부터 — 규칙 → 저장해 둔 값 → 상한 안에서만 LLM.

- 장르를 아는 방송은 안 바꾸고, 모름(교양·빈 칸)만 채운다. 못 채우면 그대로 둔다
- 같은 프로그램은 두 번 묻지 않는다 (모른다는 답도 저장)
- 상한(호출 수·금액)을 넘기 전에 멈춘다. 출연자는 건드리지 않는다
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.api.schedules import open_session
from app.engine import usage
from app.engine.enrich import llm as llm_step
from app.engine.enrich import run
from app.engine.enrich.rules import by_channel, by_title
from app.engine.enrich.store import SeriesInfo
from app.models.db import Channel, PlanItem, Program

DAY = datetime(2026, 12, 1)


class ScriptLLM:
    """받은 줄마다 answers[제목] 으로 답하는 가짜 (네트워크 없음)."""

    model = "fake"

    def __init__(self, answers: dict[str, str] | None = None, raw: str | None = None) -> None:
        self.answers, self.raw, self.prompts = answers or {}, raw, []

    async def reply(self, system: str, messages: list) -> str:
        text = messages[-1].text
        self.prompts.append(text)
        if self.raw is not None:
            return self.raw
        out = []
        for line in text.splitlines():
            no, _channel, title = line.split("|", 2)
            out.append(f"{no}|{self.answers.get(title, '모름||0')}")
        return "\n".join(out)


@pytest.fixture
def session(tmp_path):
    gen = open_session(tmp_path / "t.db")
    s = next(gen)
    for p in s.scalars(select(Program)).all():
        s.delete(p)
    s.add(Channel(id="X", number=900, name="X"))
    s.add(Channel(id="EBS English", number=901, name="EBS English"))
    s.commit()
    yield s
    gen.close()


def add(session, title, genre="교양", channel="X", hour=10, n=1, cast=None):
    for i in range(n):
        start = DAY + timedelta(days=i, hours=hour)
        session.add(
            Program(
                id=f"{channel}-{title}-{i}",
                channel_id=channel,
                title=title,
                series_key=f"title:{title}",
                genre=genre,
                genres=[genre],
                start=start,
                end=start + timedelta(minutes=30),
                cast=cast or [],
            )
        )
    session.commit()


def genre_of(session, title):
    p = session.scalars(select(Program).where(Program.title == title)).first()
    session.refresh(p)
    return p.genre, list(p.genres)


def test_rules_only_touch_unknown_and_add_tags(session):
    add(session, "걸어서 세계속으로")  # 모름 → 제목 규칙: 다큐 + 여행
    add(session, "1박 2일", genre="예능")  # 아는 장르 → 장르는 그대로, 태그만
    add(session, "오늘의 뉴스쇼", genre="예능")  # '뉴스' 가 걸려도 아는 장르는 안 바꿈
    add(session, "Fun Reading", channel="EBS English")  # 채널 규칙: 교육
    add(session, "알 수 없는 방송", cast=["김가상"])
    rep = run(session)
    assert genre_of(session, "걸어서 세계속으로") == ("다큐", ["다큐", "여행"])
    assert genre_of(session, "1박 2일") == ("예능", ["예능", "여행"])
    assert genre_of(session, "오늘의 뉴스쇼") == ("예능", ["예능"])
    assert genre_of(session, "Fun Reading") == ("교육", ["교육"])
    assert genre_of(session, "알 수 없는 방송") == ("교양", ["교양"])  # 못 채우면 그대로
    assert rep.filled == {"rule_title": 1, "rule_channel": 1}
    assert rep.unknown_series == 3 and rep.left_unknown == 1 and rep.left_not_asked == 1
    assert rep.llm == {"waiting": 1}  # LLM 은 안 켰음
    p = session.scalars(select(Program).where(Program.title == "알 수 없는 방송")).one()
    assert p.cast == ["김가상"]  # 출연자는 안 건드림
    basis = {i.title: i.basis for i in session.scalars(select(SeriesInfo))}
    assert basis["걸어서 세계속으로"] == "rule_title" and basis["Fun Reading"] == "rule_channel"


def test_channel_rule_needs_every_channel_to_agree():
    assert by_channel(["EBS English"]).genre == "교육"
    assert by_channel(["EBS English", "X"]) is None
    assert by_title("아무 제목") is None


def test_dry_run_changes_nothing(session):
    add(session, "걸어서 세계속으로")
    rep = run(session, dry_run=True, use_llm=True, llm=ScriptLLM())
    assert rep.rows_changed == 1 and rep.dry_run
    assert genre_of(session, "걸어서 세계속으로") == ("교양", ["교양"])
    assert session.scalars(select(SeriesInfo)).all() == []


def test_llm_fills_rest_once_and_keeps_low_confidence_out(session):
    add(session, "가상 요리 교실", n=2)
    add(session, "가상 토크")
    add(session, "가상 수수께끼")
    llm = ScriptLLM({"가상 요리 교실": "요리|요리|9", "가상 토크": "예능||4"})
    rep = run(session, use_llm=True, llm=llm, max_usd=None)
    assert (
        len(llm.prompts) == 1 and llm.prompts[0].splitlines()[0] == "1|X|가상 요리 교실"
    )  # 많이 나오는 것부터, 한 번에
    assert genre_of(session, "가상 요리 교실") == ("요리", ["요리"])
    assert genre_of(session, "가상 토크") == ("교양", ["교양"])  # 확신 낮음 → 저장만
    assert rep.filled == {"llm": 1} and rep.llm["calls"] == 1 and rep.llm["unknown"] == 1
    saved = {i.title: i for i in session.scalars(select(SeriesInfo))}
    assert saved["가상 요리 교실"].basis == "llm" and saved["가상 요리 교실"].model == "fake"
    assert saved["가상 수수께끼"].genre == ""  # 모른다는 답도 저장

    again = ScriptLLM()
    rep2 = run(session, use_llm=True, llm=again, max_usd=None)
    assert again.prompts == [] and rep2.llm == {"waiting": 0}  # 다시 안 물음
    assert rep2.unknown_series == 2  # 채운 건 이제 모름이 아님


def test_saved_values_are_reapplied_after_epg_is_reloaded(session):
    add(session, "가상 요리 교실")
    run(session, use_llm=True, llm=ScriptLLM({"가상 요리 교실": "요리||9"}), max_usd=None)
    for p in session.scalars(select(Program)).all():  # 수집기가 편성표를 다시 썼다고 치고
        p.genre, p.genres = "교양", ["교양"]
    session.commit()
    run(session)  # LLM 없이
    assert genre_of(session, "가상 요리 교실") == ("요리", ["요리"])


def test_caps_stop_before_spending(session):
    for i in range(5):
        add(session, f"가상 방송 {i}")
    llm = ScriptLLM()
    rep = run(session, use_llm=True, llm=llm, max_calls=2, batch=2, max_usd=None)
    assert len(llm.prompts) == 2 and rep.llm["stopped_by"] == "max_calls" and rep.llm["waiting"] == 1
    # 금액 상한: 단가표에 없는 모델이면 금액을 지킬 수 없으니 아예 안 부름
    llm2 = ScriptLLM()
    llm2.model = "단가표에-없는-모델"
    rep2 = run(session, use_llm=True, llm=llm2, max_usd=0.01)
    assert llm2.prompts == [] and rep2.llm["stopped_by"] == "no_price"


def test_max_usd_uses_price_table(tmp_path):
    prices = tmp_path / "p.toml"
    prices.write_text(
        '[[price]]\nkind="llm"\nmodel="m"\ncurrency="USD"\ninput_per_mtok=1000000\noutput_per_mtok=0\n',
        encoding="utf-8",
    )
    llm = ScriptLLM()
    llm.model = "m"
    items = [llm_step.Item(f"k{i}", f"제목 {i}", "X") for i in range(4)]
    one = llm_step.estimate_tokens(items[:2])[0]  # 토큰 1개 = 1달러로 둔 단가표
    rep = llm_step.ask(items, llm, max_calls=9, max_usd=one * 1.5, batch=2, prices_path=prices)
    assert rep.calls == 1 and rep.stopped_by == "max_usd" and rep.cost_is_estimate


def test_parse_drops_bad_lines():
    got, bad = llm_step.parse(
        "1|요리|요리|9\n2|없는장르||9\n3|다큐|없는태그|9\n설명입니다\n9|다큐||9\n4|모름||0", 4
    )
    assert set(got) == {1, 4} and bad == 4
    assert got[1].genre == "요리" and got[4].genre == ""


def test_llm_error_stops_and_engine_data_stays(session):
    add(session, "가상 방송")

    class Broken(ScriptLLM):
        async def reply(self, system, messages):
            raise RuntimeError("끊김")

    rep = run(session, use_llm=True, llm=Broken(), max_usd=None)
    assert rep.llm["stopped_by"] == "error:RuntimeError"
    assert genre_of(session, "가상 방송") == ("교양", ["교양"])


def test_changed_days_drop_saved_plans(session):
    add(session, "걸어서 세계속으로")
    session.add(
        PlanItem(senior_id="s1", date="2026-12-01", program_id="x", score=1.0, reason="", kind="pick")
    )
    session.commit()
    rep = run(session)
    assert rep.plans_cleared_days == ["2026-12-01"]
    assert session.scalars(select(PlanItem)).all() == []


def test_llm_call_is_written_to_usage_log(session, tmp_path, monkeypatch):
    monkeypatch.setattr(usage.cfg, "enabled", True)
    monkeypatch.setattr(usage.cfg, "db_path", str(tmp_path / "u.db"))
    add(session, "가상 방송")
    run(
        session, use_llm=True, llm=usage.metered(ScriptLLM(), llm_step.PURPOSE, provider="fake"), max_usd=None
    )
    from app.models.db import UsageLog, make_engine

    eng = make_engine(tmp_path / "u.db")
    with eng.connect() as con:
        rows = con.execute(select(UsageLog.purpose, UsageLog.kind)).all()
    eng.dispose()
    assert rows == [("enrich.genre", "llm")]
