"""진열대 넣기: 수집 DB 의 후보 채널 편성 → 공통 DB channels·programs (엔진이 보는 표).

- `--load` 를 줄 때만 부른다. 고른 날짜 범위의 programs 만 바꾸고(그 날짜 방송을 지우고 새로 넣음),
  seniors·watch_logs 등 다른 표와 범위 밖 날짜는 그대로 둔다.
- 표 모양은 그대로 (models/db.py). channels.id = U+ 채널 이름 (예: 'KBS1'), 후보 채널만 넣는다.
- programs
  - title = 정리한 제목, series_key = series.py 의 시리즈 키, cast = [] (출연진은 다음 단계)
  - 장르 = 제목 키워드(genre_map) → 채널 장르(CHANNEL_GENRE_TO_STANDARD) → '기타'
  - end = 같은 채널 다음 방송 시작(다음 날 첫 방송까지 봄). 다음 방송을 모르면 시작 + ESTIMATED_MINUTES (추정)
  - is_live = '(생)'·'<생>' 표시가 있을 때만. is_new 는 규칙으로 알 수 없어 False (모름)
  - '방송 시간이 아닙니다'·'성인 유료 채널' 같은 안내 항목은 넣지 않는다 (앞 방송의 끝은 안내 시작 시각)
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.db import Channel, Program

from .collect_db import Series, SrcChannel, SrcProgram
from .normalize import UNKNOWN_GENRE, to_standard_genre
from .series import compare_key
from .titles import is_not_on_air

# ── 고칠 수 있는 표 ────────────────────────────────────

# U+ 채널 장르 → 표준 장르 (제목 키워드로 못 정했을 때). 지상파/종편은 채널만으로 알 수 없어 기타
CHANNEL_GENRE_TO_STANDARD = {
    "뉴스/경제": "뉴스",
    "영화": "영화",
    "스포츠/취미": "스포츠",
    "교양/다큐": "다큐",
    "여성/오락": "예능",
    "공공/종교": "교양",
    "어린이/교육": "교양",
}
ESTIMATED_MINUTES = 60  # 다음 방송을 모를 때 끝 시각 추정

# ── 규칙 ──────────────────────────────────────────────


@dataclass
class LoadStats:
    channels: int = 0
    programs_by_day: dict[str, int] = field(default_factory=dict)
    genres: Counter = field(default_factory=Counter)
    estimated_end: int = 0  # 끝 시각을 추정한 방송 수

    @property
    def programs(self) -> int:
        return sum(self.programs_by_day.values())


def standard_genre(title: str, channel_genre: str) -> str:
    """제목 키워드 → 채널 장르 → 기타."""
    g = to_standard_genre(None, title)
    if g != UNKNOWN_GENRE:
        return g
    return CHANNEL_GENRE_TO_STANDARD.get(channel_genre, UNKNOWN_GENRE)


def load_shelf(
    collect: Session, session: Session, first_day: date, last_day: date, source: str = "uplus"
) -> LoadStats:
    """first_day ~ last_day 의 후보 채널 편성을 공통 DB 에 넣는다 (그 날짜 programs 는 바꿔치기)."""
    if last_day < first_day:
        raise ValueError(f"날짜 범위가 거꾸로임: {first_day} ~ {last_day}")
    lo = datetime.combine(first_day, datetime.min.time())
    hi = datetime.combine(last_day + timedelta(days=1), datetime.min.time())

    cands = list(
        collect.scalars(
            select(SrcChannel).where(SrcChannel.source == source, SrcChannel.is_candidate.is_(True))
        )
    )
    if dup := [n for n, k in Counter(c.name for c in cands).items() if k > 1]:
        raise ValueError(f"후보 채널 이름이 겹쳐 channels.id 로 쓸 수 없음: {dup}")
    by_src = {c.src_id: c for c in cands}

    # 끝 시각 계산용으로 범위 다음 날까지 읽는다
    rows = collect.scalars(
        select(SrcProgram)
        .where(
            SrcProgram.source == source,
            SrcProgram.src_channel_id.in_(by_src),
            SrcProgram.start >= lo,
            SrcProgram.start < hi + timedelta(days=1),
        )
        .order_by(SrcProgram.src_channel_id, SrcProgram.start)
    ).all()
    series_keys = dict(collect.execute(select(Series.id, Series.series_key)).all())
    per_channel: dict[str, list[SrcProgram]] = defaultdict(list)
    for p in rows:
        per_channel[p.src_channel_id].append(p)

    stats = LoadStats(channels=len(cands))
    session.execute(delete(Program).where(Program.start >= lo, Program.start < hi))
    for c in cands:
        session.merge(Channel(id=c.name, number=c.number or 0, name=c.name))

    ids: set[str] = set()
    for src_id, plist in per_channel.items():
        ch = by_src[src_id]
        for i, p in enumerate(plist):
            if p.start >= hi:
                break
            if is_not_on_air(p.raw_title):  # 안내 항목(옛 수집분에 남아 있을 수 있음)은 넣지 않음
                continue
            nxt = plist[i + 1].start if i + 1 < len(plist) else None
            end = nxt or p.start + timedelta(minutes=ESTIMATED_MINUTES)
            if nxt is None:
                stats.estimated_end += 1
            genre = standard_genre(p.title, ch.genre)
            pid = f"{ch.name}-{p.start:%Y%m%d-%H%M}"
            while pid in ids:  # 같은 분에 두 편 (드묾)
                pid += "+"
            ids.add(pid)
            extra = p.extra or {}
            session.add(
                Program(
                    id=pid,
                    channel_id=ch.name,
                    title=p.title,
                    series_key=series_keys.get(p.series_id) or f"title:{compare_key(p.title)}",
                    genre=genre,
                    genres=[genre],
                    start=p.start,
                    end=end,
                    cast=[],
                    is_new=False,
                    is_live="생" in (extra.get("tags") or []),
                )
            )
            day = p.start.date().isoformat()
            stats.programs_by_day[day] = stats.programs_by_day.get(day, 0) + 1
            stats.genres[genre] += 1
    session.commit()
    return stats
