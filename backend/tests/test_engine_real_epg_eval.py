"""실제 편성표(U+tv 4일 스냅샷)로 개인화 평가 (sim.real_schedule · offline_eval epg='real').

스냅샷은 4일뿐 → 28일은 4일을 돌려 씀 (같은 하루 28번 반복인 샘플보다 기준선 ①에 덜 유리).
"""

import itertools
from collections import defaultdict
from datetime import timedelta

from app.engine import offline_eval as oe
from app.engine.epg_snapshot import read_snapshot
from app.engine.sim import DAYS, FIRST_DAY, real_schedule


def test_real_schedule_covers_28_days_with_unique_ids():
    progs = real_schedule()
    days = {p.start.date() for p in progs}
    assert days == {FIRST_DAY + timedelta(days=n) for n in range(DAYS)}
    assert len({p.id for p in progs}) == len(progs)


def test_real_schedule_rotates_the_four_snapshot_days():
    snap = read_snapshot()["programs"]
    snap_days = sorted({p["start"][:10] for p in snap})
    titles = defaultdict(set)
    for p in snap:
        titles[snap_days.index(p["start"][:10])].add((p["channel_id"], p["title"], p["start"][11:16]))
    by_day = defaultdict(set)
    for p in real_schedule():
        by_day[(p.start.date() - FIRST_DAY).days].add((p.channel_id, p.title, f"{p.start:%H:%M}"))
    for n in (0, 1, 4, 27):
        assert by_day[n] == titles[n % 4], n


def test_real_schedule_has_no_overlap_on_a_channel():
    by_ch = defaultdict(list)
    for p in real_schedule():
        by_ch[p.channel_id].append(p)
    for ch, progs in by_ch.items():
        progs.sort(key=lambda p: p.start)
        for a, b in itertools.pairwise(progs):
            assert a.end <= b.start, (ch, a.id, b.id)


def test_offline_eval_runs_on_real_epg():
    s = oe.run(2, seed=3, history_days=(21,), types=["뚜렷한 취향"], workers=1, epg="real")["전체"]
    assert s["engine"]["planned_per_day"] > 0
    assert s["engine"]["actual_per_day"] > 0
