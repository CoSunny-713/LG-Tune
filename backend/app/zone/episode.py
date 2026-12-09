"""방송 회차 정보 찾기 — 요리·여행·배움 방송에 '무엇이(음식) 어디가(장소) 나왔나'.

편성표(U+ 등)에는 회차 설명이 없어서, 회차마다 웹 검색을 한 번 해 zone_episodes 에 저장하고 모든 어르신이 같이 쓴다.
- 회차 = (시리즈, 방송일). 재방송 '(재)' 는 본방 이름으로 묶음. 이미 찾은 회차는 다시 안 찾음 (실패도 저장 → 하루 안엔 재시도 X)
- AI 가 지어낸 이름은 버림: 출처 문장에 그 이름이 나와야 저장 (adapters.ClaudeAI). 못 찾으면 status=none →
  화면은 "방송 정보에 없어요"
- 가짜(ZONE_AI=fake)는 episode_samples.json 시연 샘플만 → sample=true

밤에 미리:  uv run python -m app.zone.episode --date 2026-12-01 [--limit 30] [--dry-run]
그 자리에서: ensure(session, program) — 저장된 게 없으면 그 회차 하나만 찾음 (API 가 부름)
"""

import argparse
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..data.enrich.budget import PaidLlmDisabled
from ..data.sources import SourceError
from ..models.db import Channel, Program
from .adapters import CostCap, Found, Geocoder, ZoneAI, make_ai, make_geocoder
from .env import env
from .models import ZoneEpisode
from .themes import themes_of

log = logging.getLogger(__name__)

WANTED = ("food", "travel", "culture")  # 회차 정보가 쓸모 있는 주제 (기능 표: 레시피·지도·문화 탐방 노트)
RERUN = re.compile(r"\s*\((재|재방|再)\)\s*$")


def base_title(title: str) -> str:
    return RERUN.sub("", title or "").strip()


def wanted(p: Any) -> list[str]:
    return [t for t in themes_of(p) if t in WANTED]


def stored(session: Session, title: str, air_date: str) -> ZoneEpisode | None:
    return session.scalars(
        select(ZoneEpisode).where(ZoneEpisode.title == title, ZoneEpisode.air_date == air_date)
    ).first()


def targets(session: Session, day: date) -> list[Program]:
    """그날 방송 중 찾을 회차 (주제 맞음 · 본방/재방 하나로 · 아직 안 찾음)."""
    start = datetime.combine(day, datetime.min.time())
    rows = session.scalars(
        select(Program)
        .where(Program.start >= start, Program.start < start + timedelta(days=1))
        .order_by(Program.start)
    ).all()
    seen: set[str] = set()
    out = []
    for p in rows:
        t = base_title(p.title)
        if t in seen or not wanted(p) or stored(session, t, day.isoformat()):
            continue
        seen.add(t)
        out.append(p)
    return out


def _channel(session: Session, channel_id: str) -> str:
    ch = session.get(Channel, channel_id)
    return getattr(ch, "name", "") or channel_id


def _place(p: dict, geo: Geocoder) -> dict:
    lat_lng = geo.locate(p.get("name", ""), p.get("region", ""))
    return {**p, "lat": lat_lng[0] if lat_lng else None, "lng": lat_lng[1] if lat_lng else None}


def save(
    session: Session, p: Program, found: Found, geo: Geocoder, sample: bool, error: str = ""
) -> ZoneEpisode:
    ok = found.matched and (found.places or found.dishes)
    ep = ZoneEpisode(
        series_key=p.series_key or "",
        air_date=p.start.date().isoformat(),
        title=base_title(p.title),
        channel_id=p.channel_id,
        themes=wanted(p),
        status="error" if error else ("found" if ok else "none"),
        places=[_place(x, geo) for x in found.places] if ok else [],
        dishes=list(found.dishes) if ok else [],
        sources=list(found.sources),
        sample=sample and bool(ok),
        model=found.model,
        cost_usd=round(found.cost_usd, 6),
    )
    session.add(ep)
    session.commit()
    return ep


def find_one(session: Session, p: Program, ai: ZoneAI, geo: Geocoder) -> ZoneEpisode:
    try:
        found = ai.find_episode(
            base_title(p.title), _channel(session, p.channel_id), p.start.date().isoformat(), wanted(p)
        )
    except SourceError as e:  # Claude 거절·네트워크 — 그 회차만 error 로 남기고 넘어감
        log.warning("회차 찾기 실패 %s: %s", p.title, e)
        return save(session, p, Found(matched=False, model=getattr(ai, "name", "")), geo, False, error=str(e))
    return save(session, p, found, geo, sample=getattr(ai, "name", "") == "fake")


def ensure(
    session: Session, p: Program, ai: ZoneAI | None = None, geo: Geocoder | None = None
) -> ZoneEpisode | None:
    """화면이 물을 때: 저장된 회차 정보, 없으면 그 회차 하나만 찾아 저장. 주제가 안 맞으면 None."""
    if not wanted(p):
        return None
    ep = stored(session, base_title(p.title), p.start.date().isoformat())
    if ep:
        return ep
    try:
        return find_one(session, p, ai or make_ai(), geo or make_geocoder())
    except CostCap:
        return None
    except (
        PaidLlmDisabled,
        RuntimeError,
        SourceError,
    ) as e:  # 유료 스위치 꺼짐 등 — 화면은 "방송 정보에 없어요"
        log.warning("회차 찾기 안 함 %s: %s", p.title, e)
        return None


def collect(session: Session, day: date, limit: int | None = None, ai: ZoneAI | None = None) -> dict:
    """그날 회차를 한꺼번에 (밤에). 상한에 닿으면 멈춤."""
    ai = ai or make_ai()
    geo = make_geocoder()
    todo = targets(session, day)[:limit]
    done = {"found": 0, "none": 0, "error": 0}
    spent = 0.0
    for p in todo:
        try:
            ep = find_one(session, p, ai, geo)
        except CostCap as e:
            log.warning("멈춤: %s", e)
            break
        done[ep.status] += 1
        spent += ep.cost_usd
    return {
        "date": day.isoformat(),
        "targets": len(todo),
        **done,
        "cost_usd": round(spent, 4),
        "ai": getattr(ai, "name", ""),
    }


def main(argv: list[str] | None = None) -> None:
    from ..api.schedules import get_session

    ap = argparse.ArgumentParser(description="ZONE 회차 정보 찾기 (요리·여행·배움 방송)")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--limit", type=int, default=None, help="최대 회차 수")
    ap.add_argument("--dry-run", action="store_true", help="찾을 회차만 보여 줌 (돈 안 씀)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    session = next(get_session())
    day = date.fromisoformat(a.date)
    if a.dry_run:
        todo = targets(session, day)[: a.limit]
        for p in todo:
            print(f"{p.start:%H:%M} {base_title(p.title)} {wanted(p)}")
        from ..settings import settings

        n = settings.claude_search_max_uses
        print(
            f"찾을 회차 {len(todo)}개 · 회차당 최대 웹 검색 {n}번(1번 $0.01) + 토큰 값 · 상한 ${env.search_cap_usd}"
        )
        return
    print(collect(session, day, a.limit))


if __name__ == "__main__":
    main()
