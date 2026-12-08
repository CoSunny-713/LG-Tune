"""Claude 어댑터·유료 안전장치·견적/시험/실행 (가짜 클라이언트, 네트워크 없음). 값은 전부 가상."""

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.data.collect_db import (
    LlmCall,
    LlmJudgment,
    Person,
    Series,
    SeriesPerson,
    SrcChannel,
    SrcProgram,
    init_collect_db,
    make_collect_engine,
    make_collect_session_factory,
)
from app.data.enrich import llm_run as R
from app.data.enrich import search_tasks as S
from app.data.enrich.budget import CallGate, CostCapReached, PaidLlmDisabled, month_spent, task_averages
from app.data.enrich.judge import Judge
from app.data.enrich.llm import ClaudeAdapter, FakeLLM, SearchResult, Source
from app.data.enrich.pricing import UnknownModelPrice, call_cost, token_cost
from app.settings import settings


@pytest.fixture
def collect():
    engine = make_collect_engine(":memory:")
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as s:
        yield s


@pytest.fixture
def paid_on(monkeypatch):
    monkeypatch.setattr(settings, "allow_paid_llm", True)


# ── 가짜 Anthropic 클라이언트 ──


def usage(i=100, o=50, searches=0):
    return SimpleNamespace(
        input_tokens=i,
        output_tokens=o,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
        server_tool_use=SimpleNamespace(web_search_requests=searches),
    )


def resp(text="", stop="end_turn", u=None, citations=None, extra=()):
    blocks = [*extra, SimpleNamespace(type="text", text=text, citations=citations)]
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=u or usage(), _request_id="req_x")


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.messages = SimpleNamespace(create=self._create, count_tokens=self._count)

    def _create(self, **kw):
        self.calls.append(kw)
        return self.responses.pop(0)

    @staticmethod
    def _count(**kw):
        return SimpleNamespace(input_tokens=len(kw["messages"][0]["content"]))


class EchoClient(FakeClient):
    """질문에 들어 있는 가상N 항목 전부에 답하는 가짜 (묶음 작업용). 질문 글을 asked 에 모은다."""

    def __init__(self, u=None):
        super().__init__([])
        self.asked = []
        self.u = u or usage(2000, 100)

    def _create(self, **kw):
        import re

        text = kw["messages"][0]["content"]
        self.asked.append(text)
        return resp(label_answer([int(x) for x in re.findall(r"가상(\d+)", text)]), u=self.u)


def adapter(collect, responses, cap=None, mode="trial"):
    gate = CallGate(collect, mode, cap)
    client = FakeClient(responses)
    return ClaudeAdapter(gate, client=client, key="가짜키"), client, gate


# ── 가격표 ──


def test_cost_math_and_unknown_model():
    # Haiku 5.5: 입력 $0.10 / 출력 $0.50 (100만 토큰당), 검색 $10 / 1,000회
    assert token_cost("claude-haiku-5-5", 50_000, 50_000) == pytest.approx(0.03)
    assert call_cost("claude-sonnet-5-5", 0, 0, searches=3) == pytest.approx(0.03)
    assert token_cost("claude-haiku-5-5", 200_000, 0) == pytest.approx(0.10)  # 긴 프롬프트(10만 초과)는 $0.50
    with pytest.raises(UnknownModelPrice):
        token_cost("없는-모델", 1, 1)


# ── 어댑터 ──


def test_ask_json_sends_schema_no_sampling_params_and_logs_cost(collect, paid_on):
    ad, client, gate = adapter(collect, [resp('{"ok": true}', u=usage(1000, 200))])
    assert (
        ad.ask_json("가상 질문", {"type": "object", "properties": {"ok": {"type": "boolean"}}})
        == '{"ok": true}'
    )
    kw = client.calls[0]
    assert kw["model"] == settings.claude_judge_model and "temperature" not in kw and "tools" not in kw
    fmt = kw["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False
    row = collect.scalars(select(LlmCall)).one()
    assert (row.call_kind, row.input_tokens, row.output_tokens, row.web_searches) == ("judge", 1000, 200, 0)
    assert row.cost_usd == pytest.approx(token_cost(row.model, 1000, 200)) and gate.spent == pytest.approx(
        row.cost_usd
    )


def test_switch_off_blocks_every_paid_call_but_token_count_is_free(collect, monkeypatch):
    monkeypatch.setattr(settings, "allow_paid_llm", False)
    ad, client, _gate = adapter(collect, [resp("{}")])
    with pytest.raises(PaidLlmDisabled):
        ad.ask_json("가상")
    with pytest.raises(PaidLlmDisabled):
        ad.search("가상")
    assert client.calls == [] and collect.scalars(select(LlmCall)).all() == []
    assert ad.count_tokens("claude-haiku-5-5", "열두 글자 가상 질문입니다") == 14  # 가짜 세기: 글자 수


def test_adapter_without_gate_refuses(paid_on):
    with pytest.raises(RuntimeError):
        ClaudeAdapter(None, client=FakeClient([resp("{}")])).ask_json("가상")


def test_search_reads_citations_resumes_pause_and_counts_searches(collect, paid_on):
    cite = SimpleNamespace(url="https://example.invalid/a", title="가상신문")
    first = resp("", stop="pause_turn", u=usage(500, 10, 1),
                 extra=[SimpleNamespace(type="server_tool_use", name="web_search", input={"query": "가상 쇼 진행자"})])  # fmt: skip
    second = resp("지금 진행자는 가상사회자입니다.", u=usage(800, 60, 1), citations=[cite])
    ad, client, gate = adapter(collect, [first, second])
    r = ad.search("가상 쇼 진행자?")
    assert [s.title for s in r.sources] == ["가상신문"] and r.queries == ["가상 쇼 진행자"]
    assert [s.uri for s in r.evidence_for("가상사회자")] == ["https://example.invalid/a"]
    tool = client.calls[0]["tools"][0]
    assert tool["name"] == "web_search" and tool["max_uses"] == settings.claude_search_max_uses
    assert (
        client.calls[1]["messages"][1]["role"] == "assistant"
    )  # 쉬었던 턴을 이어받음 (user 메시지를 더 얹지 않음)
    rows = collect.scalars(select(LlmCall)).all()
    assert [x.web_searches for x in rows] == [1, 1] and len(rows) == 2
    want = call_cost(settings.claude_search_model, 1300, 70, searches=2)
    assert gate.spent == pytest.approx(want) and want > 0.02  # 검색 2회 = $0.02 이상


def test_cost_cap_stops_before_the_call(collect, paid_on):
    ad, client, _gate = adapter(collect, [resp('{"a": 1}')], cap=0.000001)
    with pytest.raises(CostCapReached):
        ad.ask_json("가상 " * 50)
    assert client.calls == []  # 넘을 수 있는 호출은 하기 전에 막는다


def test_search_worst_case_blocks_small_cap(collect, paid_on):
    ad, client, _ = adapter(collect, [resp("x")], cap=0.01)  # 검색 3회만 해도 $0.03
    with pytest.raises(CostCapReached):
        ad.search("가상")
    assert client.calls == []


def test_max_tokens_stop_gives_empty_answer(collect, paid_on):
    ad, _, _ = adapter(collect, [resp('{"a"', stop="max_tokens")])
    assert ad.ask_json("가상") == ""


# ── 기록·합계 ──


def test_usage_report_and_month_total(collect, paid_on):
    ad, _, gate = adapter(collect, [resp("{}", u=usage(1000, 100)), resp("{}", u=usage(2000, 300))])
    gate.task = "가상작업"
    gate.begin_item(5)
    ad.ask_json("가")
    ad.ask_json("나")
    rows = collect.scalars(select(LlmCall).order_by(LlmCall.id)).all()
    assert [r.items for r in rows] == [5, 0] and all(r.task == "가상작업" for r in rows)
    assert month_spent(collect) == pytest.approx(gate.spent)
    avg = task_averages(collect)["가상작업"]
    assert avg.items == 5 and avg.per("input_tokens") == 600
    text = R.usage_report(collect)
    assert "가상작업" in text and "claude-haiku-5-5" in text and "합계" in text


# ── 견적·시험·실행 ──


def fake_task(n, uses="judge", demo_first=True):
    """검색 없는 묶음 작업 하나 (대상 n개). 앞쪽 절반은 시연일 방송."""
    from app.data.enrich import llm_tasks as T

    def make_items(ctx):
        return [
            ({"id": i, "꼬리표": f"가상{i}"}, (0 if i <= n // 2 and demo_first else 1, i))
            for i in range(1, n + 1)
        ]

    return R.Task(
        "가상작업",
        "가상",
        uses,
        R._batch_builder("가상작업", make_items),
        out_per_item=14,
        batch=(T.label_prompt, T.LABEL_SCHEMA, T.validate_label),
    )


def label_answer(ids):
    import json

    return json.dumps({"items": [{"id": i, "kind": "꾸밈"} for i in ids]})


def test_estimate_before_trial_counts_pending_only_and_marks_search_unknown(collect):
    task = fake_task(25)
    ctx = R.Ctx(collect)
    ests, _pending = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [task])
    e = ests[0]
    assert e.pending == 25 and e.calls == 3 and e.cost > 0 and "글자 수 추정" in e.basis
    counted, _ = R.estimate_all(ctx, Judge(FakeLLM(), collect), lambda m, p: 1, [task])
    assert counted[0].input_tokens < e.input_tokens  # 토큰 세기 함수를 쓰면 그 비율로 계산
    srch = R.Task("검색작업", "가상검색", "search", lambda c, j: [R.Item({"id": 1}, (1,))])
    s_est, _ = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [srch])
    assert s_est[0].cost is None and s_est[0].basis == "시험 필요"
    assert "시험 필요" in R.format_estimate(s_est, 0.0) and "가격표 (공식 요금표" in R.format_estimate(
        ests, 0.0
    )


def test_trial_samples_n_per_task_then_estimate_uses_measured_average(collect, paid_on):
    task = fake_task(40)
    ctx = R.Ctx(collect)
    _, pending = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [task])
    client = EchoClient(usage(1000, 100))
    reports, gate = R.run_tasks(
        ctx, "trial", 5.0, pending, [task], lambda g: ClaudeAdapter(g, client=client, key="k"), limit=10
    )
    rep = reports[0]
    assert rep.processed == 10 and gate.calls == 1 and not rep.stopped  # 10개 = 묶음 1번
    assert collect.scalars(select(LlmCall)).first().run_mode == "trial"
    ests, _ = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [task])
    e = ests[0]
    assert "시험 실측" in e.basis and e.pending == 30  # 시험한 10개는 '이미 판단'으로 빠짐
    assert e.input_tokens == pytest.approx(100 * 30)  # 개당 100토큰 (1000토큰 / 10개) × 남은 30개


def test_run_stops_at_cap_and_resumes_without_asking_again(collect, paid_on):
    task = fake_task(30)  # 10개씩 3묶음, 시연일 몫(앞 15개) 먼저
    ctx = R.Ctx(collect)
    _, pending = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [task])
    client = EchoClient()

    def make(gate):
        return ClaudeAdapter(gate, client=client, key="k")

    one_call = call_cost(settings.claude_judge_model, 2000, 100)
    reports, gate = R.run_tasks(
        ctx, "run", 6 * one_call, pending, [task], make
    )  # 호출 2번까지만 들어가는 상한
    assert reports[0].stopped and gate.spent <= 6 * one_call
    assert 1 <= len(client.asked) < 3
    assert "가상1" in client.asked[0]  # 시연일(앞쪽) 항목부터

    _, pending2 = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [task])
    assert 0 < len(pending2[task.name]) < 30
    reports2, _ = R.run_tasks(ctx, "run", 1.0, pending2, [task], make)
    assert not reports2[0].stopped
    _, pending3 = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [task])
    assert pending3[task.name] == []
    assert len(set(client.asked)) == len(client.asked)  # 같은 질문을 두 번 보내지 않음


def test_run_with_switch_off_makes_no_call(collect, monkeypatch):
    monkeypatch.setattr(settings, "allow_paid_llm", False)
    task = fake_task(5)
    ctx = R.Ctx(collect)
    _, pending = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [task])
    client = FakeClient([resp(label_answer(range(1, 6)))])
    reports, gate = R.run_tasks(
        ctx, "run", 1.0, pending, [task], lambda g: ClaudeAdapter(g, client=client, key="k")
    )
    assert client.calls == [] and reports[0].stopped and gate.calls == 0


# ── 검색 작업 대상·검사 ──


def seed(collect):
    ch = SrcChannel(source="uplus", src_id="1", name="가상채널", is_candidate=True, genre="")
    old = Series(series_key="가상쇼", title="가상쇼")
    trot = Series(series_key="가상트롯", title="가상트롯")
    free = Series(series_key="가상드라마", title="가상드라마")
    collect.add_all([ch, old, trot, free])
    collect.flush()
    for day in (3, 4, 5):
        collect.add(
            SrcProgram(
                source="uplus",
                src_channel_id="1",
                start=datetime(2026, 12, day, 20, 0),
                raw_title="가상트롯",
                title="가상트롯",
                genre="09",
                description="가상 설명",
                series_id=trot.id,
            )
        )
    for h in (7, 8, 9):
        collect.add(
            SrcProgram(
                source="uplus",
                src_channel_id="1",
                start=datetime(2026, 12, 2, h, 0),
                raw_title="가상드라마",
                title="가상드라마",
                genre="01",
                series_id=free.id,
            )
        )
    collect.add(
        SrcProgram(
            source="uplus",
            src_channel_id="1",
            start=datetime(2026, 12, 1, 7, 0),
            raw_title="가상쇼",
            title="가상쇼",
            genre="08",
            series_id=old.id,
        )
    )
    person = Person(name="옛진행자", name_key="옛진행자")
    collect.add(person)
    collect.flush()
    collect.add(SeriesPerson(series_id=old.id, person_id=person.id, role="check"))
    collect.commit()


def test_search_targets_order_and_filters(collect):
    seed(collect)
    ep = sorted(S.episode_targets(collect), key=lambda t: t["priority"])
    assert [t["day"] for t in ep] == ["2026-12-04", "2026-12-03", "2026-12-05"]  # 시연일 먼저
    chk = S.check_targets(collect)
    assert [(t["title"], t["known"]) for t in chk] == [("가상쇼", ["옛진행자"])]
    find = sorted(S.find_targets(collect), key=lambda t: t["priority"])
    assert [t["title"] for t in find] == ["가상트롯", "가상드라마"]  # 시연일 방송(12/4)이 있는 쪽 먼저
    assert "가상쇼" not in [t["title"] for t in find]  # 1편뿐이라 제외


def test_validate_people_keeps_only_evidenced_hangul_names():
    res = SearchResult(
        "글", [Source("https://example.invalid/a", "신문")], [("진행은 가상사회자 씨가 맡는다", [0])], []
    )
    obj = {
        "status": "확인",
        "confidence": 0.9,
        "people": [
            {"name": "가상사회자", "role": "host"},
            {"name": "지어낸이름", "role": "host"},  # 근거 문장에 없음
            {"name": "Gasang", "role": "host"},  # 한글 아님
            {"name": "가상사회자", "role": "host"},  # 중복
        ],
    }
    out = S.validate_people(obj, res, S.CAST_ROLES)
    assert out["status"] == "확인" and [p["name"] for p in out["people"]] == ["가상사회자"]
    assert out["people"][0]["sources"] == ["https://example.invalid/a"]
    assert S.validate_people({**obj, "status": "모름"}, res, S.CAST_ROLES)["people"] == []
    assert S.validate_people({"people": "숫자", "confidence": 1}, res, S.CAST_ROLES) is None
    assert S.validate_people({**obj, "confidence": 3}, res, S.CAST_ROLES) is None


def test_search_task_end_to_end_with_claude_adapter(collect, paid_on):
    seed(collect)
    cite = SimpleNamespace(url="https://example.invalid/a", title="가상신문")
    search_resp = resp("지금 진행자는 가상사회자입니다.", u=usage(3000, 100, 2), citations=[cite])
    struct = '{"status": "확인", "confidence": 0.9, "people": [{"name": "가상사회자", "role": "host"}]}'
    client = FakeClient([search_resp, resp(struct, u=usage(400, 80))])
    ctx = R.Ctx(collect)
    task = R.TASK_BY_NAME["check_cast"]
    _, pending = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [task])
    assert len(pending["check_cast"]) == 1
    reports, _gate = R.run_tasks(
        ctx, "trial", 5.0, pending, [task], lambda g: ClaudeAdapter(g, client=client, key="k")
    )
    assert reports[0].kinds["답함"] == 1 and not reports[0].stopped
    saved = collect.scalars(select(LlmJudgment).where(LlmJudgment.kind == "check_cast")).one()
    assert saved.answer["people"][0]["name"] == "가상사회자" and saved.model.startswith("claude:")
    rows = collect.scalars(select(LlmCall).order_by(LlmCall.id)).all()
    assert [(r.call_kind, r.items, r.task) for r in rows] == [
        ("search", 1, "check_cast"),
        ("judge", 0, "check_cast"),
    ]
    ests, _ = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, [task])
    assert ests[0].pending == 0


def test_rejected_request_stops_everything_and_names_the_reason(collect, paid_on):
    from app.data.enrich.llm import ClaudeRejected

    seed(collect)

    class Rejecting(FakeClient):
        def _create(self, **kw):
            self.calls.append(kw)
            raise ClaudeRejected("Claude 가 요청을 거절함 (BadRequestError 400): 가상 도구 종류 오류")

    client = Rejecting([])
    ctx = R.Ctx(collect)
    tasks = [R.TASK_BY_NAME["check_cast"], R.TASK_BY_NAME["find_cast"]]
    _, pending = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, tasks)
    reports, _ = R.run_tasks(
        ctx, "trial", 5.0, pending, tasks, lambda g: ClaudeAdapter(g, client=client, key="k"), search_limit=10
    )
    assert len(client.calls) == 1 and "도구 종류" in reports[0].stopped  # 첫 거절에서 전체 멈춤


def test_trial_limits_by_kind_and_demo_only(collect, paid_on):
    seed(collect)
    ctx = R.Ctx(collect)
    tasks = [R.TASK_BY_NAME["find_cast"], R.TASK_BY_NAME["episode_singers"]]
    _, pending = R.estimate_all(ctx, Judge(FakeLLM(), collect), None, tasks)
    client = FakeClient([resp("글")] * 20)
    reports, _ = R.run_tasks(
        ctx,
        "trial",
        5.0,
        pending,
        tasks,
        lambda g: ClaudeAdapter(g, client=client, key="k"),
        limit=30,
        search_limit=1,
        demo_only=frozenset({"find_cast", "episode_singers"}),
    )
    assert [r.processed for r in reports] == [1, 1]  # 검색 작업은 1개씩, 시연일 대상에서만
    saved = collect.scalars(select(LlmJudgment).where(LlmJudgment.kind == "episode_singers")).all()
    assert all(j.question["day"] == "2026-12-04" for j in saved)
