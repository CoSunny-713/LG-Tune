"""화면 속 질문에 답하기 — "저 사람 누구야?" "저 노래 뭐야?" "저 강아지 무슨 종이야?" "이거 언제 끝나?" 등.

12/10 사용자: 음식뿐 아니라 많은 질문이 들어올 텐데 다 대처 가능하게. 규칙은 지어내지 않기:
  1. 편성표 사실 (언제·몇 번 채널·장르·출연자) → 바로 답
  2. 음식·장소 = 회차 정보 (episode.ensure, 이미 있는 My Point 길)
  3. 그 밖 = 그 회차 웹 검색 한 번 (adapters.ask_episode). 답 속 이름이 출처 문장에 다 나와야 씀
  4. 못 찾으면 "방송 정보에서 찾지 못했어요" + 아는 것(무슨 방송인지)
같은 회차·같은 종류 질문은 서버가 켜져 있는 동안 기억 (검색은 회차·종류마다 한 번).
"""

import logging
import re
from collections import OrderedDict

from sqlalchemy.orm import Session

from ..data.enrich.budget import PaidLlmDisabled
from ..data.sources import SourceError
from ..models.db import Program
from . import episode
from .adapters import Answer, CostCap, ZoneAI, make_ai
from .contracts import FeatureAnswer, FeatureSource
from .voice import compact

log = logging.getLogger(__name__)

# 질문 종류 (앞에서부터 먼저 맞는 것). 받아쓰기 글자는 띄어쓰기를 뺀 모양(compact)으로 봄
KINDS: tuple[tuple[str, str], ...] = (
    ("when", r"언제|몇시|끝나|끝내|시작해|시작하|남았"),
    ("channel", r"몇번|무슨채널|어느채널|채널이|어디서해|어디서하|방송국"),
    ("song", r"노래|곡|음악|부른|부르는"),
    ("food", r"음식|요리|반찬|메뉴|먹는|먹던|만드는|레시피|찌개|김치|나물"),
    ("animal", r"동물|강아지|고양이|멍멍이|댕댕이|품종|무슨종|물고기|짐승"),
    (
        "who",
        r"누구|누군|누가|사람|가수|배우|출연|진행자|사회자|아나운서|선수|탤런트|남자|여자|아저씨|아줌마|이름",
    ),
    ("place", r"어디|장소|동네|마을|나라|도시|바다|섬|시장|식당"),
    ("story", r"줄거리|내용|무슨얘기|무슨이야기|어떻게돼|어떻게되|결말|왜저래|왜그래|무슨일"),
)
LABEL = {
    "who": "나온 분",
    "song": "나온 노래",
    "animal": "나온 동물",
    "story": "방송 내용",
    "food": "나온 음식",
    "place": "나온 곳",
    "other": "그 답",
}
_CACHE: OrderedDict[tuple, Answer] = OrderedDict()
CACHE_MAX = 500


def kind_of(question: str) -> str:
    c = compact(question)
    for kind, pat in KINDS:
        if re.search(pat, c):
            return kind
    return "other"


def _eun(word: str) -> str:
    """은/는."""
    ch = (word or " ")[-1]
    return "은" if "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 else "는"


def _ask(ai: ZoneAI, session: Session, p: Program, question: str, kind: str) -> Answer:
    title = episode.base_title(p.title)
    day = p.start.date().isoformat()
    key = (title, day, kind if kind != "other" else compact(question))
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    try:
        got = ai.ask_episode(title, episode._channel(session, p.channel_id), day, question, kind)
    except (CostCap, PaidLlmDisabled, RuntimeError, SourceError) as e:  # 유료 스위치 꺼짐·상한·네트워크
        log.warning("질문 찾기 안 함 %s %s: %s", title, kind, e)
        return Answer(matched=False, model="error")
    _CACHE[key] = got
    while len(_CACHE) > CACHE_MAX:
        _CACHE.popitem(last=False)
    return got


def answer(session: Session, p: Program, question: str, ai: ZoneAI | None = None) -> FeatureAnswer:
    from .features import _about, _clock, _episode, _ida, say_about

    title = episode.base_title(p.title)
    about = _about(session, p)
    kind = kind_of(question)
    base = {
        "program_id": p.id,
        "title": title,
        "air_date": p.start.date().isoformat(),
        "question": question,
        "kind": kind,
        "about": about,
    }
    what = say_about(title, about).split(".")[0] + "." if about else f"지금 보시는 건 ‘{title}’{_ida(title)}."

    if kind == "when" and about:
        return FeatureAnswer(
            **base,
            status="schedule",
            say=f"‘{title}’{_eun(title)} {_clock(about.start)}부터 {_clock(about.end)}까지 해요.",
        )
    if kind == "channel" and about:
        num = f"{about.number}번 " if about.number else ""
        return FeatureAnswer(
            **base, status="schedule", say=f"{num}{about.channel}에서 하는 ‘{title}’{_ida(title)}."
        )
    if kind in ("food", "place"):
        ep = _episode(session, p, None)
        if ep.status == "found":
            return FeatureAnswer(**base, status="found", say=ep.say, episode=ep, sample=ep.sample)
    if kind == "who" and about and about.cast and not re.search(r"노래|가수", compact(question)):
        names = about.cast
        return FeatureAnswer(
            **base,
            status="schedule",
            names=names,
            say=f"{what} 편성표에 나온 출연자는 {', '.join(names)} 님이에요.",
        )

    got = _ask(ai or make_ai(), session, p, question, kind)
    if got.matched and got.answer:
        return FeatureAnswer(
            **base,
            status="found",
            say=got.answer,
            names=got.names,
            sources=[FeatureSource(**s) for s in got.sources],
            sample=got.model == "fake",
        )
    label = LABEL.get(kind, LABEL["other"])
    tail = f" {label}{'은' if _ida(label) == '이에요' else '는'} 방송 정보에서 찾지 못했어요."
    return FeatureAnswer(**base, status="error" if got.model == "error" else "none", say=what + tail)
