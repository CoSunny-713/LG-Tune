"""에이전트 구조 (D84) — 총괄 메인 → 추천 편성표 · ZONE 에이전트(편성표 생성 + 콘텐츠 생성) · 기타 연동/확장.
새 시스템이 아니라 있는 것(하루표 엔진·ZONE 편성·질문 갈래 D82·대화 기억)을 구조도대로 나눠 끼운 것.

샘플 12/1: 음악 11편(트로트 대잔치 13:00 KBS1 …) · 여행 4편(고향 한 바퀴·한국 기행) · 요리 4편(시골 밥상·요리 한 상·요리 비결).
s1 하루표 16:30~17:30 = 어르신 노래교실(트로트). 판정은 응답만 봄. LLM 은 가짜만 (네트워크 없음).
"""

import pytest
from fastapi.testclient import TestClient

import app.api.commands as commands_api
from app.api.schedules import get_session, open_session
from app.engine import config
from app.engine.agents import zone_content as zone_agent
from app.engine.voice_parse import parse
from app.main import app

DAY = "2026-12-01"
BASE = "/api/schedules/s1"
SONG = "KBS1-20261201-1630"
TRAVEL = {"고향 한 바퀴", "한국 기행"}
COOK = {"시골 밥상", "시골 밥상 (재)", "요리 한 상", "요리 비결"}


@pytest.fixture
def client(tmp_path):
    def s():
        yield from open_session(tmp_path / "za.db")

    app.dependency_overrides[get_session] = s
    yield TestClient(app)
    app.dependency_overrides.pop(get_session, None)


def say(client, text, at="16:40", **kw):
    r = client.post("/api/commands", json={"senior_id": "s1", "text": text, "at": f"{DAY}T{at}:00", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def card(client, ref, at="09:00", **params):
    r = client.get(f"{BASE}/zones/my/{ref}/agent", params={"at": f"{DAY}T{at}:00", **params})
    assert r.status_code == 200, r.text
    j = r.json()
    return {**j, **j["content"], "agent_name": j["name"]}  # 콘텐츠 생성 칸을 펼쳐서 봄


def saved(client, **params):
    return client.get(f"{BASE}/saved", params=params).json()["items"]


class StubLLM:
    def __init__(self, raw):
        self.raw, self.calls, self.system = raw, 0, ""

    async def reply(self, system, messages):
        self.calls += 1
        self.system = system
        return self.raw


@pytest.fixture
def llm(monkeypatch):
    def use(raw):
        stub = StubLLM(raw)
        monkeypatch.setattr(commands_api, "_llm", lambda: stub)
        return stub

    return use


# ── 말 해석 ──


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("이거 찜해 줘", "save"),
        ("가요무대 찜해 줘", "save"),
        ("방금 알려 준 거 저장해 줘", "save"),
        ("이거 담아 줘", "save"),
        ("찜한 거 뭐 있어?", "question"),  # 목록을 묻는 말은 질문
        ("찜 취소", "undo"),
        ("이전 설정으로 되돌려 줘", "sound"),  # 기존 말은 그대로
        ("가요무대 틀어 줘", "play"),
    ],
)
def test_parse(text, kind):
    assert parse(text).kind == kind


# ── ZONE 도우미 카드 (취향 제안) ──


def test_card_picks_are_in_zone_and_personal(client):
    c = card(client, "cat:music")
    assert c["zone_name"] == "음악" and c["agent_name"] == "음악 ZONE 에이전트"
    assert 1 <= len(c["picks"]) <= config.ZONE_AGENT_PICKS
    titles = [p["title"] for p in c["picks"]]
    assert len({t.replace(" (재)", "") for t in titles}) == len(titles)  # 같은 방송 두 번 안 권함
    for p in c["picks"]:
        assert p["why"] and p["say"].endswith("틀어 줘") and p["save_say"].endswith("찜해 줘")
        assert p["end"] > f"{DAY}T09:00:00"  # 이미 끝난 방송은 안 권함


def test_card_differs_by_zone(client):
    travel, cook = card(client, "cat:travel"), card(client, "cat:cooking")
    assert {p["title"] for p in travel["picks"]} <= TRAVEL
    assert {p["title"] for p in cook["picks"]} <= COOK
    assert travel["agent_name"] != cook["agent_name"]
    assert cook["cannot"] == "레시피·재료"  # 아직 못 알려 드리는 것도 ZONE 마다 다름


def test_card_questions_have_no_dead_end(client):
    """카드의 추천 질문은 눌렀을 때 전부 답이 나와야 함 (모른다로 끝나는 질문 없음)."""
    for ref in ("cat:music", "cat:travel", "cat:cooking"):
        c = card(client, ref)
        assert c["questions"]
        for q in c["questions"]:
            r = say(client, q, at="09:00", zone=ref, context="ask")
            assert r["answer"]["known"] is True, (ref, q, r["reply"])
            assert r["answer"]["via"] == "data"


def test_card_unknown_zone(client):
    assert client.get(f"{BASE}/zones/my/cat:nope/agent", params={"at": f"{DAY}T09:00:00"}).status_code == 404
    assert client.get(f"{BASE}/zones/my/zone:999/agent", params={"at": f"{DAY}T09:00:00"}).status_code == 404
    r = client.get("/api/schedules/nobody/zones/my/cat:music/agent", params={"at": f"{DAY}T09:00:00"})
    assert r.status_code == 404


def test_card_works_for_custom_zone(client):
    z = client.post(
        f"{BASE}/zones", json={"name": "송미란 ZONE", "cast": ["송미란"]}, params={"at": f"{DAY}T09:00:00"}
    )
    assert z.status_code == 201, z.text
    c = card(client, f"zone:{z.json()['id']}")
    assert c["agent_name"] == "송미란 ZONE 에이전트" and c["picks"]


def test_focus_comes_from_own_logs(client):
    f = card(client, "cat:music")["focus"]
    assert f is not None and f["minutes"] > 0 and f["value"] in f["text"]
    assert f["kind"] in ("genre", "cast")


# ── ZONE 안에서 묻기 ──


def test_zone_question_lists_zone_programs(client, llm):
    stub = llm('{"known": true, "answer": "지어낸 답"}')
    r = say(client, "뭐 있어?", at="09:00", zone="cat:travel")
    a = r["answer"]
    assert r["kind"] == "question" and a["via"] == "data" and a["known"]
    assert a["related"] and {x["title"] for x in a["related"]} <= TRAVEL
    assert r["agent"] == "여행 ZONE 에이전트"
    assert any("여행 ZONE 에이전트" in s for s in r["steps"])
    assert "필수규칙:통과" in r["steps"]  # ZONE 갈래도 필수 규칙을 지남
    assert stub.calls == 0  # 편성표로 답이 나오면 LLM 안 부름


def test_without_zone_is_general_agent(client):
    r = say(client, "이거 언제 끝나?")
    assert r["agent"] == "총괄" and r["answer"]["via"] == "data"


def test_zone_keeps_general_questions(client):
    """ZONE 화면에서도 지금 방송 질문은 그대로 답함."""
    r = say(client, "이거 언제 끝나?", zone="cat:music")
    assert r["answer"]["known"] and "5시 반" in r["reply"]


def test_deep_question_is_honest_and_skips_llm(client, llm):
    """가사 같은 방송 내용은 데이터가 없음 → 지어내지 않고, LLM 에도 안 보냄 (요리 ZONE 의 일반 요리법만 예외, D86)."""
    stub = llm('{"known": true, "answer": "된장 두 숟갈 넣으세요"}')
    r = say(client, "가사 알려 줘", at="12:10", zone="cat:music")
    assert r["answer"]["known"] is False and r["answer"]["via"] == "none"
    assert "가사" in r["reply"] and "찜" in r["reply"]
    assert stub.calls == 0


def test_llm_gets_zone_lines_only_when_data_fails(client, llm):
    stub = llm('{"known": true, "answer": "오늘은 트로트 방송이 많아요."}')
    r = say(client, "오늘 분위기 어때?", at="09:00", zone="cat:music", context="ask")
    assert stub.calls == 1 and r["answer"]["via"] == "llm"
    assert "음악 ZONE" in stub.system and "트로트" in stub.system
    assert "답:LLM(답함)" in r["steps"]


def test_bad_zone_ref_on_command(client):
    r = client.post(
        "/api/commands",
        json={"senior_id": "s1", "text": "뭐 있어?", "at": f"{DAY}T09:00:00", "zone": "cat:nope"},
    )
    assert r.status_code == 404


def test_cast_question(client):
    r = say(client, "송미란 언제 나와?", at="09:00", zone="cat:music")
    assert r["answer"]["known"] and "송미란" in r["reply"]
    assert r["answer"]["sources"] == ["편성표 출연자 정보"]


# ── 찜 (관련 정보 저장) ──


def test_save_current_program(client):
    before = client.get(f"{BASE}", params={"at": f"{DAY}T16:40:00"}).json()["items"]
    r = say(client, "이거 찜해 줘", zone="cat:music")
    assert r["kind"] == "save" and len(r["memo_ids"]) == 1 and "어르신 노래교실" in r["reply"]
    assert "갈래:기억→음악 ZONE" in r["steps"]
    items = saved(client)
    assert len(items) == 1
    s = items[0]
    assert (s["what"], s["zone"], s["title"], s["program_id"]) == (
        "program",
        "cat:music",
        "어르신 노래교실",
        SONG,
    )
    again = say(client, "이거 찜해 줘", zone="cat:music")
    assert "이미" in again["reply"] and len(saved(client)) == 1  # 두 번 안 쌓임
    after = client.get(f"{BASE}", params={"at": f"{DAY}T16:40:00"}).json()["items"]
    assert before == after  # 찜은 하루표를 안 바꿈


def test_save_without_zone_files_into_matching_zone(client):
    say(client, "이거 찜해 줘")  # 총괄에게 말해도 맞는 ZONE 에 담김
    assert saved(client)[0]["zone"] == "cat:music"
    assert saved(client, zone="cat:music") and not saved(client, zone="cat:travel")


def test_save_by_title_and_undo(client):
    r = say(client, "시골 밥상 찜해 줘", at="09:00", zone="cat:cooking")
    assert r["kind"] == "save" and saved(client)[0]["title"].startswith("시골 밥상")
    assert "취소" in say(client, "방금 거 취소", at="09:01")["reply"]
    assert saved(client) == []


def test_save_unknown_title(client):
    r = say(client, "없는방송이름 찜해 줘", at="09:00", zone="cat:cooking")
    assert r["memo_ids"] == [] and saved(client) == []


def test_save_last_answer(client):
    q = say(client, "뭐 있어?", at="09:00", zone="cat:travel")
    r = say(client, "방금 알려 준 거 저장해 줘", at="09:01", zone="cat:travel")
    s = saved(client)[0]
    assert r["kind"] == "save" and s["what"] == "info" and s["zone"] == "cat:travel"
    assert s["text"] == q["reply"] and s["question"] == "뭐 있어?"


def test_save_last_answer_refuses_unknown(client):
    """'확인할 수 없어요' 같은 답은 정보가 아니라 저장 안 함."""
    say(client, "레시피 알려 줘", at="12:10", zone="cat:cooking")
    r = say(client, "방금 알려 준 거 저장해 줘", at="12:11", zone="cat:cooking")
    assert r["memo_ids"] == [] and saved(client) == []


def test_save_needs_confirm_when_unsure(client):
    r = say(client, "이거 찜해 줘", confidence=0.3)
    assert r["needs_confirm"] and saved(client) == []
    assert say(client, "이거 찜해 줘", confidence=0.3, confirm=True)["memo_ids"]


def test_saved_question_and_pick_order(client):
    assert "없어요" in say(client, "찜한 거 뭐 있어?", at="09:00", zone="cat:music")["reply"]
    assert card(client, "cat:music")["picks"][0]["title"] != "트로트 쇼 (재)"
    say(client, "트로트 쇼 찜해 줘", at="09:00", zone="cat:music")
    r = say(client, "찜한 거 뭐 있어?", at="09:01", zone="cat:music")
    assert r["answer"]["known"] and "트로트 쇼" in r["reply"] and r["answer"]["sources"] == ["찜 목록"]
    c = card(client, "cat:music", at="09:02")
    assert c["picks"][0]["title"] == "트로트 쇼 (재)" and c["picks"][0]["saved"] is True  # 찜한 방송 먼저
    assert "찜" in c["picks"][0]["why"]
    assert [s["title"] for s in c["saved"]] == ["트로트 쇼 (재)"]
    assert card(client, "cat:travel")["saved"] == []  # 다른 ZONE 엔 안 보임


def test_zone_keeps_meal_time(client):
    """ZONE 도우미도 하루표와 같은 규칙: 식사 시간(12:00~13:00)에 하는 방송은 안 권함."""
    for p in card(client, "cat:cooking")["picks"]:
        assert not ("12:00" <= p["start"][11:16] < "13:00"), p


def test_save_button_and_delete(client):
    body = {"program_id": SONG, "at": f"{DAY}T16:40:00"}
    r = client.post(f"{BASE}/saved", json=body)
    assert r.status_code == 201 and r.json()["zone"] == "cat:music"
    assert client.post(f"{BASE}/saved", json=body).json()["id"] == r.json()["id"]
    assert client.post(f"{BASE}/saved", json={**body, "program_id": "nope"}).status_code == 404
    assert client.get(f"{BASE}/memos").status_code == 200  # 가족 화면 기억 목록도 그대로 열림
    night = client.post(f"{BASE}/memos/consolidate", params={"day": "2027-06-01"})  # 반년 뒤 밤 정리
    assert night.status_code == 200 and len(saved(client)) == 1  # 찜은 만료로 안 지워짐
    assert client.delete(f"{BASE}/saved/{r.json()['id']}").status_code == 204
    assert saved(client) == []
    assert client.delete(f"{BASE}/saved/{r.json()['id']}").status_code == 404


# ── ZONE 추천 (A ZONE 을 즐겨 보는 집은 B ZONE 도) ──


def test_co_watch_counts():
    favs = {
        "me": {"cat:music"},
        "a": {"cat:music", "cat:travel"},
        "b": {"cat:music", "cat:travel"},
        "c": {"cat:music", "cat:cooking"},
        "d": {"cat:travel", "cat:cooking"},  # 음악을 안 보는 집은 안 셈
    }
    n, counts = zone_agent.co_watch(favs, "cat:music", "me")
    assert n == 3 and counts == {"cat:travel": 2, "cat:cooking": 1}


def test_neighbors_real_data_is_not_enough(client):
    """샘플은 3집뿐 → 추천을 만들지 않고 모자란다고 말함 (적은 집으로 %를 말하지 않음)."""
    n = card(client, "cat:music")["next_zones"]
    assert n["status"] == "not_enough" and n["items"] == [] and n["virtual"] is False
    assert n["households"] < n["min_households"] == config.ZONE_NEIGHBOR_MIN_HOUSEHOLDS


def test_neighbors_demo_is_marked_virtual(client):
    n = card(client, "cat:music", demo="true")["next_zones"]
    assert n["status"] == "ok" and n["virtual"] is True and "가상" in n["note"]
    assert n["households"] >= n["min_households"] and n["items"]
    for x in n["items"]:
        assert x["ref"] != "cat:music" and 0 < x["share"] <= 1 and x["households"] <= n["households"]
        assert "가상" in x["text"]
    assert n == card(client, "cat:music", demo="true")["next_zones"]  # 볼 때마다 같음


# ── 구조도 그대로: 총괄 메인 → 추천 편성표 · ZONE(편성표 생성 + 콘텐츠 생성) · 기타 연동/확장 ──


def test_overview_matches_structure_diagram(client):
    r = client.get(f"{BASE}/agents", params={"at": f"{DAY}T09:00:00"})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["main"]["name"] == "총괄 메인 에이전트" and o["main"]["voice_path"] == "/api/commands"
    rec = o["recommend"]
    assert rec["name"] == "추천 편성표 에이전트" and rec["schedule_path"] == BASE and rec["uses_llm"] is False
    shown = config.ZONE_DEMO_ONLY or [c["key"] for c in config.CATEGORY_ZONES]
    assert sorted(z["ref"] for z in o["zones"]) == sorted(f"cat:{k}" for k in shown)
    for z in o["zones"]:
        label = f"{z['zone_name']} ZONE"
        assert z["name"] == f"{label} 에이전트"
        assert z["schedule"]["name"] == f"{label} 편성표 생성 에이전트" and z["schedule"]["uses_llm"] is False
        assert z["content"]["name"] == f"{label} 콘텐츠 생성 에이전트"
        sched = client.get(z["schedule"]["schedule_path"], params={"at": f"{DAY}T09:00:00"})
        assert sched.status_code == 200 and len(sched.json()["items"]) == z["schedule"]["item_count"]
        assert client.get(z["content"]["card_path"], params={"at": f"{DAY}T09:00:00"}).status_code == 200
    ext = {e["key"]: e for e in o["extensions"]}
    assert set(ext) == {"easy_tv", "voice_access", "tv_convenience"}
    assert ext["easy_tv"]["status"] == "planned"  # 안 만든 건 안 만들었다고 적음
    assert ext["voice_access"]["status"] == "ready" and "/api/commands" in ext["voice_access"]["paths"]


def test_card_has_schedule_and_content_agents(client):
    c = card(client, "cat:music")
    op = c["schedule"]
    assert op["status"] == "ok" and op["item_count"] >= 1 and op["first_start"] >= f"{DAY}T09:00:00"
    assert c["content"]["name"] == "음악 ZONE 콘텐츠 생성 에이전트"
    assert set(c["content"]) >= {"picks", "questions", "saved", "next_zones", "cannot"}


def test_hidden_zone_leaves_overview(client):
    assert client.patch(f"{BASE}/zones/my/cat:sports", json={"hidden": True}).status_code == 200
    refs = [z["ref"] for z in client.get(f"{BASE}/agents", params={"at": f"{DAY}T09:00:00"}).json()["zones"]]
    assert "cat:sports" not in refs and "cat:music" in refs


def test_new_zone_is_one_config_line(client, monkeypatch):
    """새 ZONE = config 한 줄. 편성표 생성·콘텐츠 생성 에이전트가 같은 구조로 따라 붙음 (코드 추가 없음)."""
    trot = {"key": "trot", "name": "트로트", "genres": ("트로트",), "keywords": ()}
    monkeypatch.setattr(config, "CATEGORY_ZONES", (*config.CATEGORY_ZONES, trot))
    monkeypatch.setattr(config, "ZONE_DEMO_ONLY", None)  # 시연용 4개 제한을 풀면 새 줄이 바로 보임
    z = next(
        z
        for z in client.get(f"{BASE}/agents", params={"at": f"{DAY}T09:00:00"}).json()["zones"]
        if z["ref"] == "cat:trot"
    )
    assert z["schedule"]["name"] == "트로트 ZONE 편성표 생성 에이전트" and z["schedule"]["item_count"] >= 1
    c = card(client, "cat:trot")
    assert c["agent_name"] == "트로트 ZONE 에이전트" and c["picks"] and c["cannot"] == "방송 내용"
    r = say(client, "뭐 있어?", at="09:00", zone="cat:trot")
    assert r["agent"] == "트로트 ZONE 에이전트" and r["answer"]["known"]


# ── 총괄이 말을 ZONE 으로 나눠 보냄 ──


def test_total_routes_by_zone_name_in_speech(client):
    r = say(client, "여행 방송 뭐 있어?", at="09:00")  # 화면이 zone 을 안 알려 줘도
    assert (r["agent"], r["agent_layer"], r["routed_zone"]) == (
        "여행 ZONE 에이전트",
        "zone_content",
        "cat:travel",
    )
    assert "갈래:질문→여행 ZONE" in r["steps"] and "필수규칙:통과" in r["steps"]
    assert {x["title"] for x in r["answer"]["related"]} <= TRAVEL


def test_total_keeps_non_zone_speech(client):
    r = say(client, "이거 언제 끝나?")
    assert (r["agent"], r["agent_layer"], r["routed_zone"]) == ("총괄", "main", None)


# ── 실제로 일한 층만 찍음 ──


def test_layers_only_main_when_nothing_replanned(client):
    r = say(client, "소리 좀 키워 줘", zone="cat:music")
    assert r["agent_layers"] == ["main"] and r["schedule"] is None and r["zone_schedule"] is None


def test_replan_marks_recommend_agent(client):
    r = say(client, "다른 거 틀어 줘")  # ZONE 화면이 아님 → 하루표만 다시 짬
    assert r["kind"] == "skip_today" and r["schedule"] is not None
    assert (r["agent"], r["agent_layer"], r["agent_layers"]) == (
        "추천 편성표 에이전트",
        "recommend",
        ["main", "recommend"],
    )
    assert r["zone_schedule"] is None and r["routed_zone"] is None


def test_replan_in_zone_marks_zone_schedule_agent(client):
    at = f"{DAY}T16:40:00"
    before = client.get(f"{BASE}/zones/my/cat:music/schedule", params={"at": at}).json()["items"]
    assert SONG in [x["program_id"] for x in before]
    r = say(client, "다른 거 틀어 줘", zone="cat:music")  # 지금 방송(어르신 노래교실)을 오늘만 뺌
    assert r["agent_layers"] == ["main", "recommend", "zone_schedule"]
    assert (r["agent"], r["agent_layer"]) == ("음악 ZONE 편성표 생성 에이전트", "zone_schedule")
    ids = [x["program_id"] for x in r["zone_schedule"]["items"]]
    assert SONG not in ids  # 같은 규칙이 ZONE 편성에도 적용됨
    assert (
        r["zone_schedule"]["items"]
        == client.get(f"{BASE}/zones/my/cat:music/schedule", params={"at": at}).json()["items"]
    )


def test_confirm_question_marks_no_layer(client):
    r = say(client, "트로트 이제 안 볼래", zone="cat:music")  # 확인 질문만 — 아직 아무것도 안 바뀜
    assert r["needs_confirm"] and r["agent_layers"] == ["main"] and r["zone_schedule"] is None


# ── ZONE 화면의 '비슷한 거 더 보여 줘' ──


@pytest.mark.parametrize(
    "text", ["비슷한 거 더 보여줘", "비슷한 거 더 보여 줘", "이런 거 더 없어?", "더 추천해 줘"]
)
def test_more_like_this_goes_to_zone_picks(client, text):
    r = say(client, text, zone="cat:music")  # 16:40, 어르신 노래교실 보는 중
    a = r["answer"]
    assert r["kind"] == "question" and r["switch"] is None  # 채널을 돌리지 않음
    assert (r["agent"], r["agent_layer"]) == ("음악 ZONE 에이전트", "zone_content")
    assert a["known"] and a["via"] == "data" and a["related"]
    assert SONG not in [x["program_id"] for x in a["related"]]  # 지금 보는 방송은 빼고


def test_more_without_zone_is_unchanged(client):
    assert say(client, "비슷한 거 더 보여줘")["kind"] == "play"  # ZONE 화면 밖에선 기존 해석 그대로
