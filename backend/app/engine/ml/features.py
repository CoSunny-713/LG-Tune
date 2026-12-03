"""특징 만들기: (어르신, 기준일, 방송) → 숫자 줄. 기준일 '전날까지'의 기록만 쓴다 (정답 누수 막기).

모두 시청 기록과 편성표만으로 만들 수 있는 값이다 (가상 어르신의 숨긴 취향은 안 봄).
관심도 = 한 방송에 머문 시간: 5분 미만은 무시, 30분 이상이면 최대 (엔진 D89 와 같은 뜻).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .. import config
from .world import BANDS, Persona, World

NAMES = [
    "엔진 점수",
    "이 시리즈를 골라 본 양",
    "이 시리즈를 켜 둔 양",
    "이 시리즈를 마지막으로 본 지 며칠",
    "이 시리즈를 이 시각에 본 횟수",
    "이 채널 시청 시간 비율",
    "이 채널을 고른 비율",
    "이 시각에 이 채널을 본 비율",
    "이 채널에서 금방 돌린 횟수",
    "이 장르를 고른 비율",
    "이 시간대에 이 장르를 고른 비율",
    "평일·주말에 이 장르를 고른 비율",
    "비슷한 분들이 본 시리즈",
    "비슷한 분들이 본 채널",
    "채널 인기",
    "이 시각 채널 인기",
    "시리즈 인기",
    "이 시각 장르 인기",
    "방송 시작 뒤 지난 분",
    "남은 분",
    "방송 길이",
    "시각",
    "주말",
    "장르",
    "그분의 기록 수",
    "그분이 이 시각에 고르는 비율",
    "그분 취향이 퍼진 정도",
    "좋아하는 출연자",
]
ENGINE, GENRE = 0, 23
N = len(NAMES)


def dwell(minutes: np.ndarray) -> np.ndarray:
    return np.minimum(minutes, 30.0) / 30.0


def band_of(hour: np.ndarray) -> np.ndarray:
    out = np.full(np.shape(hour), len(BANDS) - 1, dtype=np.int32)
    for i, (a, b) in enumerate(BANDS):
        out = np.where((hour >= a) & (hour < b), i, out)
    return out


@dataclass
class Logs:
    """한 분의 시청 기록 배열."""

    d: np.ndarray
    t: np.ndarray
    p: np.ndarray
    w: np.ndarray  # 본 분
    pick: np.ndarray  # 직접 고름 + 5분 이상
    exit: np.ndarray  # 직접 골랐다가 5분 안에 돌림

    @classmethod
    def of(cls, ps: Persona) -> Logs:
        ev = ps.events
        d = np.asarray([e.d for e in ev], dtype=np.int32)
        w = np.asarray([e.watched for e in ev], dtype=np.float64)
        chose = np.asarray([e.how in ("chosen", "plan") for e in ev], dtype=bool)
        return cls(
            d=d,
            t=np.asarray([e.t for e in ev], dtype=np.float64),
            p=np.asarray([e.p for e in ev], dtype=np.int32),
            w=w,
            pick=chose & (w >= config.MIN_WATCH_MIN),
            exit=chose & (w < config.MIN_WATCH_MIN),
        )


@dataclass
class State:
    """한 분의 기준일 전까지 요약."""

    ser_pick: np.ndarray
    ser_any: np.ndarray
    ser_last: np.ndarray
    ser_hour: dict[int, float]  # 시리즈*24+시 → 횟수
    ch_min: np.ndarray
    ch_pick: np.ndarray
    ch_hour: np.ndarray  # (채널, 24)
    ch_exit: np.ndarray
    genre: np.ndarray
    genre_band: np.ndarray  # (4, 장르)
    genre_wk: np.ndarray  # (2, 장르)
    cast: np.ndarray
    hour_pick: np.ndarray
    n_picks: int
    entropy: float
    cutoff: int


def _share(x: np.ndarray, axis: int | None = None) -> np.ndarray:
    total = x.sum(axis=axis, keepdims=axis is not None)
    return x / np.maximum(total, 1e-9)


def make_state(world: World, lg: Logs, cutoff: int) -> State:
    S, C, G = len(world.series), len(world.channels), len(world.genres)
    m = (lg.d < cutoff) & (lg.w >= config.MIN_WATCH_MIN)
    mp = m & lg.pick
    p, dw, hour = lg.p[m], dwell(lg.w[m]), (lg.t[m] % 1440 // 60).astype(np.int32)
    pp, dwp, hp = lg.p[mp], dwell(lg.w[mp]), (lg.t[mp] % 1440 // 60).astype(np.int32)
    ser_last = np.full(S, -99, dtype=np.int32)
    np.maximum.at(ser_last, world.se[p], lg.d[m])
    ser_hour: dict[int, float] = {}
    for k in world.se[pp] * 24 + hp:
        ser_hour[int(k)] = ser_hour.get(int(k), 0.0) + 1.0
    ch_hour = np.zeros((C, 24))
    np.add.at(ch_hour, (world.ch[p], hour), lg.w[m])
    genre_band = np.zeros((len(BANDS), G))
    np.add.at(genre_band, (band_of(hp), world.ge[pp]), dwp)
    weekend = np.asarray([world.days[d].weekday() >= 5 for d in lg.d[mp]], dtype=np.int32)
    genre_wk = np.zeros((2, G))
    np.add.at(genre_wk, (weekend, world.ge[pp]), dwp)
    cast = np.zeros(max(1, len(world.cast)))
    for i, x in zip(pp, dwp, strict=True):
        for k in world.cast_of[i]:
            cast[k] += x
    genre = _share(np.bincount(world.ge[pp], weights=dwp, minlength=G))
    nz = genre[genre > 0]
    me = lg.exit & (lg.d < cutoff)
    return State(
        ser_pick=np.bincount(world.se[pp], weights=dwp, minlength=S),
        ser_any=np.bincount(world.se[p], weights=dw, minlength=S),
        ser_last=ser_last,
        ser_hour=ser_hour,
        ch_min=_share(np.bincount(world.ch[p], weights=lg.w[m], minlength=C)),
        ch_pick=_share(np.bincount(world.ch[pp], weights=dwp, minlength=C)),
        ch_hour=_share(ch_hour, axis=0),
        ch_exit=np.bincount(world.ch[lg.p[me]], minlength=C).astype(float),
        genre=genre,
        genre_band=_share(genre_band, axis=1),
        genre_wk=_share(genre_wk, axis=1),
        cast=cast,
        hour_pick=_share(np.bincount(hp, minlength=24).astype(float)),
        n_picks=int(mp.sum()),
        entropy=float(-(nz * np.log(nz)).sum()),
        cutoff=cutoff,
    )


@dataclass
class Crowd:
    """여러 집 통계 (학습용 어르신들의 기준일 전 기록): 인기 + '비슷한 분들이 본 것' 계산용 닮음 표."""

    pop_ch: np.ndarray
    pop_ch_hour: np.ndarray
    pop_series: np.ndarray
    pop_genre_hour: np.ndarray
    sim_series: np.ndarray  # (시리즈, 시리즈) 같이 본 정도, 대각선 0
    sim_ch: np.ndarray


def _cosine(x: np.ndarray) -> np.ndarray:
    x = x.astype(np.float32)
    norm = np.sqrt((x * x).sum(axis=0))
    sim = (x.T @ x) / np.maximum(np.outer(norm, norm), 1e-9)
    np.fill_diagonal(sim, 0.0)
    return sim


def make_crowd(world: World, logs: list[Logs], cutoff: int) -> Crowd:
    S, C, G = len(world.series), len(world.channels), len(world.genres)
    xs, xc = np.zeros((len(logs), S), dtype=np.float32), np.zeros((len(logs), C), dtype=np.float32)
    ch_hour, genre_hour = np.zeros((C, 24)), np.zeros((G, 24))
    for u, lg in enumerate(logs):
        m = (lg.d < cutoff) & lg.pick
        p, dw, hour = lg.p[m], dwell(lg.w[m]), (lg.t[m] % 1440 // 60).astype(np.int32)
        np.add.at(xs[u], world.se[p], dw)
        np.add.at(xc[u], world.ch[p], dw)
        np.add.at(ch_hour, (world.ch[p], hour), dw)
        np.add.at(genre_hour, (world.ge[p], hour), dw)
    return Crowd(
        pop_ch=_share(xc.sum(axis=0)),
        pop_ch_hour=_share(ch_hour, axis=0),
        pop_series=_share(xs.sum(axis=0)),
        pop_genre_hour=_share(genre_hour, axis=0),
        sim_series=_cosine(np.minimum(xs, 3.0)),
        sim_ch=_cosine(np.minimum(xc, 6.0)),
    )


def crowd_taste(st: State, crowd: Crowd) -> tuple[np.ndarray, np.ndarray]:
    """'비슷한 분들이 본 것': 내가 본 시리즈·채널과 같이 본 정도 (자기 자신 것은 대각선 0 이라 빠짐)."""
    xs, xc = (
        np.minimum(st.ser_pick, 3.0).astype(np.float32),
        np.minimum(st.ch_pick * 6, 6.0).astype(np.float32),
    )
    return (xs @ crowd.sim_series) / max(float(xs.sum()), 1e-9), (xc @ crowd.sim_ch) / max(
        float(xc.sum()), 1e-9
    )


def rows(
    world: World,
    st: State,
    crowd: Crowd,
    cf: tuple[np.ndarray, np.ndarray],
    idx: np.ndarray,
    t: np.ndarray | float,
    day: int,
    engine: np.ndarray | None = None,
) -> np.ndarray:
    """방송 idx 들을 시각 t 에 고를 때의 특징 (len(idx), N)."""
    t = np.broadcast_to(np.asarray(t, dtype=np.float64), idx.shape)
    se, ch, ge = world.se[idx], world.ch[idx], world.ge[idx]
    hour = (t % 1440 // 60).astype(np.int32)
    weekend = int(world.days[day].weekday() >= 5)
    x = np.zeros((len(idx), N), dtype=np.float32)
    if engine is not None:
        x[:, 0] = engine
    x[:, 1] = st.ser_pick[se]
    x[:, 2] = st.ser_any[se]
    x[:, 3] = np.where(st.ser_last[se] >= 0, st.cutoff - st.ser_last[se], 99)
    if st.ser_hour:
        x[:, 4] = [st.ser_hour.get(int(k), 0.0) for k in se * 24 + hour]
    x[:, 5] = st.ch_min[ch]
    x[:, 6] = st.ch_pick[ch]
    x[:, 7] = st.ch_hour[ch, hour]
    x[:, 8] = st.ch_exit[ch]
    x[:, 9] = st.genre[ge]
    x[:, 10] = st.genre_band[band_of(hour), ge]
    x[:, 11] = st.genre_wk[weekend, ge]
    x[:, 12] = cf[0][se]
    x[:, 13] = cf[1][ch]
    x[:, 14] = crowd.pop_ch[ch]
    x[:, 15] = crowd.pop_ch_hour[ch, hour]
    x[:, 16] = crowd.pop_series[se]
    x[:, 17] = crowd.pop_genre_hour[ge, hour]
    x[:, 18] = t - world.start[idx]
    x[:, 19] = world.end[idx] - t
    x[:, 20] = world.end[idx] - world.start[idx]
    x[:, 21] = hour
    x[:, 22] = weekend
    x[:, 23] = ge
    x[:, 24] = st.n_picks
    x[:, 25] = st.hour_pick[hour]
    x[:, 26] = st.entropy
    if st.cast.any():
        x[:, 27] = [max((st.cast[k] for k in world.cast_of[i]), default=0.0) for i in idx]
    return x
