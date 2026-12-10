"""ZONE 이 사람마다·취향 따라 바뀌나 (가상 어르신 시험, 12/8). 팀 엔진은 읽기만 — 화면 API 와 같은 함수를 부른다.

임시 DB(팀 샘플) 위에 편성표 며칠치를 깔고, 숨긴 '진짜 취향'으로 시청 기록을 만든 뒤
n일째 아침에 service.zone_list / zone_schedule 을 부른다. 엔진·ZONE 은 진짜 취향을 모르고 기록만 본다.

재는 것
- 1위 적중: '나의 ZONE' 맨 앞 테마 ZONE 이 그분이 제일 좋아하는 테마인가
- ZONE 안 맞춤: 좋아하는 테마 ZONE 편성 중 그분이 즐겨 본 프로그램 비율 vs 다른 사람(같은 테마 아님) 기준값
- 따라가기: 15일째부터 취향이 바뀌는 사람은 15·16·17·18·22일째 1위가 새 취향으로 옮겨 가나
- 조합 ZONE: 두세 테마를 섞어 보는 사람에게만 조합 제안이 뜨나 (한 테마 애호가에겐 안 떠야)

편성: --epg 로 U+ 스냅샷 JSON(channels·programs, 4일)을 주면 그걸 날마다 돌려 씀. 없으면 팀 샘플 하루를 날마다 복사.
실행: cd backend && uv run python -m app.zone.eval --epg <스냅샷.json> [--n 3] [--seed 0]
"""

import argparse
import json
import random
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path

from sqlalchemy import select

from ..api.schedules import open_session
from ..models.db import Channel, Program, Senior, WatchLog
from . import service
from .themes import BY_KEY, themes_of

DAY1 = date(2026, 11, 10)  # 1일째 (시연일 12/1 과 안 겹치게)
SHIFT = 15  # 이날부터 바뀐 취향으로 봄
DAYS = (8, 14, 15, 16, 17, 18, 22)

# (이름, 처음 취향, 바뀐 취향). 테마 키 = themes.THEMES, "etc" = 테마 밖 방송
PEOPLE: list[tuple[str, dict[str, float], dict[str, float] | None]] = [
    ("요리 애호", {"food": 0.7, "etc": 0.3}, None),
    ("추억·트로트 애호", {"memory": 0.7, "etc": 0.3}, None),
    ("여행 애호", {"travel": 0.7, "etc": 0.3}, None),
    ("배움 애호", {"culture": 0.7, "etc": 0.3}, None),
    ("요리+여행", {"food": 0.4, "travel": 0.4, "etc": 0.2}, None),
    ("요리+여행+추억", {"food": 0.3, "travel": 0.3, "memory": 0.25, "etc": 0.15}, None),
    ("여행6·요리2·추억2", {"travel": 0.5, "food": 0.17, "memory": 0.17, "etc": 0.16}, None),
    ("추억6·요리2·여행2", {"memory": 0.5, "food": 0.17, "travel": 0.17, "etc": 0.16}, None),
    ("추억→요리", {"memory": 0.7, "etc": 0.3}, {"food": 0.7, "etc": 0.3}),
    ("여행→배움", {"travel": 0.7, "etc": 0.3}, {"culture": 0.7, "etc": 0.3}),
    # 12/9 숨겨 두는 ZONE (뉴스·드라마·예능·응원·운동) — 앞에 저절로 나오나
    ("뉴스 애호", {"news": 0.7, "etc": 0.3}, None),
    ("드라마 애호", {"drama": 0.7, "etc": 0.3}, None),
    ("예능 애호", {"variety": 0.7, "etc": 0.3}, None),
    ("스포츠 애호", {"sports": 0.7, "etc": 0.3}, None),
    ("운동 애호", {"exercise": 0.7, "etc": 0.3}, None),
    ("드라마+예능", {"drama": 0.4, "variety": 0.4, "etc": 0.2}, None),
    ("추억→드라마", {"memory": 0.7, "etc": 0.3}, {"drama": 0.7, "etc": 0.3}),
]
MIXERS = {"요리+여행", "요리+여행+추억", "드라마+예능", "여행6·요리2·추억2", "추억6·요리2·여행2"}


@dataclass
class Person:
    sid: str
    label: str
    first: dict[str, float]
    after: dict[str, float] | None
    rng: random.Random
    daily_min: int
    fav: dict[str, set[str]] = field(default_factory=dict)  # 테마 → 즐겨 보는 프로그램 (그 테마 안 절반)

    def taste(self, n: int) -> dict[str, float]:
        return self.after if self.after and n >= SHIFT else self.first

    def top(self, n: int) -> str:
        t = self.taste(n)
        return max((k for k in t if k != "etc"), key=lambda k: t[k])

    def tops(self, n: int) -> set[str]:
        """똑같이 좋아하는 테마가 둘이면 둘 다 정답 (요리+여행)."""
        t = self.taste(n)
        best = max(v for k, v in t.items() if k != "etc")
        return {k for k, v in t.items() if k != "etc" and v == best}


def _load_epg(path: str | None, session) -> list[list[dict]]:
    """날짜별 방송 줄 (스냅샷이면 4일, 아니면 팀 샘플 하루)."""
    if not path:
        rows = [
            {
                "channel_id": p.channel_id,
                "title": p.title,
                "series_key": p.series_key,
                "genre": p.genre,
                "genres": list(p.genres or []),
                "start": p.start,
                "end": p.end,
                "is_new": p.is_new,
                "is_live": p.is_live,
            }
            for p in session.scalars(select(Program))
        ]
        return [rows]
    snap = json.loads(Path(path).read_text(encoding="utf-8"))
    have = {c.id for c in session.scalars(select(Channel))}
    for c in snap["channels"]:
        if c["id"] not in have:
            session.add(Channel(id=c["id"], number=c["number"], name=c["name"]))
    by_day: dict[date, list[dict]] = defaultdict(list)
    for p in snap["programs"]:
        s, e = datetime.fromisoformat(p["start"]), datetime.fromisoformat(p["end"])
        by_day[s.date()].append({**p, "start": s, "end": e})
    return [by_day[d] for d in sorted(by_day)]


def build_db(epg: str | None, n_days: int):
    path = Path(tempfile.mkdtemp()) / "zone_eval.db"
    s = next(open_session(path))
    days = _load_epg(epg, s)
    for n in range(1, n_days + 1):
        src = days[(n - 1) % len(days)]
        d = DAY1 + timedelta(days=n - 1)
        for i, p in enumerate(src):
            shift = datetime.combine(d, time()) - datetime.combine(p["start"].date(), time())
            s.add(
                Program(
                    id=f"e{n}-{i}",
                    channel_id=p["channel_id"],
                    title=p["title"],
                    series_key=p["series_key"],
                    genre=p["genre"],
                    genres=list(p.get("genres") or []),
                    start=p["start"] + shift,
                    end=p["end"] + shift,
                    cast=[],
                    is_new=bool(p.get("is_new")),
                    is_live=bool(p.get("is_live")),
                )
            )
    s.commit()
    return s


def _theme(p: Program) -> list[str]:
    return themes_of(p) or ["etc"]


def make_people(s, n: int, seed: int) -> list[Person]:
    base = s.get(Senior, "s1")
    rng = random.Random(seed)
    series_by_theme: dict[str, set[str]] = defaultdict(set)
    for p in s.scalars(select(Program)):
        for k in _theme(p):
            series_by_theme[k].add(p.series_key)
    out = []
    for label, first, after in PEOPLE:
        for j in range(n):
            sid = f"ev-{len(out)}"
            s.add(
                Senior(
                    id=sid,
                    name=f"{label} {j + 1}",
                    age=base.age,
                    wake_time="06:30",
                    sleep_time="22:30",
                    pref_source=base.pref_source,
                    seed_prefs={},
                    family_picks=[],
                )
            )
            r = random.Random(rng.random())
            fav = {k: set(r.sample(sorted(v), max(1, len(v) // 2))) for k, v in series_by_theme.items()}
            out.append(Person(sid, label, first, after, r, r.choice((180, 240, 300)), fav))
    s.commit()
    return out


def simulate_day(s, person: Person, n: int) -> None:
    """n일째 시청: 시간 순으로 훑으며 좋아하는 테마·즐겨 보는 프로그램일수록 골라 봄 (하루 시청량까지)."""
    d = DAY1 + timedelta(days=n - 1)
    lo, hi = datetime.combine(d, time(7)), datetime.combine(d, time(22))
    progs = s.scalars(
        select(Program).where(Program.start >= lo, Program.start < hi).order_by(Program.start, Program.id)
    ).all()
    taste, r = person.taste(n), person.rng
    free, used = lo, 0.0
    for p in progs:
        if p.start < free or used >= person.daily_min:
            continue
        ks = _theme(p)
        w = max(taste.get(k, 0.0) for k in ks)
        if w == 0:
            continue
        liked = any(p.series_key in person.fav.get(k, ()) for k in ks)
        if r.random() > w * (0.5 if liked else 0.12):
            continue
        dur = (p.end - p.start).total_seconds() / 60
        m = round(dur * r.uniform(0.6, 1.0) if liked else dur * r.uniform(0.15, 0.6), 1)
        s.add(
            WatchLog(
                senior_id=person.sid,
                channel_id=p.channel_id,
                series_key=p.series_key,
                genre=p.genre,
                genres=list(p.genres or []),
                cast=[],
                started_at=p.start,
                watched_min=m,
                how_started="chosen" if r.random() < 0.7 else "auto",
            )
        )
        free, used = p.start + timedelta(minutes=m), used + m


@dataclass
class Row:
    label: str
    n: int
    top_true: str
    top_zone: str | None
    ok: bool
    fav_share: float | None  # 좋아하는 테마 ZONE 편성 중 즐겨 보는 프로그램 분 비율
    base_share: float | None  # 같은 ZONE 을 그 테마 애호가가 아닌 사람이 받았을 때 비율 (기대값)
    mix: str | None
    zone_items: frozenset[str]
    surfaced: frozenset[str] = frozenset()  # 앞에 저절로 나온 숨김 ZONE (liked)
    likes: frozenset[str] = frozenset()  # 그날 진짜 취향 테마
    mix_main: str | None = None  # 조합 제안의 주 주제 (비중 1위)
    tops: frozenset[str] = frozenset()
    metric: dict[str, float] = field(default_factory=dict)  # schedule_metrics
    sid: str = ""
    videos: frozenset[str] = frozenset()


def _share(items, fav: set[str], keys: dict[str, str]) -> float | None:
    items = [i for i in items if i.program_id in keys]  # 실시간 방송 칸만 (영상·광고는 프로그램 표에 없음)
    tot = sum((i.end - i.start).total_seconds() for i in items)
    if not tot:
        return None
    hit = sum((i.end - i.start).total_seconds() for i in items if keys[i.program_id] in fav)
    return hit / tot


SOURCES = ("live", "lgch", "youtube", "ad")


def schedule_metrics(items, wake: datetime, sleep: datetime, themes: list[str]) -> dict[str, float]:
    """ZONE 편성표 하나의 숫자. 분 = 깨어 있는 시간 안만."""
    clip = [(i, max(i.start, wake), min(i.end, sleep)) for i in sorted(items, key=lambda i: i.start)]
    clip = [(i, a, b) for i, a, b in clip if b > a]
    mins = {k: 0.0 for k in SOURCES}
    for i, a, b in clip:
        mins[i.source] += (b - a).total_seconds() / 60
    shows = [(i, a, b) for i, a, b in clip if i.source != "ad"]
    show_min = sum((b - a).total_seconds() / 60 for _, a, b in shows)
    themed = sum((b - a).total_seconds() / 60 for i, a, b in shows if set(i.themes) & set(themes))
    switches = sum(x[0].source != y[0].source for x, y in pairwise(shows))
    holes, t_ = [], wake
    for _, a, b in clip:
        if a > t_:
            holes.append((a - t_).total_seconds() / 60)
        t_ = max(t_, b)
    if sleep > t_:
        holes.append((sleep - t_).total_seconds() / 60)
    hours = sum(mins.values()) / 60
    return {
        **{f"min_{k}": v for k, v in mins.items()},
        "theme_fill": themed / show_min if show_min else 0.0,
        "switches_per_hour": switches / hours if hours else 0.0,
        "ad_min_per_hour": mins["ad"] / hours if hours else 0.0,
        "score": sum(i.score for i, _, _ in shows) / len(shows) if shows else 0.0,
        "empty": sum(holes),
        "longest": max(holes, default=0.0),
    }


def repeats(days: list[set[str]]) -> int:
    """여러 날 편성에서 같은 영상이 다시 나온 횟수 (days = 날마다 영상 id 모음)."""
    return sum(len(v) for v in days) - len(set().union(*days)) if days else 0


def difference(sets: list[set[str]]) -> float | None:
    """사람 간 차이 = 1 − Jaccard 평균."""
    got = [1 - len(a & b) / len(a | b) for i, a in enumerate(sets) for b in sets[i + 1 :] if a | b]
    return sum(got) / len(got) if got else None


def measure(s, people: list[Person], n: int) -> list[Row]:
    d = DAY1 + timedelta(days=n - 1)
    keys = dict(s.execute(select(Program.id, Program.series_key)).all())
    plans: dict[tuple[str, str], list] = {}
    rows = []
    for p in people:
        lst = service.zone_list(s, p.sid, d, None)
        themes = [z for z in lst.zones if z.kind == "theme"]
        top = p.top(n)
        items = service.zone_schedule(s, p.sid, f"theme:{top}", d, None).items
        plans[(p.sid, top)] = items
        wake, sleep = (
            datetime.combine(d, time(6, 30)),
            datetime.combine(d, time(22, 30)),
        )  # make_people 과 같음
        metric = schedule_metrics(items, wake, sleep, [top])
        rows.append(
            Row(
                p.label,
                n,
                top,
                themes[0].ref[6:] if themes else None,
                bool(themes) and themes[0].ref[6:] in p.tops(n),
                _share(items, p.fav.get(top, set()), keys),
                None,
                lst.mix_suggestion.name if lst.mix_suggestion else None,
                frozenset(i.program_id for i in items),
                frozenset(z.ref[6:] for z in themes if z.shown == "liked"),
                frozenset(k for k in p.taste(n) if k != "etc"),
                lst.mix_suggestion.main if lst.mix_suggestion else None,
                frozenset(p.tops(n)),
                metric,
                p.sid,
                frozenset(i.program_id for i in items if i.source in ("youtube", "lgch")),
            )
        )
    # 기준값: 같은 테마 ZONE 을 '그 테마가 1위가 아닌' 사람들 편성으로 쟀을 때 이 사람의 즐겨 보는 프로그램 비율
    for p, row in zip(people, rows, strict=True):
        others = [q for q in people if q.top(n) != row.top_true]
        vals = []
        for q in others[:6]:
            k = (q.sid, row.top_true)
            if k not in plans:
                plans[k] = service.zone_schedule(s, q.sid, f"theme:{row.top_true}", d, None).items
            v = _share(plans[k], p.fav.get(row.top_true, set()), keys)
            if v is not None:
                vals.append(v)
        row.base_share = sum(vals) / len(vals) if vals else None
    return rows


def run(epg: str | None, n: int = 3, seed: int = 0, days: tuple[int, ...] = DAYS) -> list[Row]:
    s = build_db(epg, max(days))
    people = make_people(s, n, seed)
    out: list[Row] = []
    done = 0
    for day in sorted(days):
        for k in range(done + 1, day):
            for p in people:
                simulate_day(s, p, k)
        s.commit()
        done = day - 1
        out += measure(s, people, day)
    s.close()
    return out


def pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.0f}%"


def report(rows: list[Row]) -> str:
    name = {k: v.name for k, v in BY_KEY.items()}
    lines = ["사람 | 날 | 진짜 1위 | 나의 ZONE 1위 | 즐겨 보는 프로그램 비율 (기준) | 조합 제안"]
    by: dict[tuple[str, int], list[Row]] = defaultdict(list)
    for r in rows:
        by[(r.label, r.n)].append(r)
    for (label, n), rs in sorted(by.items(), key=lambda x: ([p[0] for p in PEOPLE].index(x[0][0]), x[0][1])):
        hit = sum(r.ok for r in rs)
        fs = [r.fav_share for r in rs if r.fav_share is not None]
        bs = [r.base_share for r in rs if r.base_share is not None]
        mixes = sorted({r.mix for r in rs if r.mix})
        lines.append(
            f"{label} | {n} | {name[rs[0].top_true]} | {hit}/{len(rs)} | "
            f"{pct(sum(fs) / len(fs) if fs else None)} ({pct(sum(bs) / len(bs) if bs else None)}) | "
            f"{sum(r.mix is not None for r in rs)}/{len(rs)} {', '.join(mixes)}"
        )
    # 사람마다 다른가: 같은 테마 ZONE 을 받은 두 사람 편성이 얼마나 겹치나 (마지막 날)
    last = max(r.n for r in rows)
    same = defaultdict(list)
    for r in rows:
        if r.n == last:
            same[r.top_true].append(r.zone_items)
    ov = []
    for sets in same.values():
        for i in range(len(sets)):
            for j in range(i + 1, len(sets)):
                u = sets[i] | sets[j]
                if u:
                    ov.append(len(sets[i] & sets[j]) / len(u))
    lines.append(
        f"같은 테마 ZONE 두 사람 편성 겹침 ({last}일째, 평균): {pct(sum(ov) / len(ov) if ov else None)}"
    )
    # 숨김 ZONE 앞에 꺼내기: 좋아하는 숨김 테마가 나왔나 / 안 좋아하는 숨김 테마가 나왔나 (8일째 이후)
    hidden = {k for k, t in BY_KEY.items() if not t.featured}
    late = [r for r in rows if r.n >= 8]
    want = [(r, k) for r in late for k in r.likes & hidden]
    got = sum(k in r.surfaced for r, k in want)
    wrong = [r for r in late if r.surfaced - r.likes]
    lines.append(
        f"숨김 ZONE 앞에 나옴: 좋아하는 숨김 테마 {got}/{len(want)}, "
        f"안 좋아하는 숨김 테마가 나온 사람·날 {len(wrong)}/{len(late)}"
        + (
            f" (예: {wrong[0].label} {wrong[0].n}일째 {sorted(wrong[0].surfaced - wrong[0].likes)})"
            if wrong
            else ""
        )
    )
    with_main = [r for r in rows if r.n >= 8 and r.mix_main and r.label in MIXERS]
    lines.append(
        f"조합 제안 주 주제 = 그분이 가장 많이 보는 테마 (섞어 보는 사람): "
        f"{sum(r.mix_main in r.tops for r in with_main)}/{len(with_main)}"
    )
    single = [r for r in rows if r.label not in MIXERS and r.n >= 8]
    mixers = [r for r in rows if r.label in MIXERS and r.n >= 8]
    lines.append(
        f"조합 제안: 섞어 보는 사람 {sum(r.mix is not None for r in mixers)}/{len(mixers)}, "
        f"한 테마 애호·바뀌는 사람 {sum(r.mix is not None for r in single)}/{len(single)}"
    )
    lines.append("")
    lines.append(_metric_lines(rows))
    return "\n".join(lines)


def _metric_lines(rows: list[Row]) -> str:
    got = [r for r in rows if r.metric]
    if not got:
        return ""
    avg = {k: sum(r.metric[k] for r in got) / len(got) for k in got[0].metric}
    by_person: dict[tuple[str, str], list[set[str]]] = defaultdict(list)
    same: dict[tuple[str, int], list[set[str]]] = defaultdict(list)
    for r in got:
        by_person[(r.sid, r.top_true)].append(set(r.videos))
        same[(r.top_true, r.n)].append(set(r.zone_items))
    diff = [d for d in (difference(v) for v in same.values()) if d is not None]
    return "\n".join(
        [
            "ZONE 편성표 지표 (진짜 1위 테마 ZONE, 모든 사람·날 평균)",
            f"테마 충족률 {pct(avg['theme_fill'])} · 칸 점수 {avg['score']:.2f}",
            "분: " + " · ".join(f"{k} {avg['min_' + k]:.0f}" for k in SOURCES),
            f"시간당 출처 바뀜 {avg['switches_per_hour']:.2f} · 시간당 광고 {avg['ad_min_per_hour']:.2f}분",
            f"빈 시간 합 {avg['empty']:.0f}분 · 가장 긴 빈 구간 {avg['longest']:.0f}분",
            f"여러 날 같은 영상 반복 (사람당 평균, 잰 날들 사이) {sum(repeats(v) for v in by_person.values()) / len(by_person):.1f}",
            f"사람 간 차이 1−Jaccard: {pct(sum(diff) / len(diff) if diff else None)}",
        ]
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epg", default=None)
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    print(report(run(a.epg, a.n, a.seed)))


if __name__ == "__main__":
    main()
