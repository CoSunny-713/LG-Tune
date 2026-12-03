"""고른 이유: 칸 하나 → 어르신께 보여 줄 한 줄 + 그 근거 코드(basis).

근거 코드는 기준표 M5(이유가 실제 근거와 일치) 검사에 쓴다. 예: "cast:송미란" = 송미란 님이 실제로 나오고 좋아함.
여러 근거면 "+" 로 잇는다 (예: "series+new" = 자주 보는 프로그램의 새 회차).
"""

from dataclasses import dataclass

from .plan import BACKGROUND, NOVELTY, PIN, PREFER, REPRESENTATIVE, Entry

KEEP_ON = "평소 이 시간엔 TV 를 켜 두셔서"

UNKNOWN_TASTE = "아직 취향을 몰라서 새로 하는 방송 위주로 골랐어요"


@dataclass(frozen=True)
class Reason:
    text: str
    basis: str


def has_batchim(word: str) -> bool:
    last = word[-1] if word else ""
    return "가" <= last <= "힣" and (ord(last) - ord("가")) % 28 != 0


def ieyo(word: str) -> str:
    """받침 있으면 '이에요', 없으면 '예요' (프로그램이에요 / 트로트예요)."""
    return f"{word}이에요" if has_batchim(word) else f"{word}예요"


def wa(word: str) -> str:
    """받침 있으면 '과', 없으면 '와' (교양과 / 트로트와)."""
    return f"{word}과" if has_batchim(word) else f"{word}와"


def explain(
    e: Entry, knows_taste: bool = True, favorite: str | None = None, trial: tuple[str, ...] = ()
) -> Reason:
    """칸의 역할·종류·점수 내역에서 이유와 근거를 만든다."""
    genre = getattr(e.source, "genre", "")
    if e.kind == "fill" and e.fill_why and e.fill_why != "habit":
        return _fill_reason(e)
    if e.kind == "fill":
        if e.role == BACKGROUND:
            return Reason(f"{KEEP_ON} {e.channel_id} 이어서 틀어 드려요", "background")
        return Reason("채널을 그대로 두고 이어서 봐요", "fill")
    if e.role == NOVELTY:
        what = "콘텐츠" if e.kind == "lg" else "방송"
        if genre in trial:  # 관심사 맛보기 (D73)
            return Reason(f"관심사로 고르신 {genre} 맛보기 " + ieyo(what), f"trial:{genre}")
        return Reason(
            f"새로 추천해 드려요 — 좋아하시는 {wa(favorite or '')} 가까운 {genre} " + ieyo(what),
            f"novelty:{genre}",
        )
    if e.kind == "lg":
        return _lg_reason(e, genre)
    if e.role == PIN:
        return Reason("매일 챙겨 드리기로 한 " + ieyo("방송"), "pin")
    if e.role == PREFER:
        return Reason(
            f"이 시간엔 {e.rule_genre} 보시기로 하셔서 챙긴 " + ieyo("방송"), f"prefer:{e.rule_genre}"
        )
    if e.role == REPRESENTATIVE:
        return Reason(f"오늘 꼭 챙겨 보실 {e.title} 새 회차예요", "representative")
    if not knows_taste:
        return Reason(UNKNOWN_TASTE, "unknown_taste")
    return _from_score(e)


def _fill_reason(e: Entry) -> Reason:
    """빈 시간을 취향으로 채운 방송의 이유 (gaps 채우는 순서)."""
    if e.fill_why == "series":
        return Reason("하루표에 있는 프로그램의 다른 " + ieyo("회차"), "more_episode")
    if e.fill_why == "cast":
        return Reason(f"{e.scored.top_cast} 님이 나와요", f"cast:{e.scored.top_cast}")
    if e.fill_why == "genre":
        return Reason(f"좋아하시는 {e.scored.top_genre} " + ieyo("방송"), f"genre:{e.scored.top_genre}")
    if e.fill_why == "explore":  # 첫 주 고루 채우기 (D87): 아는 취향이면 그 이유, 모르면 '고루'
        parts = e.scored.parts if e.scored else {}
        if parts.get("series", 0) > 0:
            return Reason("자주 보시는 " + ieyo("프로그램"), "series")
        if parts.get("cast", 0) > 0 and e.scored.top_cast:
            return Reason(f"{e.scored.top_cast} 님이 나와요", f"cast:{e.scored.top_cast}")
        if parts.get("genre", 0) > 0 and e.scored.top_genre:
            return Reason(f"좋아하시는 {e.scored.top_genre} " + ieyo("방송"), f"genre:{e.scored.top_genre}")
        genre = getattr(e.source, "genre", "")
        return Reason(f"여러 가지를 고루 보여 드려요 — {genre} " + ieyo("방송"), f"explore:{genre}")
    if e.scored and not e.scored.timeslot_seen:
        return Reason("채널을 그대로 두고 이어서 봐요", "fill")  # 기록 없는 시간대는 습관 이유를 못 댐
    return Reason("이 시간에 자주 보시는 " + ieyo("방송"), "timeslot")  # (habit 은 배경 편성 이유로)


def _lg_reason(e: Entry, genre: str) -> Reason:
    """LG 콘텐츠 이유는 취향 근거(좋아하는 출연자·장르)를 말한다. 배경 편성이면 '켜 두셔서'로 시작."""
    parts = e.scored.parts if e.scored else {}
    cast = e.scored.top_cast if e.scored else None
    liked = {k: v for k, v in parts.items() if k in ("cast", "genre") and v > 0}
    if not cast:
        liked.pop("cast", None)
    if not liked:
        return Reason("빈 시간에 볼 만한 " + ieyo(f"{e.channel_id} {genre}"), f"lg:{genre}")
    if max(liked, key=lambda k: (liked[k], k)) == "cast":
        what, basis = f"{cast} 님이 나오는 {e.channel_id} 콘텐츠", f"cast:{cast}"
    else:
        top_genre = e.scored.top_genre
        what, basis = f"좋아하시는 {top_genre} 장르 {e.channel_id} 콘텐츠", f"genre:{top_genre}"
    if e.role == BACKGROUND:
        return Reason(f"{KEEP_ON} {what}를 이어서 틀어 드려요", f"background+{basis}")
    return Reason(ieyo(what), basis)


def _from_score(e: Entry) -> Reason:
    """점수를 가장 많이 올린 항목으로 이유를 고른다 (기여가 0 인 항목은 이유로 안 씀)."""
    p = e.source
    parts = e.scored.parts if e.scored else {}
    positive = {k: v for k, v in parts.items() if v > 0}
    if e.scored and e.scored.top_cast is None:
        positive.pop("cast", None)  # 출연자 정보가 없을 때 넣은 기본값은 "○○ 님이 나와요"의 근거가 아님
    if e.scored and not e.scored.timeslot_seen:
        positive.pop("timeslot", None)  # 기록 없는 시간대의 중립값은 "이 시간에 자주 보시는"의 근거가 아님
    if not positive:
        return Reason("오늘 볼 만한 " + ieyo("방송"), "none")
    top = max(positive, key=lambda k: (positive[k], k))
    if top == "series":
        if getattr(p, "is_new", False):
            return Reason("자주 보시는 " + ieyo("프로그램 새 회차"), "series+new")
        return Reason("자주 보시는 " + ieyo("프로그램"), "series")
    if top == "cast":
        return Reason(f"{e.scored.top_cast} 님이 나와요", f"cast:{e.scored.top_cast}")
    if top == "genre":
        return Reason(f"좋아하시는 {e.scored.top_genre} " + ieyo("방송"), f"genre:{e.scored.top_genre}")
    if top == "timeslot":
        return Reason("이 시간에 자주 보시는 " + ieyo("방송"), "timeslot")
    if top == "channel":  # 자주 보는 채널 (D96, config.CHANNEL_WEIGHT 를 켰을 때만 생김)
        return Reason(f"자주 보시는 채널({e.channel_id})의 " + ieyo("방송"), "channel")
    if top == "fresh":
        if getattr(p, "is_live", False):
            return Reason(ieyo("생방송"), "live")
        return Reason("새로 하는 " + ieyo("회차"), "new")
    return Reason("가족이 추천한 " + ieyo("프로그램"), "family")


def make_reason(e: Entry, knows_taste: bool = True, favorite: str | None = None) -> str:
    return explain(e, knows_taste, favorite).text
