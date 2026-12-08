"""방송 성격 판정 (어린이·교육 / 외국어 / 성인). 편성표 제목·채널만으로 판단한다."""

import re
from typing import Any

from . import config

_HANGUL = re.compile("[가-힣]")
_LATIN = re.compile("[A-Za-z]")

KIDS_EDU, FOREIGN, ADULT = "어린이·교육", "외국어", "성인"


def hangul_ratio(title: str) -> float | None:
    """제목의 글자(한글+영문) 중 한글 비율. 글자가 없으면(숫자·기호뿐) None."""
    hangul = len(_HANGUL.findall(title))
    latin = len(_LATIN.findall(title))
    return hangul / (hangul + latin) if hangul + latin else None


def unfit_kind(
    title: str, channel_id: str, chan: Any = None, rating: str | None = None, origin: str | None = None
) -> str | None:
    """하루표에 넣기 전에 '좋아한다는 신호'가 있어야 하는 방송이면 그 종류, 아니면 None.
    채널 분류(chan: 보강된 channels 칸)와 시청 등급이 우선이고, 제목·채널 이름 규칙은 보조.
    보강 칸이 없으면(chan·rating 이 None) 제목·채널 이름 규칙만으로 판정한다."""
    if chan is not None and (chan.is_kids or chan.category == config.KIDS_CATEGORY):
        return KIDS_EDU
    if channel_id in config.KIDS_EDU_CHANNELS or any(w in title for w in config.KIDS_EDU_WORDS):
        return KIDS_EDU
    if rating == config.ADULT_RATING or any(w in title for w in config.ADULT_WORDS):
        return ADULT
    if chan is not None and chan.is_foreign:
        return FOREIGN
    if not config.FOREIGN_3H:  # 3g 판정: 제목에 한글이 한 글자도 없으면 외국어
        return None if _HANGUL.search(title) else FOREIGN
    if (
        chan is not None
        and (chan.foreign_matched or 0) >= config.CHANNEL_FOREIGN_MIN_MATCHED
        and (chan.foreign_share or 0) >= config.CHANNEL_FOREIGN_SHARE_MIN
    ):
        return FOREIGN
    if config.FOREIGN_BY_ORIGIN and origin is not None and origin not in config.KOREA_CODES:
        return FOREIGN
    ratio = hangul_ratio(title)
    if ratio is not None and ratio < config.FOREIGN_HANGUL_RATIO_MAX:
        return FOREIGN
    return None


def program_kind(p: Any, extra: Any = None) -> str | None:
    if extra is None:
        return unfit_kind(p.title, p.channel_id)
    return unfit_kind(
        p.title,
        p.channel_id,
        extra.channel(p.channel_id),
        extra.program(p.id).rating,
        extra.origins.get(p.series_key),
    )


def log_kind(log: Any, chan: Any = None) -> str | None:
    """시청 기록은 제목이 없어 시리즈 키(title:정리한제목)로 판단. 채널 분류는 있으면 같이 씀."""
    key = log.series_key or ""
    title = key.split(":", 1)[1] if ":" in key else key
    return unfit_kind(title, log.channel_id, chan)
