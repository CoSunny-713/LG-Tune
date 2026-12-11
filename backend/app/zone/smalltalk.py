"""일반 질문 대답 (12/10 사용자: 셋톱처럼 웬만한 건 대답. 부르는 이름 없이 버튼 누르고 말하기, 날씨는 안 함).

명령이 아닌 말에만 온다 = 음성 분류(voice.understand)가 '모르는 말'(guide, 기본 안내)로 끝낸 뒤.
그래서 "요리 틀어줘" 같은 명령 판단은 이 파일이 생기기 전과 똑같다. 순서:

| 무엇 | 어떻게 | AI |
| --- | --- | --- |
| 급한 말(쓰러졌어·숨이 안 쉬어져) | 119·가족에게 연락하라고 | 안 씀 |
| 시간·날짜·요일 · "넌 누구야" · 인사 | 정해 둔 문장 | 안 씀 |
| 건강·약·돈·법 | 답하지 않고 의사·약사·가족·은행에 물어보라고 (틀린 답이 위험) | 안 씀 |
| 뉴스·세상 소식 | 지어내지 않고 뉴스 ZONE 을 틀지 되물음 | 안 씀 |
| 그 밖의 상식·잡담 | Haiku 한두 문장. 존댓말·길이를 코드로 다시 검사, 모르면 모른다고 | 씀 |

방송 내용(누가 나왔나·줄거리·음식)은 여기서 답하지 않는다 → 화면 속 질문(ask.py).
키가 없거나(가짜 AI·test) 늦거나 답이 이상하면 None → 호출한 쪽이 원래 안내 문장을 그대로 씀.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from . import voice

KST = ZoneInfo("Asia/Seoul")
MAX_CHARS = 110  # 소리로 읽을 길이 (두 문장쯤)
WEEKDAY = "월화수목금토일"

R_URGENT = r"쓰러(졌|지|질)|숨(을|이)?(못쉬|안쉬|막혀)|가슴이?너무아|살려(줘|주)|119|피가(많이|계속)|의식이없"
R_TIME = r"몇시(야|냐|니|지|고|예요|에요|인가|인지|쯤|됐|나됐|여|요|$)|지금시간|현재(시각|시간)|시간(이|좀)?(어떻게됐|알려|갈차|몇시)"
R_TIME_NOT = r"몇시(에|부터|까지)|언제|방송|끝나|시작|해요?$"
R_DATE = r"며칠|몇일(이|야|이야|이냐|이지|인가|$)|몇월|오늘날짜|날짜(가|좀)?(어떻게|알려|뭐)|(무슨|몇|먼|뭔)요일|요일(이)?(뭐|어떻게)"
R_DATE_NOT = r"언제|방송|에해|동안|전에|후에|뒤에|남았"
R_WHO = r"(너|넌|니|네|자네|당신|얘)(는|은|가)?(누구|뭐야|뭐니|뭐하는|이름)|(이름|성함)(이|은)?(뭐|뭔|어떻게)|누구세요|누구(냐|니|고)$"
R_WHO_NOT = r"저사람|이사람|그사람|저분|이분|저여자|저남자|가수|배우|출연|나오는|노래|방송"
R_HELLO = r"^(안녕|안녕하세요|안녕하십니까|반가워|반갑습니다|좋은아침|잘잤어|잘있었어)"
R_THANKS = r"고마워|고맙|감사|수고했|수고많|잘했어|똑똑하네|기특"
R_NIGHT = r"잘자|주무세요|잘게|자러간다|이만잘"
R_HEALTH = (
    r"(?<![예계])약(을|은|이|도)?(먹|복용|끊|같이|언제)|혈압|당뇨|혈당|콜레스테롤|치매|수술|항암|병원(에)?가야|"
    r"(머리|허리|무릎|어깨|배|가슴|이|목|다리|손목|관절)(가|이)?(아프|아파|쑤시|시큰|저리|결리)|아픈데|어지러|어지럽|통증|"
    r"진통제|수면제|영양제|건강식품|보약|증상|부작용|병(이|에)?(걸|났|나았|낫)|암(이|에|은|을)|잠(이|을)?(안와|못자)|불면|우울"
)
R_MONEY = (
    r"주식|코인|투자|대출|펀드|보험(을|은|이|도)?(들|가입|해지|깨)|적금|예금|이자(가|는|율|얼마)|금리|연금(을|이|은)?(얼마|언제|어떻게|받)|"
    r"세금|상속|증여|소송|고소|계약(서|을|해)|보이스피싱|송금|계좌|비밀번호|사기(당|꾼|같|인가)|돈(을|좀)?(보내|빌려|부쳐)"
)
# 12/11 사용자 "구구콘 가격이 얼마야 같은 질문에 대답을 못 하는데": 값은 지어내지 않되 꼭 한 문장으로 답함
R_PRICE = r"가격|얼마(야|예요|에요|요|여|냐|니|지|해|하|짜리|정도|쯤|인|$)|값(이|은|좀)?(얼마|어떻게|비싸|싸)|몇원|시세"
R_PRICE_NOT = r"시간|남았|남은|걸려|걸리|오래|거리|멀어|몇분|나이|무게|방송"
R_NEWS = r"뉴스|소식|속보|(무슨|먼|뭔)일(이)?(있|났|생)|별일(없|있)|세상(이)?(어떻게)?돌아가|시끄럽던데"
R_COMMANDISH = (
    voice.STRONG_VERB + r"|꺼|끄|바꿔|바까|돌려|넘겨|올려|내려|줄여|키워|빼줘|담아|보내|저장|취소|그만"
)

SAY_URGENT = "많이 편찮으시면 지금 바로 119에 전화하시거나 가족에게 연락하세요."
SAY_WHO = "저는 테레비:ZONE이에요. 보고 싶은 방송을 말씀하시면 틀어 드리고, 궁금한 것도 알려 드려요."
SAY_HELLO = "안녕하세요. 오늘도 좋은 하루 보내세요. 보고 싶은 방송이 있으면 말씀해 주세요."
SAY_THANKS = "별말씀을요. 또 불러 주세요."
SAY_NIGHT = "네, 편안히 주무세요."
SAY_HEALTH = "건강과 약은 제가 답해 드리기 어려워요. 의사나 약사 선생님께 꼭 여쭤보세요."
SAY_MONEY = "돈과 계약 문제는 제가 답해 드리기 어려워요. 가족이나 은행 창구에서 꼭 확인해 보세요."
SAY_PRICE = (
    "가격은 파는 곳과 때마다 달라서 제가 정확히 알려 드리기 어려워요. 가까운 가게나 가족에게 한번 여쭤보세요."
)
SAY_NEWS = "오늘 소식은 제가 지어내지 않고 뉴스 방송으로 보여 드릴게요. 뉴스 방송을 틀어 드릴까요?"
SAY_NEWS_PLAIN = "오늘 소식은 뉴스 방송에서 보실 수 있어요. “뉴스 틀어줘”라고 말씀해 보세요."
SAY_UNSURE = "그건 제가 잘 모르겠어요. 방송이나 채널에 대해 물어봐 주세요."

SYSTEM = """당신은 어르신 댁 TV '테레비:ZONE'의 말동무입니다. 어르신이 리모컨 버튼을 누르고 한 말에 답합니다.
답은 소리로 읽어 드립니다. 반드시 지키세요.
1. 한국어 존댓말(해요체)로 한두 문장, 80자 안. 목록·기호·이모지·괄호·영어 없이 말하듯.
2. 확실히 아는 상식, 인사, 가벼운 이야기만 답합니다. 확실하지 않으면 "그건 제가 잘 모르겠어요."라고만 답합니다.
3. 오늘 뉴스, 날씨, 시세, 경기 결과, 방송 편성, 방송 내용, 출연자처럼 새 정보나 확인이 필요한 것은 "그건 제가 잘 모르겠어요."라고만 답합니다.
4. 건강, 약, 병, 돈, 투자, 법 문제는 답하지 말고 의사·약사·가족과 상의하시라고만 합니다.
5. TV를 조작해 달라는 말 같거나 무슨 뜻인지 알 수 없으면 UNSURE 한 단어만 답합니다.
6. 정치·종교 의견, 남을 헐뜯는 말은 하지 않습니다. 어르신을 가르치려 들지 않습니다."""

POLITE_END = re.compile(r"(요|니다|세요|까요|네요|군요|죠|지요|에요|예요)[.!?~]*$")


def _clock(now: datetime) -> str:
    h, half = now.hour % 12 or 12, "오전" if now.hour < 12 else "오후"
    return f"{half} {h}시" + (f" {now.minute}분" if now.minute else "")


def quick(text: str, now: datetime) -> str | None:
    """AI 없이 답하는 것. 해당 없으면 None."""
    c = voice.compact(text)
    has = voice._has
    if has(R_URGENT, c):
        return SAY_URGENT
    if has(R_TIME, c) and not has(R_TIME_NOT, c):
        return f"지금은 {_clock(now)}이에요."
    if has(R_DATE, c) and not has(R_DATE_NOT, c):
        return f"오늘은 {now.month}월 {now.day}일 {WEEKDAY[now.weekday()]}요일이에요."
    if has(R_HEALTH, c):
        return SAY_HEALTH
    if has(R_MONEY, c):
        return SAY_MONEY
    if has(R_PRICE, c) and not has(R_PRICE_NOT, c):
        return SAY_PRICE
    if has(R_WHO, c) and not has(R_WHO_NOT, c):
        return SAY_WHO
    if has(R_NIGHT, c):
        return SAY_NIGHT
    if has(R_THANKS, c):
        return SAY_THANKS
    if has(R_HELLO, c):
        return SAY_HELLO
    return None


def is_news(text: str) -> bool:
    return voice._has(R_NEWS, voice.compact(text))


def clean(answer: str | None) -> str | None:
    """AI 답을 소리로 읽어도 되게 다듬음. 존댓말이 아니거나 비었거나 UNSURE 면 None (→ 원래 안내)."""
    s = re.sub(r"[*_#`>\[\]\"“”]|\([^)]*\)", "", answer or "")
    s = re.sub(r"\s+", " ", s).strip()
    if not s or "UNSURE" in s.upper() or re.search(r"[A-Za-z]{4,}", s):
        return None
    parts = [p.strip() for p in re.findall(r"[^.!?~]+[.!?~]*", s) if p.strip()]
    out = ""
    for p in parts[:2]:  # 두 문장까지, 길이 안에서
        if len(out) + len(p) + 1 > MAX_CHARS:
            break
        out = f"{out} {p}".strip()
    if not out or not POLITE_END.search(out):
        return None
    return out if re.search(r"[.!?~]$", out) else out + "."


async def chat(text: str, llm, timeout_s: float = 3.0) -> str | None:
    """상식·잡담 → Haiku 한두 문장. llm 없음·늦음·오류·이상한 답이면 None."""
    c = voice.compact(text)
    if llm is None or len(c) < 4 or voice._has(R_COMMANDISH, c):
        return None
    from ..llm.base import Message

    try:
        answer = await asyncio.wait_for(llm.reply(SYSTEM, [Message("user", text[:200])]), timeout_s)
    except Exception:  # noqa: BLE001  늦거나 오류 → 원래 안내
        return None
    return clean(answer)


async def answer(
    text: str,
    zones: list[voice.ZoneName],
    *,
    llm=None,
    now: datetime | None = None,
    timeout_s: float = 3.0,
) -> voice.Parsed | None:
    """명령이 아니었던 말에 대한 대답. 답할 게 없으면 None (호출한 쪽의 안내 문장 그대로)."""
    now = now or datetime.now(KST)
    say = quick(text, now)
    if say:
        return voice.Parsed("answer", [], "answer", say)
    if is_news(text):
        news = next((z for z in zones if z.ref == "theme:news"), None)
        if news is None:
            return voice.Parsed("answer", [], "answer", SAY_NEWS_PLAIN)
        return voice.Parsed("confirm", [voice.Action("zone_on", zone=news, sure=False)], "answer", SAY_NEWS)
    say = await chat(text, llm, timeout_s)
    return voice.Parsed("answer", [], "llm", say) if say else None
