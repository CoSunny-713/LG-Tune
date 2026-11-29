"""스카이라이프 편성표로 U+ 스냅샷의 출연진 칸을 채운다 (출연자 선호가 실제 편성표에서도 동작하게).

U+ 응답엔 출연진이 없다. 스카이라이프 공개 편성표 API(iptv-org/epg 의 skylife.co.kr 수집기가 쓰는 주소)는
방송마다 출연진(쉼표 목록)을 준다. 같은 채널에서 시작 시각이 10분 안이고 제목이 겹치는 방송에만 옮긴다.
- 역할(진행·주연·고정·손님)은 출처가 없어 비워 둔다 → 엔진은 역할 무게 1.0 (scoring.py)
- 맞는 방송을 못 찾으면 비워 둔다. 출연진을 추정·생성하지 않는다
- 장르·새 회차는 건드리지 않는다 (평가 기준이 흔들리지 않게). 스카이라이프 분류는 보고서에만 씀

실행 (backend 폴더, 스카이라이프에 닿는 PC 에서):
  uv run python -m app.engine.epg_snapshot.skylife fetch <원본 폴더>      # 날짜별 응답 저장 (Git 에 올리지 않음)
  uv run python -m app.engine.epg_snapshot.skylife enrich <원본 폴더>     # 스냅샷 JSON 에 출연진 채움
"""

import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from . import SNAPSHOT
from .build import DAYS

URL = "https://www.skylife.co.kr/api/api/public/tv/schedule/{day}"
MAX_START_DIFF = timedelta(minutes=10)
MAX_CAST = 10

# 우리 채널 id → 스카이라이프 채널 이름 (iptv-org/epg sites/skylife.co.kr 채널 목록 기준).
# 가요TV·토마토클래식·국악방송·LOVE NATURE·BBC Lifestyle·헬스메디TV·시니어TV 는 스카이라이프에 없음
SKYLIFE_NAMES = {
    "KBS1": "KBS1",
    "KBS2": "KBS2",
    "MBC": "MBC",
    "SBS": "SBS",
    "EBS1": "EBS",
    "TVC": "TV조선",
    "KBSLIFE": "KBS LIFE",
    "INETTV": "I.net",
    "SILVERI": "실버아이TV",
    "ARTE": "한경arteTV",
    "MOUNTAIN": "마운틴TV",
    "BBCEARTH": "BBC Earth",
    "ANIMALPLANET": "Animal Planet",
    "SPORTSLIFE": "생활체육TV",
    "KBSN": "KBS N Sports",
    "MBCSPORTS": "MBC SPORTS+",
    "SBSSPORTS": "SBS Sports",
    "SPOTV": "SPOTV",
    "JTBCSPORTS": "JTBC GOLF&SPORTS",
}

SOURCE_NOTE = (
    "출연진만 스카이라이프 공개 편성표(skylife.co.kr, iptv-org/epg 수집기가 쓰는 API 주소)에서 옮김. "
    "같은 채널·시작 10분 안·제목 겹침일 때만, 근거는 각 방송 cast_basis. 역할은 출처가 없어 비움. "
    "원본 응답은 저장소에 올리지 않음"
)

_NOT_NAME = {"외", "등", "외다수", "출연"}


def split_cast(raw: str | None) -> list[str]:
    """'김동건, 송가인 외' → ['김동건', '송가인'] (빈 칸·중복·'외'·'등' 제거)."""
    out: list[str] = []
    for part in (raw or "").split(","):
        name = re.sub(r"\s+(외|등)$", "", part.strip()).strip()
        if name and name not in _NOT_NAME and name not in out:
            out.append(name)
    return out[:MAX_CAST]


def parse(raw: object) -> dict[str, list[dict]]:
    """스카이라이프 하루 응답 → {채널 이름: [{title, start, end, cast, category}]}. 모양이 다르면 빈 결과."""
    if not isinstance(raw, list):
        return {}
    out: dict[str, list[dict]] = {}
    for cat in raw:
        for ch in (cat or {}).get("channels") or []:
            for p in ch.get("programs") or []:
                try:
                    start = datetime.strptime(p["startTime"], "%Y%m%d%H%M%S")
                    end = datetime.strptime(p["endTime"], "%Y%m%d%H%M%S")
                except (KeyError, TypeError, ValueError):
                    continue
                out.setdefault(ch.get("name", ""), []).append(
                    {
                        "title": p.get("name") or "",
                        "start": start,
                        "end": end,
                        "cast": split_cast(p.get("cast")),
                        "category": p.get("mainCategory"),
                    }
                )
    return out


def _norm(title: str) -> str:
    title = re.sub(r"[\(\[<][^\)\]>]*[\)\]>]", "", title)  # (재)·[부제]·<재> 같은 괄호 덩어리
    return re.sub(r"[\s\W_]+", "", title).lower()


def _same_title(a: str, b: str) -> bool:
    x, y = _norm(a), _norm(b)
    return len(x) >= 2 and len(y) >= 2 and (x in y or y in x)


def enrich(snapshot: dict, days_raw: list[object]) -> dict[str, int]:
    """스냅샷(read_snapshot 결과)의 방송에 출연진을 채운다. 이미 출연진이 있으면 그대로 둔다."""
    sky: dict[str, list[dict]] = {}
    for raw in days_raw:
        for name, progs in parse(raw).items():
            sky.setdefault(name, []).extend(progs)
    matched = filled = 0
    for p in snapshot["programs"]:
        name = SKYLIFE_NAMES.get(p["channel_id"])
        if not name or p.get("cast"):
            continue
        start = datetime.fromisoformat(p["start"])
        hits = [
            s
            for s in sky.get(name, [])
            if abs(s["start"] - start) <= MAX_START_DIFF and _same_title(p["title"], s["title"])
        ]
        if not hits:
            continue
        matched += 1
        best = min(hits, key=lambda s: abs(s["start"] - start))
        if best["cast"]:
            p["cast"], p["cast_roles"], p["cast_basis"] = best["cast"], {}, "skylife"
            filled += 1
    snapshot.setdefault("_출처", {})["출연진"] = SOURCE_NOTE
    return {"matched": matched, "filled": filled, "programs": len(snapshot["programs"])}


def fetch(out_dir: Path, pause_s: float = 1.0) -> list[Path]:
    """수집 날짜(build.DAYS)마다 1번 요청해 원본을 저장한다. 테스트에서는 부르지 않는다 (네트워크)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for k, day in enumerate(DAYS):
        if k:
            time.sleep(pause_s)
        req = urllib.request.Request(
            URL.format(day=day.strftime("%Y%m%d")), headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
        path = out_dir / f"{day:%Y%m%d}.json"
        path.write_bytes(body)
        saved.append(path)
    return saved


def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] not in ("fetch", "enrich"):
        sys.exit("사용법: python -m app.engine.epg_snapshot.skylife fetch|enrich <원본 폴더> [스냅샷 파일]")
    raw_dir = Path(sys.argv[2])
    if sys.argv[1] == "fetch":
        for p in fetch(raw_dir):
            print(p, p.stat().st_size, "bytes")
        return
    target = Path(sys.argv[3]) if len(sys.argv) > 3 else SNAPSHOT
    snap = json.loads(target.read_text(encoding="utf-8"))
    days = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(raw_dir.glob("*.json"))]
    stats = enrich(snap, days)
    seen = {n for d in days for n in parse(d)}
    stats["missing_channels"] = sorted(set(SKYLIFE_NAMES.values()) - seen)
    target.write_text(json.dumps(snap, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
