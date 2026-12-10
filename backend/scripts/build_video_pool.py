"""ZONE 편성용 영상 목록(video_pool.json)과 광고 목록(ad_pool.json)을 YouTube Data API v3 로 만든다.

    cd backend && uv run python scripts/build_video_pool.py [--dry-run]

- 키: 환경 변수 YOUTUBE_API_KEY, 없으면 backend/.env (youtube_api.py). 출력하지 않는다
- 아래 CHANNELS 의 공식 채널만. search 는 안 쓴다 (playlists · playlistItems · videos = 1단위씩)
- 제외: 퍼가기 불가 · 비공개 · 연령 제한 · 한국에서 차단 · 어린이용(madeForKids) · 생중계 · 제목 걸러내기(BAD)
- 주제·세부 주제는 제목·재생목록 이름 규칙이라 틀린 것이 섞일 수 있다. 눈에 띈 것은 DROP 에 적는다
- 목록은 유튜브 API 서비스 약관에 따라 주기적으로(30일 안에) 다시 만든다
"""

import argparse
import json
import re
import statistics
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import youtube_api as api

ZONE_DIR = Path(__file__).resolve().parents[1] / "app" / "zone"
THEMES = ("food", "memory", "culture", "travel")  # 같은 영상은 앞 테마 하나에만
MIN_SEC, MAX_SEC = 240, 9000
LONG_SEC, LONG_QUOTA, SHORT_QUOTA = 1200, 48, 32

# 채널 ID → (이름, 공식이라고 본 근거 = channels.list 의 이름·소개·구독자 2026-12-10, 쓰는 테마, 읽을 재생목록 제목 규칙)
# 뺀 것: '한국맛집K'(@KBS_food) — 소개에 'KBS 공식' 이라 적혀 있지만 채널 스스로의 문구 말고는 확인 못 함
CHANNELS = {
    "UC4LW3sOslC14Vn5bcoNUBkg": ("KBS 다큐", "소개 'KBS 다큐 공식 채널' · ⓒKBS · 283만", ("food", "travel", "culture"), r"밥상|맛|음식|자연|지식|역사"),
    "UCHlSeJxRIXZWMARC2oMwmcQ": ("KBS 교양", "소개 'KBS 교양 공식 채널' · 185만", ("food", "travel", "culture"), r"밥상|맛|요리|먹|동네|여행|건강|생생"),
    "UCFw4M1BJYYdN1YtS8SzlDzg": ("KBS 트래블", "KBS '걸어서 세계속으로' 채널 · 86만", ("travel", "food"), r"걸어서|걸세|맛|먹|여행"),
    "UCFCtZJTuJhE18k8IXwmXTYQ": ("EBS 다큐", "EBS 다큐 대표 채널(EBS 소개문) · 549만", ("food", "travel", "culture"), r"밥|맛|요리|음식|기행|정원|건축|명의"),
    "UCl_tB4AqPkkxuYcJQHz6dMw": ("EBS 교양", "EBS 교양 대표 채널(EBS 소개문) · 310만", ("food", "travel", "culture"), r"밥|맛|요리|음식|기행|장수|취미"),
    "UC-swf20n5xdKW0waeLpXPFQ": ("EBS", "소개 'EBS 공식 유튜브 채널' · 72만", ("food", "travel", "culture"), r"밥|맛|요리|식당|기행|여행"),
    "UCKdvqF-mmgiifS_pinO_bRA": ("EBS 건강", "EBS 명의·귀하신 몸 건강 채널 · 51만", ("culture",), r"EBS ?건강"),
    "UCiV4_cGVt-t-j6jMQ7RCrXw": ("KBS 생로병사의 비밀", "소개 'KBS 생로병사의 비밀 공식 채널' · 88만", ("culture",), r"생로"),
    "UCyehTGXOlmDGDBOavSD1kWQ": ("KBS클래식", "소개 'KBS 한국방송 클래식 전문 채널 · Official' · 5.5만", ("culture",), r"국악|콘서트|오케스트라"),
    "UCG5bAssl2H0wjLG4BEv5ScQ": ("옛드 (MBC)", "소개 '전통 드라마 명가 MBC' · 435만", ("memory",), r"전원일기|수사반장|허준|대장금|사랑이 뭐길래|육남매|상도|서울의 달"),
    "UCn0nlepACCBD6rxj-GUwn5A": ("KBS Drama Classic", "소개에 kbs.co.kr · 214만", ("memory",), r"용의 눈물|태조|첫사랑|TV문학관|목욕탕"),
    "UCmZ19AIj_wcpwRcqG7p9L8g": ("KBS 가요톱10 클래식", "KBS KPOP Classic 채널 · 109만", ("memory",), r"가요톱10|7080|작은 음악회|꿈의 콘서트"),
    "UCR5cyf8hncN_AaQPfmvmlgA": ("KBS 레전드 케이팝", "소개 'official YouTube channel for KBS' · 228만", ("memory",), r"가요무대|7080|열린음악회"),
    "UC33yEDM8q3N8BeMpZMdP66Q": ("TV조선 뮤직", "소개 'TV CHOSUN 음악전문채널 · ©TV CHOSUN' · 93만", ("memory",), r"트롯|트로트"),
    "UCsxbX6QnOLal_qzzMK9AR9g": ("MBN MUSIC", "소개 'MBN 공식 음악 채널' · 238만", ("memory",), r"트롯|가요"),
    "UCp3Vy7dFjIheDLbMekpdMQw": ("KBS 같이삽시다", "소개 'KBS 시니어 공식채널' · 193만", ("food", "memory"), r"밥상|요리|레시피|노래|추억"),
}  # fmt: skip
LG = ("UCrIAnDo3VuWex3fywkGpB1g", "LG전자")  # 소개 'LG전자 공식 유튜브 채널' · 49.6만

BAD = re.compile(
    r"살인|살해|범인|범죄|시신|유괴|납치|폭행|마약|불륜|외도|바람난|19금|섹시|노출|베드신|키스|정치|대통령|탄핵|선거|국회|의원|정당"
    r"|북한|계엄|독재|전쟁|학살|사망|죽음|죽은|죽여|죽이|자살|사형|고문|귀신|괴담|이혼|폭로|논란|암살|복수|칼|피로 쓴|키즈|어린이|동요|뽀로로"
    r"|아이돌|예고|선공개|티저|#?[Ss]horts|쇼츠|ASMR|LIVE|Live Streaming|생중계|라이브|광고|협찬|미방분|재벌|감옥|체포|총격|말기|시한부"
    r"|응급|사고|참사|화재|지진|학대|버려|갑질|뇌졸중|암으로|암치료|파도파도"
    r"|위기탈출|멤버십|전설의 고향|등골|배째|보이그룹|14세|반란|대군|지옥|정력|취미는 ?과학|힙합|고래 사냥|첫 남편|결혼 공개|강아지|짝짓기|양자역학|노벨 화학상|죽어"
)
DROP = (  # 눈으로 보고 주제에 안 맞아 뺀 것 (제목 일부)
    "골탕", "플란다스", "최불암, 그와", "국민 배우", "전한 온기", "백인종", "꼬마 디자이너", "12살", "10살", "전교생", "취재파일",
    "닭가슴살", "코로나", "먹방계", "SNS", "수학계", "청년정책", "18살", "목욕 트럭", "산호", "알레르기", "부장님한테", "섬유 공방",
    "와인투어", "알아두면 좋은", "아이들이 직접 농사", "운동맛집",
)  # fmt: skip

# 모든 테마에서 제외: 어린이 · 광고성 · 자극적 제목
KIDS = re.compile(
    r"어린이|키즈|유치원|초등|꼬마|신동|국악소녀|(?<![0-9,])([1-9]|1[0-4])살|(?<![0-9,])([1-9]|1[0-4])세(?!기)"
)
SALESY = re.compile(r"협찬|할인|특가|출시|이벤트|광고|PPL|판매|월정액|구매")
SENSATIONAL = re.compile(r"충격|경악|대참사|지옥|폭망|난리|결정적 실수|쓰러")
# 추억에서만 허용: 경연·무대 · 예능·연예인 중심
STAGE_OR_STAR = re.compile(
    r"미스터 ?트[롯로]|미스 ?트[롯로]|트[롯로] ?쇼|트롯랭킹|경연|서바이벌|오디션|트롯키친|디너쇼|금요일밤에|금타는 금요일|불후의 ?명곡"
    r"|사내라면|천만트롯|트롯라디오|현역가왕|가왕전|듀엣|가요제|TVCHOSUN MUSIC|MBN MUSIC"
    r"|먹방|편스토랑|곽튜브|곽준빈|추성훈|황신혜|같이 ?삽시다|연예인|아이돌|게스트|깜짝 카메라|몰카|MC들|챌린지|밥값은 ?해야|결혼 공개|맛피아|류승룡"
)


def unfit(theme: str, title: str, channel: str) -> str:
    """거름 규칙에 걸리면 그 이유, 아니면 빈 글자."""
    for name, rule in (("어린이", KIDS), ("광고성", SALESY), ("자극적", SENSATIONAL)):
        if rule.search(title):
            return name
    if theme != "memory" and STAGE_OR_STAR.search(f"{title} {channel}"):
        return "무대·연예인"
    return ""


KW = {
    "food": r"밥상|요리|맛집|맛있|음식|레시피|밥|김치|국수|반찬|백반|장터|식당|손맛|별미|한 ?끼|먹거리|먹는|국밥|찌개",
    "travel": r"기행|여행|세계|걸어서|한 ?바퀴|트레킹|섬|마을|풍경|따라 떠|도시|둘레길",
    "memory": r"전원일기|수사반장|허준|대장금|사랑이 뭐길래|육남매|상도|서울의 ?달|용의 눈물|태조|첫사랑|문학관|전설의 고향|목욕탕"
    r"|가요|7080|트로트|트롯|콘서트|노래|명곡|추억|그 시절|메들리|음악회|영웅시대",
    "culture": r"건강|명의|생로병사|정원|꽃|원예|텃밭|클래식|교향|국악|연주|공예|장인|취미|그림|미술|관절|혈압|당뇨|치매|수면|걷기|근육|식단|협주|합창",
}
DEFAULT = {  # 제목 낱말이 없어도 그 테마로 보는 채널
    "memory": {"UCG5bAssl2H0wjLG4BEv5ScQ", "UCn0nlepACCBD6rxj-GUwn5A", "UCmZ19AIj_wcpwRcqG7p9L8g", "UCR5cyf8hncN_AaQPfmvmlgA"},
    "culture": {"UCiV4_cGVt-t-j6jMQ7RCrXw", "UCKdvqF-mmgiifS_pinO_bRA", "UCyehTGXOlmDGDBOavSD1kWQ"},
    "travel": {"UCFw4M1BJYYdN1YtS8SzlDzg"},
}  # fmt: skip
OLD_DRAMA = r"전원일기|수사반장|허준|대장금|사랑이 뭐길래|육남매|상도|서울의 ?달|용의 눈물|태조 ?왕건|첫사랑|젊은이의 양지|목욕탕집|보고 ?또 ?보고|TV문학관|전설의 고향|영웅시대"
DRAMA_CHANNELS = {"UCG5bAssl2H0wjLG4BEv5ScQ", "UCn0nlepACCBD6rxj-GUwn5A"}
PROGRAMS = (
    "한국인의 밥상", "동네 한 바퀴", "백반기행", "한국기행", "세계테마기행", "걸어서 세계속으로", "가요무대", "콘서트7080", "가요톱10",
    "열린음악회", "생로병사의 비밀", "명의", "전원일기", "수사반장", "허준", "대장금", "사랑이 뭐길래", "육남매", "상도", "용의 눈물",
    "태조 왕건", "TV문학관", "영웅시대", "미스터트롯", "미스트롯",
)  # fmt: skip

AD_CATEGORIES = (  # (분류, 어울리는 ZONE, [(제목 규칙, 제품)])
    ("주방", ["food"], [(r"얼음 ?정수기", "얼음정수기"), (r"정수기", "정수기"), (r"냉장고|김치톡톡", "냉장고"), (r"식기 ?세척", "식기세척기"), (r"광파|오븐", "광파오븐"), (r"전기레인지|인덕션", "전기레인지")]),
    ("TV", ["memory", "travel", "culture"], [(r"올레드|OLED", "올레드 TV"), (r"스탠바이 ?미", "스탠바이미"), (r"QNED|LG TV", "TV")]),
    ("생활", ["travel", "memory", "culture"], [(r"스타일러", "스타일러"), (r"워시콤보|워시타워|세탁기|트롬", "세탁·건조기"), (r"청소기|코드제로|로보킹", "청소기"), (r"제습기", "제습기")]),
    ("공기·건강", ["culture", "memory"], [(r"공기 ?청정", "공기청정기"), (r"휘센|에어컨|콜드프리", "에어컨"), (r"바스 ?에어", "욕실 공기 시스템"), (r"안마|메디|프라엘", "건강 기기"), (r"가습", "가습기")]),
)  # fmt: skip
AD_BAD = re.compile(
    r"ASMR|[Tt]easer|티저|#|챌린지|인턴|앰버서더|Real Test|ART|전파사|메이킹|비하인드|인터뷰|사용법|꿀팁|방법|속보|썰|리뷰|세척 서비스|가전 세척"
    r"|AI DOL|실태|담당자|알바|배우들|쉬운|설치|클래스|현장|공개합니다|출시 기념|이벤트|게이밍|모니터"
)
AD_PER_CATEGORY = 7


def seconds(iso: str) -> int:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def pages(resource: str, limit: int, **params):
    token = None
    for _ in range(limit):
        got = api.call(resource, maxResults=50, **params, **({"pageToken": token} if token else {}))
        yield from got.get("items", [])
        token = got.get("nextPageToken")
        if not token:
            return


def playlist_ids(playlist: str, limit: int) -> list[str]:
    try:
        return [
            i["contentDetails"]["videoId"]
            for i in pages("playlistItems", limit, part="contentDetails", playlistId=playlist)
        ]
    except api.ApiError as e:
        if "404" in str(e):
            return []
        raise


def details(ids: list[str]) -> list[dict]:
    out = []
    for i in range(0, len(ids), 50):
        out += api.call("videos", part="snippet,contentDetails,status", id=",".join(ids[i : i + 50])).get(
            "items", []
        )
    return out


def playable(v: dict) -> bool:
    status, content = v["status"], v["contentDetails"]
    region = content.get("regionRestriction", {})
    return (
        status.get("embeddable", False)
        and status.get("privacyStatus") == "public"
        and not status.get("madeForKids", False)
        and content.get("contentRating", {}).get("ytRating") != "ytAgeRestricted"
        and "KR" not in region.get("blocked", [])
        and ("allowed" not in region or "KR" in region["allowed"])
        and v["snippet"].get("liveBroadcastContent", "none") == "none"
    )


def program_of(text: str, channel: str) -> str:
    flat = re.sub(r"\s", "", text)
    for p in PROGRAMS:
        if p.replace(" ", "") in flat:
            return p
    return {
        "UCFw4M1BJYYdN1YtS8SzlDzg": "걸어서 세계속으로",
        "UCiV4_cGVt-t-j6jMQ7RCrXw": "생로병사의 비밀",
    }.get(channel, "")


def facets_of(theme: str, text: str, program: str, channel: str) -> list[str]:
    def has(pat: str) -> bool:
        return re.search(pat, text) is not None

    f = []
    if theme == "food":
        f += ["맛집"] if has(r"맛집|식당|백반|노포|밥집") else []
        f += ["향토음식"] if has(r"밥상|향토|고향|토속|제철|바다|섬|산골") else []
        f += ["시장"] if has(r"시장|장터|오일장") else []
        f += ["집밥"] if has(r"레시피|만드는|만들|집밥|반찬|김치|요리") else []
    elif theme == "travel":
        abroad = program in ("세계테마기행", "걸어서 세계속으로") or has(
            r"세계|일본|중국|유럽|프랑스|이탈리아|스페인|베트남|태국|인도|미국|남미|아프리카|몽골|튀르키예|그리스|스위스|호주|뉴질랜드|캐나다|멕시코|페루|이집트|타이완"
        )
        f.append("해외여행" if abroad and program not in ("한국기행", "동네 한 바퀴") else "국내여행")
        f += ["문화유산"] if has(r"유산|역사|궁|사찰|성곽|고대|문화재|유적|박물관") else []
    elif theme == "memory":
        f += ["옛드라마"] if has(OLD_DRAMA) else []
        f += ["옛가요"] if has(r"가요|7080|콘서트|노래|명곡|음악회") else []
        f += ["트로트"] if has(r"트로트|트롯|가요무대") else []
        f += ["옛이야기"] if has(r"그 시절|추억|옛날|옛 ") else []
    else:
        if channel in ("UCiV4_cGVt-t-j6jMQ7RCrXw", "UCKdvqF-mmgiifS_pinO_bRA") or has(
            r"건강|명의|생로병사|혈압|당뇨|치매|관절"
        ):
            f.append("건강")
        if has(r"국악|판소리|가야금|해금"):
            f.append("국악")
        elif has(r"클래식|교향|협주|연주|심포니|오케스트라|합창"):
            f.append("클래식")
        f += ["취미"] if has(r"정원|꽃|원예|텃밭|공예|장인|취미|그림|미술") else []
    return f


def collect_videos() -> dict[str, list[dict]]:
    """테마 → 후보 (재생할 수 있고 걸러지지 않은 것)."""
    pool: dict[str, dict[str, dict]] = defaultdict(dict)
    for cid, (name, _why, themes, playlist_rule) in CHANNELS.items():
        lists = [
            (p["id"], p["snippet"]["title"])
            for p in pages("playlists", 3, part="snippet", channelId=cid)
            if re.search(playlist_rule, p["snippet"]["title"])
            and not re.search(r"예고|[Ss]horts|쇼츠", p["snippet"]["title"])
        ][:8]
        source: dict[str, str] = {}  # 영상 ID → 재생목록 이름 (업로드 목록은 빈 이름)
        for pid, title in lists:
            for v in playlist_ids(pid, 2):
                source.setdefault(v, title)
        for v in playlist_ids("UU" + cid[2:], 4):
            source.setdefault(v, "")
        for v in details(list(source)):
            title, sec = v["snippet"]["title"], seconds(v["contentDetails"].get("duration", ""))
            if (
                not MIN_SEC <= sec <= MAX_SEC
                or not playable(v)
                or BAD.search(title)
                or BAD.search(source.get(v["id"], ""))
                or any(d in title for d in DROP)
            ):
                continue
            listed = source.get(v["id"], "")
            for theme in themes:
                # 주제는 제목이 먼저. 재생목록 이름은 음식·여행에서만 보조 (잡다한 재생목록이 많음)
                text = title + (
                    " " + listed if theme in ("food", "travel") and re.search(KW[theme], listed) else ""
                )
                if not (re.search(KW[theme], text) or cid in DEFAULT.get(theme, ())):
                    continue
                if cid in DRAMA_CHANNELS and not re.search(OLD_DRAMA, title + " " + listed):
                    continue
                program = program_of(title + " " + listed, cid)
                facets = facets_of(theme, text + " " + listed, program, cid)
                if facets and not unfit(theme, title + " " + listed, v["snippet"]["channelTitle"]):
                    pool[theme][v["id"]] = {
                        "zone": theme, "id": v["id"], "title": title, "channel": v["snippet"]["channelTitle"],
                        "channel_id": cid, "program": program, "facets": facets, "duration_sec": sec, "_list": listed,
                    }  # fmt: skip
        print(f"  {name}: 재생목록 {len(lists)}개 · 영상 {len(source)}개 확인", flush=True)
    return {t: list(pool[t].values()) for t in THEMES}


def pick(items: list[dict], used: set[str]) -> list[dict]:
    """긴 것 LONG_QUOTA · 짧은 것 SHORT_QUOTA. 채널·프로그램을 돌아가며 골라 한쪽에 몰리지 않게."""
    out: list[dict] = []
    titles: set[str] = set()
    for long_, quota in ((True, LONG_QUOTA), (False, SHORT_QUOTA)):
        groups: dict[tuple, list[dict]] = defaultdict(list)
        for r in items:
            if r["id"] not in used and (r["duration_sec"] >= LONG_SEC) == long_:
                groups[(r["channel_id"], r["program"], r["_list"][:8])].append(r)
        for g in groups.values():
            g.sort(key=lambda r: r["id"])
        per_channel: Counter = Counter()
        got = 0
        while got < quota and any(groups.values()):
            for k in sorted(groups, key=lambda k: (per_channel[k[0]], k)):
                if groups[k] and got < quota:
                    r = groups[k].pop()
                    key = re.sub(r"[^가-힣]", "", r["title"])[:14] or r["id"]
                    if key not in titles:
                        titles.add(key)
                        out.append(r)
                        per_channel[k[0]] += 1
                        got += 1
    return out


def collect_ads() -> list[dict]:
    cid = LG[0]
    ids = playlist_ids("UU" + cid[2:], 40)
    got: dict[str, list[dict]] = defaultdict(list)
    seen: set[str] = set()
    rows = sorted(details(ids), key=lambda v: v["snippet"]["publishedAt"], reverse=True)  # 새 광고 먼저
    for v in rows:
        title, sec = v["snippet"]["title"], seconds(v["contentDetails"].get("duration", ""))
        if not 15 <= sec <= 60 or not playable(v) or AD_BAD.search(title):
            continue
        hit = next(
            ((c, z, p) for c, z, rules in AD_CATEGORIES for pat, p in rules if re.search(pat, title)), None
        )
        key = re.sub(r"\W", "", title.lower())
        if not hit or key in seen:
            continue
        seen.add(key)
        category, zones, product = hit
        got[category].append(
            {"id": v["id"], "title": title, "channel": v["snippet"]["channelTitle"], "duration_sec": sec,
             "product_category": category, "product": product, "zones": zones}
        )  # fmt: skip
    out = []
    for category, _zones, _rules in AD_CATEGORIES:
        by_product: dict[str, list[dict]] = defaultdict(list)
        for r in got[category]:
            by_product[r["product"]].append(r)
        chosen: list[dict] = []
        while len(chosen) < AD_PER_CATEGORY and any(by_product.values()):  # 제품을 돌아가며
            for p in sorted(by_product):
                if by_product[p] and len(chosen) < AD_PER_CATEGORY:
                    chosen.append(by_product[p].pop(0))
        print(f"  광고 {category}: 후보 {len(got[category])} → {len(chosen)}")
        out += chosen
    return out


def finish(row: dict, today: str) -> dict:
    row = {k: v for k, v in row.items() if k != "_list"}
    return {**row, "checked": today, "embed_url": f"https://www.youtube.com/embed/{row['id']}?rel=0",
            "watch_url": f"https://www.youtube.com/watch?v={row['id']}"}  # fmt: skip


def write(name: str, note: str, key: str, rows: list[dict]) -> None:
    text = json.dumps({"_설명": note, key: rows}, ensure_ascii=False, indent=1)
    (ZONE_DIR / name).write_text(text + "\n", encoding="utf-8", newline="\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="파일을 쓰지 않고 제목만 보여 줌")
    a = ap.parse_args()
    today = date.today().isoformat()
    try:
        pool = collect_videos()
        used: set[str] = set()
        videos = []
        for theme in THEMES:
            got = pick(pool[theme], used)
            used |= {r["id"] for r in got}
            videos += [finish(r, today) for r in got]
            d = [r["duration_sec"] / 60 for r in got]
            print(
                f"{theme}: 후보 {len(pool[theme])} → {len(got)}개, 중앙값 {statistics.median(d):.1f}분, "
                f"20분 이상 {sum(x >= 20 for x in d) / len(d):.0%}"
            )
            print("   채널:", dict(Counter(r["channel"] for r in got).most_common()))
        ads = [finish(r, today) for r in collect_ads()]
    except api.ApiError as e:
        print("API 오류:", e)
        return 1
    finally:
        print("쓴 할당량 단위:", sum(api.USED.values()), dict(api.USED))
    if a.dry_run:
        for r in videos:
            print(r["zone"], r["duration_sec"] // 60, r["title"][:60])
        for r in ads:
            print("ad", r["product_category"], r["duration_sec"], r["title"][:60])
        return 0
    write(
        "video_pool.json",
        "ZONE 편성용 유튜브 영상. scripts/build_video_pool.py 가 YouTube Data API v3 로 만듦 — 손으로 고치지 말 것. "
        "checked = API 로 퍼가기 허용·공개·한국 재생 가능을 확인한 날. 영상은 저장하지 않고 유튜브 재생기로만 튼다.",
        "videos",
        videos,
    )
    write(
        "ad_pool.json",
        "광고 후보(LG전자 공식 유튜브 채널 15~60초). scripts/build_video_pool.py 가 만듦 — 손으로 고치지 말 것. 시연용 광고 자리.",
        "ads",
        ads,
    )
    print(f"저장: 영상 {len(videos)}개 · 광고 {len(ads)}개")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
