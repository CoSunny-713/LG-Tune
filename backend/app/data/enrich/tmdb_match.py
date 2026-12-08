"""시리즈 ↔ TMDB 작품 짝짓기. 규칙으로 확신할 때만 '확실', 아니면 '애매'(다음 PR 에서 LLM) 또는 '없음'.

판단 재료
- 제목 유사도: 핵심 제목(앞 '일일드라마'·방송사 이름 등 뗀 것)과 TMDB name·original_name 을 비교용 제목으로 비교
- 한국 작품: origin_country 에 KR 또는 original_language = ko
- 방송사: 그 시리즈가 나온 채널 이름의 방송사(KBS·MBC·SBS·JTBC …) ↔ TMDB 상세의 networks
- 첫 방송일: 같은 조건의 후보가 여럿이면 판단하지 않고 '애매' (재방송이 많아 날짜로 고르기 어려움)

결과 status
- confident: 제목이 같고(유사도 ≥ EXACT) 한국 작품인 후보가 하나뿐이고, 방송사를 알면 방송사도 맞음
- ambiguous: 제목이 같은 한국 작품이 여럿이거나, 방송사가 안 맞거나, 제목이 비슷하기만 함(≥ CLOSE),
  또는 방송사를 확인할 수 없는데 제목이 흔함(짧거나 GENERIC_TITLES, 같은 제목 작품이 여럿) — 잘못 연결하면 엉뚱한
  출연자가 추천되므로 보수적으로
- none: 후보 없음 또는 비슷한 제목 없음
"""

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from ..series import compare_key, is_generic
from ..sources.tmdb import TmdbClient

# ── 고칠 수 있는 목록 ──────────────────────────────────

# 검색 전에 제목 앞에서 떼는 말 (TMDB 작품 이름엔 없음). 떼고 못 찾으면 원래 제목으로 한 번 더
QUERY_PREFIXES = [
    "일일드라마",
    "주말드라마",
    "아침드라마",
    "월화드라마",
    "수목드라마",
    "금토드라마",
    "주말특별기획",
    "특별기획",
    "미니시리즈",
    "대하드라마",
    "밤드라마",
    "KBS",
    "MBC",
    "SBS",
    "EBS",
    "OBS",
    "JTBC",
    "TV조선",
    "MBN",
    "채널A",
    "tvN",
    "ENA",
]
# 채널 이름에 들어 있는 방송사 → TMDB networks 이름(비교용, 앞부분)
BROADCASTERS = {
    "KBS": "kbs",
    "MBC": "mbc",
    "SBS": "sbs",
    "EBS": "ebs",
    "JTBC": "jtbc",
    "TV조선": "tvchosun",
    "MBN": "mbn",
    "채널A": "channela",
    "tvN": "tvn",
    "ENA": "ena",
    "OBS": "obs",
}
MIN_DISTINCT_LEN = 4  # 방송사를 확인할 수 없을 때 '확실' 로 볼 제목의 최소 길이 (비교용 제목 글자 수)
_SEASON = re.compile(r"\s*(?:시즌\s*\d+|S\d+|\d+)\s*$", re.IGNORECASE)
_SUBTITLE = re.compile(r"\s*[:：\-]\s*.+$")
EXACT = 0.92  # 이 이상이면 '같은 제목'
CLOSE = 0.75  # 이 이상이면 '비슷한 제목' (애매)
MAX_DETAILS = 3  # 같은 제목 후보가 여럿일 때 상세를 볼 최대 수

# ── 규칙 ──────────────────────────────────────────────


@dataclass
class Match:
    status: str  # confident | ambiguous | none
    tmdb_id: int | None = None
    name: str = ""
    score: float = 0.0
    reason: str = ""
    candidates: list[dict[str, Any]] = field(
        default_factory=list
    )  # 애매할 때 LLM 에 넘길 후보 (id·이름·첫 방송·나라)
    query: str = ""  # 실제로 결과를 쓴 검색어


def query_title(title: str) -> str:
    """검색어: 앞의 '일일드라마'·방송사 이름 등을 뗀 제목."""
    t = title.strip()
    changed = True
    while changed:
        changed = False
        for pre in QUERY_PREFIXES:
            if t.startswith(pre) and t[len(pre) :].strip():
                t, changed = t[len(pre) :].strip(" -:·"), True
    return t


def queries_for(title: str) -> list[str]:
    """찾아볼 검색어 차례: 앞말 뗀 제목 → 끝 시즌 번호 뗀 것 → ':' 뒤 부제까지 뗀 것 → 원래 제목.

    예: '미스트롯 4' → ['미스트롯 4', '미스트롯'], '크래시2 : 분노의 도로' → [..., '크래시']
    """
    q = query_title(title)
    out = [q]
    no_season = _SEASON.sub("", q).strip()
    no_sub = _SEASON.sub("", _SUBTITLE.sub("", q)).strip()
    for x in (no_season, no_sub, title.strip()):
        if x and x not in out:
            out.append(x)
    return out


def similarity(a: str, b: str) -> float:
    ka, kb = compare_key(a), compare_key(b)
    if not ka or not kb:
        return 0.0
    if ka == kb:
        return 1.0
    return SequenceMatcher(None, ka, kb).ratio()


def broadcaster_tokens(channel_names: list[str]) -> set[str]:
    return {tok for name in channel_names for key, tok in BROADCASTERS.items() if key.lower() in name.lower()}


def _is_korean(c: dict[str, Any]) -> bool:
    return "KR" in (c.get("origin_country") or []) or c.get("original_language") == "ko"


def _brief(c: dict[str, Any], score: float) -> dict[str, Any]:
    return {
        "id": c.get("id"),
        "name": c.get("name"),
        "original_name": c.get("original_name"),
        "first_air_date": c.get("first_air_date"),
        "origin_country": c.get("origin_country"),
        "score": round(score, 2),
    }


def match_series(tmdb: TmdbClient, title: str, channel_names: list[str]) -> Match:
    # 검색어를 차례로 써 보고, 같은 제목(≥ EXACT) 후보가 나오는 첫 검색어에서 멈춤
    seen: dict[int, tuple[float, dict[str, Any], str]] = {}
    used = ""
    for q in queries_for(title):
        for c in tmdb.search_tv(q):
            sc = max(similarity(q, c.get("name", "")), similarity(q, c.get("original_name", "")))
            if c.get("id") is not None and sc > seen.get(c["id"], (-1, None, ""))[0]:
                seen[c["id"]] = (sc, c, q)
        if any(sc >= EXACT for sc, _, qq in seen.values() if qq == q):
            used = q
            break
    if not seen:
        return Match("none", reason="검색 결과 없음", query=query_title(title))
    used = used or max(seen.values(), key=lambda x: x[0])[2]
    result = _decide(tmdb, title, channel_names, seen, used)
    result.query = used
    return result


def _decide(
    tmdb: TmdbClient,
    title: str,
    channel_names: list[str],
    seen: dict[int, tuple[float, dict[str, Any], str]],
    used: str,
) -> Match:

    scored = sorted(((sc, c) for sc, c, _ in seen.values()), key=lambda x: -x[0])
    best_score = scored[0][0]
    exact = [c for sc, c in scored if sc >= EXACT]
    exact_kr = [c for c in exact if _is_korean(c)]
    briefs = [_brief(c, sc) for sc, c in scored[:5]]
    note = "" if used == query_title(title) else f" (검색어 '{used}')"
    if not exact_kr:
        if best_score >= CLOSE:
            return Match(
                "ambiguous", score=best_score, reason="제목이 비슷하기만 함" + note, candidates=briefs
            )
        return Match("none", score=best_score, reason="비슷한 제목 없음" + note, candidates=briefs)

    tokens = broadcaster_tokens(channel_names)
    if not tokens:
        key = compare_key(used)
        common = len(key) < MIN_DISTINCT_LEN or is_generic(key) or len(exact) > 1
        if len(exact_kr) == 1 and not common:
            c = exact_kr[0]
            return Match(
                "confident", c["id"], c.get("name", ""), 1.0, "같은 제목 한국 작품 하나" + note, briefs
            )
        why = "방송사를 확인할 수 없고 제목이 흔함" if common else f"같은 제목 한국 작품 {len(exact_kr)}개"
        return Match("ambiguous", score=1.0, reason=why + note, candidates=briefs)

    if len(exact_kr) > MAX_DETAILS:  # 방송사를 다 확인할 수 없는 후보가 남으면 확정하지 않음
        return Match(
            "ambiguous",
            score=1.0,
            reason="방송사를 확인하지 않은 같은 제목 후보가 남음" + note,
            candidates=briefs,
        )
    fits = []
    for c in exact_kr:
        nets = {compare_key(n.get("name", "")) for n in tmdb.tv(c["id"]).get("networks") or []}
        if any(n.startswith(tok) for n in nets for tok in tokens):
            fits.append(c)
    if len(fits) == 1:
        c = fits[0]
        return Match(
            "confident", c["id"], c.get("name", ""), 1.0, "같은 제목·한국·방송사 맞음" + note, briefs
        )
    if not fits:
        return Match(
            "ambiguous", score=1.0, reason="같은 제목이지만 방송사가 안 맞음" + note, candidates=briefs
        )
    return Match(
        "ambiguous", score=1.0, reason=f"같은 제목·방송사 후보 {len(fits)}개" + note, candidates=briefs
    )
