"""실제 편성 기반 테스트 세트: 진열대(공통 DB programs)의 실제 편성으로 시청자 3명·시청 기록·음성 규칙을 만든다.

실행 (backend 폴더):  uv run python -m app.data.testset
  1) 공통 DB(settings.mymode_db_path)의 seniors·watch_logs·user_rules·plan_items 를 바꿔 넣는다 (표 모양 그대로)
  2) 팀원 공유용으로 공통 DB 를 통째로 backend/data/mymode-testset.db 에 복사한다 (Git 에서 빠짐: backend/data/*.db*)
     받은 사람은 이 파일을 backend/data/mymode.db 로 두면 된다

- 실제 편성 기반이라 **로컬 전용, 커밋하지 않는다.** data/sample(가짜 샘플)과 CI 테스트는 그대로
- 날짜: HISTORY_DAYS(12/1~12/4) = 시청 기록, DEMO_DAY(12/5) = 하루표를 만들 날 (기록 없음)
- 시청자 3명의 이름·나이·기상/취침·pref_source 는 data/sample/seniors.json 과 같다. 선호 시리즈는 실제 시리즈 키
- 씨앗(SEED) 고정: 같은 진열대면 몇 번 돌려도 같은 결과
- 좋아하는 출연자(PROFILES 의 cast → seed_prefs.cast): 진열대 programs.cast(TMDB 진행·고정)에 있는 이름.
  기록의 cast 는 본 방송의 출연진 그대로. 신규 사용자 s3 은 비움
- 덮어쓰기 전 확인: 시청자 관련 표에 테스트 세트(PROFILES 의 id) 밖의 시청자·기록이 있으면 멈춘다.
  --force 를 줄 때만 덮어쓴다 (가짜 샘플 s1·s2·s3 은 같은 id 라 그대로 바꿔 넣음)
- 방송 공백(안내 항목)에는 진열대에 방송이 없으므로 기록도 생기지 않는다
"""

import argparse
import random
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models.db import (
    PlanItem,
    Program,
    Senior,
    UserRule,
    WatchLog,
    init_db,
    make_engine,
    make_session_factory,
)
from app.settings import settings

SEED = 20261201
SHELF_DAYS = [date(2026, 12, 1) + timedelta(days=i) for i in range(5)]  # 진열대 12/1 ~ 12/5
DEMO_DAY = date(2026, 12, 5)  # 기본 시연일 (--demo-date 로 바꿈). 기록은 시연일 전날까지
HISTORY_DAYS = [d for d in SHELF_DAYS if d < DEMO_DAY]  # 기본 12/1 ~ 12/4
EXPORT_NAME = "mymode-testset.db"

# ── 시청자 설정 (실제 시리즈 키는 진열대 12/1~12/4 에 매일 나오는 것으로 고름, 이슈 #36) ──


@dataclass
class RuleSpec:
    kind: str  # exclude | pin
    target: str  # series_key
    created_at: datetime


@dataclass
class Profile:
    id: str
    name: str
    age: int
    wake: str
    sleep: str
    pref_source: str
    genres: list[str]  # seed_prefs.genres
    series: list[str]  # seed_prefs.series (실제 시리즈 키)
    family_picks: list[str]
    also_likes: list[str]  # 선호에 적진 않았지만 자주 보는 시리즈
    channels: list[str]  # 자주 보는 채널
    days: list[date] | None  # 기록을 만들 날 (None = 시연일 전 모든 날). 시연일과 그 뒤는 늘 빠짐
    per_day: int  # 하루 기록 수 (이어보기 포함)
    continued: float  # 이어보기 비율
    plan: float  # 계획 시청 비율 (좋아하는 시리즈·가족 추천을 하루표로 봄)
    short: float  # 5분 미만 중간 끄기 비율
    feedback: tuple[str, float] = ("none", 0.0)  # (종류, 비율)
    rules: list[RuleSpec] = field(default_factory=list)
    prime_hours: tuple[int, int] = (18, 22)  # 이 시간대 방송을 더 자주 봄
    early_views: dict[str, list[date]] = field(default_factory=dict)  # 규칙 전에 본 시리즈 → 날짜
    cast: list[str] = field(default_factory=list)  # 좋아하는 출연자 (진열대 programs.cast 의 이름)
    recent_days: int | None = None  # 신규 사용자: 시연일 직전 며칠만 기록


PROFILES = [
    Profile(
        id="s1",
        name="김영숙",
        age=75,
        wake="06:00",
        sleep="22:00",
        pref_source="child",
        genres=["트로트", "드라마"],
        series=["title:욕망의덫", "title:가요무대"],  # 편성 꼬리표를 떼서 본방·재방이 한 시리즈
        family_picks=["title:전국노래자랑"],
        also_likes=["title:엄마가미쳤어요", "title:가요사랑콘서트", "title:미스트롯4"],
        channels=["KBS2", "KBS1", "THE M", "KBS LIFE"],
        days=None,
        per_day=6,
        continued=0.25,
        plan=0.29,
        short=0.16,
        feedback=("next", 0.05),
        rules=[RuleSpec("exclude", "title:가족관계증명서", datetime(2026, 12, 3, 8, 0))],
        prime_hours=(18, 22),
        early_views={"title:가족관계증명서": [date(2026, 12, 1), date(2026, 12, 2)]},
        cast=[
            "장서희",
            "남성진",
        ],  # 욕망의 덫 주연 / 엄마가 미쳤어요·전원일기 (지난 진행자 아님, 12/5 에도 출연)
    ),
    Profile(
        id="s2",
        name="박철수",
        age=80,
        wake="05:30",
        sleep="21:30",
        pref_source="self",
        genres=["뉴스", "드라마", "시사"],  # 사극: 낮에 매일 나오는 사극이 없어 드라마로 (야인시대)
        series=["title:야인시대"],
        family_picks=[],
        also_likes=["title:kbs뉴스광장", "title:아침앤매일경제", "title:시사팩트오늘", "title:kbs뉴스7"],
        channels=["KBS1", "MBN", "TV조선", "SBS"],
        days=None,
        per_day=6,
        continued=0.32,
        plan=0.12,
        short=0.16,
        feedback=("help", 0.07),
        rules=[
            RuleSpec("pin", "title:sbs8뉴스", datetime(2026, 11, 30, 20, 0))
        ],  # 12/5(토)에도 방송, 21:30 전에 끝
        prime_hours=(6, 9),
        cast=["안재모", "김영철"],  # 야인시대 (드라마 고정 출연, 12/5 에도 출연)
    ),
    Profile(
        id="s3",
        name="이순자",
        age=70,
        wake="06:30",
        sleep="22:30",
        pref_source="age_default",
        genres=["교양", "건강", "트로트"],
        series=[],
        family_picks=["title:행복한백세시대"],
        also_likes=["title:굿모닝백세생활", "title:6시내고향"],
        channels=["OBS", "KBS1", "MGTV"],
        days=None,
        recent_days=1,  # 신규 사용자: 시연일 전날 하루치만
        per_day=2,
        continued=0.0,
        plan=0.0,
        short=0.4,
        prime_hours=(6, 9),
    ),
]

# ── 생성 ──────────────────────────────────────────────

# 2단계로 고른다: ① 종류를 이 비율로 고르고 ② 그 종류 안에서 방송을 고른다 (자주 보는 시간대는 W_PRIME 배)
# 한 번에 가중치로 고르면 후보 수천 편의 '그 밖' 방송이 선호 시리즈 몇 편을 압도해서 이렇게 나눔
CATEGORY_SHARE = {
    "favorite": 0.40,  # seed 시리즈·가족 추천·매일 챙김(pin)
    "also": 0.22,  # 자주 보는 시리즈
    "cast": 0.13,  # 좋아하는 출연자가 나오는 방송 (seed_prefs.cast)
    "genre_channel": 0.12,  # 좋아하는 장르 + 자주 보는 채널
    "genre": 0.08,  # 좋아하는 장르
    "other": 0.05,  # 그 밖
}
W_PRIME = 3.0


@dataclass
class TestSet:
    seniors: list[Senior]
    logs: list[WatchLog]
    rules: list[UserRule]

    def summary(self) -> dict:
        by_day: dict[str, Counter] = defaultdict(Counter)
        genres: dict[str, Counter] = defaultdict(Counter)
        how: dict[str, Counter] = defaultdict(Counter)
        for lg in self.logs:
            by_day[lg.senior_id][lg.started_at.date().isoformat()] += 1
            genres[lg.senior_id][lg.genre] += 1
            how[lg.senior_id][lg.how_started] += 1
        return {"by_day": by_day, "genres": genres, "how": how}


def _hm(day: date, text: str) -> datetime:
    h, m = map(int, text.split(":"))
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=h, minutes=m)


def _minutes(p: Program) -> float:
    return (p.end - p.start).total_seconds() / 60


def check_series_exist(session: Session, profiles: list[Profile]) -> None:
    """고른 시리즈 키가 진열대 기록 날짜에 실제로 있는지. 없으면 진열대가 바뀐 것 → 고르기 다시."""
    lo = datetime.combine(min(HISTORY_DAYS), datetime.min.time())
    hi = datetime.combine(max(HISTORY_DAYS) + timedelta(days=1), datetime.min.time())
    have = set(session.scalars(select(Program.series_key).where(Program.start >= lo, Program.start < hi)))
    need = {
        k
        for pf in profiles
        for k in [*pf.series, *pf.family_picks, *pf.also_likes] + [r.target for r in pf.rules]
    }
    if missing := sorted(need - have):
        raise ValueError(
            f"진열대 12/1~12/4 에 없는 시리즈 키: {missing} — 진열대를 넣었는지, PROFILES 를 다시 골라야 하는지 확인"
        )


def history_days(pf: Profile, demo_day: date) -> list[date]:
    days = [d for d in (pf.days if pf.days is not None else SHELF_DAYS) if d < demo_day]
    return days[-pf.recent_days :] if pf.recent_days else days


def build_testset(
    session: Session, profiles: list[Profile] = PROFILES, seed: int = SEED, demo_day: date = DEMO_DAY
) -> TestSet:
    """진열대 편성으로 시청자·기록·규칙을 만든다 (DB 에 쓰지는 않음). 기록은 demo_day 전날까지."""
    check_series_exist(session, profiles)
    rng = random.Random(seed)
    seniors, logs, rules = [], [], []
    for pf in profiles:
        seniors.append(
            Senior(
                id=pf.id,
                name=pf.name,
                age=pf.age,
                wake_time=pf.wake,
                sleep_time=pf.sleep,
                pref_source=pf.pref_source,
                seed_prefs={"series": pf.series, "cast": pf.cast, "genres": pf.genres},
                family_picks=pf.family_picks,
            )
        )
        for r in pf.rules:
            rules.append(
                UserRule(
                    senior_id=pf.id,
                    kind=r.kind,
                    target_type="series",
                    target=r.target,
                    active=True,
                    created_at=r.created_at,
                )
            )
        mine = [lg for day in history_days(pf, demo_day) for lg in _day_logs(session, pf, day, rng)]
        _apply_quotas(mine, pf, rng)
        logs.extend(mine)
    return TestSet(seniors=seniors, logs=logs, rules=rules)


def _day_logs(session: Session, pf: Profile, day: date, rng: random.Random) -> list[WatchLog]:
    wake, sleep = _hm(day, pf.wake), _hm(day, pf.sleep)
    progs = list(
        session.scalars(
            select(Program)
            .where(Program.start >= wake, Program.start < sleep)
            .order_by(Program.start, Program.channel_id, Program.id)
        )
    )
    by_channel: dict[str, list[Program]] = defaultdict(list)
    for p in progs:
        by_channel[p.channel_id].append(p)
    excluded_from = {r.target: r.created_at for r in pf.rules if r.kind == "exclude"}

    def excluded(p: Program) -> bool:  # "이거 이제 안 볼래" 뒤에 시작하는 방송은 안 봄
        return p.series_key in excluded_from and p.start >= excluded_from[p.series_key]

    favorites = set(pf.series) | set(pf.family_picks) | {r.target for r in pf.rules if r.kind == "pin"}

    def category(p: Program) -> str:
        if p.series_key in favorites:
            return "favorite"
        if p.series_key in pf.also_likes:
            return "also"
        if pf.cast and set(p.cast or []) & set(pf.cast):
            return "cast"
        if p.genre in pf.genres:
            return "genre_channel" if p.channel_id in pf.channels else "genre"
        return "other"

    def pick(pool: list[Program]) -> Program:
        groups: dict[str, list[Program]] = defaultdict(list)
        for x in pool:
            groups[category(x)].append(x)
        cats = [c for c in CATEGORY_SHARE if groups[c]]
        cat = rng.choices(cats, weights=[CATEGORY_SHARE[c] for c in cats])[0]
        # 시리즈를 먼저 고른다 (하루 여러 번 나오는 시리즈만 계속 뽑히지 않게), 그다음 그 시리즈의 방송
        by_series: dict[str, list[Program]] = defaultdict(list)
        for x in groups[cat]:
            by_series[x.series_key].append(x)
        cands = by_series[rng.choice(sorted(by_series))]
        prime = [W_PRIME if pf.prime_hours[0] <= x.start.hour < pf.prime_hours[1] else 1.0 for x in cands]
        return rng.choices(cands, weights=prime)[0]

    liked_share = CATEGORY_SHARE["favorite"] + CATEGORY_SHARE["also"]
    # 계획 시청은 좋아하는 시리즈를 본 경우에만 → 그 안에서의 확률로 바꿔 전체 비율을 맞춤
    p_plan = min(pf.plan / max((1 - pf.continued) * liked_share, 1e-9), 1.0)

    taken: list[tuple[datetime, datetime]] = []

    def free(p: Program) -> bool:
        return p.end <= sleep + timedelta(hours=3) and all(p.end <= a or p.start >= b for a, b in taken)

    picks: list[tuple[Program, str]] = []

    def take(p: Program, how: str) -> None:
        taken.append((p.start, p.end))
        picks.append((p, how))

    # 1) 반드시: 매일 챙기는(pin) 시리즈, 규칙 전에 본 시리즈
    for target in [r.target for r in pf.rules if r.kind == "pin"] + [
        k for k, ds in pf.early_views.items() if day in ds
    ]:
        if p := next((x for x in progs if x.series_key == target and free(x)), None):
            take(p, "chosen")
    # 2) 나머지: 종류·시리즈를 골라 보고, 하루 목표 개수만큼은 다음 방송까지 이어 봄(continued)
    want_cont = round(pf.per_day * pf.continued)
    conts = 0
    tries = 0
    while len(picks) < pf.per_day and tries < 200:
        tries += 1
        pool = [p for p in progs if not excluded(p) and free(p)]
        if not pool:
            break
        p = pick(pool)
        liked = p.series_key in favorites or p.series_key in pf.also_likes
        take(p, "plan" if liked and rng.random() < p_plan else "chosen")
        if conts < want_cont and len(picks) < pf.per_day:
            ch = by_channel[p.channel_id]
            nxt = next((x for x in ch if x.start == p.end and not excluded(x) and free(x)), None)
            if nxt is not None:
                take(nxt, "continued")
                conts += 1

    out = []
    for p, how in sorted(picks, key=lambda x: x[0].start):
        dur = _minutes(p)
        if how == "continued":
            watched = round(min(dur * rng.uniform(0.6, 1.0), 120), 1)  # 틀어만 놓음
        else:
            watched = round(min(dur * rng.uniform(0.5, 1.0), 120), 1)
        out.append(
            WatchLog(
                senior_id=pf.id,
                channel_id=p.channel_id,
                series_key=p.series_key,
                genre=p.genre,
                genres=list(p.genres or [p.genre]),
                cast=list(p.cast or []),
                started_at=p.start,
                watched_min=max(watched, 0.5),
                feedback="none",  # 비율은 _apply_quotas 에서
                how_started=how,
                cancelled=False,
            )
        )
    return out


def _apply_quotas(logs: list[WatchLog], pf: Profile, rng: random.Random) -> None:
    """중간 끄기·피드백은 확률이 아니라 정확한 개수로 붙인다 (기록이 적어 확률이면 비율이 크게 흔들림)."""
    n = len(logs)
    for lg in rng.sample(logs, round(pf.short * n)):
        lg.watched_min = round(rng.uniform(1.0, 4.9), 1)  # 중간에 끔
    kind, ratio = pf.feedback
    for lg in rng.sample(logs, round(ratio * n)) if ratio else []:
        lg.feedback = kind


class NotTestSetData(Exception):
    """시청자 관련 표에 테스트 세트가 아닌 시청자·기록이 있음."""


def foreign_rows(session: Session, ids: set[str]) -> dict[str, int]:
    """테스트 세트 id 밖의 줄 수 (표 이름 → 수). 비어 있으면 덮어써도 됨."""
    out = {}
    checks = [
        ("seniors", Senior, Senior.id),
        ("watch_logs", WatchLog, WatchLog.senior_id),
        ("user_rules", UserRule, UserRule.senior_id),
        ("plan_items", PlanItem, PlanItem.senior_id),
    ]
    for name, model, col in checks:
        n = session.scalar(select(func.count()).select_from(model).where(col.not_in(ids)))
        if n:
            out[name] = n
    return out


@dataclass
class DemoCheck:
    senior_id: str
    item: str  # '선호 시리즈 …' / '가족 추천 …' / 'pin …' / '선호 출연자 …'
    count: int  # 시연일 깨어 있는 시간의 방송 수
    first: str = ""  # 첫 방송 예 'HH:MM 채널 제목'


def check_demo_day(session: Session, profiles: list[Profile], demo_day: date) -> list[DemoCheck]:
    """시연일에 선호 시리즈·pin·가족 추천·선호 출연자 방송이 깨어 있는 시간에 실제로 있는지."""
    out = []
    for pf in profiles:
        wake, sleep = _hm(demo_day, pf.wake), _hm(demo_day, pf.sleep)
        progs = list(
            session.scalars(
                select(Program).where(Program.start >= wake, Program.start < sleep).order_by(Program.start)
            )
        )
        items = (
            [(f"선호 시리즈 {k}", lambda p, k=k: p.series_key == k) for k in pf.series]
            + [(f"가족 추천 {k}", lambda p, k=k: p.series_key == k) for k in pf.family_picks]
            + [
                (f"pin {r.target}", lambda p, k=r.target: p.series_key == k)
                for r in pf.rules
                if r.kind == "pin"
            ]
            + [(f"선호 출연자 {n}", lambda p, n=n: n in (p.cast or [])) for n in pf.cast]
        )
        for label, hit in items:
            found = [p for p in progs if hit(p)]
            first = f"{found[0].start:%H:%M} {found[0].channel_id} {found[0].title}" if found else ""
            out.append(DemoCheck(pf.id, label, len(found), first))
    return out


def write_testset(session: Session, ts: TestSet, force: bool = False) -> None:
    """공통 DB 의 seniors·watch_logs·user_rules·plan_items 를 바꿔 넣는다 (다른 표는 그대로).

    테스트 세트 밖의 시청자·기록이 있으면 NotTestSetData (force=True 면 그래도 덮어씀).
    """
    ids = {s.id for s in ts.seniors}
    if not force and (other := foreign_rows(session, ids)):
        who = sorted(
            {
                *session.scalars(select(Senior.id).where(Senior.id.not_in(ids))),
                *session.scalars(select(WatchLog.senior_id).where(WatchLog.senior_id.not_in(ids))),
            }
        )[:5]
        raise NotTestSetData(
            f"테스트 세트({sorted(ids)}) 밖의 시청자·기록이 있어 덮어쓰지 않음: {other}, 시청자 예 {who}. "
            "정말 바꾸려면 --force"
        )
    for model in (PlanItem, WatchLog, UserRule, Senior):
        session.execute(delete(model))
    session.add_all([*ts.seniors, *ts.rules, *ts.logs])
    session.commit()


def export_db(src: str | Path, dst: str | Path) -> Path:
    """공통 DB 를 통째로 복사 (sqlite 백업 기능으로 안전하게)."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(src) as a, sqlite3.connect(dst) as b:
        a.backup(b)
    return dst


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="실제 편성 기반 테스트 세트 (로컬 전용)")
    parser.add_argument("--force", action="store_true", help="테스트 세트 밖의 시청자·기록이 있어도 덮어쓰기")
    parser.add_argument(
        "--demo-date",
        type=date.fromisoformat,
        default=DEMO_DAY,
        help="시연일 (기본 2026-12-05). 기록은 전날까지",
    )
    parser.add_argument("--check-only", action="store_true", help="DB 를 바꾸지 않고 시연일 점검만")
    args = parser.parse_args(argv)
    db_path = Path(settings.mymode_db_path)
    engine = make_engine(db_path)
    init_db(engine)
    with make_session_factory(engine)() as session:
        checks = check_demo_day(session, PROFILES, args.demo_date)
        print(f"시연일 {args.demo_date} 점검 (깨어 있는 시간의 방송 수):")
        for c in checks:
            print(f"  {'  ' if c.count else '⚠ '}{c.senior_id} {c.item}: {c.count}편 {c.first}")
        if missing := [c for c in checks if not c.count]:
            print(
                f"경고: 시연일에 방송이 없는 선호 {len(missing)}개 — 시연일을 바꾸거나 PROFILES 를 다시 고르기"
            )
        if args.check_only:
            return
        ts = build_testset(session, demo_day=args.demo_date)
        try:
            write_testset(session, ts, force=args.force)
        except NotTestSetData as e:
            raise SystemExit(str(e)) from None
    out = export_db(db_path, db_path.parent / EXPORT_NAME)
    s = ts.summary()
    print(f"시청자 {len(ts.seniors)}명, 기록 {len(ts.logs)}건, 규칙 {len(ts.rules)}개 → {db_path}")
    for sid in sorted(s["by_day"]):
        print(f"  {sid}: 날짜별 {dict(sorted(s['by_day'][sid].items()))}, 시작 {dict(s['how'][sid])}")
        print(f"       장르 {dict(s['genres'][sid].most_common())}")
        likes = next(p.cast for p in PROFILES if p.id == sid)
        if likes:
            n = sum(bool(set(lg.cast) & set(likes)) for lg in ts.logs if lg.senior_id == sid)
            print(f"       좋아하는 출연자 {likes} 가 나오는 방송 기록 {n}건")
    print(f"공유용 복사: {out}  (Git 에서 빠짐. 받은 사람은 backend/data/mymode.db 로 두기)")


if __name__ == "__main__":
    main()
