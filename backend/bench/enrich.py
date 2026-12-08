"""수집 DB(collect.db) → 팀 DB 개인 스키마(a_dev) 데이터 보강. a_dev 에만 쓰고 public 은 건드리지 않는다 (엔진의 public 쓰기 거부 장치가 막음).

    uv run python -m bench --enrich

새 칸·새 표는 전부 NULL 허용 또는 기본값 → 나중에 public 에 넣어도 팀원 코드가 안 깨진다.
programs : episode(숫자 글자) part(1부·2부) is_rerun description rating cast_roles + 기존 is_new 를 새로 계산
channels : category(U+ 채널 장르) is_foreign is_kids
series / people / series_people : 새 표
여러 번 돌려도 같은 결과 (모두 a_dev 의 값을 다시 계산해서 덮어씀).
"""

import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from . import db

COLLECT_DB = Path(__file__).resolve().parents[1] / "data" / "collect.db"
HANGUL = re.compile("[가-힣]")
FOREIGN_TITLE_SHARE = (
    0.5  # 이 채널 방송 제목의 이만큼 이상에 한글이 없으면 외국어 채널 (가정: 데이터에서 보이는 경계)
)
KIDS_CATEGORY = "어린이/교육"  # U+ 채널 장르

DDL = [
    "alter table programs add column if not exists episode varchar",
    "alter table programs add column if not exists part integer",
    "alter table programs add column if not exists is_rerun boolean",
    "alter table programs add column if not exists description text",
    "alter table programs add column if not exists rating varchar",
    "alter table programs add column if not exists cast_roles json default '{}'::json",
    "alter table channels add column if not exists category varchar",
    "alter table channels add column if not exists is_foreign boolean default false",
    "alter table channels add column if not exists is_kids boolean default false",
    "alter table channels add column if not exists foreign_share double precision",
    "alter table channels add column if not exists foreign_matched integer",
    "alter table series add column if not exists origin_country varchar",
    "alter table series add column if not exists origin_source varchar",  # 'tmdb_search': bench.origin_fill 이 검색으로 채움
    """create table if not exists series (
        series_key varchar primary key, title varchar, genres json default '[]'::json,
        keywords json default '[]'::json, tmdb_id integer, origin_country varchar,
        airings_per_week double precision, channel_count integer)""",
    "create table if not exists people (id integer primary key, name varchar not null, tmdb_id integer)",
    """create table if not exists series_people (
        series_key varchar not null, person_id integer not null, role varchar not null,
        episode_count integer, primary key (series_key, person_id))""",
]


def _json(v: Any, default: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else (v if v is not None else default)


def read_collect() -> dict[str, Any]:
    """수집 DB 에서 진열대 방송과 이어 붙일 값들을 읽는다 (읽기 전용)."""
    c = sqlite3.connect(f"file:{COLLECT_DB}?mode=ro", uri=True)
    progs = {}
    q = (
        "select ch.name, p.start, p.episode, p.description, p.rating, p.extra, p.series_id "
        "from src_programs p join src_channels ch on ch.source = p.source and ch.src_id = p.src_channel_id "
        "where p.source = 'uplus'"
    )
    for name, start, ep, desc, rating, extra, sid in c.execute(q):
        e = _json(extra, {})
        pid = f"{name}-{datetime.fromisoformat(start):%Y%m%d-%H%M}"
        progs[pid] = {
            "episode": str(ep) if ep is not None else None,
            "part": e.get("part"),
            "rerun": bool(e.get("rerun")),
            "description": (desc or "").strip() or None,
            "rating": rating or None,
            "sid": sid,
        }
    origin: dict[int, str] = {}  # TMDB 번호 → 제작 국가(첫 번째). TMDB 에 연결된 시리즈만
    for key, payload in c.execute(
        "select key, payload from raw_responses where source = 'tmdb' and kind = 'tv'"
    ):
        d = _json(payload, {})
        if d.get("origin_country"):
            origin[int(key)] = d["origin_country"][0]
    chans = {
        n: g or None for n, g in c.execute("select name, genre from src_channels where source = 'uplus'")
    }
    series = {
        r[0]: {"series_key": r[1], "title": r[2], "tmdb_id": r[3], "keywords": _json(r[4], [])}
        for r in c.execute("select id, series_key, title, tmdb_id, keywords from series")
    }
    people = {
        r[0]: {"id": r[0], "name": r[1], "tmdb_id": r[2]}
        for r in c.execute("select id, name, tmdb_id from people")
    }
    links = c.execute("select series_id, person_id, role, episode_count from series_people").fetchall()
    return {
        "progs": progs,
        "chans": chans,
        "series": series,
        "people": people,
        "links": links,
        "origin": origin,
    }


def compute_new_flags(rows: list[dict[str, Any]]) -> dict[str, bool]:
    """is_new = 재방송이 아니고, 같은 (시리즈, 회차)의 방송 중 가장 먼저 하는 것.
    회차를 모르면 (시리즈, 날짜)로 묶는다. 재방송 표시(<재>)가 있는 방송은 항상 False."""
    first: dict[tuple, tuple] = {}
    for r in sorted(rows, key=lambda r: (r["start"], r["id"])):
        if r["rerun"]:
            continue
        key = (r["series_key"], r["episode"]) if r["episode"] else (r["series_key"], r["start"].date())
        first.setdefault(key, (r["start"], r["id"]))
    return {
        r["id"]: (not r["rerun"])
        and first[(r["series_key"], r["episode"]) if r["episode"] else (r["series_key"], r["start"].date())][
            1
        ]
        == r["id"]
        for r in rows
    }


def enrich(engine: Engine) -> dict[str, Any]:
    src = read_collect()
    with engine.begin() as c:
        for stmt in DDL:
            c.execute(text(stmt))
        prog_rows = [
            dict(r._mapping)
            for r in c.execute(text('select id, channel_id, series_key, genre, start, "cast" from programs'))
        ]
        channel_rows = [r[0] for r in c.execute(text("select id from channels"))]
    for r in prog_rows:
        r["cast"] = _json(r["cast"], [])
        s = src["progs"].get(r["id"], {})
        r.update(episode=s.get("episode"), rerun=s.get("rerun", False))

    # series_key → 수집 DB 시리즈 id (역할·출연진 연결용)
    sid_of: dict[str, int] = {}
    for r in prog_rows:
        sid = src["progs"].get(r["id"], {}).get("sid")
        if sid is not None and r["series_key"] not in sid_of:
            sid_of[r["series_key"]] = sid
    key_of_sid = {v: k for k, v in sid_of.items()}
    roles: dict[int, dict[str, str]] = defaultdict(dict)
    link_rows = []
    for series_id, person_id, role, ep_count in src["links"]:
        if series_id not in key_of_sid or person_id not in src["people"]:
            continue
        link_rows.append(
            {
                "series_key": key_of_sid[series_id],
                "person_id": person_id,
                "role": role,
                "episode_count": ep_count,
            }
        )
        if role in ("host", "regular"):
            roles[series_id][src["people"][person_id]["name"]] = role

    new_flag = compute_new_flags(prog_rows)

    # 채널: 카테고리(U+ 채널 장르), 외국어(제목에 한글이 거의 없음), 어린이
    hangul_share: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    with engine.connect() as c:
        for ch, title in c.execute(text("select channel_id, title from programs")):
            hangul_share[ch][1] += 1
            hangul_share[ch][0] += 0 if HANGUL.search(title) else 1
    # 채널별 외국 시리즈 비중: 그 채널 방송 중 TMDB 제작 국가를 아는 시리즈(중복 없이) 가운데 한국이 아닌 것의 비율
    origin_of = {
        key: src["origin"].get(src["series"].get(sid, {}).get("tmdb_id")) for key, sid in sid_of.items()
    }
    chan_series: dict[str, set[str]] = defaultdict(set)
    for r in prog_rows:
        if origin_of.get(r["series_key"]):
            chan_series[r["channel_id"]].add(r["series_key"])
    chan_upd = []
    for ch in channel_rows:
        no, tot = hangul_share.get(ch, [0, 0])
        cat = src["chans"].get(ch)
        known = chan_series.get(ch, set())
        chan_upd.append(
            {
                "id": ch,
                "category": cat,
                "is_foreign": bool(tot and no / tot >= FOREIGN_TITLE_SHARE),
                "is_kids": cat == KIDS_CATEGORY,
                "foreign_share": round(sum(origin_of[k] != "KR" for k in known) / len(known), 3)
                if known
                else None,
                "foreign_matched": len(known),
            }
        )

    prog_upd = []
    for r in prog_rows:
        s = src["progs"].get(r["id"], {})
        sid = sid_of.get(r["series_key"])
        cast_roles = {n: roles[sid][n] for n in r["cast"] if sid in roles and n in roles[sid]}
        prog_upd.append(
            {
                "id": r["id"],
                "episode": r.get("episode"),
                "part": s.get("part"),
                "is_rerun": s.get("rerun"),
                "is_new": new_flag[r["id"]],
                "description": s.get("description"),
                "rating": s.get("rating"),
                "cast_roles": json.dumps(cast_roles, ensure_ascii=False),
            }
        )

    # series 표: 진열대 방송으로 센 값
    days = {r["start"].date() for r in prog_rows}
    per_series: dict[str, dict[str, Any]] = {}
    for r in prog_rows:
        d = per_series.setdefault(r["series_key"], {"n": 0, "ch": set(), "genres": Counter()})
        d["n"] += 1
        d["ch"].add(r["channel_id"])
        d["genres"][r["genre"]] += 1
    with engine.connect() as c:
        titles = dict(
            c.execute(text("select series_key, min(title) from programs group by series_key")).all()
        )
    series_upd = []
    for key, d in per_series.items():
        sid = sid_of.get(key)
        meta = src["series"].get(sid, {})
        series_upd.append(
            {
                "series_key": key,
                "title": titles.get(key) or meta.get("title"),
                "genres": json.dumps([g for g, _ in d["genres"].most_common()], ensure_ascii=False),
                "keywords": json.dumps(meta.get("keywords", []), ensure_ascii=False),
                "tmdb_id": meta.get("tmdb_id"),
                "origin_country": origin_of.get(key),
                "airings_per_week": round(d["n"] * 7 / len(days), 2),
                "channel_count": len(d["ch"]),
            }
        )
    used_people = {lk["person_id"] for lk in link_rows}
    people_upd = [src["people"][p] for p in sorted(used_people)]

    with engine.begin() as c:
        c.execute(
            text(
                "create temp table _e_prog (id varchar, episode varchar, part integer, is_rerun boolean, "
                "is_new boolean, description text, rating varchar, cast_roles text) on commit drop"
            )
        )
        c.execute(
            text(
                "insert into _e_prog values (:id, :episode, :part, :is_rerun, :is_new, :description, :rating, :cast_roles)"
            ),
            prog_upd,
        )
        c.execute(
            text(
                "update programs p set episode = t.episode, part = t.part, is_rerun = t.is_rerun, is_new = t.is_new, "
                "description = t.description, rating = t.rating, cast_roles = t.cast_roles::json "
                "from _e_prog t where p.id = t.id"
            )
        )
        c.execute(
            text(
                "update channels set category = :category, is_foreign = :is_foreign, is_kids = :is_kids, "
                "foreign_share = :foreign_share, foreign_matched = :foreign_matched where id = :id"
            ),
            chan_upd,
        )
        searched = c.execute(
            text("select series_key, origin_country from series where origin_source = 'tmdb_search'")
        ).all()  # 검색으로 채운 제작 국가는 다시 적용 (아래에서 표를 비우므로)
        for table in ("series_people", "people", "series"):  # a_dev 새 표만 비우고 다시 채움
            c.execute(text(f"delete from {table}"))
        c.execute(
            text(
                "insert into series (series_key, title, genres, keywords, tmdb_id, origin_country, airings_per_week, channel_count) "
                "values (:series_key, :title, cast(:genres as json), cast(:keywords as json), :tmdb_id, :origin_country, :airings_per_week, :channel_count)"
            ),
            series_upd,
        )
        if searched:
            c.execute(
                text(
                    "update series set origin_country = :country, origin_source = 'tmdb_search' "
                    "where series_key = :key and origin_country is null"
                ),
                [{"key": k, "country": v} for k, v in searched],
            )
        c.execute(text("insert into people (id, name, tmdb_id) values (:id, :name, :tmdb_id)"), people_upd)
        c.execute(
            text(
                "insert into series_people (series_key, person_id, role, episode_count) "
                "values (:series_key, :person_id, :role, :episode_count)"
            ),
            link_rows,
        )
    return fill_report(engine)


def fill_report(engine: Engine) -> dict[str, Any]:
    """칸별 채워진 비율."""
    out: dict[str, Any] = {}
    with engine.connect() as c:
        n = c.execute(text("select count(*) from programs")).scalar_one()
        for col, cond in [
            ("episode", "episode is not null"),
            ("part", "part is not null"),
            ("is_rerun", "is_rerun is not null"),
            ("is_rerun=true", "is_rerun"),
            ("is_new=true", "is_new"),
            ("description", "description is not null"),
            ("rating", "rating is not null"),
            ("cast_roles(비어 있지 않음)", "cast_roles::text <> '{}'"),
            ("cast(비어 있지 않음)", "\"cast\"::text <> '[]'"),
        ]:
            out[f"programs.{col}"] = (
                c.execute(text(f"select count(*) from programs where {cond}")).scalar_one(),
                n,
            )
        m = c.execute(text("select count(*) from channels")).scalar_one()
        for col, cond in [
            ("category", "category is not null"),
            ("is_foreign=true", "is_foreign"),
            ("is_kids=true", "is_kids"),
        ]:
            out[f"channels.{col}"] = (
                c.execute(text(f"select count(*) from channels where {cond}")).scalar_one(),
                m,
            )
        k = c.execute(text("select count(*) from series")).scalar_one()
        out["series(행)"] = (k, k)
        out["series.tmdb_id"] = (
            c.execute(text("select count(*) from series where tmdb_id is not null")).scalar_one(),
            k,
        )
        out["series.genres(비어 있지 않음)"] = (
            c.execute(text("select count(*) from series where genres::text <> '[]'")).scalar_one(),
            k,
        )
        out["series.origin_country"] = (
            c.execute(text("select count(*) from series where origin_country is not null")).scalar_one(),
            k,
        )
        out["channels.foreign_share(값 있음)"] = (
            c.execute(text("select count(*) from channels where foreign_share is not null")).scalar_one(),
            c.execute(text("select count(*) from channels")).scalar_one(),
        )
        out["series.keywords(비어 있지 않음)"] = (
            c.execute(text("select count(*) from series where keywords::text <> '[]'")).scalar_one(),
            k,
        )
        out["people(행)"] = (c.execute(text("select count(*) from people")).scalar_one(),) * 2
        out["series_people(행)"] = (c.execute(text("select count(*) from series_people")).scalar_one(),) * 2
        role = dict(c.execute(text("select role, count(*) from series_people group by 1")).all())
        out["series_people.role"] = (sum(role.values()), role)
    return out


def format_report(rep: dict[str, Any]) -> str:
    lines = ["칸 | 채워짐 | 전체 | 비율"]
    for k, (a, b) in rep.items():
        if isinstance(b, dict):
            lines.append(f"{k} | {b}")
        else:
            lines.append(f"{k} | {a} | {b} | {a / b:.1%}" if b else f"{k} | {a}")
    return "\n".join(lines)


def main(engine: Engine) -> int:
    print(format_report(enrich(engine)))
    ok, lines = db.verify(engine)
    print(
        "\n".join(lines[:3]),
        "\n검증(해시·날짜별 행 수는 보강 전과 같아야 함):",
        "public 과 같음" if ok else "다름!",
    )
    return 0 if ok else 1


def date_fill_report(engine: Engine) -> list[dict[str, Any]]:
    """날짜별로 보강 칸이 채워진 비율 (programs 전체 대비)."""
    sql = (
        "select start::date::text d, count(*) n, "
        "sum((episode is not null)::int) ep, sum((is_rerun is not null)::int) rr, "
        "sum(is_rerun::int) rerun, sum(is_new::int) newn, "
        "sum((description is not null)::int) de, sum((rating is not null)::int) ra, "
        'sum((json_array_length("cast") > 0)::int) ca, '
        "sum((cast_roles::text not in ('{}', 'null'))::int) cr "
        "from programs group by 1 order by 1"
    )
    keys = ["d", "n", "episode", "is_rerun 채움", "재방송", "is_new", "설명", "등급", "출연진", "cast_roles"]
    with engine.connect() as c:
        return [dict(zip(keys, r, strict=True)) for r in c.execute(text(sql))]


def baseline_hash(engine: Engine, before: str = "2026-12-09") -> dict[str, str]:
    """기준판(옛 날짜) 보강 값의 해시 — 새 날짜 보강이 옛 값을 안 바꿨는지 확인용."""
    import hashlib

    qs = {
        "programs": "select id, episode, part, is_rerun, is_new, description, rating, cast_roles::text, "
        f"\"cast\"::text from programs where start < '{before}' order by id",
        "channels": "select id, category, is_foreign, is_kids, foreign_share, foreign_matched from channels order by id",
        "series": "select series_key, title, genres::text, tmdb_id, origin_country from series order by series_key",
    }
    out = {}
    with engine.connect() as c:
        for name, q in qs.items():
            h = hashlib.md5()
            for r in c.execute(text(q)):
                h.update(repr(tuple(r)).encode())
            out[name] = h.hexdigest()[:12]
    return out
