"""LLM 으로 빈칸 채우기 — 검색 없는 작업 (이슈 #47).

② tmdb_pick: TMDB '애매' 시리즈 → 후보(첫 방송일·방송사·줄거리)를 주고 맞는 작품 고르기
⑤ genre_keywords: 시리즈 장르 검증 + 키워드 3~5개 (10개씩 묶어서)
⑤ label_role: 뜻 모를 앞 꼬리표가 '프로그램 이름'인지 '꾸밈'인지 (10개씩)
⑤ korean_name: 로마자 출연자 이름 → 한글 이름 (10개씩)

원칙: 공개 편성 정보만 보낸다(시청자 정보 없음). 정해진 JSON 형식을 서버가 검사하고, 확신 없으면 '모름'.
결과는 llm_judgments 에 저장(kind = 작업 이름)해 다시 묻지 않는다. 적용(DB 반영)은 전체 실행 때.
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..collect_db import Person, Series, SeriesMatch, SeriesPerson, SrcChannel, SrcProgram
from ..genres import standard_genre, unify_by_series
from ..sources import SourceError
from ..sources.tmdb import TmdbClient
from .judge import Judge
from .llm import dumps

STANDARD_GENRES = [
    "뉴스",
    "시사",
    "드라마",
    "사극",
    "예능",
    "트로트",
    "교양",
    "다큐",
    "건강",
    "요리",
    "스포츠",
    "영화",
    "취미",
]
PICK_MIN_CONFIDENCE = 0.7
NAME_MIN_CONFIDENCE = 0.8
BATCH = 10  # 묶음 크기 (호출 1번에 묻는 항목 수 상한)
MISSING_ROUNDS = 3  # 빠진 항목을 다시 묻는 최대 횟수 (처음 묻기 포함)
_HANGUL_NAME = re.compile(r"^[가-힣]{2,5}$")


@dataclass
class SeriesInfo:
    series: Series
    genre: str
    channels: list[str]
    count: int
    samples: list[str] = field(default_factory=list)  # 편성 설명·부제 예

    def brief(self) -> dict[str, Any]:
        return {
            "제목": self.series.title,
            "채널": self.channels[:4],
            "장르": self.genre,
            "5일간_방송_수": self.count,
            "설명_예": self.samples[:2],
        }


def series_infos(collect: Session, series_ids: set[int] | None = None) -> dict[int, SeriesInfo]:
    """후보 채널에 나온 시리즈의 공개 편성 정보 (제목·채널·장르·편수·설명 예)."""
    cands = {
        c.src_id: c
        for c in collect.scalars(
            select(SrcChannel).where(SrcChannel.source == "uplus", SrcChannel.is_candidate.is_(True))
        )
    }
    q = select(
        SrcProgram.series_id,
        SrcProgram.title,
        SrcProgram.genre,
        SrcProgram.src_channel_id,
        SrcProgram.description,
        SrcProgram.extra,
    ).where(SrcProgram.src_channel_id.in_(cands), SrcProgram.series_id.is_not(None))
    if series_ids is not None:
        q = q.where(SrcProgram.series_id.in_(series_ids))
    count: Counter = Counter()
    chans: dict[int, Counter] = defaultdict(Counter)
    samples: dict[int, list[str]] = defaultdict(list)
    pairs = []
    for sid, title, code, ch, desc, extra in collect.execute(q):
        count[sid] += 1
        chans[sid][cands[ch].name] += 1
        pairs.append((sid, standard_genre(title, code, cands[ch].genre)))
        for text in ((desc or "")[:100], (extra or {}).get("subtitle", "")):
            if text and text not in samples[sid] and len(samples[sid]) < 3:
                samples[sid].append(text)
    genre = unify_by_series(pairs)
    series = {s.id: s for s in collect.scalars(select(Series).where(Series.id.in_(count)))}
    return {
        sid: SeriesInfo(
            series[sid], genre[sid], [c for c, _ in chans[sid].most_common()], count[sid], samples[sid]
        )
        for sid in count
    }


# ── ② TMDB 애매 → 고르기 ────────────────────────────────

PICK_SCHEMA = {
    "type": "object",
    "properties": {
        "choice_id": {"type": "integer", "description": "맞는 후보의 id. 없거나 모르면 0"},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["choice_id", "confidence", "reason"],
}


def ambiguous_targets(collect: Session, infos: dict[int, SeriesInfo]) -> list[tuple[SeriesInfo, SeriesMatch]]:
    rows = collect.execute(
        select(SeriesMatch).where(SeriesMatch.source == "tmdb", SeriesMatch.status == "ambiguous")
    ).scalars()
    out = [(infos[m.series_id], m) for m in rows if m.series_id in infos and m.candidates]
    out.sort(key=lambda x: (-x[0].count, x[0].series.series_key))
    return out


def candidate_details(tmdb: TmdbClient, cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for c in cands[:5]:
        try:
            tv = tmdb.tv(c["id"])
        except SourceError:
            tv = {}
        out.append(
            {
                "id": c["id"],
                "이름": c.get("name"),
                "원제": c.get("original_name"),
                "첫_방송": tv.get("first_air_date") or c.get("first_air_date"),
                "방송사": [n.get("name") for n in tv.get("networks") or []],
                "나라": tv.get("origin_country") or c.get("origin_country"),
                "회차": tv.get("number_of_episodes"),
                "줄거리": (tv.get("overview") or "")[:200],
            }
        )
    return out


def pick_prompt(info: SeriesInfo, details: list[dict[str, Any]]) -> str:
    return (
        "한국 TV 편성표의 프로그램이 아래 TMDB 후보 중 어느 작품인지 고르세요.\n"
        "- 제목이 같아도 나라·방송사·시기가 다르면 다른 작품입니다. 케이블 채널은 지상파·종편 프로그램을 재방송하기도 합니다.\n"
        "- 확실하지 않으면 choice_id 를 0 으로, confidence 를 낮게 답하세요. 추측하지 마세요.\n"
        f"편성표 프로그램: {dumps(info.brief())}\n"
        f"TMDB 후보: {dumps(details)}\n"
        "JSON 으로만 답하세요: choice_id(정수), confidence(0~1), reason(한 문장)."
    )


def validate_pick(obj: dict[str, Any], ids: set[int]) -> dict[str, Any] | None:
    try:
        cid, conf = int(obj["choice_id"]), float(obj["confidence"])
    except (KeyError, TypeError, ValueError):
        return None
    if not 0 <= conf <= 1 or (cid and cid not in ids):
        return None
    ok = bool(cid) and conf >= PICK_MIN_CONFIDENCE
    return {
        "status": "확실" if ok else "모름",
        "choice_id": cid if ok else None,
        "confidence": conf,
        "reason": str(obj.get("reason", ""))[:200],
    }


def run_tmdb_pick(
    judge: Judge, tmdb: TmdbClient, info: SeriesInfo, match: SeriesMatch, kind: str = "tmdb_pick"
) -> dict | None:
    details = candidate_details(tmdb, match.candidates)
    ids = {d["id"] for d in details}
    question = {"series_key": info.series.series_key, "candidates": sorted(ids)}
    return judge.ask_task(
        kind, question, pick_prompt(info, details), PICK_SCHEMA, lambda o: validate_pick(o, ids)
    )


# ── ⑤ 묶음 작업 ────────────────────────────────────────


def _items_schema(item_props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "integer"}, **item_props},
                    "required": ["id", *required],
                },
            }
        },
        "required": ["items"],
    }


GENRE_SCHEMA = _items_schema(
    {"genre": {"type": "string"}, "keywords": {"type": "array", "items": {"type": "string"}}},
    ["genre", "keywords"],
)
LABEL_SCHEMA = _items_schema({"kind": {"type": "string"}}, ["kind"])
NAME_SCHEMA = _items_schema(
    {"korean_name": {"type": "string"}, "confidence": {"type": "number"}}, ["korean_name", "confidence"]
)


def genre_prompt(batch: list[dict[str, Any]]) -> str:
    return (
        "한국 TV 프로그램마다 (1) 표준 장르 하나와 (2) 시청자가 찾을 만한 키워드 3~5개를 답하세요.\n"
        f"- 표준 장르는 이 중 하나: {', '.join(STANDARD_GENRES)}. 모르면 '모름'.\n"
        "- 키워드는 주제·형식·대상 (예: 여행, 시골, 노년, 맛집). 출연자 이름은 넣지 마세요. 제목에 없는 내용을 지어내지 마세요.\n"
        f"프로그램: {dumps(batch)}\n"
        "JSON 으로만: items = [{id, genre, keywords}]"
    )


def validate_genre(obj: dict[str, Any], ids: set[int]) -> dict[str, Any] | None:
    items = obj.get("items")
    if not isinstance(items, list):
        return None
    out = {}
    for it in items:
        if not isinstance(it, dict) or it.get("id") not in ids:
            continue
        g = it.get("genre")
        raw_kws = it.get("keywords")
        if not isinstance(raw_kws, list):  # 목록이어야 하는 칸이 다른 모양이면 이 항목은 버림
            continue
        kws = [k.strip() for k in raw_kws if isinstance(k, str) and 0 < len(k.strip()) <= 15]
        out[str(it["id"])] = {
            "genre": g if g in STANDARD_GENRES else "모름",
            "keywords": kws[:5] if len(kws) >= 3 else [],
        }
    return {"items": out, "confidence": 1.0} if out else None


def label_prompt(batch: list[dict[str, Any]]) -> str:
    return (
        "한국 TV 편성표 제목 앞의 [대괄호 꼬리표]가 무엇인지 고르세요.\n"
        "- '프로그램이름': 꼬리표가 큰 프로그램·시리즈 이름이고 뒤는 그 안의 회차·코너 (예: [미스터트롯3] 가수의 여정)\n"
        "- '꾸밈': 방송 형식·홍보·분류 표시 (예: [자막], [재방송], [특선], [인기 다큐])\n"
        "- '모름': 확실하지 않음\n"
        f"꼬리표: {dumps(batch)}\n"
        "JSON 으로만: items = [{id, kind}]  (kind 는 프로그램이름 / 꾸밈 / 모름)"
    )


def validate_label(obj: dict[str, Any], ids: set[int]) -> dict[str, Any] | None:
    items = obj.get("items")
    if not isinstance(items, list):
        return None
    out = {
        str(it["id"]): (it.get("kind") if it.get("kind") in ("프로그램이름", "꾸밈") else "모름")
        for it in items
        if isinstance(it, dict) and it.get("id") in ids
    }
    return {"items": out, "confidence": 1.0} if out else None


def name_prompt(batch: list[dict[str, Any]]) -> str:
    return (
        "로마자로 적힌 한국 방송인의 한글 이름을 답하세요.\n"
        "- 출연 프로그램을 참고하세요. 확실하지 않으면 korean_name 을 '모름', confidence 를 낮게. 추측하지 마세요.\n"
        "- 한국인이 아니면 '모름'.\n"
        f"사람: {dumps(batch)}\n"
        "JSON 으로만: items = [{id, korean_name, confidence}]"
    )


def validate_name(obj: dict[str, Any], ids: set[int]) -> dict[str, Any] | None:
    items = obj.get("items")
    if not isinstance(items, list):
        return None
    out = {}
    for it in items:
        if not isinstance(it, dict) or it.get("id") not in ids:
            continue
        name, conf = str(it.get("korean_name", "")).strip(), it.get("confidence")
        conf = float(conf) if isinstance(conf, int | float) else 0.0
        ok = bool(_HANGUL_NAME.match(name)) and conf >= NAME_MIN_CONFIDENCE
        out[str(it["id"])] = {"korean_name": name if ok else "모름", "confidence": conf}
    return {"items": out, "confidence": 1.0} if out else None


def run_batches(
    judge: Judge, kind: str, items: list[dict[str, Any]], prompt_fn, schema, validate_fn
) -> dict[str, Any]:
    """BATCH 개씩 묶어 묻고, id → 결과를 합친다.

    답에서 빠진(또는 모양이 틀린) 항목은 그 항목들만 모아 다시 묻는다 (최대 MISSING_ROUNDS 번, #49).
    각 묶음 답은 저장되므로 다시 실행해도 같은 순서로 저장분을 읽고, 아직 답 못 받은 묶음부터 이어서 한다.
    """
    merged: dict[str, Any] = {}
    for i in range(0, len(items), BATCH):
        todo = items[i : i + BATCH]
        for _ in range(MISSING_ROUNDS):
            ids = {b["id"] for b in todo}
            question = {"items": [{k: v for k, v in b.items()} for b in todo]}
            res = judge.ask_task(
                kind,
                question,
                prompt_fn(todo),
                schema,
                lambda o, ids=ids: validate_fn(o, ids),
                items=len(todo),
            )
            if res:
                merged |= res["items"]
            todo = [b for b in todo if str(b["id"]) not in merged]
            if not todo:
                break
    return merged


def unknown_labels(collect: Session, limit: int) -> list[dict[str, Any]]:
    rows = collect.execute(
        select(SrcProgram.extra, SrcProgram.title).where(SrcProgram.extra.is_not(None))
    ).all()
    seen: dict[str, Counter] = defaultdict(Counter)
    for extra, title in rows:
        if (extra or {}).get("label_role") == "모름":
            seen[extra["label"]][title] += 1
    labels = sorted(seen, key=lambda lb: -sum(seen[lb].values()))[:limit]
    return [
        {"id": i, "꼬리표": lb, "제목_예": [t for t, _ in seen[lb].most_common(2)]}
        for i, lb in enumerate(labels, 1)
    ]


def romanized_people(collect: Session, limit: int) -> list[dict[str, Any]]:
    rows = collect.execute(
        select(Person.id, Person.name, Person.department, Series.title)
        .join(SeriesPerson, SeriesPerson.person_id == Person.id)
        .join(Series, Series.id == SeriesPerson.series_id)
        .where(SeriesPerson.role.in_(("host", "regular")), Series.tmdb_id.is_not(None))
    ).all()
    by: dict[int, dict[str, Any]] = {}
    for pid, name, dept, title in rows:
        if re.search("[가-힣]", name):
            continue
        d = by.setdefault(pid, {"id": pid, "로마자_이름": name, "분야": dept, "출연_프로그램": []})
        if title not in d["출연_프로그램"] and len(d["출연_프로그램"]) < 3:
            d["출연_프로그램"].append(title)
    return sorted(by.values(), key=lambda d: d["id"])[:limit]


def pending_batch_items(judge: Judge, kind: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """run_batches 와 같은 순서로 저장된 답만 읽어서(LLM 안 부름) 아직 답 못 받은 항목을 돌려준다."""
    pending: list[dict[str, Any]] = []
    for i in range(0, len(items), BATCH):
        todo = items[i : i + BATCH]
        for _ in range(MISSING_ROUNDS):
            res = judge.saved_answer(kind, {"items": [dict(b) for b in todo]})
            if res is None:
                pending += todo
                break
            done = set(res.get("items", {}))
            todo = [b for b in todo if str(b["id"]) not in done]
            if not todo:
                break
    return pending
