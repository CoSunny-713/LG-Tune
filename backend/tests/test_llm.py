"""데이터 보강 LLM (enrich/llm.py · judge.py · llm_tasks.py): 가짜 LLM·가짜 응답만, 네트워크 없음. 값은 전부 가상."""

import json

import pytest
from sqlalchemy import select

from app.data.collect_db import (
    LlmJudgment,
    init_collect_db,
    make_collect_engine,
    make_collect_session_factory,
)
from app.data.enrich import llm_tasks as T
from app.data.enrich.judge import Judge, SearchBudgetExceeded
from app.data.enrich.llm import FakeLLM, GeminiAdapter, SearchResult, Source, make_llm
from app.data.sources import SourceError
from app.data.sources.http import PoliteClient

KEY = "가짜키-출력되면-안됨"


@pytest.fixture
def collect():
    engine = make_collect_engine(":memory:")
    init_collect_db(engine)
    with make_collect_session_factory(engine)() as s:
        yield s


# ── Gemini 어댑터 (가짜 POST) ──


def gemini(responses):
    seen = []

    def post(url, headers, timeout, body):
        seen.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
        return json.dumps(responses.pop(0), ensure_ascii=False).encode()

    client = PoliteClient(interval_s=0, sleep=lambda s: None, post_opener=post)
    return GeminiAdapter(judge_model="가상-판단", search_model="가상-검색", client=client, key=KEY), seen


def test_gemini_ask_json_sends_key_in_header_and_schema():
    g, seen = gemini([{"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}])
    assert g.ask_json("가상 질문", {"type": "object"}) == '{"ok": true}'
    assert seen[0]["url"].endswith("/가상-판단:generateContent")
    assert seen[0]["headers"]["x-goog-api-key"] == KEY and KEY not in seen[0]["url"]
    cfg = seen[0]["body"]["generationConfig"]
    assert cfg["responseMimeType"] == "application/json" and cfg["responseSchema"] == {"type": "object"}
    assert "tools" not in seen[0]["body"]


def test_gemini_search_reads_grounding():
    resp = {
        "candidates": [
            {
                "content": {"parts": [{"text": "가상 노래자랑의 지금 진행자는 가상사회자입니다."}]},
                "groundingMetadata": {
                    "webSearchQueries": ["가상 노래자랑 진행자"],
                    "groundingChunks": [{"web": {"uri": "https://example.invalid/a", "title": "가상신문"}}],
                    "groundingSupports": [
                        {"segment": {"text": "지금 진행자는 가상사회자입니다."}, "groundingChunkIndices": [0]}
                    ],
                },
            }
        ]
    }
    g, seen = gemini([resp])
    r = g.search("가상 노래자랑 진행자")
    assert seen[0]["body"]["tools"] == [{"google_search": {}}]
    assert seen[0]["url"].endswith("/가상-검색:generateContent")
    assert r.queries == ["가상 노래자랑 진행자"]
    assert [s.title for s in r.evidence_for("가상사회자")] == ["가상신문"]
    assert r.evidence_for("지어낸이름") == []


def test_make_llm_is_fake_in_test_profile(monkeypatch):
    from app.data.enrich import llm as llm_mod

    monkeypatch.setattr(llm_mod.settings, "profile", "test")
    assert isinstance(make_llm(), FakeLLM)


# ── 판단기 ──


def test_ask_task_saves_and_does_not_ask_again(collect):
    llm = FakeLLM(answers={"가상": '{"x": 1, "confidence": 0.9}'})
    judge = Judge(llm, collect)
    a = judge.ask_task("가상작업", {"q": 1}, "가상 질문", {}, lambda o: o)
    b = judge.ask_task("가상작업", {"q": 1}, "가상 질문", {}, lambda o: o)
    assert a == b == {"x": 1, "confidence": 0.9}
    assert llm.calls == 1
    assert collect.scalars(select(LlmJudgment)).one().model == "fake"


def test_ask_task_rejected_answer_is_not_saved(collect):
    llm = FakeLLM(default="JSON 아님")
    judge = Judge(llm, collect)
    assert judge.ask_task("가상작업", {"q": 2}, "가상", {}, lambda o: o) is None
    assert collect.scalars(select(LlmJudgment)).all() == []


def search_validate(obj, result):
    """테스트용: 근거 문장에 있는 이름만 남김."""
    keep = [p for p in obj.get("people", []) if result.evidence_for(p["name"])]
    return {"status": "확인" if keep else "모름", "people": keep, "confidence": 1.0}


def fake_search_llm():
    sr = SearchResult(
        text="가상 노래자랑 지금 진행자는 가상사회자.",
        sources=[Source("https://example.invalid/a", "가상신문")],
        supports=[("지금 진행자는 가상사회자", [0])],
        queries=["가상 노래자랑 진행자"],
    )
    # 정리 단계에서 근거 없는 '지어낸이름' 을 끼워 넣어도 버려지는지
    structured = (
        '{"people": [{"name": "가상사회자", "role": "host"}, {"name": "지어낸이름", "role": "host"}]}'
    )
    return FakeLLM(answers={"정리": structured}, searches={"가상 노래자랑": sr})


def test_search_task_keeps_only_names_with_evidence(collect):
    llm = fake_search_llm()
    judge = Judge(llm, collect, daily_search_limit=10)
    r = judge.search_task(
        "가상검색",
        {"t": "가상 노래자랑"},
        "가상 노래자랑 진행자?",
        lambda res: f"정리: {res.text}",
        {},
        search_validate,
    )
    assert [p["name"] for p in r["people"]] == ["가상사회자"]
    assert r["queries"] == ["가상 노래자랑 진행자"]
    assert (llm.search_calls, judge.searches_today()) == (1, 1)
    # 다시 물어도 검색 안 함
    judge.search_task(
        "가상검색", {"t": "가상 노래자랑"}, "가상 노래자랑 진행자?", lambda res: "정리", {}, search_validate
    )
    assert llm.search_calls == 1


def test_search_budget_stops(collect):
    llm = fake_search_llm()
    judge = Judge(llm, collect, daily_search_limit=1)
    judge.search_task("가상검색", {"t": 1}, "가상 노래자랑 1", lambda res: "정리", {}, search_validate)
    with pytest.raises(SearchBudgetExceeded):
        judge.search_task("가상검색", {"t": 2}, "가상 노래자랑 2", lambda res: "정리", {}, search_validate)
    assert llm.search_calls == 1


# ── 작업별 검사 ──


def test_validate_pick():
    ids = {11, 12}
    assert T.validate_pick({"choice_id": 11, "confidence": 0.9, "reason": "가상"}, ids)["choice_id"] == 11
    assert T.validate_pick({"choice_id": 11, "confidence": 0.5, "reason": "가상"}, ids)["status"] == "모름"
    assert T.validate_pick({"choice_id": 0, "confidence": 0.9, "reason": "가상"}, ids)["status"] == "모름"
    assert (
        T.validate_pick({"choice_id": 99, "confidence": 0.9, "reason": "가상"}, ids) is None
    )  # 후보에 없는 id
    assert T.validate_pick({"choice_id": 11, "confidence": 3, "reason": "가상"}, ids) is None


def test_validate_genre_and_keywords():
    r = T.validate_genre(
        {
            "items": [
                {"id": 1, "genre": "다큐", "keywords": ["여행", "시골", "노년"]},
                {"id": 2, "genre": "가상장르", "keywords": ["하나"]},
            ]
        },
        {1, 2},
    )["items"]
    assert r["1"] == {"genre": "다큐", "keywords": ["여행", "시골", "노년"]}
    assert r["2"] == {"genre": "모름", "keywords": []}  # 표준 장르 밖·키워드 3개 미만


def test_validate_label_and_name():
    assert T.validate_label({"items": [{"id": 1, "kind": "꾸밈"}, {"id": 2, "kind": "아무거나"}]}, {1, 2})[
        "items"
    ] == {
        "1": "꾸밈",
        "2": "모름",
    }
    r = T.validate_name(
        {
            "items": [
                {"id": 1, "korean_name": "가상배", "confidence": 0.9},
                {"id": 2, "korean_name": "Gasang", "confidence": 0.9},
                {"id": 3, "korean_name": "가상순", "confidence": 0.4},
            ]
        },
        {1, 2, 3},
    )["items"]
    assert (r["1"]["korean_name"], r["2"]["korean_name"], r["3"]["korean_name"]) == ("가상배", "모름", "모름")


def test_run_batches_asks_once_per_batch(collect, monkeypatch):
    monkeypatch.setattr(T, "BATCH", 2)
    answer = (
        '{"items": [{"id": 1, "kind": "꾸밈"}, {"id": 2, "kind": "꾸밈"}, {"id": 3, "kind": "프로그램이름"}]}'
    )
    llm = FakeLLM(default=answer)
    items = [{"id": i, "꼬리표": f"가상{i}"} for i in (1, 2, 3)]
    res = T.run_batches(Judge(llm, collect), "label", items, T.label_prompt, T.LABEL_SCHEMA, T.validate_label)
    assert llm.calls == 2 and res == {"1": "꾸밈", "2": "꾸밈", "3": "프로그램이름"}


def test_wrong_shaped_answers_do_not_crash_and_are_not_saved(collect):
    # CodeRabbit #48 Major: keywords 가 숫자, id 가 목록이어도 오류로 멈추지 않고 '형식 틀림' 으로 처리
    ids = {1}
    bad1 = '{"items": [{"id": 1, "genre": "다큐", "keywords": 42}]}'
    bad2 = '{"items": [{"id": [1], "genre": "다큐", "keywords": ["가", "나", "다"]}]}'
    for bad in (bad1, bad2):
        judge = Judge(FakeLLM(default=bad), collect)
        assert judge.ask_task("가상", {"q": bad}, "가상", {}, lambda o: T.validate_genre(o, ids)) is None
    assert collect.scalars(select(LlmJudgment)).all() == []
    assert T.validate_genre(json.loads(bad1), ids) is None  # 검사 함수 자체도 숫자 keywords 는 버림


def test_search_validate_error_is_not_saved_but_search_is_kept(collect):
    # 정리 결과 검사에서 오류가 나도 멈추지 않고, 최종 결과는 저장 안 함(None). 검색 결과는 저장돼 있어 다시 검색하지 않음 (#49)
    llm = fake_search_llm()
    judge = Judge(llm, collect, daily_search_limit=5)

    def boom(obj, result):
        raise TypeError("엉뚱한 모양")

    assert (
        judge.search_task("가상검색", {"t": "x"}, "가상 노래자랑 진행자?", lambda res: "정리", {}, boom)
        is None
    )
    assert judge.searches_today() == 1
    again = judge.search_task(
        "가상검색", {"t": "x"}, "가상 노래자랑 진행자?", lambda res: "정리", {}, search_validate
    )
    assert [p["name"] for p in again["people"]] == ["가상사회자"]
    assert llm.search_calls == 1  # 두 번째는 정리만 다시


class FlakyStructure(FakeLLM):
    """정리(ask_json) 요청이 처음 한 번 실패하는 가짜."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fail_next = True

    def ask_json(self, prompt, schema=None):
        if self.fail_next:
            self.fail_next = False
            raise SourceError("가상 네트워크 오류")
        return super().ask_json(prompt, schema)


def test_structure_failure_does_not_search_again(collect):
    base = fake_search_llm()
    llm = FlakyStructure(answers=base.answers, searches=base.searches)
    judge = Judge(llm, collect, daily_search_limit=5)
    args = ("가상검색", {"t": "y"}, "가상 노래자랑 진행자?", lambda res: "정리", {}, search_validate)
    with pytest.raises(SourceError):
        judge.search_task(*args)
    assert collect.scalars(select(LlmJudgment).where(LlmJudgment.kind == "가상검색:search")).one()
    r = judge.search_task(*args)
    assert [p["name"] for p in r["people"]] == ["가상사회자"]
    assert llm.search_calls == 1 and judge.searches_today() == 1


class PartialBatch(FakeLLM):
    """첫 묻기에는 1번만 답하고, 빠진 항목만 다시 물으면 답하는 가짜."""

    def ask_json(self, prompt, schema=None):
        self.calls += 1
        if "가상2" in prompt and "가상1" in prompt:
            return '{"items": [{"id": 1, "kind": "꾸밈"}]}'
        return '{"items": [{"id": 2, "kind": "프로그램이름"}]}'


def test_missing_batch_items_are_asked_again(collect):
    items = [{"id": i, "꼬리표": f"가상{i}"} for i in (1, 2)]
    llm = PartialBatch()
    judge = Judge(llm, collect)
    assert T.pending_batch_items(judge, "label", items) == items
    res = T.run_batches(judge, "label", items, T.label_prompt, T.LABEL_SCHEMA, T.validate_label)
    assert res == {"1": "꾸밈", "2": "프로그램이름"} and llm.calls == 2
    assert T.pending_batch_items(judge, "label", items) == []
    T.run_batches(judge, "label", items, T.label_prompt, T.LABEL_SCHEMA, T.validate_label)
    assert llm.calls == 2  # 다시 실행해도 저장분만 읽음
