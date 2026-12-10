"""시연용 채널표 (12/9). 번호는 IPTV 지상파·종편 번호를 본뜬 것이고 실제 셋톱 번호와 다를 수 있다.

12/10 사용자: 표에 있는 번호만이 아니라 **어느 번호를 말하든 그 채널로** (1~999). 표는 '그 번호에 뭐가 나오는지'와
방송국 이름 → 번호용. 표에 없는 번호는 확인 화면이 아무 방송이나 그 번호로 틀어 줌.

확인 화면(frontend/preview/zone-flow/index.html 의 CH)과 같은 표. 바꾸면 둘 다 고칠 것.
음성 "7번 틀어줘", "KBS2 틀어줘", "엠비씨로 돌려" → 이 표의 번호로.
"""

import re

# (번호, 방송국, 지금 나오는 방송(확인 화면 예시), 방송국을 부르는 말(띄어쓰기 뺀 소문자))
CHANNELS: list[tuple[int, str, str, str]] = [
    (7, "KBS2", "불후의 명곡", r"kbs2|kbs투|케이비에스2|케이비에스투|2tv|투티비"),
    (9, "KBS1", "역사저널 그날", r"kbs1|kbs원|케이비에스1|케이비에스원|1tv|일티비|원티비"),
    (11, "MBC", "나 혼자 산다", r"mbc|엠비씨|엠비시|문화방송"),
    (19, "TV조선", "미스터트롯3", r"tv조선|티비조선|조선tv|조선티비"),
    (101, "LG Channels", "추억의 콘서트", r"lg채널|엘지채널|lgchannels|엘지채널스"),
    (102, "LG Channels", "동물의 왕국", r"$^"),
    (103, "LG Channels", "주말 텃밭 교실", r"$^"),
    (104, "LG Channels", "그때 그 거리", r"$^"),
    (105, "LG Channels", "손으로 만드는 하루", r"$^"),
]
# 방송국 이름만 있는 채널 (이름 → 번호용, 확인 화면은 아무 방송이나 틂). 번호는 시연용 가정
STATIONS: list[tuple[int, str, str]] = [
    (5, "SBS", r"sbs|에스비에스|에스비스"),
    (13, "EBS", r"ebs|이비에스"),
    (15, "JTBC", r"jtbc|제이티비씨|제이티비시"),
    (16, "MBN", r"mbn|엠비엔"),
    (17, "tvN", r"tvn|티비엔"),
    (18, "채널A", r"채널a|채널에이"),
]
MAX_CH = 999
BY_NUMBER = {n: (station, program) for n, station, program, _ in CHANNELS}
STATION_OF = {n: st for n, st, _, _ in CHANNELS} | {n: st for n, st, _ in STATIONS}
KBS_ONLY = r"kbs|케이비에스"  # 1·2 를 안 말함 → KBS1 로 되묻기

SINO = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}


def sino(word: str) -> int | None:
    """'칠' 7 · '십일' 11 · '백일' 101 (받아쓰기가 숫자 대신 한글로 줄 때)."""
    if not word or not re.fullmatch(r"[일이삼사오육칠팔구십백]+", word):
        return None
    total, cur = 0, 0
    for ch in word:
        if ch == "백":
            total += (cur or 1) * 100
            cur = 0
        elif ch == "십":
            total += (cur or 1) * 10
            cur = 0
        else:
            cur = SINO[ch]
    return total + cur


def label(n: int) -> str:
    station = STATION_OF.get(n)
    return f"{n}번 {station}" if station else f"{n}번"
