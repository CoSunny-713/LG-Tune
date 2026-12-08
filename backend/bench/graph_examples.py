"""그래프로 새로 잡힌 인물 예시 (누구에서 출발해 왜 잡혔나).

    uv run python -m bench.graph_examples [3일|1일|설정만] [개수]

정보 단계마다 시청자 5명(조정용·검증용 평가일 하나씩)의 엔진 프로필에서, 직접 본·말한 사람이 아닌데 그래프로 점수를 받은
사람 가운데 점수가 높은 순으로 보여 준다. '정답 인물'은 시청자가 실제로 좋아하는 인물(엔진은 모름).
"""

import sys
from datetime import date, timedelta

from sqlalchemy.orm import Session

from app.engine_v2.graph import build_graph, explain
from app.engine_v2.service import load_inputs
from app.models.db import Senior

from . import db
from .run import HISTORY_DAYS, SPLITS, _logs_for, load_personas, load_programs
from .sim import simulate_day


def main(stage: str = "3일", limit: int = 5) -> None:
    from app.engine_v2 import config

    config.GRAPH = True  # 기본값은 꺼져 있지만 예시를 보려면 켠다
    engine = db.team_engine()
    rows = []
    try:
        personas = load_personas()
        by_day = load_programs(engine)
        for spec in SPLITS.values():
            for pid in spec["personas"]:
                persona = personas[pid]
                day = spec["days"][0]
                hist = [day - timedelta(days=k) for k in range(HISTORY_DAYS[stage], 0, -1)]
                views = [v for d in hist for v in simulate_day(persona, d, by_day.get(d, []))]
                seed = {} if stage == "없음" else dict(persona.says)
                with engine.connect() as conn:
                    outer = conn.begin()
                    try:
                        session = Session(
                            bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False
                        )
                        sid = f"bench_{pid}"
                        senior = Senior(id=sid, name=persona.name, age=persona.age, wake_time=persona.wake,
                                        sleep_time=persona.sleep, pref_source="self", seed_prefs=seed, family_picks=[])  # fmt: skip
                        session.add(senior)
                        session.add_all(_logs_for(views, sid, False))
                        session.flush()
                        x = load_inputs(session, sid, day)
                        graph = build_graph(x.extra.links)
                        taste = {n: v for n, v in x.profile.base.cast.items() if v > 0}
                        for name, score in sorted(x.profile.graph_cast.items(), key=lambda kv: -kv[1])[
                            :limit
                        ]:
                            via = explain(graph, taste, name)
                            rows.append(
                                (pid, day, name, score, via, name in persona.truth["cast"], len(taste))
                            )
                    finally:
                        outer.rollback()
    finally:
        engine.dispose()
    print(f"정보 단계 '{stage}' — 시청자별 그래프로 새로 잡힌 사람 (점수 높은 순)")
    for pid, day, name, score, via, hit, n_seed in rows:
        why = f"{via[0]} 님에서 출발 → 함께 나온 시리즈 {via[1]}" if via else "경로를 못 찾음"
        print(
            f"{pid} {day} | {name} (점수 {score:.2f}) | {why} | 정답 인물: {'예' if hit else '아니오'} | 출발 후보 {n_seed}명"
        )


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    _ = date
    a = sys.argv[1:]
    main(a[0] if a else "3일", int(a[1]) if len(a) > 1 else 5)
