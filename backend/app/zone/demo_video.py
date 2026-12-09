"""시연용 대체 영상 (실제 방송 아님).

시연 화면은 방송 신호가 없어서 재생 자리가 비어 있다. 편성 칸을 틀면 **같은 장르의 유튜브 공식 채널 영상**을
퍼가기(embed)로 대신 틀어 현실감을 준다. 영상 목록은 demo_videos.json (ZONE 9개, 방송사·기관 공식 채널).

고르는 규칙 (assign):
1. 칸 제목에 영상의 프로그램 이름이 들어 있으면 그 영상 (한국인의 밥상 칸 → 한국인의 밥상 영상)
2. 아니면 그 칸의 테마 영상 중 아직 안 쓴 것을 차례로 (시작 자리는 날짜마다 다름 → 날마다 다른 영상).
   이때 같은 편성에 있는 다른 칸의 프로그램 영상은 맨 뒤로 미룸 ('요리 대결' 칸에 다음 방송인 한국인의 밥상 영상이 나오지 않게)
3. 한 번 응답 안에서는 같은 영상을 다시 안 씀. 테마 영상을 다 썼을 때만 처음부터 다시 돎
4. 테마가 없는 칸(어린이 등)은 영상 없음 (None) → 화면은 그림 그대로

화면 연결: https://www.youtube.com/embed/{id}?start={start} (DemoVideo.embed_url). 방송 화면이 아니므로
화면에는 반드시 NOTICE("시연용 대체 영상 · 실제 방송 아님")를 같이 띄운다.
"""

import json
from datetime import date
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from pydantic import BaseModel, Field

from .themes import BY_KEY, norm, themes_of

FILE = Path(__file__).parent / "demo_videos.json"
NOTICE = "시연용 대체 영상 · 실제 방송 아님"


class DemoVideo(BaseModel):
    zone: str = Field(description="테마 키 (food·travel·memory·culture·news·drama·variety·sports·exercise)")
    id: str = Field(description="유튜브 영상 ID (11글자)")
    title: str
    channel: str = Field(description="올린 채널 (유튜브 oEmbed author_name)")
    program: str = Field(
        default="", description="프로그램 이름·종목. 칸 제목에 이 말이 있으면 이 영상을 먼저 씀"
    )
    start: int = Field(default=0, description="시작 초 (딥링크)")
    duration_sec: int | None = Field(
        default=None, description="길이(초). 모르면 null — 화면이 재생기에서 읽음"
    )
    checked: str = Field(description="있음·퍼가기 허용을 확인한 날 (유튜브 oEmbed)")
    embed_url: str = Field(default="", description="퍼가기 주소")
    watch_url: str = Field(default="", description="유튜브에서 보기 주소 (출처)")


class DemoVideoList(BaseModel):
    notice: str = NOTICE
    count: int
    zones: dict[str, int] = Field(description="테마마다 영상 수")
    videos: list[DemoVideo]


class DemoSlot(BaseModel):
    program_id: str
    title: str
    start: str
    end: str
    video: DemoVideo | None = Field(default=None, description="이 칸에서 틀 대체 영상 (없으면 그림 그대로)")


class DemoSlotsResponse(BaseModel):
    notice: str = NOTICE
    ref: str
    name: str
    date: str
    items: list[DemoSlot]


def _full(row: dict) -> DemoVideo:
    v = DemoVideo(**row)
    v.embed_url = f"https://www.youtube.com/embed/{v.id}?start={v.start}&rel=0"
    v.watch_url = f"https://www.youtube.com/watch?v={v.id}" + (f"&t={v.start}s" if v.start else "")
    return v


@lru_cache(maxsize=1)
def videos() -> tuple[DemoVideo, ...]:
    """확인을 마친(checked) 영상만. 확인 못 한 줄은 파일에 남겨 두되 쓰지 않는다."""
    rows = json.loads(FILE.read_text(encoding="utf-8"))["videos"]
    return tuple(_full(r) for r in rows if r.get("checked") and r["zone"] in BY_KEY)


@lru_cache(maxsize=1)
def by_zone() -> dict[str, tuple[DemoVideo, ...]]:
    out: dict[str, list[DemoVideo]] = {}
    for v in videos():
        out.setdefault(v.zone, []).append(v)
    return {k: tuple(vs) for k, vs in out.items()}


def listing(zone: str | None = None) -> DemoVideoList:
    vs = [v for v in videos() if zone in (None, v.zone)]
    return DemoVideoList(count=len(vs), zones={k: len(x) for k, x in by_zone().items()}, videos=vs)


def themes_for(title: str, genres: list[str] | None = None) -> list[str]:
    """제목·장르만 아는 칸(팀 하루표 칸 등)의 테마."""
    g = [x for x in (genres or []) if x]
    return themes_of(SimpleNamespace(title=title, genre=g[0] if g else "", genres=g))


def assign(
    slots: list[tuple[str, list[str]]], day: date, prefer: list[str] | None = None
) -> list[DemoVideo | None]:
    """칸마다 대체 영상 하나. slots = [(제목, 테마 키들)], prefer = 이 ZONE 의 테마(먼저 봄)."""
    pool, used, out = by_zone(), set(), []
    cursor = {k: (day.toordinal() * 5) % len(vs) for k, vs in pool.items()}
    titles = [norm(t) for t, _ in slots]

    def held(v: DemoVideo, t: str) -> bool:  # 다른 칸의 프로그램 영상인가
        p = norm(v.program)
        return bool(p) and p not in t and any(p in x for x in titles)

    for title, themes in slots:
        own = [k for k in themes if k in pool]
        first = [k for k in (prefer or []) if k in pool and (k in own or not own)]
        keys = list(dict.fromkeys([*first, *own]))
        pick, t = None, norm(title)
        for k in keys:  # 1. 같은 프로그램
            pick = next((v for v in pool[k] if v.program and norm(v.program) in t and v.id not in used), None)
            if pick:
                break
        if not pick and keys:  # 2·3. 테마 안에서 차례로, 안 쓴 것 먼저
            k = keys[0]
            vs, n = pool[k], len(pool[k])
            order = [vs[(cursor[k] + i) % n] for i in range(n)]
            free = [v for v in order if v.id not in used]
            pick = next((v for v in free if not held(v, t)), free[0] if free else order[0])
            cursor[k] = (vs.index(pick) + 1) % n
        if pick:
            used.add(pick.id)
        out.append(pick)
    return out


def match(
    title: str, genres: list[str] | None, day: date, seq: int = 0, exclude: list[str] | None = None
) -> DemoVideo | None:
    """칸 하나만 물을 때 (하루표 화면). seq = 그 칸이 하루표에서 몇 번째인지 → 같은 장르 칸끼리 안 겹치게.

    exclude = 빼고 고를 영상 ID ("이거 말고 딴 거" — 지금까지 튼 영상을 넘기면 같은 장르의 다른 영상).
    """
    return pick(themes_for(title, genres), title, day, seq, exclude)


def pick(
    themes: list[str], title: str, day: date, seq: int = 0, exclude: list[str] | None = None
) -> DemoVideo | None:
    """테마를 이미 아는 칸(ZONE 칸)의 영상 하나. 고르는 순서는 match 와 같음."""
    skip = set(exclude or [])
    pool = {k: tuple(v for v in vs if v.id not in skip) or vs for k, vs in by_zone().items()}
    keys = [k for k in themes if k in pool]
    if not keys:
        return None
    t = norm(title)
    for k in keys:
        same = [v for v in pool[k] if v.program and norm(v.program) in t]
        if same:
            return same[(day.toordinal() + seq) % len(same)]
    vs = pool[keys[0]]
    return vs[(day.toordinal() * 5 + seq) % len(vs)]


def export_js(path: Path) -> int:
    """확인 화면(frontend/preview/zone-flow)이 서버 없이 쓰게 목록을 JS 파일로. 확인 못 한 줄도 넣되 checked=null."""
    rows = json.loads(FILE.read_text(encoding="utf-8"))["videos"]
    keep = ("zone", "id", "title", "channel", "program", "start", "duration_sec", "checked")
    doc = {"notice": NOTICE, "videos": [{k: r.get(k) for k in keep} for r in rows]}
    text = "// 자동 생성: cd backend && uv run python -m app.zone.demo_video (원본 backend/app/zone/demo_videos.json). 손으로 고치지 말 것\n"
    text += "window.DEMO_VIDEOS = " + json.dumps(doc, ensure_ascii=False, indent=1) + ";\n"
    path.write_text(text, encoding="utf-8")
    return len(rows)


if __name__ == "__main__":
    out = Path(__file__).parents[3] / "frontend" / "preview" / "zone-flow" / "demo-videos.js"
    print(f"{export_js(out)}개 → {out}")
