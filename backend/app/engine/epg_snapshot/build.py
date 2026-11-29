"""U+tv 편성표 수집본(압축 형식) → 시연용 고정 편성표 JSON.

실행 (backend 폴더): uv run python -m app.engine.epg_snapshot.build <수집본 폴더> [출력 파일]
수집본 폴더 = dict.json(제목 목록) + rows.txt(채널·날짜별 'HHMM,제목번호[,r][,e회차][,s부제]' 줄).
수집본 원본은 Git 에 올리지 않는다 (재배포 위험). 이 스크립트와 결과 JSON(필요 칸만)만 올린다.
"""

import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from .classify import CHANNELS, classify

DAYS = [date(2026, 11, 29) + timedelta(days=k) for k in range(4)]  # 수집한 날짜 (일~수)
OUT = Path(__file__).with_name("uplus_20261129_20261202.json")
OFF_AIR = re.compile(r"방송\s?시간이 아닙니다")
LAST_MIN = 60  # 채널의 마지막 방송은 끝 시각을 모름 → 60분으로 둠
SUFFIX = re.compile(r"\s+(\(?\d부\)?|특별판|베스트|미리보기|하이라이트|스페셜)$")
SOURCE = {
    "출처": "LG유플러스 U+tv 채널 편성표 (lguplus.com/iptv/channel-guide, 편성표 조회 API)",
    "수집": "2026-11-29 1회, 26채널(스포츠 5개 포함) × 4일(2026-11-29~12-02), 요청 사이 0.4초. robots.txt 상 해당 경로 허용 확인",
    "용도": "비상업 시연·테스트용 고정 스냅샷. 원본 응답은 저장소에 올리지 않음",
    "참고 코드": "epg2xml (BSD-3-Clause) LG provider 의 API 주소·칸 이름 참고, 코드 복사 없음",
    "시작·끝": "U+ 는 시작 시각만 줌 → 끝 = 같은 채널 다음 방송 시작. 채널 마지막 방송은 60분으로 둠",
    "장르": "U+ 장르 코드는 대부분 '뉴스/정보'라 안 씀 → classify.py 의 제목·채널 규칙. 근거는 각 방송 genre_basis",
    "LG채널": "lgchannels.com 채널리스트(2026-11-29 확인)의 실제 채널 이름·분류. 회차·길이는 공개 안 됨 → 60분 가정",
    "새 회차·생방송": "U+ 의 <재> 표시만 믿음. 지상파·종편에서 <재> 없으면 새 회차로 봄(추정). 뉴스·'생방송' 제목만 생방송",
}


# LG채널(무료 실시간 채널, 국내) 중 하루표·ZONE 빈칸에 쓸 것. 출처: lgchannels.com 채널리스트 (2026-11-29 확인).
# 채널 하나 = 한 프로그램을 계속 트는 채널. 편성표(회차·길이)는 공개 안 됨 → 한 번 틀면 60분으로 둠(가정).
# 장르: ZONE 세부 태그가 곧 정체인 채널은 태그(여행·자연·동물·가요)를, 아니면 표준 장르를 씀 (LgContent 는 장르 1개뿐)
LG_DURATION_MIN = 60
LG_CHANNELS = [
    ("IP873", "트롯챔피언", "트로트"),
    ("IP876", "태군노래자랑", "트로트"),
    ("IP872", "essential;", "가요"),
    ("IP877", "SMTOWN", "가요"),
    ("IP413", "걸어서 세계 여행", "여행"),
    ("IP411", "MBN 여행생활자 집시맨", "여행"),
    ("IP322", "JTBC 트래블러", "여행"),
    ("IP333", "tvN 바퀴달린 집", "여행"),
    ("IP309", "톡파원 25시", "여행"),
    ("IP302", "KBS 1박 2일 시즌1", "예능"),
    ("IP351", "E채널 토요일은 밥이 좋아", "요리"),
    ("IP352", "iHQ 맛있는 녀석들", "요리"),
    ("IP355", "우리의식탁", "요리"),
    ("IP304", "JTBC 냉장고를 부탁해", "요리"),
    ("IP119", "tvN 언니네 산지직송", "요리"),
    ("IP126", "JTBC 한끼줍쇼", "예능"),
    ("IP342", "MBN 나는 자연인이다", "자연·동물"),
    ("IP605", "EBS 왜그러냥?귀엽개!", "자연·동물"),
    ("IP370", "건축탐구 집", "교양"),
    ("IP374", "극한직업", "다큐"),
    ("IP405", "MBN 휴먼다큐 사노라면", "다큐"),
    ("IP373", "EBS 가족", "교양"),
    ("IP420", "MBN 속풀이쇼 동치미", "예능"),
    ("IP315", "KBS 개그콘서트", "예능"),
    ("IP305", "KBS JOY 무엇이든 물어보살", "예능"),
    ("IP311", "나 혼자 산다", "예능"),
    ("IP235", "KBS 최고다 이순신", "드라마"),
    ("IP219", "KBS 신사와 아가씨", "드라마"),
    ("IP190", "YTN", "뉴스"),
    ("IP191", "연합뉴스TV", "뉴스"),
    ("IP806", "World Billiards TV", "스포츠"),
    ("IP810", "JTBC 골프", "스포츠"),
]


def clean(title: str) -> str:
    title = re.sub(r"<재>|\(재\)", "", title)
    title = re.sub(r"\s*\(\d+회\)", "", title)
    title = re.sub(
        r"\s+\[+[^\[\]]*\]*(\.\.)?$", "", title
    )  # 맨 뒤 (잘린) [부제] 제거. 맨 앞 [대진·말머리]는 둠
    return re.sub(r"\s+", " ", title.replace("..", "")).strip()


def series_of(title: str) -> str:
    base = re.sub(r"^(\[[^\]]*\]\s*)+", "", title).strip() or title  # 맨 앞 [대진] 빼고 묶음
    while (s := SUFFIX.sub("", base).strip()) != base:
        base = s
    return base or title


def build(raw_dir: Path) -> dict:
    titles = json.loads((raw_dir / "dict.json").read_text(encoding="utf-8"))
    rows: list[tuple[str, datetime, dict]] = []
    for line in (raw_dir / "rows.txt").read_text(encoding="utf-8").splitlines():
        head, body = line.split(":", 1)
        ch, day = head.split()
        for item in body.split(";"):
            parts = item.split(",")
            hhmm, idx, extra = parts[0], int(parts[1]), parts[2:]
            start = datetime.combine(DAYS[int(day)], datetime.min.time()) + timedelta(
                hours=int(hhmm[:2]), minutes=int(hhmm[2:])
            )
            info = {
                "raw": titles[idx],
                "rerun": "r" in extra,
                "ep": next((x[1:] for x in extra if x.startswith("e")), None),
                "sub": next((x[1:].strip() for x in extra if x.startswith("s")), None),
            }
            rows.append((ch, start, info))

    sports = raw_dir / "sports.txt"  # 스포츠 채널 추가 수집본 (같은 날, 'HHMM|원제목' 형식)
    if sports.exists():
        for line in sports.read_text(encoding="utf-8").splitlines():
            head, body = line.split(":", 1)
            ch, day = head.split()
            for item in body.split(";"):
                hhmm, raw = item.split("|", 1)
                start = datetime.combine(DAYS[int(day)], datetime.min.time()) + timedelta(
                    hours=int(hhmm[:2]), minutes=int(hhmm[2:])
                )
                ep = re.search(r"\((\d+)회\)", raw)
                info = {"raw": raw, "rerun": "<재>" in raw, "ep": ep.group(1) if ep else None, "sub": None}
                rows.append((ch, start, info))

    programs = []
    by_channel: dict[str, list[tuple[datetime, dict]]] = {}
    for ch, start, info in rows:
        by_channel.setdefault(ch, []).append((start, info))
    for ch, items in by_channel.items():
        items.sort(key=lambda x: x[0])
        c = CHANNELS[ch]
        for k, (start, info) in enumerate(items):
            end = items[k + 1][0] if k + 1 < len(items) else start + timedelta(minutes=LAST_MIN)
            raw = info["raw"]
            title = clean(raw)
            if not title or OFF_AIR.search(raw) or end <= start:
                continue
            genre, tags, basis = classify(ch, f"{raw} {info['sub'] or ''}")
            live = c.base and (genre == "뉴스" or "생방송" in raw or "(생)" in raw or "라이브" in title)
            programs.append(
                {
                    "id": f"{ch}-{start:%Y%m%d-%H%M}",
                    "channel_id": ch,
                    "title": title,
                    "series_key": series_of(title),
                    "genre": genre,
                    "genres": [genre, *[t for t in tags if t != genre]],
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "cast": [],
                    "cast_roles": {},
                    "episode": info["ep"] or info["sub"] or None,
                    "is_new": bool(c.base and not info["rerun"] and genre != "어린이"),
                    "is_live": bool(live),
                    "genre_basis": basis,
                }
            )
    programs.sort(key=lambda p: (p["start"], p["channel_id"]))
    ids = [p["id"] for p in programs]
    assert len(ids) == len(set(ids)), "같은 채널·시각 중복"
    channels = [{"id": c.id, "number": c.number, "name": c.name} for c in CHANNELS.values()]
    lg = [
        {
            "id": f"lgch-{no}",
            "title": title,
            "genre": genre,
            "cast": [],
            "duration_min": LG_DURATION_MIN,
            "source": "LG채널",
        }
        for no, title, genre in LG_CHANNELS
    ]
    return {"_출처": SOURCE, "channels": channels, "programs": programs, "lg_contents": lg}


def main() -> None:
    raw_dir = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT
    data = build(raw_dir)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(
        f"{out}: 채널 {len(data['channels'])}개, 방송 {len(data['programs'])}편, LG채널 {len(data['lg_contents'])}개"
    )


if __name__ == "__main__":
    main()
