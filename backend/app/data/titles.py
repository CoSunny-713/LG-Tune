"""편성표 제목 정리: 받은 제목에서 회차·부·부제·꼬리표 등을 떼어 '핵심 제목'만 남긴다.

뗀 부분은 버리지 않고 CleanTitle 의 칸(→ src_programs.extra)에 남긴다.
목록은 이 파일 맨 위에서만 고친다.

예
- '나의 이방인 [3부]<재>'           → '나의 이방인'  part=3, rerun
- '특선 다큐 아시아 [바닷속 세계]'  → '특선 다큐 아시아'  subtitle='바닷속 세계'
- '[자막] 가상 드라마 (12회)'        → '가상 드라마'  labels=['자막'], episode=12
- '[미스터트롯3] 김용빈의 위대한 여정' → 그대로 (목록에 없는 앞 꼬리표는 떼지 않음, label_role='모름')
- 'KBS 뉴스광장(청주)'              → 'KBS 뉴스광장'  region='청주'
- '일일드라마 욕망의 덫'            → '욕망의 덫'  slot='일일드라마' (재방송 '욕망의 덫' 과 같은 시리즈로 묶임)
"""

import re
from dataclasses import dataclass, field
from typing import Any

# ── 고칠 수 있는 목록 ──────────────────────────────────

# 앞 [꼬리표] 중 '표시'로 보고 떼는 것 (시리즈 이름이 아님). 여기 없는 앞 꼬리표는 떼지 않는다
FLAG_LABELS = {
    "자막",
    "음성다중",
    "영어중계",
    "동시방영작",
    "재능 오리지널",
    "tvN시네마",
    "HD",
    "UHD",
    "4K",
    "LIVE",
    "생방송",
    "생중계",
}
# 제목 앞 편성 꼬리표 (방송 시간대·형식 이름이지 프로그램 이름이 아님). 떼어 extra.slot 에 남김
SLOT_PREFIXES = (
    "일일드라마",
    "일일연속극",
    "아침드라마",
    "저녁일일드라마",
    "주말드라마",
    "주말연속극",
    "주말특별기획",
    "월화드라마",
    "수목드라마",
    "금토드라마",
    "토일드라마",
    "대하드라마",
    "밤드라마",
    "특별기획",
    "미니시리즈",
)
LANG_TAGS = {"원어", "영어", "자막", "더빙", "한국어 더빙", "한국어더빙", "우리말 더빙", "수어", "화면해설"}
FINAL_TAGS = {"최종회", "마지막회", "마지막 회"}
FIRST_TAGS = {"첫회", "첫 회", "첫방송", "첫방"}
RERUN_TAGS = {"재", "재방", "재방송"}
REGIONS = [
    "경인",
    "대전",
    "청주",
    "충주",
    "대구",
    "대구경북",
    "안동",
    "포항",
    "광주",
    "순천",
    "목포",
    "여수",
    "전주",
    "제주",
    "원주",
    "춘천",
    "강릉",
    "삼척",
    "부산",
    "울산",
    "창원",
    "마산",
    "진주",
    "경남",
    "경북",
    "전남",
    "전북",
    "충북",
    "충남",
    "강원",
]
# 방송이 아닌 안내 항목 (건너뜀)
NOT_ON_AIR_PATTERNS = (
    r"^\s*방송\s*시간이\s*아닙니다",
    r"^\s*성인\s*유료\s*채널",
    r"^\s*다음\s*방송을\s*준비\s*중입니다",
)

# ── 규칙 ──────────────────────────────────────────────

_NOT_ON_AIR = [re.compile(p) for p in NOT_ON_AIR_PATTERNS]
_TAIL_ANGLE = re.compile(r"\s*<([^<>]{1,8})>\s*$")
_TAIL_DOUBLE = re.compile(r"\s*\[\[(.+?)\]\]\s*$")  # 겹대괄호 부제: '… [[결승 1회전 가VS나]]'
_TAIL_PART_RANGE = re.compile(r"(?<=\s)(\d+)\s*~\s*(\d+)\s*부\s*$")  # '… 1~2부'
_LEAD_PAREN_TAG = re.compile(r"^\s*\((생|재|본)\)\s*(.+)$")  # '(생) …'
_TAIL_CUT = re.compile(r"\s*[\[(]([^\[\]()]+)$")  # U+ 가 긴 제목을 잘라 닫는 ] 가 없음: '… [부제..'
_TAIL_BRACKET = re.compile(r"\s*(?:\[([^\[\]]*)\]|\(([^()]*)\))\s*$")
_TAIL_PART_SUB = re.compile(r"\s+(\d+)\s*(부|회)\s*[:：\-]\s*(.+)$")
_TAIL_BARE = re.compile(r"(?<=\s)(\d+)\s*(부|회)\s*$")
_LEAD_LABEL = re.compile(r"^\s*\[([^\[\]]+)\]\s*(.+)$")
_REGION = re.compile(rf"^({'|'.join(sorted(REGIONS, key=len, reverse=True))})\s*(수중계|참여)?$")
_PART_RANGE = re.compile(r"^(\d+)\s*부\s*\(\s*(\d+)\s*[~\-]\s*(\d+)\s*회?\s*\)$")
_EP_RANGE = re.compile(r"^(\d+)\s*회?\s*[~\-]\s*(\d+)\s*회$")
_EP_RANGE_SUB = re.compile(r"^(.+?)\s+(\d+)\s*(부|회)\s*[-:：]\s*(.+)$")


@dataclass
class CleanTitle:
    title: str  # 핵심 제목 (시리즈 묶기 재료)
    episode: int | None = None  # N회
    part: int | None = None  # N부 (한 회를 나눈 것)
    rerun: bool = False  # <재>
    final: bool = False  # [최종회]
    first: bool = False  # [첫회]
    subtitle: str = ""  # 끝 [부제]
    labels: list[str] = field(default_factory=list)  # 뗀 앞 꼬리표 (FLAG_LABELS)
    label: str = ""  # 떼지 않은 앞 꼬리표 (뜻을 모름)
    lang: str = ""  # (원어)·(자막)·(한국어 더빙) …
    region: str = ""  # (청주)·(광주 수중계) …
    episode_range: str = ""  # [1회-3회], [2부(16~38회)] 의 회차 범위
    part_range: str = ""  # '1~2부' 의 부 범위
    slot: str = ""  # 앞 편성 꼬리표 ('일일드라마' 등)
    tags: list[str] = field(default_factory=list)  # 그 밖의 <…> 표시

    def extra(self) -> dict[str, Any]:
        """src_programs.extra 에 넣을 칸 (빈 값은 뺌)."""
        d = {
            "part": self.part,
            "rerun": self.rerun,
            "final": self.final,
            "first": self.first,
            "subtitle": self.subtitle,
            "labels": self.labels,
            "label": self.label,
            "label_role": "모름" if self.label else "",
            "lang": self.lang,
            "region": self.region,
            "episode_range": self.episode_range,
            "part_range": self.part_range,
            "slot": self.slot,
            "tags": self.tags,
        }
        return {k: v for k, v in d.items() if v not in (None, False, "", [])}


def is_not_on_air(raw_title: str) -> bool:
    """'방송 시간이 아닙니다(…)', '성인 유료 채널' 같은 방송이 아닌 안내인지."""
    return any(p.match(raw_title) for p in _NOT_ON_AIR)


def _bracket_tag(g: str, out: CleanTitle) -> None:
    """끝 괄호 안 내용 하나를 알맞은 칸에 넣는다. 모르는 내용은 부제."""
    g = g.strip()
    if g in FINAL_TAGS:
        out.final = True
    elif g in FIRST_TAGS:
        out.first = True
    elif g in RERUN_TAGS:
        out.rerun = True
    elif g in LANG_TAGS:
        out.lang = g
    elif m := re.fullmatch(r"(\d+)\s*부", g):
        out.part = int(m.group(1))
    elif m := re.fullmatch(r"(\d+)\s*회|(\d+)", g):
        out.episode = int(m.group(1) or m.group(2))
    elif m := _PART_RANGE.match(g):
        out.part, out.episode_range = int(m.group(1)), f"{m.group(2)}-{m.group(3)}"
    elif m := _EP_RANGE.match(g):
        out.episode_range = f"{m.group(1)}-{m.group(2)}"
    elif m := _REGION.match(g):
        out.region = g
    elif m := _EP_RANGE_SUB.match(g):  # [부경대편 2부-동북아에 …]
        n = int(m.group(2))
        if m.group(3) == "부":
            out.part = n
        else:
            out.episode = n
        out.subtitle = _join(f"{m.group(1)} - {m.group(4)}", out.subtitle)
    else:
        out.subtitle = _join(g, out.subtitle)


def _is_subtitle(g: str) -> bool:
    """끝 괄호 내용이 회차·부·최종회·언어·지역 같은 '표시'가 아니라 부제로 분류되는지."""
    probe = CleanTitle(title="")
    _bracket_tag(g, probe)
    return bool(probe.subtitle)


def _join(inner: str, outer: str) -> str:
    return f"{inner} / {outer}" if outer else inner


def _strip_lead_marks(t: str, out: CleanTitle) -> str:
    """앞의 (생)·(재) 표시와 목록에 있는 [꼬리표]를 순서 상관없이 뗀다."""
    while True:
        if m := _LEAD_PAREN_TAG.match(t):
            if m.group(1) == "재":
                out.rerun = True
            else:
                out.tags.append(m.group(1))
        elif (m := _LEAD_LABEL.match(t)) and m.group(1).strip() in FLAG_LABELS:
            out.labels.append(m.group(1).strip())
        elif m := _LEAD_SLOT.match(t):
            out.slot = m.group(1)
        else:
            return t
        t = m.group(2)


_LEAD_SLOT = re.compile(rf"^\s*({'|'.join(sorted(SLOT_PREFIXES, key=len, reverse=True))})\s+(\S.*)$")
_ONLY_LABELS = re.compile(r"^\s*(?:\[[^\[\]]+\]\s*)*$")


def _has_core(prefix: str) -> bool:
    """끝 괄호를 떼고 남을 앞부분에 진짜 제목 글자가 있는지. '[뜻 모를 꼬리표]' 만 남으면 떼지 않는다."""
    return bool(prefix.strip()) and not _ONLY_LABELS.match(prefix)


def clean_title(raw_title: str) -> CleanTitle:
    """끝의 표기를 순서 상관없이 떼고, 앞 꼬리표는 목록에 있을 때만 뗀다."""
    t = raw_title.strip()
    out = CleanTitle(title="")
    # 앞 (생)·목록 꼬리표를 먼저 뗀다. '(생) [자막] [가상제목]' 의 '[가상제목]' 이 부제로 떼이지 않게
    t = _strip_lead_marks(t, out)
    changed = True
    while changed:
        changed = False
        if m := _TAIL_ANGLE.search(t):
            tag = m.group(1).strip()
            if tag in RERUN_TAGS:
                out.rerun = True
            else:
                out.tags.insert(0, tag)
            t, changed = t[: m.start()], True
            continue
        if (m := _TAIL_DOUBLE.search(t)) and _has_core(t[: m.start()]):
            out.subtitle = _join(m.group(1).strip(), out.subtitle)
            t, changed = t[: m.start()], True
            continue
        if m := _TAIL_PART_RANGE.search(t):
            out.part_range = f"{m.group(1)}-{m.group(2)}"
            t, changed = t[: m.start()], True
            continue
        if (m := _TAIL_CUT.search(t)) and _has_core(t[: m.start()]):
            out.subtitle = _join(m.group(1).strip(), out.subtitle)
            t, changed = t[: m.start()], True
            continue
        if m := _TAIL_BRACKET.search(t):
            g = m.group(1) if m.group(1) is not None else m.group(2)
            prefix = t[: m.start()]
            # 부제는 앞에 진짜 제목이 있을 때만 떼고, 회차·부 같은 표시는 '[꼬리표]' 뒤여도 뗀다
            if _has_core(prefix) or (prefix.strip() and not _is_subtitle(g)):
                _bracket_tag(g, out)
                t, changed = t[: m.start()], True
                continue
        if m := _TAIL_PART_SUB.search(t):  # '… 2부 : 최후의 결전'
            n = int(m.group(1))
            if m.group(2) == "부":
                out.part = n
            else:
                out.episode = n
            out.subtitle = _join(m.group(3).strip(), out.subtitle)
            t, changed = t[: m.start()], True
            continue
        if m := _TAIL_BARE.search(t):  # '모닝와이드 1부', '장터 이야기 7회'
            if m.group(2) == "부":
                out.part = int(m.group(1))
            else:
                out.episode = int(m.group(1))
            t, changed = t[: m.start()], True

    # 앞 표시·꼬리표: 목록에 있으면 떼고(여러 개 가능), 없으면 그대로 두고 표시만
    t = _strip_lead_marks(t, out)
    if m := _LEAD_LABEL.match(t):
        out.label = m.group(1).strip()
    elif m := re.fullmatch(r"\s*\[([^\[\]]+)\]\s*", t):  # 제목 전체가 [ ] 로 감싸짐: '[장보러와요]'
        t = m.group(1)

    out.title = re.sub(r"\s+", " ", t).strip() or raw_title.strip()
    return out
