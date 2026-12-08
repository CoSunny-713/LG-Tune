"""검증용 가상 시청자 3명(q1~q3)을 실제 편성에서 난수로 뽑아 personas_valid.json 에 쓴다 (한 번 만들어 커밋).

    uv run python -m bench.make_personas

- 난수 씨앗은 손으로 만든 p1~p5 와 다른 "검증-2026-12"
- 장르 2~4개, 그 장르에서 4일 이상 나오는 시리즈 1~3개, 인물 3~5명(검증 평가일 12/6·12/8 둘 다 나오는 사람 + 하루만 나오는 사람)
- 엔진에는 says(일부)만 들어간다
"""

import json
import random
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from . import db
from .run import load_programs

SEED = "검증-2026-12"
VALID_DAYS = {date(2026, 12, 6), date(2026, 12, 8)}
GENRES = ["드라마", "예능", "교양", "트로트", "뉴스", "다큐", "시사", "건강", "요리", "스포츠"]
WINDOWS = [(5, 8), (6, 9), (9, 12), (12, 14), (13, 17), (17, 20), (18, 22), (20, 24)]
OUT = Path(__file__).parent / "personas_valid.json"


def make(rng: random.Random, n: int, by_day: dict) -> dict:
    progs = [p for ps in by_day.values() for p in ps]
    genres = rng.sample(GENRES, rng.randint(2, 4))
    weights = {g: (1.0 if i == 0 else rng.choice([1.0, 0.9, 0.8, 0.6])) for i, g in enumerate(genres)}
    series_days: dict[str, set] = defaultdict(set)
    for p in progs:
        if p.genre in genres and 6 <= p.start.hour < 23:
            series_days[p.series_key].add(p.start.date())
    pool = sorted(k for k, d in series_days.items() if len(d) >= 4)
    series = rng.sample(pool, min(len(pool), rng.randint(1, 3)))
    cast_days: dict[str, set] = defaultdict(set)
    cast_genre: Counter = Counter()
    for p in progs:
        for c in p.cast:
            cast_days[c].add(p.start.date())
            if p.genre in genres:
                cast_genre[c] += 1
    names = sorted(cast_genre) or sorted(cast_days)
    every = [c for c in names if VALID_DAYS <= cast_days[c]]
    some = [c for c in names if len(VALID_DAYS & cast_days[c]) == 1]
    if len(every) < 2:  # 뉴스·트로트처럼 출연진 정보가 거의 없는 장르 → 전체에서
        every = sorted(c for c in cast_days if VALID_DAYS <= cast_days[c])
    if not some:
        some = sorted(c for c in cast_days if len(VALID_DAYS & cast_days[c]) == 1)
    cast = rng.sample(every, 2) + rng.sample(some, rng.randint(1, 3))
    wins = sorted(rng.sample(WINDOWS, rng.randint(2, 3)))
    tv_hours = [[a, b, round(rng.uniform(0.5, 0.95), 2)] for a, b in wins]
    says_cast = rng.sample(cast, rng.randint(0, 1))
    return {
        "id": f"q{n}",
        "name": f"검증 시청자 {n} ({'·'.join(genres)})",
        "age": rng.randint(65, 85),
        "wake": rng.choice(["05:00", "05:30", "06:00", "06:30", "07:00"]),
        "sleep": rng.choice(["21:00", "21:30", "22:00", "22:30", "23:00"]),
        "truth": {"cast": cast, "genres": weights, "series": series, "tv_hours": tv_hours},
        "says": {
            "genres": rng.sample(genres, rng.randint(1, 2)),
            "series": rng.sample(series, rng.randint(0, 1)),
            "cast": says_cast,
        },
        "cast_days": {
            c: "검증 평가일 둘 다" if VALID_DAYS <= cast_days[c] else "검증 평가일 하루만" for c in cast
        },
    }


def main() -> None:
    engine = db.team_engine()
    try:
        by_day = load_programs(engine)
    finally:
        engine.dispose()
    rng = random.Random(SEED)
    personas = [make(rng, n, by_day) for n in (1, 2, 3)]
    OUT.write_text(
        json.dumps(
            {"_설명": f"검증용 가상 시청자 (bench/make_personas.py, 난수 씨앗 {SEED})", "personas": personas},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    for p in personas:
        print(p["id"], p["name"], p["truth"]["series"], p["truth"]["cast"], p["truth"]["tv_hours"])


if __name__ == "__main__":
    main()
