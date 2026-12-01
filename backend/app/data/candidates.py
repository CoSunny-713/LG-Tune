"""후보 채널 고르기: src_channels.is_candidate 를 규칙으로 채운다 (이슈 #31 결정).

후보 = 하루표에 들어갈 수 있는 채널. 진열대(공통 channels·programs)에는 후보 채널만 넣는다.
목록은 이 파일 맨 위에서만 고친다. 규칙은 위에서부터 차례로 보고, 처음 걸린 이유로 뺀다.

1. 편성 없는 채널 → 뺌
2. 이름이 KEEP_CHANNELS 에 있으면 → 남김 (예외)
3. 장르가 EXCLUDE_GENRES 이거나 장르가 없음 → 뺌 (홈쇼핑·어린이/교육, 장르 없음 = U+ 성인 분류)
4. 이름이 PROMO_CHANNELS·ADULT_CHANNELS·RELIGION_CHANNELS 에 있음 → 뺌 (홍보·VOD 안내·성인·종교)
5. 같은 번호를 지역 방송이 나눠 쓰면 SEOUL_BY_NUMBER 의 서울 채널만 남김 (같은 이름이 둘이면 하나만)
"""

from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from .collect_db import SrcChannel, SrcProgram

# ── 고칠 수 있는 목록 ──────────────────────────────────

# 장르째로 빼는 U+ 채널 장르. 공공/종교는 장르째로 빼지 않음 (공공 채널은 남기고 종교만 이름으로 뺌)
EXCLUDE_GENRES = {"홈쇼핑", "어린이/교육"}

ADULT_CHANNELS = {"플레이보이", "미드나잇", "핑크하우스", "비너스TV", "비키", "허니TV", "디자이어TV"}
RELIGION_CHANNELS = {
    "CTS",
    "CBS",
    "CGN",
    "C채널",
    "GOODTV",
    "가톨릭평화방송",
    "BTN",
    "BBS",
    "상생방송",
    "원음방송",
}

# 방송이 아니라 U+ 홍보·VOD 안내 채널 (이름 그대로, 또는 이름에 들어간 말)
PROMO_CHANNELS = {"U+tv 라이브", "U+투데이", "유플릭스무비"}
PROMO_NAME_PARTS = ("월정액",)

# 장르로는 빠지지만 남기는 채널: 어른도 보는 EBS 계열 교육 채널
KEEP_CHANNELS = {"EBS+1", "EBS+2", "EBS English"}

# 같은 번호를 지역 방송이 나눠 쓰는 번호 → 남길 서울 채널 이름
SEOUL_BY_NUMBER = {5: "SBS", 7: "KBS2", 9: "KBS1", 11: "MBC"}

# ── 규칙 ──────────────────────────────────────────────


@dataclass
class CandidateStats:
    candidates: int = 0
    excluded: Counter = field(default_factory=Counter)  # 뺀 이유 → 채널 수
    by_genre: Counter = field(default_factory=Counter)  # 후보의 장르 → 채널 수


def exclude_reason(ch: SrcChannel, has_programs: bool) -> str:
    """뺄 이유. 후보면 ''."""
    if not has_programs:
        return "편성 없음"
    if ch.name in KEEP_CHANNELS:
        return ""
    if not ch.genre:
        return "장르 없음(성인 분류)"
    if ch.genre in EXCLUDE_GENRES:
        return f"장르: {ch.genre}"
    if ch.name in PROMO_CHANNELS or any(part in ch.name for part in PROMO_NAME_PARTS):
        return "홍보·VOD 안내"
    if ch.name in ADULT_CHANNELS:
        return "성인"
    if ch.name in RELIGION_CHANNELS:
        return "종교"
    seoul = SEOUL_BY_NUMBER.get(ch.number)
    if seoul and ch.name != seoul:
        return "지역 방송"
    return ""


def mark_candidates(collect: Session, source: str = "uplus") -> CandidateStats:
    """그 출처 채널의 is_candidate 를 다시 계산해 저장한다 (몇 번 돌려도 같은 결과)."""
    with_programs = set(
        collect.scalars(select(SrcProgram.src_channel_id).where(SrcProgram.source == source).distinct())
    )
    channels = sorted(
        collect.scalars(select(SrcChannel).where(SrcChannel.source == source)),
        key=lambda c: (len(c.src_id), c.src_id),  # 같은 이름이 둘이면 ID 가 작은 쪽을 남김 (정해진 순서)
    )
    stats = CandidateStats()
    seen: set[str] = set()
    for ch in channels:
        reason = exclude_reason(ch, ch.src_id in with_programs)
        if not reason and ch.name in seen:
            reason = "같은 이름 중복"
        ch.is_candidate = not reason
        if reason:
            stats.excluded[reason] += 1
        else:
            seen.add(ch.name)
            stats.candidates += 1
            stats.by_genre[ch.genre] += 1
    collect.commit()
    return stats
