"""처음 설정 2단계 '최근 재미있게 본 프로그램' 찾기 (확인 화면 전용).

어르신이 리모컨으로 글자를 치기 어려워서 주로 말로 찾는다: 폰 리모컨 말하기 → "임영웅 나오는 거", "동물농장".
말에서 군말("나오는 거", "찾아줘" …)을 걷어 낸 낱말로 편성표의 실제 프로그램만 찾는다 (제목 · 출연자 · 장르).
없는 프로그램을 지어내지 않는다: 편성표에 없으면 "못 찾았어요".

- 찾는 범위: 시연일 앞뒤 SEARCH_DAYS 일 (주 1회 방송도 들어오게), 번호 있는 채널만 (처음 설정 후보와 같음)
- 어린이 방송은 뺀다 (시니어 서비스, video_filter.KIDS 와 같은 규칙)
- 팀 DB 왕복이 느려서 범위 안 프로그램 목록(시리즈당 한 줄)을 CACHE_TTL 동안 들고 있는다
"""

import re
import time as clock
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..engine.genres import genres_of
from ..models.db import Channel, Program
from .themes import themes_of
from .video_filter import KIDS

SEARCH_DAYS = 7
SEARCH_LIMIT = 30
CACHE_TTL = 600.0  # 초
KIDS_MORE = re.compile(r"뽀로로|핑크퐁|타요|코코몽|동요|애니메이션")


# 처음 설정 후보로 안 맞는 것: 학생 강의 · 유료 상품 안내 (찾기에선 이름을 말하면 나옴)
NOT_SETUP = re.compile(r"중학|고등|수능|특강|강의|뉴런|클래스 ?e|월정액|할인|특가|이벤트|광고|금융|증시")
SEASON = re.compile(
    r"^(\[[^\]]*\]\s*)+|\s*\[.*$|\s*(시즌|season|s)\s*\d+.*$|\s*(스페셜|베스트|다시보기|재방송)\s*$",
    re.IGNORECASE,
)


def is_kids(title: str) -> bool:
    return bool(KIDS.search(title) or KIDS_MORE.search(title))


def base_title(title: str) -> str:
    """같은 프로그램의 시즌·스페셜을 하나로: "요리조리 세계속으로 S2" = "요리조리 세계속으로 시즌2"."""
    t = SEASON.sub("", title).strip() or title
    return re.sub(r"[\s:·\-]+", "", t).lower()


# 말에서 걷어 낼 군말 (붙여 말해도 걷히게 띄어쓰기 없이 비교)
FILLER = re.compile(
    r"(이|가|을|를|은|는|도|만)?"
    r"(나오는|나온|나왔던|출연하는|하는|하던|했던|보던|봤던|본|좋아하는)?"
    r"(거|것|프로그램|프로|방송)"
    r"(좀|도)?"
    r"(찾아|보여|틀어|검색해|골라)?"
    r"(줘|줘요|주세요|봐|봐줘|볼래|줄래)?$"
)
DROP = {
    "나오는", "나온", "나왔던", "출연하는", "하는", "하던", "했던", "보던", "봤던", "본", "좋아하는",
    "거", "것", "프로그램", "프로", "방송", "좀", "그", "그거", "저", "저거", "뭐", "있어", "있나", "있니",
    "찾아", "찾아줘", "찾아봐", "찾아주세요", "보여줘", "보여주세요", "틀어줘", "검색", "검색해줘", "해줘",
    "최근", "요즘", "재밌게", "재미있게", "재밌는", "재미있는", "내가", "제가", "우리", "자주",
}  # fmt: skip
PARTICLE = re.compile(r"(이랑|랑|하고|이나|나|이|가|을|를|은|는|도|만|의)$")
PUNCT = re.compile(r"[\s.,!?~“”\"‘’'·]+")


def words_of(text: str) -> list[str]:
    """말 → 찾을 낱말. "임영웅 나오는 거 찾아줘" → ["임영웅"], "TV 동물농장" → ["tv", "동물농장"]."""
    out: list[str] = []
    for raw in PUNCT.split(str(text).lower()):
        w = raw
        for _ in range(3):  # "임영웅나오는거찾아줘" 처럼 붙여 말한 군말을 끝에서부터 걷음
            stripped = FILLER.sub("", w)
            if stripped == w or not stripped:
                break
            w = stripped
        if not w or w in DROP:
            continue
        if len(w) > 2 and w not in ("tv",):
            w = PARTICLE.sub("", w) or w
        if w and w not in DROP and w not in out:
            out.append(w)
    return out


@dataclass
class Row:
    title: str
    series_key: str
    channel_id: str
    genres: list[str]
    themes: list[str]
    cast: list[str] = field(default_factory=list)
    airings: int = 0
    flat: str = ""  # 띄어쓰기 없는 소문자 제목


_cache: dict[tuple[str, date], tuple[float, list[Row]]] = {}


def _bind_key(session: Session) -> str:
    bind = session.get_bind()
    return str(getattr(bind, "url", id(bind)))


def pool(session: Session, day: date) -> list[Row]:
    """day 앞뒤 SEARCH_DAYS 일의 프로그램을 시리즈당 한 줄로 (출연자는 회차들을 합침)."""
    key = (_bind_key(session), day)
    hit = _cache.get(key)
    if hit and clock.monotonic() - hit[0] < CACHE_TTL:
        return hit[1]
    lo = datetime.combine(day - timedelta(days=SEARCH_DAYS), datetime.min.time())
    hi = datetime.combine(day + timedelta(days=SEARCH_DAYS + 1), datetime.min.time())
    numbered = {c.id for c in session.scalars(select(Channel)) if c.number is not None}
    rows: dict[str, Row] = {}
    for p in session.scalars(
        select(Program).where(Program.start >= lo, Program.start < hi).order_by(Program.start, Program.id)
    ):
        if p.channel_id not in numbered or is_kids(p.title):
            continue
        r = rows.get(p.series_key)
        if r is None:
            r = rows[p.series_key] = Row(
                title=p.title,
                series_key=p.series_key,
                channel_id=p.channel_id,
                genres=genres_of(p),
                themes=themes_of(p),
                flat=p.title.replace(" ", "").lower(),
            )
        r.airings += 1
        for name in p.cast or []:
            if name and name not in r.cast:
                r.cast.append(name)
    out = list(rows.values())
    _cache[key] = (clock.monotonic(), out)
    return out


def _hit(r: Row, w: str, labels: dict[str, Iterable[str]]) -> tuple[int, str]:
    """낱말 하나가 이 프로그램에 맞는 정도와 이유. 제목·출연자 3, 장르 1, 안 맞으면 0."""
    if w in r.flat:
        return 3, "제목"
    for name in r.cast:
        if w in name.replace(" ", "").lower():
            return 3, f"출연: {name}"
    for label, genres in labels.items():
        if w in label.replace("·", "") and set(genres) & set(r.genres):
            return 1, f"장르: {label}"
    if any(w == g or w in g for g in r.genres):
        return 1, f"장르: {r.genres[0]}"
    return 0, ""


def search(rows: list[Row], words: list[str], labels: dict[str, Iterable[str]]) -> list[tuple[Row, str]]:
    """모든 낱말이 맞는 것 먼저(점수·방송 횟수 순). 하나도 없고 낱말이 여럿이면 하나라도 맞는 것."""
    if not words:
        return []
    scored: list[tuple[int, int, int, Row, str]] = []
    for r in rows:
        hits = [_hit(r, w, labels) for w in words]
        n = sum(1 for s, _ in hits if s)
        if not n:
            continue
        why = next((y for s, y in sorted(hits, key=lambda h: -h[0]) if s), "")
        scored.append((n, sum(s for s, _ in hits), r.airings, r, why))
    full = [x for x in scored if x[0] == len(words)]
    picked = full or scored
    picked.sort(key=lambda x: (-x[0], -x[1], -x[2], x[3].title))
    out: list[tuple[Row, str]] = []
    seen: set[str] = set()
    for *_, r, why in picked:
        if base_title(r.title) in seen:
            continue
        seen.add(base_title(r.title))
        out.append((r, why))
        if len(out) == SEARCH_LIMIT:
            break
    return out
