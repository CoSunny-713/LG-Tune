"""음성 처리 실행 그래프 (D79) — POST /api/commands 의 본체. 설계: 설계/음성_전환_설계.md 4절

AI 하나가 말 이해부터 답까지 통째로 하지 않고, 하는 일을 노드로 나눠 정해진 길(엣지)로만 지나간다.

| 요소 | 여기서 |
| 노드 | NODES — 듣기 · 이해(규칙) · 이해(LLM) · 대답 확인 · 갈래 · 필수규칙 · 실행 · 답(LLM) · 승인 대기 · 답하기 |
| 엣지 | EDGES — 다음 노드를 정하는 함수. 조건 분기 4곳 (LLM 필요? / 필수규칙 통과? / 사람 확인 필요? / 답에 LLM 필요?) |
| 갈래 | 전환 · 대답 · 규칙 · 기억(+ 찜, D84) · 질문(= AI 시청 도우미, D82) · 소리(D82) · 잡담 |
| 누가 | 이 그래프 = 총괄 메인 에이전트 (D84, engine/agents). '갈래' 노드가 질문·찜을 해당 ZONE 의 콘텐츠 생성 에이전트로 보냄 (새 노드 없음) |
| 상태 | State — 노드마다 넘겨받아 채움 (말·해석·대화 줄·결과·지나간 길 steps) |
| 사람 승인 | '승인 대기' 노드에서 멈추고 확인 질문을 돌려줌 → 어르신이 '네'(confirm=true)로 같은 말을 보내면 이어서 실행.
|            | 하루표를 크게 바꾸는 기억 제안은 이 그래프 밖의 2차 승인 (밤 정리 → 가족 승인 API, D74) |

비용: 뻔한 말은 규칙 노드에서 끝 (네트워크 0). 이해(LLM) 노드는 규칙이 '잡담'으로 본 말에만 가고, 분류만 함 (기억 생성 X).
답(LLM) 노드는 질문 갈래에서 편성표·기억으로 답이 안 나왔고 도우미가 켜져 있을 때만 (D82). 편성표 정보만 주고, 모르면 모른다고 답함.
필수규칙 노드는 모든 길이 반드시 지남 → LLM 이 무엇을 뽑든 잘 시간·식사·약·인식 신뢰도 확인을 건너뛸 수 없음.

LangGraph 안 씀: 노드 9개·반복 없음·상태는 요청 1번 안에서 끝(대화 상태는 DB 의 conversation_turns 가 이미 가짐).
라이브러리를 넣으면 의존성·체크포인터 설정이 늘고 얻는 게 없음. 반복·병렬·여러 요청에 걸친 중단이 필요해지면 그때 옮김
(NODES·EDGES 표가 LangGraph StateGraph 의 add_node·add_conditional_edges 와 1:1 이라 옮기기 쉬움).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from ..contracts.rest import CommandRequest, CommandResponse
from ..models.db import ConversationTurn, Senior
from . import assistant, config, switch_state
from .agents import main_agent, zone_schedule, zone_special
from .agents.registry import resolve
from .service import SeniorNotFound, load_inputs, plan_day_of, saved_items_response
from .voice_command import ACTIONS, BRANCH, HANDLERS, VIA, _Out
from .voice_parse import Intent, llm_classify, mask, parse, parse_answer
from .voice_switch import find_target, guard

END = "끝"


@dataclass
class State:
    session: Session
    senior: Senior
    req: CommandRequest
    llm: Any = None
    text: str = ""  # 가린 문장 (건강 단어·번호)
    masked: bool = False
    intent: Intent | None = None
    turn: ConversationTurn | None = None
    zone_schedule: Any = None  # (ZONE, 다시 짠 ZONE 편성표) — ZONE 화면에서 규칙이 바뀌었을 때만
    zone: Any = None  # 총괄이 이 말을 보낸 ZONE (agents.registry.Agent). 없으면 총괄이 직접
    blocked: str = ""  # 필수규칙이 멈춘 이유 → 승인 대기 질문
    out: _Out | None = None
    steps: list[str] = field(default_factory=list)


# ── 노드 (하는 일) ──


def listen(st: State) -> None:
    st.text, st.masked = mask(st.req.text.strip())


def understand_rule(st: State) -> None:
    st.intent = parse(st.req.text, st.req.context)


def understand_llm(st: State) -> None:
    st.intent = llm_classify(st.req.text, st.llm, _timeout()) or st.intent


def answer_check(st: State) -> None:
    ans = parse_answer(st.req.text)
    if ans and _is_answer(st.intent):
        st.intent = Intent("answer", slots={"answer": ans})
        st.steps[-1] = "대답 확인:대답"
    else:
        st.steps[-1] = "대답 확인:새 명령"


def branch(st: State) -> None:
    st.intent = main_agent.in_zone(
        st.intent, st.req.zone, st.req.text
    )  # ZONE 화면의 '비슷한 거 더' → 질문 갈래
    st.steps[-1] = f"갈래:{BRANCH[st.intent.kind]}"
    # 총괄이 어느 ZONE 일인지 나눔 (D84). ZONE 으로 간 말도 아래 필수규칙을 똑같이 지남
    st.zone = main_agent.route(st.session, st.senior.id, st.req.zone, st.intent.kind, st.req.text)
    if st.zone is not None:
        st.intent.slots["zone_agent"] = st.zone
        st.steps[-1] += f"→{st.zone.zone_label}"
    st.turn = ConversationTurn(
        senior_id=st.senior.id,
        role="user",
        text=st.text,
        masked=st.masked,
        kind=st.intent.kind,
        confidence=st.req.confidence,
        at=st.req.at,
    )
    st.session.add(st.turn)
    st.session.flush()


def must_rules(st: State) -> None:
    """고정 단계. ① 인식 신뢰도 낮으면 되묻기 ② 채널을 바꾸는 말이면 잘 시간·식사·약·'그만 볼래' 확인
    (하루표 칸으로 가는 전환은 하루표가 이미 지킨 것이라 통과)."""
    req, it = st.req, st.intent
    if it.kind in ACTIONS and req.confidence < config.VOICE_CONFIRM_BELOW and not req.confirm:
        st.blocked, st.steps[-1] = f'"{st.text}" 이렇게 말씀하셨어요?', "필수규칙:되묻기"
        return
    label = "통과"
    if it.kind in ("change_channel", "play"):
        target = None
        if it.kind == "play":
            target = find_target(st.session, st.senior, req.at, it.query, it.genre)
            it.slots["target"] = target
        if target is not None and target.item is not None:
            label = "하루표 칸"
        elif target is not None and target.switch is None:
            label = "이따 방송"
        else:
            why = guard(st.session, st.senior, req.at)
            if why and not req.confirm:
                st.blocked, st.steps[-1] = f"지금은 {why}. 그래도 틀까요?", f"필수규칙:막힘({why})"
                return
            label = "확인 후 통과" if why else "통과"
    st.steps[-1] = f"필수규칙:{label}"


def act(st: State) -> None:
    it = st.intent
    st.out = HANDLERS[it.kind](st.session, st.senior, st.req, it, st.turn)
    tail = f"({VIA[st.out.answer.via]})" if st.out.answer else ""
    if st.out.schedule is not None and st.req.zone and not st.out.needs_confirm:
        # ZONE 화면에서 규칙이 바뀌어 하루표를 다시 짰으면 그 ZONE 편성표도 같은 규칙으로 다시 냄 (D84)
        zone = resolve(st.session, st.senior.id, st.req.zone)
        if zone is not None:
            i = load_inputs(st.session, st.senior.id, plan_day_of(st.senior, st.req.at))
            st.zone_schedule = (zone, zone_schedule.schedule(st.session, i, zone, st.req.at))
    who = f"·{st.out.agent}" if st.out.agent else ""  # ZONE 에이전트가 답했으면 이름 (D84)
    st.steps[-1] = "실행:확인 질문" if st.out.needs_confirm else f"실행:{it.kind}{tail}{who}"


def answer_llm(st: State) -> None:
    """질문 갈래만: 편성표·기억으로 못 답한 질문을 LLM 에 한 번 (편성표 정보만 주고). 실패·모르면 '확인할 수 없어요' 그대로."""
    ans = assistant.llm_answer(st.session, st.senior, st.out.found, st.req.at, st.llm, _timeout())
    st.out.answer, st.out.reply = ans, ans.text
    st.steps[-1] = f"답:LLM({'답함' if ans.known else '모름'})"


def wait_approval(st: State) -> None:
    """사람 승인 지점: 여기서 멈추고 질문만 돌려줌. 아무것도 안 바뀜. '네'(confirm=true) 로 같은 말 → 처음부터 다시 지나며 통과."""
    if st.out is None:
        st.out = _Out(st.blocked, needs_confirm=True)


def reply(st: State) -> None:
    out, turn = st.out, st.turn
    if out.effect and not out.needs_confirm:
        turn.effect_type, turn.effect_id = out.effect
    st.session.add(
        ConversationTurn(
            senior_id=st.senior.id, role="assistant", text=out.reply, kind=st.intent.kind, at=st.req.at
        )
    )
    st.session.commit()


NODES: dict[str, tuple[str, Callable[[State], None]]] = {  # 이름 → (steps 표시, 할 일)
    "listen": ("듣기", listen),
    "understand_rule": ("이해:규칙", understand_rule),
    "understand_llm": ("이해:LLM", understand_llm),
    "answer_check": ("대답 확인", answer_check),
    "branch": ("갈래", branch),
    "must_rules": ("필수규칙", must_rules),
    "act": ("실행", act),
    "answer_llm": ("답:LLM", answer_llm),
    "wait_approval": ("승인 대기", wait_approval),
    "reply": ("답하기", reply),
}

# ── 엣지 (다음 노드) ──

EDGES: dict[str, Callable[[State], str]] = {
    "listen": lambda st: "understand_rule",
    "understand_rule": lambda st: (
        "understand_llm" if st.intent.kind == "chat" and st.llm is not None else "answer_check?"
    ),
    "understand_llm": lambda st: "answer_check?",
    "answer_check": lambda st: "branch",
    "branch": lambda st: "must_rules",
    "must_rules": lambda st: "wait_approval" if st.blocked else "act",
    "act": lambda st: (
        "wait_approval" if st.out.needs_confirm else ("answer_llm" if _needs_llm(st) else "reply")
    ),
    "answer_llm": lambda st: "reply",
    "wait_approval": lambda st: "reply",
    "reply": lambda st: END,
}


def _resolve(name: str, st: State) -> str:
    """'answer_check?' = 전환 물음에 대한 대답일 때만 들름."""
    if name == "answer_check?":
        return "answer_check" if st.req.answer_to else "branch"
    return name


def run(st: State, start: str = "listen") -> State:
    node = start
    for _ in range(len(NODES) + 2):  # 반복 없는 그래프 — 무한 루프 방지
        label, fn = NODES[node]
        st.steps.append(label)
        fn(st)
        node = _resolve(EDGES[node](st), st)
        if node == END:
            return st
    raise RuntimeError(f"그래프가 끝나지 않음: {st.steps}")


def handle(session: Session, req: CommandRequest, llm: Any = None) -> CommandResponse:
    senior = session.get(Senior, req.senior_id)
    if senior is None:
        raise SeniorNotFound(req.senior_id)
    st = run(State(session=session, senior=senior, req=req, llm=llm))
    out = st.out
    # 실제로 일한 층만 적음 (D84): 총괄은 항상(말을 듣고 나눔), 나머지는 그 층의 결과가 응답에 있을 때만
    layers = ["main"]
    to_recommend = out.zone_move is not None and out.zone_move.kind == "recommend"  # 추천으로 이동 (D86)
    layers += ["recommend"] if out.schedule is not None or to_recommend else []
    layers += ["zone_schedule"] if st.zone_schedule or (out.zone_move and not to_recommend) else []
    layers += ["zone_content"] if out.agent else []
    names = {
        "main": main_agent.GENERAL,
        "recommend": "추천 편성표 에이전트",
        "zone_schedule": (
            st.zone_schedule[0].schedule_name
            if st.zone_schedule
            else (out.zone_move.name.replace("에이전트", "편성표 생성 에이전트") if out.zone_move else "")
        ),
        "zone_content": out.agent,
    }
    fake = out.sample or bool(out.answer and out.answer.sample)
    if out.switch is not None and out.switch.action == "tune" and not out.needs_confirm:
        out.switch = _ticket(session, senior, req, out.switch, st.turn.id)
    return CommandResponse(
        kind=st.intent.kind,
        reply=out.reply,
        needs_confirm=out.needs_confirm,
        schedule=out.schedule,
        channel=out.channel,
        switch=out.switch,
        memo_ids=out.memo_ids,
        answer=out.answer,
        sample=fake,
        sample_note=zone_special.SAMPLE_NOTE if fake else None,
        sound=out.sound,
        agent=names[layers[-1]],
        agent_layer=layers[-1],
        agent_layers=layers,
        zone_move=out.zone_move,
        zone_schedule=st.zone_schedule[1] if st.zone_schedule else None,
        routed_zone=st.zone.ref if st.zone else None,
        turn_id=st.turn.id,
        request_id=req.request_id,
        steps=st.steps,
    )


def _ticket(session: Session, senior: Senior, req: CommandRequest, sw, turn_id: int):
    """말로 낸 전환에도 번호표 (D90). 하루표 칸이면 자동 전환과 같은 번호표 → 같은 칸을 두 번 안 바꿈."""
    day = plan_day_of(senior, req.at)
    item = next(
        (x for x in saved_items_response(session, senior.id, day).items if x.program_id == sw.program_id),
        None,
    )
    sid = switch_state.id_of(switch_state.PLAN, item) if item else f"say|{turn_id}"
    sw = switch_state.request(session, senior.id, sw, sid, req.at)
    session.commit()
    return sw


def graph_spec() -> dict:
    """시연·문서용: 노드·엣지 목록 (조건 분기는 글로)."""
    return {
        "nodes": [{"id": k, "label": v[0]} for k, v in NODES.items()],
        "edges": [
            ["listen", "understand_rule", ""],
            ["understand_rule", "understand_llm", "규칙이 잡담으로 봄 + LLM 있음"],
            ["understand_rule", "answer_check", "전환 물음 대답"],
            ["understand_rule", "branch", "그 외"],
            ["understand_llm", "answer_check", "전환 물음 대답"],
            ["understand_llm", "branch", "그 외"],
            ["answer_check", "branch", ""],
            ["branch", "must_rules", "모든 길"],
            ["must_rules", "wait_approval", "되묻기·막힘"],
            ["must_rules", "act", "통과"],
            ["act", "wait_approval", "확인 질문 (안 볼래·챙겨 줘)"],
            ["act", "answer_llm", "질문인데 편성표·기억에 답 없음 + 도우미 켜짐 + LLM 있음"],
            ["act", "reply", "실행됨"],
            ["answer_llm", "reply", "답했거나 모른다고 함"],
            ["wait_approval", "reply", "질문만 돌려줌"],
        ],
    }


def _needs_llm(st: State) -> bool:
    return st.llm is not None and st.out.found is not None and st.out.found.needs_llm


def _is_answer(it: Intent) -> bool:
    """대답 말('응'·'안 볼래'·'그래 틀어 줘')인지. '트로트 틀어 줘'·'9번' 같은 새 명령이면 그 명령으로."""
    if it.kind == "chat":
        return True
    if it.kind == "exclude":
        return it.this and not it.genre  # '이제·앞으로'가 있으면 parse_answer 가 이미 None
    return it.kind == "play" and not it.genre and len(it.query) <= 3


def _timeout() -> float:
    from ..settings import settings

    return settings.llm_timeout_s
