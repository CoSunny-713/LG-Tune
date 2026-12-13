"""음성 명령 API. 폰 리모컨(또는 그 백엔드)이 '눌러서 말하기' 녹음이나 글자를 보내면 뜻을 돌려준다.

POST /api/zones/{senior_id}/voice          글자로 (STT 를 다른 곳에서 했을 때 · 시험)
POST /api/zones/{senior_id}/voice/audio    녹음 그대로 (본문 = 소리 파일, Content-Type: audio/webm 등)

이 API 는 '무슨 뜻인지'만 답한다. 실제 동작은 화면이 버튼을 눌렀을 때와 같은 길로 한다 (말·버튼이 같은 결과).
"""

import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..api.schedules import get_session
from ..engine.service import SeniorNotFound
from ..llm import make_llm
from ..models.db import Channel
from ..settings import settings
from . import channels as chtable
from . import clef, flowtalk, service, smalltalk, stt, voice

router = APIRouter(tags=["zones"])
DB = Annotated[Session, Depends(get_session)]
Intent = Literal[
    "zone_on",
    "more_like",
    "other_mood",
    "exclude",
    "go_back",
    "help",
    "caption",
    "where",
    "recipe",
    "volume",
    "channel",
    "home",
    "screen_back",
    "next_program",
    "other_now",
    "zone_side",
    "save",
    "share",
    "zone_like",
    # 12/10 밤: 피그마 새 화면을 말로 여는 뜻 (flowtalk.py)
    "zone_make",
    "zone_list",
    "search",
    "singer_like",
]
# 뜻 → 폰 리모컨 버튼 (확인 화면 TVRemote.press 값). 버튼과 같은 길로 실행
PRESS = {
    ("volume", "up"): "volUp",
    ("volume", "down"): "volDown",
    ("channel", "up"): "chUp",
    ("channel", "down"): "chDown",
    ("home", None): "home",
    ("screen_back", None): "back",
}

# 뜻 → 확인 화면에서 갈 곳 (frontend/preview/zone-flow README 의 화면 id). None = 지금 화면 그대로
SCREEN = {
    "zone_on": "s03",
    "more_like": "s08",
    "other_mood": "s08",
    "go_back": "s03",
    "where": "s10",
    "recipe": "s11",
    "next_program": "s03",
    "other_now": "s03",
    "zone_side": "s03",
}


class VoiceAction(BaseModel):
    intent: Intent
    zone_ref: str | None = Field(default=None, description="zone_on 일 때 틀 ZONE (theme:trot | zone:3)")
    zone_name: str | None = None
    value: Literal["on", "off", "up", "down", "set"] | None = Field(
        default=None,
        description="caption 켜기·끄기(on|off), volume·channel 올리기·내리기(up|down), channel 번호로(set)",
    )
    number: int | None = Field(
        default=None,
        description="channel set 일 때 채널 번호 (app/zone/channels.py 시연 채널표, 확인 화면 tvChannel)",
    )
    topic: str | None = Field(
        default=None,
        description="where 의 ask = 화면 속 질문(누구·노래·동물·줄거리·언제·채널) → 들은 말 그대로 …/features/ask?q= 에 물음 (12/10)",
    )
    query: str | None = Field(
        default=None,
        description="zone_make 의 만들 말(없으면 화면이 물음) · search 의 찾을 말 · singer_like 의 가수 이름 (12/10 밤)",
    )
    press: str | None = Field(
        default=None,
        description="리모컨 버튼으로 되는 일이면 TVRemote.press 에 넣을 값 (volUp·volDown·chUp·chDown·home·back)",
    )
    count: int = Field(
        default=1, description="press 를 몇 번 누를지 (소리: 기본 2칸, 조금 1, 많이 5, 말한 숫자 최대 10)"
    )
    screen: str | None = Field(default=None, description="확인 화면에서 갈 화면 id (없으면 그대로)")
    api: str | None = Field(default=None, description="화면이 이어서 부를 우리 API (없으면 화면 안에서 처리)")
    group: str | None = Field(
        default=None,
        description="목적 5묶음 (틀기·바꾸기 · 이 방송 더 알기 · 내 편성 맞추기 · TV 조작 · 도움). 안내·온보딩용",
    )


class VoiceRequest(BaseModel):
    text: str = Field(description="들은 말 (STT 결과)")
    screen: str | None = Field(default=None, description="지금 화면 id (s03 등). '어떻게 하는 거야' 답에 씀")
    zone_ref: str | None = Field(
        default=None, description="지금 보고 있는 ZONE (있으면 '더 보여줘'가 그 ZONE 에 걸림)"
    )
    program: str | None = Field(default=None, description="지금 방송 제목 ('이 방송 빼줘' 답에 넣음)")
    pending: VoiceAction | None = Field(
        default=None, description="바로 앞 응답이 confirm 이었으면 그 actions[0] 을 그대로"
    )
    candidates: list[str] = Field(
        default_factory=list, description="화면이 아는 음성 문장 목록 (TVRemote.state().voice)"
    )
    date: str | None = None
    clock: str | None = Field(
        default=None,
        pattern=r"^\d{2}:\d{2}$",
        description='화면의 가상 시각 HH:MM (시연용 ?clock=). "지금 몇 시야" 답에 씀. 없으면 실제 한국 시각',
    )


class VoiceResponse(BaseModel):
    heard: str = Field(description="들은 말")
    status: Literal["do", "confirm", "guide", "retry", "cancel", "answer"] = Field(
        description="do 바로 실행 · confirm 되물음(say 를 들려주고 답을 pending 과 함께 다시 보냄) · "
        "guide 할 수 없는 말(예시 안내) · retry 못 들음 · cancel 되물음에 '아니' · "
        "answer 명령이 아닌 일반 질문에 대답(할 일 없음, say 만 읽음. smalltalk.py)"
    )
    actions: list[VoiceAction] = Field(description="할 일 (두 명령이면 2개, 말한 순서)")
    say: str = Field(description="어르신께 보여 주고 읽어 줄 한 줄 (TTS 에 그대로)")
    via: Literal["rule", "repair", "fuzzy", "llm", "answer", "none"] = Field(
        description="어떻게 알았나 (점검용)"
    )
    match: str | None = Field(default=None, description="candidates 중 같은 뜻인 문장 → TVRemote.say(match)")
    examples: list[str] = Field(default_factory=list, description="guide·retry 일 때 보여 줄 예시")
    stt_ms: int | None = None


def _zones(session: Session, senior_id: str) -> list[voice.ZoneName]:
    try:
        refs = service.my_refs(session, senior_id, everything=True)  # 숨긴 ZONE 도 말로 부르면 바로 (12/9)
    except SeniorNotFound:
        raise HTTPException(404, "없는 어르신이에요") from None
    return [voice.ZoneName(r.ref, r.name, tuple(t.key for t in r.parts)) for r in refs]


def _out(a: voice.Action, senior_id: str, zone_ref: str | None, day: str | None) -> VoiceAction:
    api = None
    if a.intent == "zone_on" and a.zone:
        api = f"GET /api/zones/{senior_id}/{a.zone.ref}"
    elif a.intent == "zone_like" and a.zone:  # 숨긴 ZONE 을 앞에 꺼내는 기존 길 (12/9)
        api = (
            f"DELETE /api/zones/{senior_id}/{a.zone.ref}"
            if a.value == "off"
            else f"POST /api/zones/{senior_id}/{a.zone.ref}/show"
        )
    elif a.intent in ("more_like", "other_mood") and zone_ref:
        direction = "deeper" if a.intent == "more_like" else "wider"
        api = f'POST /api/zones/{senior_id}/{zone_ref}/taste {{"direction": "{direction}"}}'
    return VoiceAction(
        intent=a.intent,
        zone_ref=a.zone.ref if a.zone else None,
        zone_name=a.zone.name if a.zone else None,
        value=a.value,
        press=PRESS.get((a.intent, a.value)),
        count=a.count,
        number=a.number,
        topic=a.topic if a.intent == "where" else None,
        screen=SCREEN.get(a.intent),
        api=api,
        group=voice.GROUP.get(a.intent),
    )


def _flow_action(hit: flowtalk.Hit, senior_id: str) -> VoiceAction:
    api = {
        "zone_make": "POST /api/zones/{viewer}/tv/make",
        "zone_list": f"GET /api/zones/{senior_id}",
        "search": "POST /api/zones/{viewer}/tv/search",
        "singer_like": f"PUT /api/zones/{senior_id}/features/prefs",
    }[hit.intent]
    return VoiceAction(
        intent=hit.intent, query=hit.query, value=hit.value, api=api, group=flowtalk.GROUP[hit.intent]
    )


def _same(a: voice.Action, b: voice.Action) -> bool:
    return (a.intent, a.zone.ref if a.zone else None, a.value, a.topic) == (
        b.intent,
        b.zone.ref if b.zone else None,
        b.value,
        b.topic,
    )


def _match(action: voice.Action, candidates: list[str], zones: list[voice.ZoneName]) -> str | None:
    """화면이 가진 문장 중 같은 뜻인 것. 화면 쪽 목록이 바뀌어도 그대로 맞는다."""
    for c in candidates[:30]:
        acts, _ = voice.classify(c, zones)
        if len(acts) == 1 and _same(acts[0], action):
            return c
    return None


def _real_channels(session: Session) -> dict[int, str]:
    """셋톱에 실제로 있는 채널 = DB 채널표(번호 있는 것) + LG 채널(101~). DB 에 번호가 하나도 없으면 빈 표(= 검사 안 함)."""
    got = {
        n: name or cid
        for cid, n, name in session.execute(select(Channel.id, Channel.number, Channel.name))
        if n is not None
    }
    if got:
        got |= {n: st for n, st, _, _ in chtable.CHANNELS if st == "LG Channels"}
    return got


def no_channel(p: voice.Parsed, real: dict[int, str]) -> voice.Parsed:
    """12/11 오후 사용자: 셋톱에 없는 번호는 지어내서 틀지 않는다 → 없다고 말하고 가까운 채널을 되묻기 ("응" 하면 그 채널)."""
    a = p.actions[0] if p.status in ("do", "confirm") and len(p.actions) == 1 else None
    if not real or a is None or a.intent != "channel" or a.value != "set" or a.number in real:
        return p
    near = min(real, key=lambda n: (abs(n - a.number), n))
    name = real[near]
    ask = voice.Action("channel", value="set", number=near, sure=False)
    return voice.Parsed(
        "confirm",
        [ask],
        p.via,
        f"{a.number}번은 지금 쓰시는 셋톱에 없는 채널이에요. 가까운 {near}번 {name} 채널을 틀어 드릴까요? "
        "보고 싶은 방송 이름을 말씀하셔도 찾아 드려요.",
    )


async def _answer(
    session: Session, senior_id: str, req: VoiceRequest, stt_ms: int | None = None
) -> VoiceResponse:
    zones = _zones(session, senior_id)
    pending = None
    if req.pending:
        zone = next((z for z in zones if z.ref == req.pending.zone_ref), None)
        pending = voice.Action(
            req.pending.intent,
            zone=zone,
            value=req.pending.value,
            sure=False,
            count=req.pending.count,
            number=req.pending.number,
            topic=req.pending.topic,
        )
    hit = flowtalk.match(req.text, zones, req.pending)  # 새 ZONE 만들기 · ZONE 목록 · 찾기 · 좋아하는 가수
    if hit is not None:
        acts = [] if hit.status == "cancel" else [_flow_action(hit, senior_id)]
        return VoiceResponse(
            heard=req.text, status=hit.status, actions=acts, say=hit.say, via="rule", stt_ms=stt_ms
        )
    if pending is not None and pending.intent in flowtalk.INTENTS:
        pending = None  # 새 뜻의 되물음에 다른 말을 함 → 그 말을 새로 알아들음
    llm = None if settings.profile == "test" or settings.llm_provider == "fake" else make_llm(settings)
    p = await voice.understand(
        req.text,
        zones,
        pending=pending,
        screen=req.screen,
        program=req.program,
        llm=llm,
        timeout_s=settings.llm_timeout_s,
    )
    if (
        p.status == "guide" and p.say == voice.GUIDE
    ):  # 명령이 아니었고 따로 안내할 말도 없을 때만 일반 질문으로
        now = datetime.now(smalltalk.KST)
        if req.clock:
            now = now.replace(hour=int(req.clock[:2]) % 24, minute=int(req.clock[3:]) % 60)
        p = await smalltalk.answer(req.text, zones, llm=llm, now=now, timeout_s=settings.llm_timeout_s) or p
    if (
        settings.profile != "test"
        and pending is None
        and req.screen == "s03"
        and req.program
        and p.status == "guide"
        and p.say == voice.GUIDE
        and voice.not_now(req.text)
        and await clef.should_keep_playing(req.text, req.screen, req.program)
    ):
        p = voice.Parsed("answer", [], "none", "")  # 화면과 방송 소리를 그대로 둔다.
    p = no_channel(p, _real_channels(session))
    return VoiceResponse(
        heard=req.text,
        status=p.status,
        actions=[_out(a, senior_id, req.zone_ref, req.date) for a in p.actions],
        say=p.say,
        via=p.via,
        match=_match(p.actions[0], req.candidates, zones)
        if p.status == "do" and len(p.actions) == 1
        else None,
        examples=list(voice.EXAMPLES) if p.status in ("guide", "retry") else [],
        stt_ms=stt_ms,
    )


@router.post("/{senior_id}/voice", response_model=VoiceResponse)
async def voice_text(senior_id: str, req: VoiceRequest, session: DB) -> VoiceResponse:
    return await _answer(session, senior_id, req)


@router.post("/{senior_id}/voice/audio", response_model=VoiceResponse)
async def voice_audio(
    senior_id: str,
    request: Request,
    session: DB,
    screen: str | None = None,
    zone_ref: str | None = None,
    program: str | None = None,
    candidates: Annotated[list[str], Query()] = [],  # noqa: B006
    day: Annotated[date | None, Query(alias="date")] = None,
) -> VoiceResponse:
    audio = await request.body()
    if not audio:
        raise HTTPException(422, "녹음이 비어 있어요")
    if len(audio) > stt.MAX_BYTES:
        raise HTTPException(413, "녹음이 너무 길어요 (한 번에 몇 초만)")
    zones = _zones(session, senior_id)
    started = time.monotonic()
    try:
        adapter = stt.make_stt(settings)
        text = await adapter.transcribe(
            audio, request.headers.get("content-type", "audio/webm"), [z.name for z in zones]
        )
    except stt.SttError:
        text = (
            ""  # STT 가 안 되면 '못 들었어요'로 (시연 중 오류 화면이 뜨지 않게). 원인은 /voice/check 로 확인
        )
    ms = int((time.monotonic() - started) * 1000)
    req = VoiceRequest(
        text=text,
        screen=screen,
        zone_ref=zone_ref,
        program=program,
        candidates=candidates,
        date=day.isoformat() if day else None,
    )
    return await _answer(session, senior_id, req, ms)


# ── 시험 화면 (개발용, 명세에 안 실음) ──
# 같은 주소(localhost:8000)에서 두 화면을 열면 브라우저끼리 바로 이어진다 (BroadcastChannel "tv-remote").
_PREVIEW = Path(__file__).parents[3] / "frontend" / "preview" / "zone-flow"


@router.get("/{senior_id}/voice/test", response_class=HTMLResponse, include_in_schema=False)
def voice_test_page(senior_id: str) -> HTMLResponse:
    """눌러서 말하기 시험 화면: 녹음 → /voice/audio → 들은 말·뜻·답 표시 → 같은 브라우저의 TV 확인 화면으로 전달."""
    page = (_PREVIEW / "voice-test.html").read_text(encoding="utf-8")
    return HTMLResponse(page.replace("__SENIOR__", senior_id))


@router.get("/{senior_id}/voice/tv", response_class=HTMLResponse, include_in_schema=False)
def voice_tv_page(senior_id: str) -> HTMLResponse:
    """TV 확인 화면(frontend/preview/zone-flow/index.html)을 같은 주소로 내줌 → 시험 화면의 말이 여기로 감."""
    return HTMLResponse(_with_videos("index.html"))


_IMG_NAME = re.compile(r"[a-z0-9_]+\.jpg")


@router.get("/{senior_id}/voice/img/{name}", include_in_schema=False)
def voice_tv_image(senior_id: str, name: str) -> FileResponse:
    """확인 화면 사진(frontend/preview/zone-flow/img/*.jpg). 화면이 'img/이름.jpg' 로 부르면 이 주소가 됨 (Vercel 은 같은 폴더에서 바로 내줌)."""
    path = _PREVIEW / "img" / name
    if not _IMG_NAME.fullmatch(name) or not path.is_file():
        raise HTTPException(status_code=404, detail="no image")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


def _with_videos(name: str) -> str:
    """확인 화면이 옆 파일(demo-videos.js = 시연용 대체 영상 목록, pics.js = 예시 그림, flows.js = 새 화면 동작)을 부르는 줄을 파일 내용으로 바꿔 한 장으로 내줌."""
    page = (_PREVIEW / name).read_text(encoding="utf-8")
    for side in ("demo-videos.js", "pics.js", "flows.js"):
        tag = f'<script src="{side}"></script>'
        if tag in page:
            page = page.replace(tag, f"<script>\n{(_PREVIEW / side).read_text(encoding='utf-8')}</script>")
    return page


@router.get("/{senior_id}/voice/video-check", response_class=HTMLResponse, include_in_schema=False)
def video_check_page(senior_id: str) -> HTMLResponse:
    """시연용 대체 영상 점검 화면: 목록의 영상을 유튜브에서 하나씩 틀어 보고 막힌 영상을 찾음 (localhost 라 재생됨)."""
    return HTMLResponse(_with_videos("video-check.html"))


_PHONE = _PREVIEW.parent / "phone"
# 폰 리모컨이 이 서버의 중계에 붙게 주소에 ?server= 를 채움 (빌드본 기본값은 배포 주소라서)
_PHONE_HERE = """<script>(function(){var q=new URLSearchParams(location.search);if(q.get("server"))return;
q.set("server",(location.protocol==="https:"?"wss://":"ws://")+location.host+"/api/zones/relay");
history.replaceState(null,"",location.pathname+"?"+q.toString());})();</script>"""


@router.get("/{senior_id}/voice/phone", response_class=HTMLResponse, include_in_schema=False)
def voice_phone_page(senior_id: str) -> HTMLResponse:
    """말하기·받은 글·사진 보내기가 되는 폰 리모컨(frontend/preview/phone, remote-controller 빌드본)을 한 장으로 내줌.

    TV 화면(/voice/tv)과 같은 ?room= 으로 열면 같은 방. 이 서버의 중계(/api/zones/relay)에 붙는다."""
    page = (_PHONE / "index.html").read_text(encoding="utf-8")

    def inline(m: re.Match) -> str:
        body = (_PHONE / m.group(2)).read_text(encoding="utf-8").replace("</script", "<\\/script")
        return (
            f'<script type="module">{body}</script>' if m.group(1) == "script" else f"<style>{body}</style>"
        )

    page = re.sub(r'<(script)[^>]*src="\./(assets/[\w.-]+\.js)"[^>]*></script>', inline, page)
    page = re.sub(r'<(link)[^>]*href="\./(assets/[\w.-]+\.css)"[^>]*>', inline, page)
    return HTMLResponse(page.replace("<head>", "<head>\n    " + _PHONE_HERE, 1))


@router.get("/{senior_id}/voice/remote", response_class=HTMLResponse, include_in_schema=False)
def voice_remote_page(senior_id: str) -> HTMLResponse:
    """폰 리모컨 시험 화면: 같은 서버 예비 중계(/api/zones/relay)로 TV 확인 화면(/voice/tv)에 버튼을 보냄. 다른 기기(폰)에서도 됨."""
    return HTMLResponse((_PREVIEW / "remote.html").read_text(encoding="utf-8"))
