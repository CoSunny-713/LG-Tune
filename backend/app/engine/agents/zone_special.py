"""ZONE 특화 정보 (D85, 11/30 회의) — 방송에 붙는 '관심 정보' 한 가지. ZONE 마다 종류만 다르다 (config 의 special).

| ZONE   | special | 편성표 데이터로 아는 것                    | 모르는 것 (지어내지 않음)        |
| 여행   | place   | 제목에 지역 이름이 있을 때만 (zone_places) | 회차별 여행지 (부제·설명 칸 없음) |
| 요리   | dish    | 없음 (제목은 프로그램 이름뿐)              | 요리 이름·레시피                  |
| 음악   | artist  | 출연자 칸, 세부 장르(트로트·가요·클래식…)  | 곡명·가사                         |
| 스포츠 | sport   | 세부 장르(야구·축구·농구·배구) + 제목 속 종목 | 경기 결과                      |

source: data = 편성표에서 읽은 것 / sample = 시연용으로 손으로 붙인 것 (zone_demo_info.json, 가상 샘플 방송에만).
LLM 은 여기서 안 쓴다 — 방송 내용을 LLM 이 답하면 지어낸 게 되므로.
같은 틀(찜·취향 제안·맛보기)에 종류만 끼우는 구조라 새 ZONE 은 config 한 줄 + (있으면) 정보 종류 하나.
"""

import json
from pathlib import Path
from typing import Any

from ...contracts.rest import ZoneTag
from .. import zone_fav
from ..genres import genres_of
from ..zone_fav import DEMO_INFO
from .registry import Agent

_HERE = Path(__file__).parent
PLACES: dict[str, list[float]] = {
    k: v
    for k, v in json.loads((_HERE / "zone_places.json").read_text(encoding="utf-8")).items()
    if k[0] != "_"
}
KIND_NAME = {
    "place": "여행지",
    "dish": "요리",
    "artist": "가수",
    "genre": "장르",
    "sport": "종목",
    "team": "팀",
}
SAMPLE_SOURCE = "시연용 샘플 정보"


def _place(name: str, source: str, basis: str) -> ZoneTag:
    lat, lng = PLACES.get(name, (None, None))
    return ZoneTag(kind="place", name=name, source=source, basis=basis, lat=lat, lng=lng)


def tags(item: Any, agent: Agent) -> list[ZoneTag]:
    """방송(또는 시청 기록) 한 편에 붙는 관심 정보. 편성표에서 읽을 수 있는 것 먼저, 없을 때만 시연용 샘플. 둘 다 없으면 빈 목록."""
    kind, title = agent.special, item.title or ""
    demo = DEMO_INFO.get(getattr(item, "series_key", "") or "", {})
    out: list[ZoneTag] = []
    if kind == "place":
        out = [_place(n, "data", "제목") for n in PLACES if n in title]
    elif kind == "sport":
        out = [
            ZoneTag(kind="sport", name=n, source=src, basis="제목·장르" if src == "data" else "시연용 샘플")
            for n, src in zone_fav.sports_of(item)
        ]
        out += [ZoneTag(kind="team", name=t, source="data", basis="제목") for t in zone_fav.teams_of(title)]
    elif kind == "artist":
        out = [ZoneTag(kind="artist", name=c, source="data", basis="출연자") for c in item.cast or []]
        out += [
            ZoneTag(kind="genre", name=g, source="data", basis="장르")
            for g in genres_of(item)
            if g in agent.topic.genres
        ]
    if not out and kind in demo:
        name = demo[kind]
        out = (
            [_place(name, "sample", "시연용 샘플")]
            if kind == "place"
            else [ZoneTag(kind=kind, name=name, source="sample", basis="시연용 샘플")]
        )
    if zone_fav.is_demo(item):  # 시연용으로 넣은 방송에서 읽은 것은 전부 예시
        out = [t.model_copy(update={"source": "sample", "basis": "시연용 샘플"}) for t in out]
    return out


def main_tag(item: Any, agent: Agent) -> ZoneTag | None:
    """그 ZONE 의 대표 정보 한 개 (여행지·요리·종목). 음악은 가수."""
    return next((t for t in tags(item, agent) if t.kind == agent.special), None)


SAMPLE_NOTE = "시연용 예시 정보가 들어 있어요."  # 어르신이 듣는 말에는 안 넣고, 응답의 sample_note 칸으로만 (화면이 TV 밖에 표시)


def spot(channel_id: str, channel_number: int | None, title: str) -> str:
    """'11번 MBC 시골 밥상'. 제목이 채널 이름으로 시작하면 채널 이름은 한 번만 ('LG채널 집밥 한 그릇')."""
    name = "" if title.startswith(channel_id) else f"{channel_id} "
    number = f"{channel_number}번 " if channel_number else ""
    return f"{number}{name}{title}"


def ro(word: str) -> str:
    """'통영으로' / '안동으로' / '서울로' / '잡채로' (받침 없거나 ㄹ 받침이면 '로')."""
    last = word.strip()[-1:] if word.strip() else ""
    if "가" <= last <= "힣":
        final = (ord(last) - ord("가")) % 28
        return f"{word}로" if final in (0, 8) else f"{word}으로"
    return f"{word}로"
