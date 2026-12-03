"""가상 세계: 편성표 14일 + 가상 어르신 + 시청 기록 (학습 시험용, numpy).

sim.py(28일·유형 6개)와 따로 둔 이유: 여기는 ① 채널 200개 넘는 편성표를 수백 명이 14일 살아야 해서 배열로 계산하고
② 엔진이 모르는 요인을 일부러 심는다 (hidden=True). 엔진 점수식(config.WEIGHTS)은 쓰지 않는다.

숨긴 요인 (hidden=True 일 때만. False 면 장르·시리즈·출연자 취향만 = sim.py 와 같은 계열)
- 취향 묶음: 어르신 10부류. 같은 부류는 장르·즐겨 보는 채널·시리즈가 겹친다 (여러 집에서 배울 거리)
- 채널 인기: 번호가 앞인 채널(지상파·종편)을 더 자주 고름
- 즐겨 보는 채널 (장르와 무관), 시간대·주말에 달라지는 장르, 날마다 같은 시각 챙겨 보는 방송(약속 시청)
- 변덕: 그날의 기분(하루 한 장르가 당김), 물림(같은 장르를 오래 보면 덜 고름), 우연 시청, 막 시작한 방송을 더 고름

같은 seed → 같은 사람·같은 기록.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np

from ...models.db import Program, Senior, WatchLog
from .. import config
from ..enrich.rules import by_channel, by_title, is_unknown
from ..sim import HABITS, WAKE_SLEEP

FIRST_DAY = date(2026, 12, 1)  # 화요일
DAYS = 14
MIN_PROGRAM_MIN = 10  # 이보다 짧은 방송(안내·광고성)은 세계에서 뺌
MIN_LEFT_MIN = 5  # 고를 때 남은 시간이 이보다 짧은 방송은 후보 아님
BANDS = [(a, b) for _, a, b in config.TIME_BANDS]  # 아침·낮·저녁·밤
N_ARCHETYPES = 10

# PR 49(D94)의 숨김 채널과 같은 목록. 그 PR 이 합쳐지면 config 값을 그대로 씀
_HIDDEN_FALLBACK = frozenset(
    [
        "CNN International",
        "CNN US",
        "BBC News",
        "CNBC",
        "블룸버그",
        "CGTN",
        "CCTV4",
        "NHK World-JAPAN",
        "NHK World Premium",
        "TV5몽드",
        "아리랑TV",
        "EBS English",
        "EBS+1",
        "EBS+2",
        "방송대학TV",
    ]
)
HIDDEN_CHANNELS = getattr(config, "HIDDEN_CHANNELS", _HIDDEN_FALLBACK)


# ───────── 요인 세기의 근거 (D96) ─────────
# 공개 통계에 맞춘 것과, 근거를 못 찾아 가정으로 둔 것을 나눠 적는다. 결과 문서의 표도 이 목록에서 나온다.
CALIBRATION = [
    # (요인, 값, 근거)
    (
        "하루 시청 시간",
        "평균 약 3시간 30분 (1시간~6시간 10분)",
        "통계청 2025 고령자 통계: 방송 시청 하루 3시간 30분",
    ),
    (
        "채널 쏠림",
        "지상파 5 + 종편 4 채널이 시청의 약 65%",
        "방미통위 2024년도 시청점유율: KBS 20.9·MBC 11.0·SBS 7.6·EBS 1.9·TV조선 7.4·JTBC 6.1·채널A 4.9·MBN 4.8%"
        + " (전 연령·계열 채널 포함 값. 고령층만의 값은 못 찾음)",
    ),
    (
        "보는 채널 수",
        "14일 동안 15~20개",
        "닐슨 2016(미국): 50세 이상은 한 달에 22.4개 채널 시청 (받는 채널 206개). 한국 값은 못 찾음",
    ),
    (
        "틀어 두는 관성 (방송이 끝나도 채널 그대로)",
        "40~85%, 다음 방송이 안 맞으면 절반",
        "근거 없음, 가정값 (물려받기 효과는 연구로 확인되나 비율은 못 찾음)",
    ),
    ("켜면 마지막 채널 그대로 보기", "30~70%", "근거 없음, 가정값"),
    ("자동으로 넘어간 방송을 그대로 볼 확률", "관성 + (1 − 관성) × 그 방송 선호 순위⁴", "근거 없음, 가정값"),
    (
        "장르 취향 분포·취향 묶음 10부류",
        "장르 1~3개에 몰림",
        "근거 없음, 가정값 (고령층 장르별 시청 비중 공개 표 못 찾음)",
    ),
    ("약속 시청·그날 기분·물림·우연 시청", "앞 실험과 같음", "근거 없음, 가정값"),
]
# 방미통위 2024년도 시청점유율(%)을 대표 채널에 그대로 줌 (KBS 는 1·2 에 반씩, CJ ENM·스카이라이프 계열은 아래처럼 — 나누는 비율은 가정)
CHANNEL_SHARE = {
    "KBS1": 10.43, "KBS2": 10.43, "MBC": 10.98, "SBS": 7.55, "EBS1": 1.86,
    "TV조선": 7.44, "JTBC": 6.15, "채널A": 4.88, "MBN": 4.75,
    "YTN": 3.46, "연합뉴스TV": 3.29, "tvN": 5.5, "ENA": 3.69,
}  # fmt: skip
OTHER_SHARE = 100.0 - sum(CHANNEL_SHARE.values())  # 나머지 채널 전체 몫 (번호가 앞일수록 조금 더)
MAIN_CHANNELS = ("KBS1", "KBS2", "MBC", "SBS", "EBS1", "TV조선", "JTBC", "채널A", "MBN")
POP_POWER = 1.15  # 채널 점유율을 따르는 세기 (실제 쏠림이 위 65% 근처가 되게 맞춘 값)


def channel_popularity(channels: list[str]) -> np.ndarray:
    rest = [i for i, c in enumerate(channels) if c not in CHANNEL_SHARE]
    decay = np.asarray([(1.0 + k / 20.0) ** -1.0 for k in range(len(rest))])
    pop = np.zeros(len(channels))
    for i, c in enumerate(channels):
        pop[i] = CHANNEL_SHARE.get(c, 0.0)
    if rest:
        pop[rest] = OTHER_SHARE * decay / decay.sum()
    if pop.sum() <= 0:
        pop[:] = 1.0
    return pop / pop.sum()


# ───────── 편성표 ─────────


def rows_from_db(path: str) -> tuple[list[dict], dict[str, int]]:
    """팀 수집 편성표(SQLite) → 방송 줄 + 채널 번호. 읽기만 한다."""
    import json

    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    numbers = {cid: num for cid, num in con.execute("select id, number from channels")}
    rows = [
        {
            "channel_id": ch,
            "title": title,
            "series_key": key,
            "genre": genre,
            "start": datetime.fromisoformat(start),
            "end": datetime.fromisoformat(end),
            "cast": json.loads(cast or "[]"),
        }
        for ch, title, key, genre, start, end, cast in con.execute(
            'select channel_id, title, series_key, genre, start, "end", "cast" from programs'
        )
    ]
    con.close()
    return rows, numbers


def rows_from_snapshot() -> tuple[list[dict], dict[str, int]]:
    """저장소에 든 실제 편성표 스냅샷(26채널·4일). 팀 DB 가 없을 때·테스트용."""
    from ..epg_snapshot import read_snapshot

    snap = read_snapshot()
    numbers = {c["id"]: c.get("number") or 999 for c in snap["channels"]}
    rows = [
        {
            "channel_id": r["channel_id"],
            "title": r["title"],
            "series_key": r["series_key"],
            "genre": r["genre"],
            "start": datetime.fromisoformat(r["start"]),
            "end": datetime.fromisoformat(r["end"]),
            "cast": list(r.get("cast") or []),
        }
        for r in snap["programs"]
    ]
    return rows, numbers


def _fill_genres(rows: list[dict]) -> None:
    """장르 모름(교양·기타)을 제목·채널 규칙으로 채움 (enrich 의 규칙 단계와 같음, LLM 없음)."""
    channels_of: dict[str, set[str]] = {}
    for r in rows:
        channels_of.setdefault(r["series_key"], set()).add(r["channel_id"])
    for r in rows:
        if is_unknown(r["genre"]):
            guess = by_title(r["title"]) or by_channel(sorted(channels_of[r["series_key"]]))
            if guess:
                r["genre"] = guess.genre


@dataclass
class World:
    days: list[date]
    channels: list[str]
    series: list[str]
    genres: list[str]
    cast: list[str]
    programs: list[Program]  # 엔진에 넘길 방송 (아래 배열과 같은 순서)
    ch: np.ndarray  # 방송 → 채널 번호
    se: np.ndarray  # 방송 → 시리즈 번호
    ge: np.ndarray  # 방송 → 장르 번호
    start: np.ndarray  # 첫날 0시부터 분
    end: np.ndarray
    day: np.ndarray  # 방송 → 며칠째 (0부터)
    cast_of: list[tuple[int, ...]]
    by_day: list[np.ndarray]  # 며칠째 → 그날 방송 번호들
    ch_pop: np.ndarray  # 채널 인기 (공개 시청점유율에 맞춘 숨긴 값, 합 1)
    daily: list[tuple[int, int, int]] = field(
        default_factory=list
    )  # 날마다 같은 시각에 하는 (시리즈, 채널, 시)

    def when(self, minute: float) -> datetime:
        return datetime.combine(self.days[0], datetime.min.time()) + timedelta(minutes=float(minute))

    def airing(self, d: int, t: float, min_left: float = MIN_LEFT_MIN) -> np.ndarray:
        idx = self.by_day[d]
        return idx[(self.start[idx] <= t) & (self.end[idx] - t >= min_left)]


def _source_day(day: date, src_days: list[date]) -> date:
    """요일 맞추기: 같은 요일이 있으면 그날, 일요일 → 토요일, 그 밖(월요일 등) → 수요일 (없으면 돌아가며)."""
    by_wd = {d.weekday(): d for d in src_days}
    wd = day.weekday()
    for want in (wd, 5 if wd == 6 else 2):
        if want in by_wd:
            return by_wd[want]
    return src_days[(day - FIRST_DAY).days % len(src_days)]


def build_world(
    rows: list[dict], numbers: dict[str, int], days: int = DAYS, first_day: date = FIRST_DAY
) -> World:
    """닷새치 편성표를 요일 맞춰 days 일로 늘림. 숨김 채널·아주 짧은 방송은 뺌, 자정 넘는 방송은 자정에서 자름."""
    rows = [dict(r) for r in rows if r["channel_id"] not in HIDDEN_CHANNELS]
    _fill_genres(rows)
    src_days = sorted({r["start"].date() for r in rows})
    by_src: dict[date, list[dict]] = {d: [] for d in src_days}
    for r in rows:
        by_src[r["start"].date()].append(r)
    channels = sorted({r["channel_id"] for r in rows}, key=lambda c: (numbers.get(c, 999), c))
    series = sorted({r["series_key"] for r in rows})
    genres = sorted({r["genre"] for r in rows})
    cast = sorted({c for r in rows for c in r["cast"]})
    ci = {c: i for i, c in enumerate(channels)}
    si = {s: i for i, s in enumerate(series)}
    gi = {g: i for i, g in enumerate(genres)}
    ki = {c: i for i, c in enumerate(cast)}
    programs, ch, se, ge, st, en, dy, cast_of = [], [], [], [], [], [], [], []
    day0 = datetime.combine(first_day, datetime.min.time())
    for n in range(days):
        day = first_day + timedelta(days=n)
        src = _source_day(day, src_days)
        shift = day - src
        midnight = datetime.combine(day + timedelta(days=1), datetime.min.time())
        for r in sorted(by_src[src], key=lambda r: (r["start"], r["channel_id"])):
            start, end = r["start"] + shift, min(r["end"] + shift, midnight)
            if (end - start).total_seconds() < MIN_PROGRAM_MIN * 60:
                continue
            programs.append(
                Program(
                    id=f"{r['channel_id']}-{start:%Y%m%d-%H%M}",
                    channel_id=r["channel_id"],
                    title=r["title"],
                    series_key=r["series_key"],
                    genre=r["genre"],
                    genres=[r["genre"]],
                    start=start,
                    end=end,
                    cast=list(r["cast"]),
                    cast_roles={},
                    episode=None,
                    is_new=False,
                    is_live=False,
                )
            )
            ch.append(ci[r["channel_id"]])
            se.append(si[r["series_key"]])
            ge.append(gi[r["genre"]])
            st.append(int((start - day0).total_seconds() // 60))
            en.append(int((end - day0).total_seconds() // 60))
            dy.append(n)
            cast_of.append(tuple(ki[c] for c in r["cast"]))
    arr = lambda x: np.asarray(x, dtype=np.int32)
    dy_a = arr(dy)
    w = World(
        days=[first_day + timedelta(days=n) for n in range(days)],
        channels=channels,
        series=series,
        genres=genres,
        cast=cast,
        programs=programs,
        ch=arr(ch),
        se=arr(se),
        ge=arr(ge),
        start=arr(st),
        end=arr(en),
        day=dy_a,
        cast_of=cast_of,
        by_day=[np.flatnonzero(dy_a == n) for n in range(days)],
        ch_pop=channel_popularity(channels),
    )
    # 날마다 같은 시각에 하는 방송 (약속 시청 후보): 같은 (시리즈, 채널, 시)가 열흘 넘게 나옴
    seen: dict[tuple[int, int, int], set[int]] = {}
    for i in range(len(programs)):
        if w.end[i] - w.start[i] >= 20:
            seen.setdefault((int(w.se[i]), int(w.ch[i]), int(w.start[i] % 1440 // 60)), set()).add(
                int(w.day[i])
            )
    w.daily = sorted(k for k, ds in seen.items() if len(ds) >= days * 0.7)
    return w


# ───────── 가상 어르신 ─────────


@dataclass
class Persona:
    uid: int
    senior: Senior
    archetype: int
    genre: np.ndarray  # 숨긴 장르 취향 (합 1)
    band_tilt: np.ndarray | None  # (시간대 4, 장르) 곱하는 값
    weekend_tilt: np.ndarray | None  # (장르) 주말에 곱하는 값
    fav_series: dict[int, float]
    fav_cast: dict[int, float]
    fav_ch: dict[int, float]
    routines: list[tuple[int, int, int, float]]  # (시리즈, 채널, 시, 지키는 확률)
    habit: str
    daily_minutes: float
    stickiness: float
    noise: float
    early_exit: float
    off_day: float
    pop_power: float  # 채널 인기를 따르는 정도
    open_stay: float  # TV 를 켰을 때 마지막에 보던 채널을 그대로 볼 확률 (관성)
    mood_p: float  # 그날 기분이 생길 확률
    events: list[tuple] = field(default_factory=list)  # 아래 simulate 참고


@dataclass
class Event:
    """시청 한 건. how: chosen·plan·continued.
    천장 계산용 (직접 고른 것만): true = 숨긴 것을 다 알 때, taste = 취향·습관은 알지만 그날 기분·물림은 모를 때.
    (그 방송보다 확률이 높은 후보 수, 확률이 같은 후보 수 — 자기 포함). 같은 확률끼리는 공평하게 나눠 채점한다."""

    d: int
    t: float
    p: int
    watched: float
    how: str
    reason: str
    true: tuple[int, int] = (0, 1)
    taste: tuple[int, int] = (0, 1)


def _focused(rng: np.random.Generator, n: int, focus: int, pool: np.ndarray | None = None) -> np.ndarray:
    """장르 무게: focus 개에 몰림."""
    w = rng.uniform(0.0, 0.3, n)
    p = pool / pool.sum() if pool is not None else None
    w[rng.choice(n, size=min(focus, n), replace=False, p=p)] = rng.uniform(3.0, 6.0, min(focus, n))
    return w / w.sum()


def make_personas(world: World, n: int, seed: int = 0, hidden: bool = True) -> list[Persona]:
    rng = np.random.default_rng([seed, 1 if hidden else 0])
    G, C = len(world.genres), len(world.channels)
    airtime = np.bincount(world.ge, weights=(world.end - world.start), minlength=G).astype(float)
    genre_pool = np.sqrt(airtime / airtime.sum()) + 0.02  # 방송이 거의 없는 장르가 취향으로 뽑히는 일을 줄임
    series_min = np.bincount(world.se, weights=(world.end - world.start), minlength=len(world.series))
    series_genre = np.zeros(len(world.series), dtype=np.int32)
    series_genre[world.se] = world.ge
    series_ch = np.zeros(len(world.series), dtype=np.int32)
    series_ch[world.se] = world.ch
    cast_pool = np.asarray(sorted({k for ks in world.cast_of for k in ks}), dtype=np.int32)

    def pick_series(g: np.ndarray, k: int) -> list[int]:
        w = (g[series_genre] ** 2) * np.sqrt(series_min) * world.ch_pop[series_ch] ** (0.5 if hidden else 0.0)
        return [int(x) for x in rng.choice(len(w), size=k, replace=False, p=w / w.sum())]

    arche = []
    for _ in range(N_ARCHETYPES):
        g = _focused(rng, G, int(rng.integers(2, 4)), genre_pool)
        pop = world.ch_pop / world.ch_pop.sum()
        arche.append((g, pick_series(g, 12), [int(x) for x in rng.choice(C, size=6, replace=False, p=pop)]))

    habits = sorted(HABITS)
    out = []
    for uid in range(n):
        a = int(rng.integers(N_ARCHETYPES))
        own = _focused(rng, G, int(rng.integers(1, 4)), genre_pool)
        g = 0.55 * arche[a][0] + 0.45 * own if hidden else own
        g = g / g.sum()
        fav_series = {s: float(rng.uniform(4, 8)) for s in pick_series(g, int(rng.integers(1, 4)))}
        fav_cast = {
            int(k): float(rng.uniform(2, 3))
            for k in (
                rng.choice(cast_pool, size=int(rng.integers(0, 3)), replace=False) if len(cast_pool) else []
            )
        }
        fav_ch: dict[int, float] = {}
        band_tilt = weekend_tilt = None
        routines: list[tuple[int, int, int, float]] = []
        habit = habits[int(rng.integers(len(habits)))]
        if hidden:
            for s in rng.choice(arche[a][1], size=2, replace=False):
                fav_series[int(s)] = float(rng.uniform(4, 8))
            pop = world.ch_pop / world.ch_pop.sum()
            own_ch = rng.choice(C, size=int(rng.integers(1, 4)), replace=False, p=pop)
            for c in [*rng.choice(arche[a][2], size=2, replace=False), *own_ch]:
                fav_ch[int(c)] = float(rng.uniform(3, 6))
            if rng.random() < 0.35:
                band_tilt = np.ones((len(BANDS), G))
                for b in range(len(BANDS)):
                    band_tilt[b, int(rng.integers(G))] = 3.0
            if rng.random() < 0.3:
                weekend_tilt = np.ones(G)
                weekend_tilt[int(rng.integers(G))] = 2.5
            on_hours = {h for h, v in HABITS[habit].items() if v > 0}
            cands = [k for k in world.daily if k[2] in on_hours]
            if cands:
                w = np.asarray(
                    [g[series_genre[s]] * world.ch_pop[c] * (3 if c in fav_ch else 1) for s, c, _ in cands]
                )
                k = int(rng.choice(3, p=[0.3, 0.45, 0.25]))
                if w.sum() > 0 and k:
                    for j in rng.choice(len(cands), size=min(k, len(cands)), replace=False, p=w / w.sum()):
                        routines.append((*cands[int(j)], float(rng.uniform(0.6, 0.9))))
        top2 = [int(x) for x in np.argsort(-g)[:2]]
        if rng.random() < 0.3:  # 가족이 고른 관심사: 상위 2개, 가끔 하나 틀림 (sim.py 와 같은 가정)
            top2[1] = int(rng.choice([x for x in range(G) if x not in top2]))
        wake, sleep = WAKE_SLEEP[habit]
        senior = Senior(
            id=f"ml-{'h' if hidden else 'p'}{seed}-{uid}",
            name=f"가상 어르신 {uid}",
            age=int(rng.integers(65, 92)),
            wake_time=wake,
            sleep_time=sleep,
            pref_source="child",
            seed_prefs={"series": [], "cast": [], "genres": [world.genres[x] for x in top2]},
            family_picks=[],
            fixed_breaks=[],
        )
        p = Persona(
            uid=uid,
            senior=senior,
            archetype=a,
            genre=g,
            band_tilt=band_tilt,
            weekend_tilt=weekend_tilt,
            fav_series=fav_series,
            fav_cast=fav_cast,
            fav_ch=fav_ch,
            routines=routines,
            habit=habit,
            daily_minutes=float(rng.triangular(70, 230, 430)),
            stickiness=float(rng.uniform(0.4, 0.85)) if hidden else float(rng.uniform(0.15, 0.8)),
            open_stay=float(rng.uniform(0.3, 0.7)) if hidden else 0.0,
            noise=float(rng.uniform(0.03, 0.3)),
            early_exit=float(rng.uniform(0.15, 0.45)),
            off_day=float(rng.uniform(0.0, 0.12)),
            pop_power=POP_POWER * float(rng.uniform(0.7, 1.3)) if hidden else 0.0,
            mood_p=0.5 if hidden else 0.0,
        )
        p.events = simulate(world, p, np.random.default_rng([seed, 7, uid, 1 if hidden else 0]), hidden)
        out.append(p)
    return out


def static_weight(world: World, ps: Persona) -> np.ndarray:
    """방송마다 '장르 말고' 곱해지는 값: 채널 인기 × 즐겨 보는 채널 × 좋아하는 시리즈 × 출연자."""
    w = world.ch_pop[world.ch] ** ps.pop_power
    for c, boost in ps.fav_ch.items():
        w = np.where(world.ch == c, w * boost, w)
    for s, boost in ps.fav_series.items():
        w = np.where(world.se == s, w * boost, w)
    if ps.fav_cast:
        for i, ks in enumerate(world.cast_of):
            for k in ks:
                if k in ps.fav_cast:
                    w[i] *= ps.fav_cast[k]
    return w


def _taste_weight(world: World, ps: Persona, base: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """평소 취향으로 본 무게 (시간대·기분·물림은 뺀 값)."""
    return base[idx] * (0.02 + ps.genre[world.ge[idx]] * len(world.genres)) ** 1.5


def keep_prob(world: World, ps: Persona, base: np.ndarray, i: int) -> float:
    """자동으로 방송 i 로 넘어갔을 때 그대로 볼 확률 (가정값): 관성 + (1 − 관성) × 선호 순위⁴.
    선호 순위 = 그 시각 방송 중인 것들 가운데 이 방송보다 덜 좋아하는 것의 비율 (0~1)."""
    cand = world.airing(int(world.day[i]), float(world.start[i]), 0.01)
    w = _taste_weight(world, ps, base, cand)
    q = float((w < _taste_weight(world, ps, base, np.asarray([i]))[0]).mean())
    return ps.stickiness + (1 - ps.stickiness) * q**4


def _band(hour: int) -> int:
    return next((i for i, (a, b) in enumerate(BANDS) if a <= hour < b), len(BANDS) - 1)


def simulate(world: World, ps: Persona, rng: np.random.Generator, hidden: bool = True) -> list[Event]:
    G = len(world.genres)
    base = static_weight(world, ps)
    habit = HABITS[ps.habit]
    hours = [h for h in range(24) if habit[h] > 0]
    hw = np.asarray([habit[h] for h in hours])
    hw = hw / hw.sum()
    routine_at = {}
    for s, c, h, adh in ps.routines:
        for i in np.flatnonzero((world.se == s) & (world.ch == c) & (world.start % 1440 // 60 == h)):
            routine_at.setdefault(int(world.day[i]), []).append((int(i), adh))
    events: list[Event] = []
    channel = -1  # 마지막에 보던 채널 (TV 를 꺼도, 날이 바뀌어도 남음)
    for d in range(len(world.days)):
        if rng.random() < ps.off_day:
            continue
        weekend = world.days[d].weekday() >= 5
        mood = int(rng.integers(G)) if rng.random() < ps.mood_p else -1
        sat = np.zeros(G)
        seen_today: set[int] = set()
        sessions: list[tuple[float, float, int]] = []
        for i, adh in routine_at.get(d, []):
            if rng.random() < adh:
                sessions.append(
                    (float(world.start[i]), float(world.end[i] - world.start[i]) + rng.uniform(0, 60), i)
                )
        left = ps.daily_minutes * rng.uniform(0.8, 1.2) - sum(s[1] for s in sessions)
        while left > 20 and len(sessions) < 7:
            h = hours[int(rng.choice(len(hours), p=hw))]
            length = min(left, rng.uniform(40, 180))
            sessions.append((d * 1440 + h * 60 + float(rng.choice([0, 0, 10, 30, 50])), length, -1))
            left -= length
        busy = 0.0
        for t0, length, forced in sorted(sessions):
            if forced >= 0 and t0 < busy:
                continue  # 이미 다른 걸 보는 중이면 약속 방송은 놓침
            t = max(t0, busy)
            end = min(t + length, (d + 1) * 1440.0)
            # 관성 ①: 켜면 마지막 채널이 나오고, 그대로 보기도 함
            how = "continued" if forced < 0 and channel >= 0 and rng.random() < ps.open_stay else "chosen"
            while t < end:
                cand = world.airing(d, t, 1.0 if how == "continued" else MIN_LEFT_MIN)
                if len(cand) == 0:
                    break
                true = taste = (0, 1)
                same = cand[world.ch[cand] == channel]
                if forced >= 0:
                    p, forced = forced, -1
                elif (
                    how == "continued"
                    and len(same)
                    and not (
                        hidden  # 관성 ②: 넘어온 방송이 취향 아래쪽 절반이면 둘 중 한 번은 돌림
                        and _taste_weight(world, ps, base, same[:1])[0]
                        < np.median(_taste_weight(world, ps, base, cand))
                        and rng.random() < 0.5
                    )
                ):
                    p = int(same[0])
                else:
                    how = "chosen"
                    gv = ps.genre.copy()
                    if ps.band_tilt is not None:
                        gv = gv * ps.band_tilt[_band(int(t % 1440 // 60))]
                    if weekend and ps.weekend_tilt is not None:
                        gv = gv * ps.weekend_tilt
                    gv = gv / gv.sum()
                    w0 = base[cand] * (0.02 + gv[world.ge[cand]] * G) ** 1.5
                    if hidden:
                        w0 = w0 * (0.3 + np.exp(-(t - world.start[cand]) / 40.0))  # 막 시작한 방송
                        gm = gv * np.exp(-sat / 150.0)
                        if mood >= 0:
                            gm[mood] *= 3.0
                        gm = gm / gm.sum()
                        w = (
                            w0
                            / (0.02 + gv[world.ge[cand]] * G) ** 1.5
                            * (0.02 + gm[world.ge[cand]] * G) ** 1.5
                        )
                        if seen_today:
                            w = np.where(np.isin(world.se[cand], list(seen_today)), w * 0.3, w)
                        rand = world.ch_pop[world.ch[cand]]
                    else:
                        w, rand = w0, np.ones(len(cand))
                    stray = ps.noise * rand / rand.sum()  # 우연 시청 몫
                    prob, prob0 = (1 - ps.noise) * w / w.sum() + stray, (1 - ps.noise) * w0 / w0.sum() + stray
                    k = int(rng.choice(len(cand), p=prob))
                    p = int(cand[k])
                    true = (int((prob > prob[k]).sum()), int((prob == prob[k]).sum()))
                    taste = (int((prob0 > prob0[k]).sum()), int((prob0 == prob0[k]).sum()))
                    if rng.random() < 0.1:
                        how = "plan"
                    liked = w[k] >= np.quantile(w, 0.8)
                    if rng.random() < ps.early_exit * (0.4 if liked else 1.5):  # 안 맞으면 금방 돌림
                        watched = float(rng.uniform(1, 4.9))
                        events.append(Event(d, t, p, watched, how, "channel_change", true, taste))
                        channel, t, how = int(world.ch[p]), t + watched, "chosen"
                        continue
                watched = float(min(world.end[p], end) - t)
                reason = "completed" if world.end[p] <= end else "power_off"
                events.append(Event(d, t, p, watched, how, reason, true, taste))
                channel = int(world.ch[p])
                sat[world.ge[p]] += watched
                seen_today.add(int(world.se[p]))
                t += watched
                how = "continued" if rng.random() < ps.stickiness else "chosen"
            busy = t
    return events


def watch_logs(world: World, ps: Persona, before_day: int) -> list[WatchLog]:
    """엔진에 넘길 시청 기록 (before_day 일째 전까지)."""
    out = []
    for e in ps.events:
        if e.d >= before_day:
            break
        p = world.programs[e.p]
        out.append(
            WatchLog(
                senior_id=ps.senior.id,
                channel_id=p.channel_id,
                series_key=p.series_key,
                genre=p.genre,
                genres=list(p.genres),
                cast=list(p.cast),
                started_at=world.when(e.t),
                watched_min=round(e.watched, 1),
                feedback="none",
                how_started=e.how,
                cancelled=False,
                end_reason=e.reason,
            )
        )
    return out


def picks(ps: Persona, days: range | None = None) -> list[Event]:
    """맞힐 대상: 직접 고른 시청 중 5분 이상 본 것 (offline_eval.watched_programs 와 같은 뜻)."""
    return [
        e
        for e in ps.events
        if e.how in ("chosen", "plan") and e.watched >= config.MIN_WATCH_MIN and (days is None or e.d in days)
    ]
