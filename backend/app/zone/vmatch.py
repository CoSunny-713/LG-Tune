"""확인 화면에서 '칸 제목과 나오는 영상이 같게' (12/11 사용자: "바둑 명국인데 갑자기 히말라야가 나오지 않았으면").

시연 화면엔 방송 신호가 없어 유튜브 공식 채널 영상을 대신 튼다 (demo_video.py). 전에는 같은 프로그램 영상이 없으면
같은 장르에서 차례로 골라, 칸 제목과 상관없는 영상이 나왔다. 여기서는 맞는 영상이 있을 때만 정해 준다:

1. 방송 칸: 칸 제목에 프로그램 이름이 들어 있고 그 프로그램 영상이 있으면 그 영상 (how=program).
   '뉴스'·'클래식' 같은 갈래 이름으로 맞은 것은 같은 갈래 (how=topic)
2. LG 채널·VOD 샘플 칸(지어낸 제목): 손으로 짝 지어 둔 영상(lg_stand_in.json)이 있으면 그 영상 (how=stand_in)
3. 둘 다 없으면 None — tvplan 이 그 칸을 유튜브 영상 칸으로 바꾼다 (제목 = 그 영상 제목)

영상은 demo_videos.json(사람이 프로그램 이름을 붙임) + video_pool.json(확인된 것). video_pool 의 program 칸은 채널로 붙인 것이라
틀린 게 있어(여행 영상에 '명의'), 그 영상 제목에 프로그램 이름이 실제로 있을 때만 같은 프로그램으로 친다.
"""

import json
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

from . import demo_video, fill
from .themes import norm

LG_FILE = Path(__file__).parent / "lg_stand_in.json"
# 프로그램 이름이 아니라 갈래를 적어 둔 것 (demo_videos.json program 칸)
KINDS = frozenset(
    norm(x)
    for x in (
        "뉴스",
        "클래식",
        "체조",
        "운동",
        "요가",
        "스트레칭",
        "야구",
        "축구",
        "농구",
        "배구",
        "씨름",
        "텃밭",
    )
)
# 영상 목록(video_pool.json) 제목에 이름이 들어 있는 프로그램 (목록의 program 칸엔 없어 손으로 적음, 12/11)
MORE_PROGRAMS = (
    "인간극장", "2TV 생생정보", "6시 내고향", "극한직업", "서장훈의 이웃집 백만장자", "금타는 금요일", "허준", "서울의 달",
    "건축탐구 집", "자연의 철학자들", "역사스페셜", "환경스페셜", "다문화 고부열전", "귀하신 몸", "영상앨범 산", "아침마당",
    "사랑을 싣고", "드라마시티", "VJ 특공대", "팔도밥상", "다큐 인사이트", "천만트롯쇼",
)  # fmt: skip
SKIP = frozenset(
    norm(x) for x in ("요리 대결", "일일드라마")
)  # 확인 화면 예시용 이름 — 실제 편성 제목과 맞추지 않음
MIN_NAME = 2


@dataclass(frozen=True)
class Known:
    id: str
    title: str
    channel: str
    start: int = 0
    curated: bool = False  # demo_videos.json (프로그램 이름을 사람이 붙임)


@dataclass(frozen=True)
class Pick:
    id: str
    title: str
    channel: str
    start: int
    how: str  # program | topic | stand_in


@lru_cache(maxsize=1)
def _pool_rows() -> tuple[tuple[str, str, str, str], ...]:
    """video_pool.json 의 확인된 영상 (ID · 제목 · 채널 · program 칸). ZONE 주제 밖으로 뺀 영상도 영상 자체는 멀쩡하므로 넣음."""
    if not fill.POOL_FILE.exists():
        return ()
    rows = json.loads(fill.POOL_FILE.read_text(encoding="utf-8"))["videos"]
    return tuple(
        (r["id"], r["title"], r.get("channel", ""), r.get("program", ""))
        for r in rows
        if r.get("checked") and r.get("duration_sec")
    )


@lru_cache(maxsize=1)
def known() -> dict[str, Known]:
    """확인을 마친 영상 전부 (영상 ID → 영상)."""
    out: dict[str, Known] = {}
    for v in demo_video.videos():
        out[v.id] = Known(v.id, v.title, v.channel, v.start, True)
    for vid, title, channel, _ in _pool_rows():
        out.setdefault(vid, Known(vid, title, channel))
    return out


@lru_cache(maxsize=1)
def by_program() -> dict[str, tuple[Known, ...]]:
    """프로그램 이름(띄어쓰기 없이) → 그 프로그램 영상. 긴 이름부터 본다."""
    out: dict[str, dict[str, Known]] = {}
    for v in demo_video.videos():
        name = norm(v.program)
        if len(name) >= MIN_NAME and name not in SKIP:
            out.setdefault(name, {})[v.id] = known()[v.id]
    for v in demo_video.videos():  # 뉴스 칸은 어느 뉴스 영상이든 같은 갈래 (방송사가 같은 것을 먼저 고름)
        if v.zone == "news":
            out.setdefault(norm("뉴스"), {}).setdefault(v.id, known()[v.id])
    names = {n for n in out if n not in KINDS}
    names |= {norm(p) for _, _, _, p in _pool_rows() if len(norm(p)) >= MIN_NAME}
    names |= {norm(p) for p in MORE_PROGRAMS}
    for vid, title, _, own in _pool_rows():
        t = norm(title)
        mine = (
            norm(own) if len(norm(own)) >= MIN_NAME else ""
        )  # 목록에 프로그램이 적힌 영상은 그 프로그램 것만
        for name in names:
            if name in t and (not mine or name == mine):
                out.setdefault(name, {}).setdefault(vid, known()[vid])
    return {k: tuple(v.values()) for k, v in sorted(out.items(), key=lambda kv: (-len(kv[0]), kv[0]))}


def for_title(title: str, day: date, used: set[str] | None = None, channel: str = "") -> Pick | None:
    """방송 칸 제목 → 같은 프로그램 영상. used = 이 응답에서 이미 다른 칸에 준 영상 (같은 프로그램이면 다른 회차를 줌).
    channel = 그 칸의 방송사: 갈래로 맞출 때(뉴스) 같은 방송사 영상을 먼저 (SBS 뉴스 칸엔 SBS 뉴스 영상)."""
    t = norm(title)
    where = norm(f"{title} {channel}")
    for name, vs in by_program().items():
        if name not in t:
            continue
        free = [v for v in vs if used is None or v.id not in used]
        if name in KINDS:  # 같은 방송사 영상이 먼저 (다 썼으면 다시 씀: 남의 방송사 영상보다 나음)
            same = [v for v in vs if any(len(w) >= 3 and norm(w) in where for w in v.channel.split())]
            free = [v for v in same if v in free] or same or free
        if not free:
            continue
        v = free[day.toordinal() % len(free)]
        if used is not None:
            used.add(v.id)
        return Pick(v.id, v.title, v.channel, v.start, "topic" if name in KINDS else "program")
    return None


@lru_cache(maxsize=1)
def _lg_table() -> dict[str, str | None]:
    if not LG_FILE.exists():
        return {}
    rows = json.loads(LG_FILE.read_text(encoding="utf-8"))["items"]
    return {k: r.get("video") for k, r in rows.items()}


def for_lg(lg_id: str, used: set[str] | None = None) -> Pick | None:
    """LG 채널·VOD 샘플 칸 → 짝 지어 둔 영상. 이미 다른 칸에 나온 영상이면 None (한 영상을 두 칸에 틀지 않음)."""
    v = known().get(_lg_table().get(lg_id) or "")
    if not v or (used is not None and v.id in used):
        return None
    if used is not None:
        used.add(v.id)
    return Pick(v.id, v.title, v.channel, v.start, "stand_in")
