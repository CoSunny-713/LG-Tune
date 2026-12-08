"""가상 시청자 시뮬레이터. 엔진 점수식(app.engine)과 일부러 다른 코드·다른 규칙으로 만든다 (엔진을 import 하지 않음).

시청자의 숨긴 정답 취향(truth)으로:
- 끌림(appeal) = 0.5·좋아하는 프로 + 0.4·좋아하는 인물(실제 출연진 기준) + 0.3·장르 선호
  '좋아할 방송' = 끌림 0.3 이상 (프로·인물 하나만 맞아도, 또는 가장 좋아하는 장르면)
- 하루: TV 켜는 시간대(tv_hours)마다 그 확률로 켠다. 켜 있는 동안
  · 지금 방송 중인 것 중 끌림 + 작은 잡음이 가장 큰 것을 골라 본다 (chosen)
  · 잡음 ① 채널 돌리기: 고르기 전에 2~4분짜리 짧은 기록 (엔진은 5분 미만을 버림)
  · 잡음 ② 틀어만 놓기: 본 방송이 끝나면 같은 채널 다음 방송을 그냥 이어 봄 (continued)
  · 볼 게 없으면 잠깐 돌려 보고 20분 쉼
- 난수는 '시청자-날짜' 로 고정 → 같은 입력이면 늘 같은 기록
- 평가일의 '볼 방송' = 그날 시뮬레이션에서 직접 골라(chosen) 10분 이상 본 방송
"""

import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

LIKE_AT = 0.3
SURF_P = 0.25  # 고르기 전에 채널을 돌려 볼 확률
LEFT_ON_P = 0.35  # 끝난 뒤 같은 채널을 틀어 둘 확률
PICK_NOISE = 0.08
NEXT_P = 0.5  # 채널 돌리다 좋아하지 않는 방송(끌림 0.15 미만)을 만났을 때 '다른 거 틀어 줘'를 말할 확률


@dataclass(frozen=True)
class Prog:
    id: str
    channel_id: str
    title: str
    series_key: str
    genre: str
    genres: tuple[str, ...]
    start: datetime
    end: datetime
    cast: tuple[str, ...]
    rating: str | None = None  # 시청 등급 (전체·7세·12세·15세·19세), a_dev 보강 칸
    chan_category: str | None = None  # U+ 채널 장르
    chan_foreign: bool = False
    chan_kids: bool = False
    episode: str | None = None  # 회차(숫자 글자), 모르면 None. a_dev 보강 칸


@dataclass
class View:
    prog: Prog
    started_at: datetime
    minutes: float
    how: str  # chosen | continued
    surf: bool = False
    feedback: str = "none"  # 명시 신호: '다른 거 틀어 줘'(next) — 좋아하지 않는 방송에서 가끔


@dataclass
class Persona:
    id: str
    name: str
    age: int
    wake: str
    sleep: str
    truth: dict[str, Any]
    says: dict[str, Any]
    cast_days: dict[str, str] = field(default_factory=dict)

    def appeal(self, p: Prog) -> float:
        t = self.truth
        series = 1.0 if p.series_key in t["series"] else 0.0
        person = 1.0 if set(p.cast) & set(t["cast"]) else 0.0
        genre = max((t["genres"].get(g, 0.0) for g in (p.genres or (p.genre,))), default=0.0)
        return 0.5 * series + 0.4 * person + 0.3 * genre

    def likes(self, p: Prog) -> bool:
        return self.appeal(p) >= LIKE_AT - 1e-9

    def in_habit(self, at: datetime) -> bool:
        """TV 켜는 시간대(tv_hours) 안에 시작하는가."""
        return any(a <= at.hour < b for a, b, _ in self.truth["tv_hours"])

    def likes_strict(self, p: Prog) -> bool:
        """엄격한 '좋아할 방송': 정답 선호 프로 / 정답 선호 인물 출연 / 정답 선호 장르이면서 습관 시간대."""
        t = self.truth
        if p.series_key in t["series"] or set(p.cast) & set(t["cast"]):
            return True
        return any(g in t["genres"] for g in (p.genres or (p.genre,))) and self.in_habit(p.start)


def airing(progs: list[Prog], at: datetime) -> list[Prog]:
    return [p for p in progs if p.start <= at < p.end]


def _next_feedback(persona: Persona, p: Prog, fb: random.Random) -> str:
    """좋아하지 않는 방송에서만 가끔 '다른 거 틀어 줘'. 좋아하는 방송에는 명시 싫어함이 없다."""
    return "next" if persona.appeal(p) < 0.15 and fb.random() < NEXT_P else "none"


def simulate_day(persona: Persona, day: date, progs: list[Prog]) -> list[View]:
    """하루 시청 (평가일 '볼 방송'과 지난 기록 둘 다 이것으로)."""
    rng = random.Random(f"{persona.id}-{day.isoformat()}")
    fb = random.Random(f"{persona.id}-{day.isoformat()}-fb")  # 따로 둔 난수: 기존 시청 기록이 바뀌지 않게
    by_channel: dict[str, list[Prog]] = {}
    for p in sorted(progs, key=lambda p: p.start):
        by_channel.setdefault(p.channel_id, []).append(p)
    wake = datetime.combine(day, time.fromisoformat(persona.wake))
    sleep = datetime.combine(day, time.fromisoformat(persona.sleep))
    views: list[View] = []
    for a, b, p_on in persona.truth["tv_hours"]:
        if rng.random() >= p_on:
            continue
        start = max(wake, datetime.combine(day, time(a % 24)))
        end = min(sleep, datetime.combine(day, time(0)) + timedelta(hours=b))
        t = start + timedelta(minutes=rng.randint(0, 20))
        while t < end - timedelta(minutes=10):
            now = airing(progs, t)
            if not now:
                t += timedelta(minutes=20)
                continue
            if rng.random() < SURF_P:  # 잡음 ①: 채널 돌리기
                for _ in range(rng.randint(1, 2)):
                    s = rng.choice(now)
                    m = rng.uniform(2, 4)
                    views.append(View(s, t, m, "chosen", surf=True, feedback=_next_feedback(persona, s, fb)))
                    t += timedelta(minutes=m)
                now = airing(progs, t) or now
            best = max(now, key=lambda p: persona.appeal(p) + rng.uniform(0, PICK_NOISE))
            if persona.appeal(best) < 0.15:  # 볼 게 없음 → 잠깐 보고 쉼
                views.append(
                    View(
                        best,
                        t,
                        rng.uniform(1, 4),
                        "chosen",
                        surf=True,
                        feedback=_next_feedback(persona, best, fb),
                    )
                )
                t += timedelta(minutes=20)
                continue
            stop = min(best.end, end)
            m = (stop - t).total_seconds() / 60
            if m >= 1:
                views.append(View(best, t, m, "chosen"))
            t = stop
            if t < end and rng.random() < LEFT_ON_P:  # 잡음 ②: 틀어만 놓기
                nxt = next((q for q in by_channel[best.channel_id] if q.start >= best.end), None)
                if nxt and nxt.start < end:
                    stop = min(nxt.end, end, nxt.start + timedelta(minutes=rng.randint(15, 50)))
                    m = (stop - nxt.start).total_seconds() / 60
                    if m >= 1:
                        views.append(View(nxt, nxt.start, m, "continued"))
                    t = stop
    return views


def will_watch(views: list[View]) -> list[str]:
    """평가일 '볼 방송': 직접 골라 10분 이상 본 방송 id (중복 없이, 시간 순)."""
    out: list[str] = []
    for v in views:
        if v.how == "chosen" and not v.surf and v.minutes >= 10 and v.prog.id not in out:
            out.append(v.prog.id)
    return out
