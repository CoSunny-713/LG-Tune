"""시리즈 묶기: src_programs → series 표, src_programs.series_id 연결.

키 규칙 (이슈 #31 결정)
- 기본: **핵심 제목만, 채널 무관** → 'title:<비교용 제목>'
  지역 방송·재방 채널에 같은 프로그램이 나와도 한 시리즈 (예: '나는 자연인이다')
- 흔한 제목(GENERIC_TITLES)이나 너무 짧은 제목은 합치지 않고 채널 계열별로 → 'ch:<채널 계열>:<비교용 제목>'
  (애매하면 나눠 둔다. 나중에 LLM·사람이 합칠 수 있음)
- 비교용 제목 = 핵심 제목(titles.clean_title)에서 띄어쓰기·문장부호를 빼고 소문자
- 채널 계열 = 같은 번호를 나눠 쓰는 지역 방송의 서울 이름 (예: '대전 KBS1' → 'KBS1')

묶기 전에 저장된 원래 제목(raw_title)으로 제목 정리를 다시 해서, 정리 규칙이 바뀌어도 옛 줄까지 맞춘다.
"""

import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .collect_db import CollectRun, Series, SrcChannel, SrcProgram, upsert
from .titles import clean_title

# ── 고칠 수 있는 목록 ──────────────────────────────────

# 여러 채널에서 서로 다른 프로그램이 같은 이름을 쓸 수 있는 흔한 제목 (비교용 제목으로 비교)
GENERIC_TITLES = {
    "뉴스",
    "종합뉴스",
    "뉴스특보",
    "주요뉴스",
    "정오뉴스",
    "날씨",
    "영화",
    "특선영화",
    "주말영화",
    "명화극장",
    "애니메이션",
    "만화",
    "드라마",
    "다큐",
    "특선다큐",
    "다큐멘터리",
    "스포츠",
    "중계방송",
    "특집",
    "광고",
    "정보",
    "생활정보",
    "인포머셜",
    "정규방송",
}
MIN_TITLE_LEN = 3  # 비교용 제목이 이보다 짧으면 흔한 제목처럼 채널 계열별로 나눈다

# ── 규칙 ──────────────────────────────────────────────

_PUNCT = re.compile(r"[\s·•ㆍ,.:;!?~'\"`\-–—_/\\|()\[\]{}<>「」『』《》〈〉“”‘’]+")
# 제목 정리 때 extra 에 들어가는 칸 (다시 정리할 때 바꿔 끼움). 화질·자막방송 같은 칸은 그대로 둠
TITLE_EXTRA_KEYS = {
    "part",
    "rerun",
    "final",
    "first",
    "subtitle",
    "labels",
    "label",
    "label_role",
    "lang",
    "region",
    "episode_range",
    "part_range",
    "slot",
    "tags",
}


def compare_key(title: str) -> str:
    """비교용 제목: 띄어쓰기·문장부호 제거, 소문자. '나는 자연인이다!' → '나는자연인이다'."""
    return _PUNCT.sub("", title).lower()


def is_generic(key: str) -> bool:
    return key in GENERIC_TITLES or len(key) < MIN_TITLE_LEN


def series_key(core_title: str, family: str) -> str:
    key = compare_key(core_title) or core_title
    return f"ch:{family}:{key}" if is_generic(key) else f"title:{key}"


def channel_families(channels: list[SrcChannel]) -> dict[str, str]:
    """채널 ID → 채널 계열 이름. 같은 번호에서 '<지역> <이름>' 이면 <이름>, 아니면 자기 이름."""
    by_no: dict[int | None, list[str]] = defaultdict(list)
    for c in channels:
        by_no[c.number].append(c.name)
    fam = {}
    for c in channels:
        base = c.name
        if c.number is not None:
            for other in sorted(by_no[c.number], key=len):
                if other != c.name and c.name.endswith(" " + other):
                    base = other
                    break
        fam[c.src_id] = base
    return fam


@dataclass
class SeriesStats:
    programs: int = 0
    series: int = 0
    split_generic: int = 0  # 흔한/짧은 제목이라 채널 계열별로 나눈 시리즈 수
    unknown_label: int = 0  # 떼지 않은 앞 꼬리표가 있는 방송 수 (label_role='모름')
    unlinked: int = 0  # 묶기 뒤에도 series_id 가 빈 방송 수 (0 이어야 정상)


def assign_series(collect: Session, source: str = "uplus", run_id: int | None = None) -> SeriesStats:
    """그 출처의 모든 방송을 다시 정리·묶어 series 표와 series_id 를 채운다 (몇 번 돌려도 같은 결과).

    run_id 를 주면 그 수집 실행 기록(collect_runs.counts["series"])에 결과를 남긴다.
    """
    channels = list(collect.scalars(select(SrcChannel).where(SrcChannel.source == source)))
    fam = channel_families(channels)
    programs = list(collect.scalars(select(SrcProgram).where(SrcProgram.source == source)))

    stats = SeriesStats(programs=len(programs))
    keys: dict[int, str] = {}
    titles: dict[str, Counter] = defaultdict(Counter)
    for p in programs:
        ct = clean_title(p.raw_title)
        p.title, p.episode = ct.title, ct.episode
        old = p.extra or {}
        kept = {k: v for k, v in old.items() if k not in TITLE_EXTRA_KEYS}
        if old.get("subtitle") is True:  # #30 때는 자막방송 여부를 subtitle=True 로 저장했음 → 옮김
            kept.setdefault("closed_caption", True)
        p.extra = kept | ct.extra()
        if ct.label:
            stats.unknown_label += 1
        key = series_key(ct.title, fam.get(p.src_channel_id, p.src_channel_id))
        keys[p.id] = key
        titles[key][ct.title] += 1
    collect.flush()

    upsert(
        collect,
        Series,
        [{"series_key": k, "title": c.most_common(1)[0][0]} for k, c in titles.items()],
        keys=["series_key"],
    )
    ids = dict(collect.execute(select(Series.series_key, Series.id)).all())
    for p in programs:
        p.series_id = ids[keys[p.id]]
    collect.commit()

    stats.series = len(titles)
    stats.split_generic = sum(k.startswith("ch:") for k in titles)
    stats.unlinked = collect.scalar(
        select(func.count())
        .select_from(SrcProgram)
        .where(SrcProgram.source == source, SrcProgram.series_id.is_(None))
    )
    if run_id is not None and (run := collect.get(CollectRun, run_id)) is not None:
        run.counts = {**(run.counts or {}), "series": asdict(stats)}
        collect.commit()
    return stats
