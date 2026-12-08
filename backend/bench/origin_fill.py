"""의심 시리즈(한 채널에서 하루 3번↑ 반복 + TMDB 미연결 + 출연진 없음)의 제작 국가를 TMDB 검색으로 얻는다.

    uv run python -m bench.origin_fill --lookup      # TMDB 검색 → bench/results/origin_fill.json (a_dev 는 안 건드림)
    uv run python -m bench.origin_fill --apply       # 그 결과를 a_dev 의 series.origin_country 에 씀 (a_dev 에만)

연결 규칙은 엄격하게 (오연결을 막기 위해 애매하면 비움)
- 정규화한 제목(띄어쓰기·문장부호 뗀 소문자)이 너무 짧거나 흔하면 건너뜀
- TMDB 검색 결과 중 정규화한 이름(name)이나 원제(original_name)가 제목과 정확히 같은 것만 후보
- 후보가 없으면 비움 / 후보에 제작 국가가 없는 것이 있으면 비움 / 후보들의 제작 국가가 갈리면 비움
- 첫 쪽 결과만 봄. 호출은 시리즈마다 한 번 (같은 검색어는 수집 DB 캐시를 씀)
TMDB 는 무료 API 이고 유료 LLM 은 쓰지 않는다. 키는 backend/.env 에서만 읽고 출력하지 않는다.
"""

import json
import sys
from pathlib import Path

from sqlalchemy import text

from app.data.collect_db import make_collect_engine, make_collect_session_factory
from app.data.enrich.tmdb_match import query_title
from app.data.series import compare_key, is_generic
from app.data.sources.tmdb import TmdbClient

from . import db

HERE = Path(__file__).parent
SUSPECTS = HERE.parent / "data" / "_suspects.json"  # 의심 시리즈 목록 (repo 에 안 올림, data/ 는 gitignore)
OUT = HERE / "results" / "origin_fill.json"

SUSPECT_SQL = """
with day_ch as (select series_key, channel_id, start::date d, count(*) n from programs group by 1, 2, 3),
rep as (select series_key, max(n) maxn from day_ch group by 1 having max(n) >= 3),
nocast as (select series_key from programs group by 1 having coalesce(sum(json_array_length("cast")), 0) = 0),
tot as (select series_key, count(*) airings, count(distinct channel_id) chans from programs group by 1)
select s.series_key, s.title, tot.airings, tot.chans, rep.maxn
from series s join rep using (series_key) join nocast using (series_key) join tot using (series_key)
where s.tmdb_id is null
order by tot.airings desc
"""


def suspects(engine) -> list[dict]:
    with engine.connect() as c:
        return [
            {
                "series_key": r[0],
                "title": r[1],
                "airings": r[2],
                "channels": r[3],
                "max_per_channel_day": r[4],
            }
            for r in c.execute(text(SUSPECT_SQL))
        ]


def resolve(title: str, results: list[dict]) -> tuple[str | None, str, int | None]:
    """(제작 국가 또는 None, 이유, TMDB 번호)."""
    key = compare_key(query_title(title))
    if is_generic(key):
        return None, "제목이 짧거나 흔함", None
    exact = [
        r
        for r in results
        if key in (compare_key(r.get("name") or ""), compare_key(r.get("original_name") or ""))
    ]
    if not exact:
        return None, "이름이 같은 결과 없음", None
    if any(not r.get("origin_country") for r in exact):
        return None, "후보에 제작 국가가 없음", None
    countries = {r["origin_country"][0] for r in exact}
    if len(countries) > 1:
        return None, "같은 이름인데 제작 국가가 갈림", None
    return countries.pop(), "확정", exact[0].get("id")


def lookup() -> int:
    engine = db.team_engine()
    try:
        rows = suspects(engine)
    finally:
        engine.dispose()
    collect = make_collect_session_factory(make_collect_engine())()
    tmdb = TmdbClient(collect)
    out, reasons = [], {}
    for i, r in enumerate(rows, 1):
        results = tmdb.search_tv(query_title(r["title"]))
        country, why, tmdb_id = resolve(r["title"], results)
        reasons[why] = reasons.get(why, 0) + 1
        out.append({**r, "country": country, "why": why, "tmdb_id": tmdb_id})
        if i % 100 == 0:
            print(f"  {i}/{len(rows)}", flush=True)
    filled = [o for o in out if o["country"]]
    stats = {
        "의심 시리즈": len(rows),
        "TMDB 네트워크 호출": tmdb.requests,
        "캐시에서 가져온 검색": tmdb.cache_hits,
        "제작 국가를 채운 시리즈": len(filled),
        "채운 비율": round(len(filled) / len(rows), 3) if rows else 0,
        "채운 것 중 한국 아님": sum(1 for o in filled if o["country"] != "KR"),
        "못 채운 이유": reasons,
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"stats": stats, "items": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False, indent=1))
    return 0


def apply() -> int:
    data = json.loads(OUT.read_text(encoding="utf-8"))
    items = [o for o in data["items"] if o["country"]]
    engine = db.team_engine()
    try:
        with engine.begin() as c:
            c.execute(text("alter table series add column if not exists origin_source varchar"))
            c.execute(
                text(
                    "update series set origin_country = :country, origin_source = 'tmdb_search' "
                    "where series_key = :series_key and origin_country is null"
                ),
                [{"country": o["country"], "series_key": o["series_key"]} for o in items],
            )
            n = c.execute(
                text("select count(*) from series where origin_source = 'tmdb_search'")
            ).scalar_one()
    finally:
        engine.dispose()
    print(f"a_dev.series.origin_country 에 {n}개 (출처 tmdb_search)")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv[1:]
    raise SystemExit(apply() if "--apply" in a else lookup())
