"""출처마다 다른 원본 → 공통 모양(ChannelDraft·ProgramDraft).

- U+ 는 시작 시각만 있음 → 끝 = 같은 채널 다음 방송의 시작 (그날 마지막 방송은 모름 = None)
- 제목 정리 규칙은 titles.py (회차·부·<재>·부제·꼬리표·언어·지역·최종회 등). 뗀 부분은 extra 에 남김
- "방송 시간이 아닙니다"·"성인 유료 채널" 같은 안내는 방송이 아니므로 건너뛴다
- series_key 는 여기서는 임시값. 실제 묶기는 series.py (채널 무관, 핵심 제목 기준)
- 장르는 data/sample/genre_map.json 의 표준 장르로 바꾼다
  (1) 장르 이름이 동의어 중 하나면 그 표준 장르 (2) 아니면 제목 키워드로 추정 (3) 그래도 없으면 "기타"
- series_key(회차 묶음)는 제목에서 회차 표기를 떼어 만든다. 규칙으로 안 되면 enrich/judge.py (LLM)
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import cache
from pathlib import Path
from typing import Any

from .raw_store import REPO_ROOT
from .titles import CleanTitle, clean_title, is_not_on_air  # noqa: F401 (다른 곳에서 normalize 를 통해 씀)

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


def normalize_uplus_schedule(
    raw: dict[str, Any], channel_id: str, day: date, stats: dict[str, int] | None = None
) -> list[ProgramDraft]:
    """U+ 채널 하나의 그날 편성 원본 → 방송.

    끝 = 다음 방송 시작. 단 그 사이에 안내 항목('방송 시간이 아닙니다' 등)이 있으면 안내 시작에서 끝남
    (안내 = 방송 공백, 안내 자체는 넣지 않음). 그날 마지막 방송은 None.
    stats 를 주면 건너뛴 항목 수를 센다: no_start(시작 시각 없음), other_day(요청 날짜와 다른 항목).
    """
    items, breaks, no_start, other_day = [], [], 0, 0
    want = day.strftime("%Y%m%d")
    for p in raw.get("brdCntTvSchIDtoList") or []:
        if not isinstance(p, dict):
            raise TypeError(f"U+ 편성 항목 형식이 아님: {p!r:.80}")
        title = (p.get("brdPgmTitNm") or "").strip()
        if not title:
            continue
        bdate = p.get("brdCntrTvChnlBrdDt") or want
        if bdate != want:  # 요청한 날짜와 다른 항목은 넣지 않음 (날짜 검사를 시각 검사보다 먼저)
            other_day += 1
            continue
        if not p.get("epgStrtTme"):
            if not is_not_on_air(title):
                no_start += 1
            continue
        start = datetime.strptime(bdate + p["epgStrtTme"], "%Y%m%d%H:%M:%S")
        if is_not_on_air(title):
            breaks.append(start)  # 방송 공백의 시작
            continue
        items.append((start, title, p))
    if stats is not None:
        stats["no_start"] = no_start
        stats["other_day"] = other_day
    if no_start and not items:
        # 방송 항목은 왔는데 시작 시각이 하나도 없음 → 응답 이상. 빈 편성으로 보면 옛 편성을 지워 버린다
        raise ValueError(f"채널 {channel_id}: 방송 {no_start}편 모두 시작 시각 없음")
    items.sort(key=lambda x: x[0])
    breaks.sort()

    programs = []
    for i, (start, title, p) in enumerate(items):
        nxt = items[i + 1][0] if i + 1 < len(items) else None
        gap = next((b for b in breaks if b > start), None)
        end = min(t for t in (nxt, gap) if t is not None) if (nxt or gap) else None
        ct = clean_title(title)
        extra = ct.extra() | {
            k: v
            for k, v in {
                "resolution": p.get("brdPgmRsolNm"),
                "closed_caption": p.get("subtBrdYn") == "Y",  # 자막 방송 (부제 subtitle 과 다름)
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
