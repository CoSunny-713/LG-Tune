"""v2 고른 이유: 실제 근거(본 기록·설정·편성 정보)가 있는 신호 중 점수를 가장 많이 올린 것만 말한다.
채운 평균값은 근거가 아니므로 이유가 되지 않는다.
개인 근거가 하나도 없으면 (3단계) 집단 사전값으로: 인기 대리 지표가 높으면 '많은 분이 즐겨 보는 저녁 드라마예요',
지상파·종편이면 '{채널} 방송이에요', 아니면 '오늘 볼 만한 방송이에요'."""

from ..engine_legacy.planner import Entry
from ..engine_legacy.reason import ieyo
from ..engine_legacy.reason import make_reason as v1_make_reason
from . import config
from .profile import Profile


def make_reason(e: Entry, profile: Profile) -> str:
    if e.kind != "pick" or e.pinned or e.scored is None or not hasattr(e.scored, "evidence"):
        return v1_make_reason(e)  # 채널 유지·LG 빈 시간·챙김 규칙은 v1 문장 그대로
    s, p = e.scored, e.source
    grounded = [k for k in s.evidence if s.parts.get(k, 0) > 0]
    if not grounded:
        return _prior_reason(e)
    top = max(grounded, key=lambda k: (s.parts[k], k))
    src = s.evidence[top]
    if top == "series":
        if src == "log":
            return "자주 보시는 " + ieyo("프로그램 새 회차" if getattr(p, "is_new", False) else "프로그램")
        return "좋아하신다고 한 " + ieyo("프로그램")
    if top == "cast":
        if src == "graph":
            return f"좋아하시는 분과 함께 나온 {s.top_cast} 님이 나와요"
        return f"{s.top_cast} 님이 나와요"
    if top == "genre":
        return f"좋아하시는 {s.top_genre} " + ieyo("방송")
    if top == "timeslot":
        return "이 시간에 자주 보시는 " + ieyo("방송")
    if top == "fresh":
        return ieyo("생방송") if getattr(p, "is_live", False) else "새로 하는 " + ieyo("회차")
    return "가족이 추천한 " + ieyo("프로그램")


def _prior_reason(e: Entry) -> str:
    pr = getattr(e.scored, "prior", None)
    if pr is None:
        return "오늘 볼 만한 " + ieyo("방송")
    if pr.popular >= config.POPULAR_REASON_MIN:
        return f"많은 분이 즐겨 보는 {pr.band} " + ieyo(pr.top_genre)
    if e.channel_id in config.CHANNEL_TIER:
        return f"{e.channel_id}에서 하는 " + ieyo(pr.top_genre)
    return "오늘 볼 만한 " + ieyo("방송")
