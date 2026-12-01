"""출처마다 다른 원본 → 공통 모양(ChannelDraft·ProgramDraft).

- U+ 는 시작 시각만 있음 → 끝 = 같은 채널 다음 방송의 시작 (그날 마지막 방송은 모름 = None)
- 제목 정리: 끝의 <재>·[N부]·(N부)·[N회]·(N회)·N회 를 떼어 회차·부·재방송 여부로 나눈다
- "방송 시간이 아닙니다" 같은 빈 시간 안내는 방송이 아니므로 건너뛴다
- 장르는 data/sample/genre_map.json 의 표준 장르로 바꾼다
  (1) 장르 이름이 동의어 중 하나면 그 표준 장르 (2) 아니면 제목 키워드로 추정 (3) 그래도 없으면 "기타"
- series_key(회차 묶음)는 제목에서 회차 표기를 떼어 만든다. 규칙으로 안 되면 enrich/judge.py (LLM)
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import cache
from pathlib import Path
from typing import Any

from .raw_store import REPO_ROOT

GENRE_MAP_PATH = REPO_ROOT / "data" / "sample" / "genre_map.json"
UNKNOWN_GENRE = "기타"


@dataclass
class ChannelDraft:
    id: str  # 출처의 채널 ID (U+: urcBrdCntrTvChnlId)
    number: int | None  # U+ 채널 번호 (리모컨 번호). 지역 방송은 같은 번호를 나눠 씀
    name: str
    genre: str = ""  # 채널 장르 (출처 원문, 예: "지상파/종편")
    is_candidate: bool = False  # 하루표 후보 채널인지. 고르는 규칙은 다음 이슈


@dataclass
class ProgramDraft:
    """방송 한 편의 공통 모양. 앞쪽 칸 이름은 models/db.py Program 과 같게."""

    channel_id: str
    title: str  # 받은 그대로의 제목
    start: datetime
    end: datetime | None  # U+ 는 그날 마지막 방송의 끝을 모름
    genres: list[str] = field(default_factory=list)  # 표준 장르, 첫 번째가 대표 장르
    cast: list[str] = field(default_factory=list)
    is_new: bool = False
    is_live: bool = False
    series_key: str = ""
    source: str = ""  # 어느 출처에서 왔는지 (uplus / skylife)
    # 아래는 수집 DB(src_programs)에만 저장. 공통 programs 표에는 안 들어감
    clean_title: str = ""  # 회차·부·<재> 표기를 뗀 제목 (series_key 재료)
    episode: int | None = None  # N회
    description: str = ""
    rating: str = ""  # "전체" | "7세" | "12세" | "15세" | "19세"
    raw_genre: str = ""  # 출처의 장르 원문 (U+ 는 장르 코드)
    extra: dict[str, Any] = field(default_factory=dict)  # 부·재방송·화질·자막 등

    @property
    def id(self) -> str:
        return f"{self.channel_id}-{self.start:%Y%m%d-%H%M}"


@cache
def _genre_map(path: Path = GENRE_MAP_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))["genres"]


def to_standard_genre(raw_genre: str | None, title: str) -> str:
    """외부 장르 이름(+제목) → 표준 장르 1개."""
    gmap = _genre_map()
    if raw_genre:
        for std, rule in gmap.items():
            if raw_genre.strip().lower() in (s.lower() for s in rule["synonyms"]):
                return std
    for std, rule in gmap.items():
        if any(k.lower() in title.lower() for k in rule["title_keywords"]):
            return std
    return UNKNOWN_GENRE


# ── 제목 정리 ───────────────────────────────────────────

_RERUN_RE = re.compile(r"\s*[<(]재[>)]\s*$")
_PART_RE = re.compile(r"\s*(?:\[(\d+)부\]|\((\d+)부\)|(?<=\s)(\d+)부)\s*$")
_EPISODE_RE = re.compile(r"\s*(?:\[(\d+)회\]|\((\d+)회\)|\((\d+)\)|(?<=\s)(\d+)회)\s*$")
_NOT_ON_AIR_RE = re.compile(r"^\s*방송\s*시간이\s*아닙니다")


@dataclass
class CleanTitle:
    title: str
    episode: int | None = None
    part: int | None = None
    rerun: bool = False


def _first_int(m: re.Match) -> int:
    return int(next(g for g in m.groups() if g))


def clean_title(raw_title: str) -> CleanTitle:
    """끝의 표기를 순서 상관없이 떼어 낸다. 예: '나의 이방인 [3부]<재>' → ('나의 이방인', 부=3, 재방송)."""
    title, out = raw_title.strip(), CleanTitle(title="")
    changed = True
    while changed:
        changed = False
        if m := _RERUN_RE.search(title):
            out.rerun, title, changed = True, title[: m.start()], True
        if m := _PART_RE.search(title):
            out.part, title, changed = _first_int(m), title[: m.start()], True
        if m := _EPISODE_RE.search(title):
            out.episode, title, changed = _first_int(m), title[: m.start()], True
    out.title = title.strip() or raw_title.strip()
    return out


def is_not_on_air(raw_title: str) -> bool:
    """'방송 시간이 아닙니다(5시부터 방송 예정)' 같은 빈 시간 안내인지."""
    return bool(_NOT_ON_AIR_RE.match(raw_title))


def make_series_key(channel_id: str, title: str) -> str:
    """같은 프로그램의 회차를 묶는 키. title 은 clean_title 로 표기를 뗀 제목."""
    return f"{channel_id}:{title}"


# ── U+ ─────────────────────────────────────────────────

UPLUS_RATING = {"0": "전체", "1": "7세", "2": "12세", "3": "15세", "4": "19세"}


def normalize_uplus_channels(raw: dict[str, Any]) -> list[ChannelDraft]:
    """U+ 채널 목록 원본 → 채널. 장르 코드는 같은 응답의 장르 표로 이름을 붙인다."""
    genre_names = {
        g["urcBrdCntrTvChnlGnreCd"]: g["urcBrdCntrTvChnlGnreNm"] for g in raw.get("brdGnreDtoList", [])
    }
    channels = []
    for ch in raw.get("brdCntrTvChnlIDtoList") or []:
        if not isinstance(ch, dict) or not ch.get("urcBrdCntrTvChnlId"):
            raise TypeError(f"U+ 채널 항목 형식이 아님: {ch!r:.80}")
        no = str(ch.get("urcBrdCntrTvChnlNo", "")).strip()
        channels.append(
            ChannelDraft(
                id=str(ch["urcBrdCntrTvChnlId"]),
                number=int(no) if no.isdigit() else None,
                name=ch.get("urcBrdCntrTvChnlDscr") or ch.get("urcBrdCntrTvChnlNm", ""),
                genre=genre_names.get(ch.get("urcBrdCntrTvChnlGnreCd", ""), ""),
            )
        )
    return channels


def normalize_uplus_schedule(raw: dict[str, Any], channel_id: str, day: date) -> list[ProgramDraft]:
    """U+ 채널 하나의 그날 편성 원본 → 방송. 끝 = 다음 방송 시작, 마지막은 None."""
    items = []
    for p in raw.get("brdCntTvSchIDtoList") or []:
        if not isinstance(p, dict):
            raise TypeError(f"U+ 편성 항목 형식이 아님: {p!r:.80}")
        title = (p.get("brdPgmTitNm") or "").strip()
        if not title or not p.get("epgStrtTme") or is_not_on_air(title):
            continue
        bdate = p.get("brdCntrTvChnlBrdDt") or day.strftime("%Y%m%d")
        start = datetime.strptime(bdate + p["epgStrtTme"], "%Y%m%d%H:%M:%S")
        items.append((start, title, p))
    items.sort(key=lambda x: x[0])

    programs = []
    for i, (start, title, p) in enumerate(items):
        end = items[i + 1][0] if i + 1 < len(items) else None
        ct = clean_title(title)
        extra = {
            k: v
            for k, v in {
                "part": ct.part,
                "rerun": ct.rerun,
                "resolution": p.get("brdPgmRsolNm"),
                "subtitle": p.get("subtBrdYn") == "Y",
                "description_video": p.get("explBrdYn") == "Y",
                "sign_language": p.get("silaBrdYn") == "Y",
            }.items()
            if v not in (None, False)
        }
        programs.append(
            ProgramDraft(
                channel_id=channel_id,
                title=title,
                start=start,
                end=end,
                genres=[to_standard_genre(None, ct.title)],
                series_key=make_series_key(channel_id, ct.title),
                source="uplus",
                clean_title=ct.title,
                episode=ct.episode,
                description=(p.get("brdPgmDscr") or "").strip(),
                rating=UPLUS_RATING.get(str(p.get("brdWtchAgeGrdCd")), ""),
                raw_genre=str(p.get("urcBrdCntrTvSchdGnreCd") or ""),
                extra=extra,
            )
        )
    return programs


def normalize_skylife(raw: dict[str, Any]) -> list[ProgramDraft]:
    """스카이라이프 원본 → 방송. 편성표 주소가 바뀌어 아직 구현 전 (이슈 #29)."""
    raise NotImplementedError("스카이라이프는 새 주소를 찾은 뒤 구현 (이슈 #29)")
