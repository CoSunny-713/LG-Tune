"""한 시리즈가 하루표에서 빠지는 이유 추적 (읽기 전용, 시나리오를 돌린 뒤 되돌림).

    uv run python -m bench.trace p1 2026-12-04 설정만 "title:꼬리에꼬리를무는그날이야기시즌3"

보여 주는 것: 그날 그 시리즈 방송, 시청자가 실제로 본 시청 기록(시뮬레이션)과 평가일에 볼 방송,
엔진이 아는 것(설정·기록), v2 의 판정(후보인가·걸러진 이유·점수·순위·기준점), v1 의 점수·순위, 하루표에 들어갔는지.
"""

import sys
from datetime import date, datetime, time, timedelta

from sqlalchemy.orm import Session

from app.engine.planner import candidate_floor
from app.engine.preference import build_profile as v1_profile
from app.engine.scoring import score_program
from app.engine_v2 import switch
from app.models.db import Program, Senior
from app.settings import settings

from . import db
from .run import HISTORY_DAYS, _logs_for, load_personas, load_programs
from .sim import simulate_day, will_watch


def main(persona_id: str, day: date, stage: str, series_key: str, cast_mode: str = "있음") -> None:
    engine = db.team_engine()
    try:
        persona = load_personas()[persona_id]
        by_day = load_programs(engine)
        sims = {}
        hist = [day - timedelta(days=k) for k in range(HISTORY_DAYS[stage], 0, -1)]
        for d in [*hist, day]:
            sims[d] = simulate_day(persona, d, by_day.get(d, []))
        views = [v for d in hist for v in sims[d]]
        seed = {} if stage == "없음" else dict(persona.says)
        watch = will_watch(sims[day])
        mine = [p for p in by_day[day] if p.series_key == series_key]
        print(f"시청자 {persona_id}({persona.name}) {day} 정보 단계 '{stage}', 출연진 {cast_mode}")
        print(f"설정(엔진이 아는 것): {seed or '없음'} | 평가일 전 시청 기록 {len(views)}건")
        got = [v for v in views if v.prog.series_key == series_key]
        print(
            f"  그 시리즈를 본 기록: {len(got)}건 {[f'{v.started_at:%m/%d %H:%M} {v.minutes:.0f}분 {v.how}' for v in got][:6]}"
        )
        print(f"그날 '{series_key}' 방송 {len(mine)}개")
        for p in mine:
            print(
                f"  {p.id} | {p.channel_id} {p.start:%H:%M}-{p.end:%H:%M} | 시청자가 보게 됨: {p.id in watch}"
            )
        wake = datetime.combine(day, time.fromisoformat(persona.wake))
        sleep = datetime.combine(day, time.fromisoformat(persona.sleep))
        print(
            f"  (시청자 기상 {persona.wake} ~ 취침 {persona.sleep}, 습관 시간대 {persona.truth['tv_hours']})"
        )
        from sqlalchemy import select

        with engine.connect() as conn:
            outer = conn.begin()
            try:
                session = Session(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
                sid = f"bench_{persona.id}"
                senior = Senior(id=sid, name=persona.name, age=persona.age, wake_time=persona.wake,
                                sleep_time=persona.sleep, pref_source="self" if seed else "none",
                                seed_prefs=seed, family_picks=[])  # fmt: skip
                logs = _logs_for(views, sid, cast_mode == "지움")
                session.add(senior)
                session.add_all(logs)
                session.flush()
                day_start = datetime.combine(day, time.min)
                progs = list(
                    session.scalars(
                        select(Program).where(
                            Program.start >= day_start, Program.start < day_start + timedelta(days=1)
                        )
                    )
                )
                # v1
                p1 = v1_profile(logs, senior, day)
                scored = sorted(((p, score_program(p, p1, [])) for p in progs if wake <= p.start < sleep),
                                key=lambda x: -x[1].score)  # fmt: skip
                floor1 = candidate_floor([s.score for _, s in scored])
                rank1 = {p.id: i + 1 for i, (p, _) in enumerate(scored)}
                plan1 = switch.make_schedule(session, sid, day, "v1")
                print(
                    f"\n[v1] 후보 {len(scored)}개, 기준점 {floor1:.3f}, 시리즈 취향값 {p1.series.get(series_key, 0):.3f}"
                )
                for p in mine:
                    s = {q.id: t for q, t in scored}.get(p.id)
                    print(
                        f"  {p.id}: 점수 {s.score if s else float('nan'):.3f} 순위 {rank1.get(p.id, '-')}위 | 하루표에 {'있음' if any(i.program_id == p.id for i in plan1.items) else '없음'}"
                    )
                # v2
                from app.engine_v2.planner import judge
                from app.engine_v2.service import load_inputs

                x = load_inputs(session, sid, day)
                judged, floor2 = judge(x.programs, x.senior, x.profile, x.rules, day, x.extra)
                ranked = sorted((j for j in judged if j.why_out is None), key=lambda j: -j.score)
                rank2 = {j.program.id: i + 1 for i, j in enumerate(ranked)}
                plan2 = switch.make_schedule(session, sid, day, "v2")
                pr = x.profile
                print(
                    f"\n[v2] 후보 {len(ranked)}개(걸러진 것 제외), 기준점 {floor2:.3f}, 강한 선호 시리즈 {pr.strong_series}, 개인 비중 α={_alpha(pr):.2f}"
                )
                print(f"  취향표 시리즈값 {pr.base.series.get(series_key, 0):.3f} (설정·기록에 없으면 0)")
                for j in judged:
                    if j.program.series_key != series_key:
                        continue
                    ev = j.scored.evidence
                    print(
                        f"  {j.program.id}: 걸러짐={j.why_out or '아니오'} | 점수 {j.score:.3f} (개인 {j.scored.personal:.3f}, 사전 {j.scored.prior.value if j.scored.prior else 0:.3f}) | 후보 순위 {rank2.get(j.program.id, '-')}위/{len(ranked)} | 근거 {ev or '없음'} | 하루표에 {'있음' if any(i.program_id == j.program.id for i in plan2.items) else '없음'}"
                    )
                top = ranked[:5]
                print("  v2 상위 5:", [(j.program.title[:14], round(j.score, 3)) for j in top])
            finally:
                outer.rollback()
    finally:
        engine.dispose()


def _alpha(profile) -> float:
    from app.engine_v2.prior import personal_share

    return personal_share(profile.n_logs, profile.seed)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    _ = settings
    a = sys.argv[1:]
    main(a[0], date.fromisoformat(a[1]), a[2], a[3], a[4] if len(a) > 4 else "있음")
