"""말로 새 ZONE 만들기 (피그마 04.1~04.4): 보고 싶다고 한 말 → ZONE 주제 1~3개.

"80년대 그 시절 노래와 추억의 드라마를 보고 싶어" → memory(주) + drama
"오늘은 지치는 날이라서 잔잔하거나 조용한 프로그램 보며 쉬고 싶어" → travel(주) + animal (분위기 말)

- 규칙이 먼저 (낱말 → 주제, 분위기 말 → 주제 묶음). 먼저 말한 주제가 주 주제 (12/9 주 1 + 부 1~2 규칙).
- 규칙이 하나도 못 찾았을 때만 AI 에게 '아래 주제 이름 중에서 고르기'만 시킨다 (이름·방송을 지어내지 못하게).
- ZONE 이름·소개는 copy.json, 방송은 그날 편성표에서만 고른다 (tvflow.tv_make). 여기서는 주제만 정함.
"""

import asyncio
import re

from .themes import BY_KEY, THEMES
from .voice import compact

MAX_PARTS = 3
# 주제 → 그 주제를 가리키는 낱말 (띄어쓰기를 뺀 글자에 맞춤)
WORDS: dict[str, str] = {
    "memory": r"추억|옛날|그시절|그때그|7080|[6-9]0년대|노래|가요|트로트|트롯|음악|명곡|콘서트|공연|무대|가수",
    "drama": r"드라마|연속극|사극|일일극|주말극",
    "variety": r"예능|웃긴|웃기는|웃음|웃고|코미디|개그|토크쇼",
    "travel": r"여행|관광|풍경|경치|해외|세계|바다|섬(?=마을|여행|구경)|떠나|나들이|동네|시장|골목|기행",
    "food": r"음식|요리|맛집|먹방|먹는|밥상|집밥|레시피|맛있는|반찬",
    "culture": r"교양|다큐|역사|취미|원예|텃밭|배우고|배워|강연|문화|예술|미술|클래식|상식",
    "animal": r"동물|강아지|고양이|반려|멍멍이",
    "love": r"연애|로맨스|중매|소개팅|맞선|사랑이야기",
    "sports": r"스포츠|야구|축구|배구|농구|골프|씨름|경기(?!도)|응원",
    "exercise": r"운동|체조|요가|스트레칭|걷기",
    "news": r"뉴스|시사|세상소식",
}
# 분위기 말 → 주제 묶음 (우리가 정한 규칙, 12/10 밤): 쉬고 싶을 땐 풍경·동물, 신날 땐 노래 무대·예능
MOODS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (r"잔잔|조용|차분|편안|쉬고|쉬면서|쉴|힐링|느긋|멍때", ("travel", "animal")),
    (r"신나|흥겨|흥나|신바람|기분좋|활기|즐거운", ("memory", "variety")),
    (r"웃고싶|우울|심심", ("variety",)),
    (r"뭉클|감동|눈물", ("drama",)),
)
NOT_AFTER = (
    r"(은|는|도|같은거|같은건)?(말고|빼고|빼|싫|제외|안봐|안볼|필요없)"  # "드라마는 빼고" → 그 주제는 뺌
)
SAY_UNKNOWN = (
    "어떤 방송이 보고 싶으신지 잘 못 알아들었어요. “옛날 노래랑 드라마 보고 싶어”처럼 한 번 더 말씀해 주세요."
)
LLM_SYSTEM = (
    "어르신이 TV에 보고 싶은 방송을 말했다. 아래 주제 이름 중 어울리는 것을 1~3개 골라, 더 원하는 것부터 "
    "쉼표로 이어 이름만 답한다. 어울리는 게 없거나 방송 이야기가 아니면 NONE 이라고만 답한다. 다른 말은 쓰지 않는다.\n"
    "주제: " + ", ".join(f"{t.key}({t.short or t.name})" for t in THEMES)
)


def topics(text: str) -> list[str]:
    """말한 순서대로 주제 키 (최대 3개). 뉴스는 조합 재료가 아니라 다른 주제가 있으면 뺌."""
    c = compact(text)
    found: dict[str, float] = {}  # 주제 → 말에서 나온 자리 (-1 = 빼 달라고 함)
    for key, pat in WORDS.items():
        m = re.search(pat, c)
        if m:
            found[key] = -1 if re.match(NOT_AFTER, c[m.end() : m.end() + 8]) else m.start()
    for pat, keys in MOODS:
        m = re.search(pat, c)
        if not m:
            continue
        for i, key in enumerate(keys):
            if found.get(key) != -1:
                found[key] = min(found.get(key, 1e9), m.start() + 0.1 * (i + 1))
    keys = [k for k, _ in sorted(((k, at) for k, at in found.items() if at >= 0), key=lambda x: x[1])]
    mixable = [k for k in keys if BY_KEY[k].mixable]
    if len(keys) > 1:
        keys = mixable or keys[:1]
    return keys[:MAX_PARTS]


def from_llm(answer: str) -> list[str]:
    """AI 답에서 우리가 아는 주제 키만 (모르는 이름·설명은 버림)."""
    out: list[str] = []
    for w in re.split(r"[,\s/·]+", (answer or "").lower()):
        k = re.sub(r"\(.*$", "", w).strip()
        if k in BY_KEY and k not in out:
            out.append(k)
    mixable = [k for k in out if BY_KEY[k].mixable]
    return (mixable if len(out) > 1 else out)[:MAX_PARTS]


async def understand(text: str, llm=None, timeout_s: float = 3.0) -> tuple[list[str], str]:
    """(주제 키, 어떻게 알았나 rule | llm | none)."""
    keys = topics(text)
    if keys:
        return keys, "rule"
    if llm is None or len(compact(text)) < 4:
        return [], "none"
    from ..llm.base import Message

    try:
        answer = await asyncio.wait_for(llm.reply(LLM_SYSTEM, [Message("user", text[:200])]), timeout_s)
    except Exception:  # noqa: BLE001  늦거나 오류 → 규칙 결과(없음) 그대로
        return [], "none"
    keys = from_llm(answer)
    return keys, "llm" if keys else "none"
