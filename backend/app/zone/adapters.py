"""ZONE 기능이 밖으로 나가는 곳 (AI·좌표·공연 일정). 모두 가짜(fake) 구현이 먼저 있고, 설정(env.py)으로 진짜를 켠다.

- ZoneAI: 회차 정보 찾기(웹 검색 + 출처) · 레시피 정리 · 취미 가이드. 진짜는 데이터 담당의 Claude 어댑터
  (app/data/enrich/llm.ClaudeAdapter)를 그대로 가져다 씀 (그 파일은 안 고침). 유료 스위치 ALLOW_PAID_LLM 과
  한 번 실행 상한(ZONE_SEARCH_CAP_USD)을 ZoneGate 가 지킴. 보내는 내용은 공개 편성 정보·음식 이름뿐 (시청자 정보 X).
- Geocoder: 장소 이름 → 좌표. 진짜는 OpenStreetMap Nominatim (키 없음, 초당 1번, 데이터 ODbL).
- Concerts: 공연 일정·예매처. 진짜는 KOPIS 공연예술통합전산망 Open API (무료, 서비스키).
"""

import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cached_property, lru_cache
from time import monotonic
from typing import Any, Protocol

from ..data.sources import SourceError
from ..settings import settings
from .env import env

# ---------------------------------------------------------------- 공통 모양


@dataclass
class Found:
    """회차 정보 찾기 결과. names 는 출처 문장에 실제로 나온 것만 (지어낸 이름은 버림)."""

    matched: bool  # 출처가 그 회차(프로그램명 + 방송일)를 가리킴
    places: list[dict] = field(default_factory=list)  # {name, region, kind, note, sources}
    dishes: list[dict] = field(default_factory=list)  # {name, recipe_url, sources}
    sources: list[dict] = field(default_factory=list)  # {url, title}
    cost_usd: float = 0.0
    model: str = ""


@dataclass
class Answer:
    """화면 속 질문 하나의 답 (12/10). answer 는 검색 근거가 있을 때만, names 는 출처 문장에 나온 이름만."""

    matched: bool
    answer: str = ""
    names: list[str] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)  # {url, title}
    cost_usd: float = 0.0
    model: str = ""


@dataclass
class Recipe:
    dish: str
    servings: int
    ingredients: list[dict]  # {name, amount}
    steps: list[str]
    shopping: list[str]
    general: bool  # True = 일반 요리법 (방송 그대로 아님)
    cook: list[str] = field(default_factory=list)  # LG 가전으로 보낼 때의 불 세기·시간 제안 (연동 자리)


@dataclass
class Guide:
    topic: str
    steps: list[str]
    prep: list[str]
    record_tip: str


@dataclass
class Concert:
    id: str
    title: str
    venue: str
    area: str
    start: str  # YYYY.MM.DD
    end: str
    cast: str = ""
    times: str = ""
    price: str = ""
    sellers: list[dict] = field(default_factory=list)  # {name, url}
    poster: str = ""  # KOPIS 포스터 주소


class ZoneAI(Protocol):
    name: str

    def find_episode(self, title: str, channel: str, air_date: str, themes: list[str]) -> Found: ...
    def ask_episode(self, title: str, channel: str, air_date: str, question: str, kind: str) -> Answer: ...
    def recipe(self, dish: str, servings: int) -> Recipe: ...
    def hobby_guide(self, topic: str) -> Guide: ...


# ---------------------------------------------------------------- 가짜 (테스트·키 없을 때)

SAMPLES: dict[str, dict] = json.loads(
    (__import__("pathlib").Path(__file__).with_name("episode_samples.json")).read_text(encoding="utf-8")
)


RECIPES: dict[str, dict] = json.loads(
    (__import__("pathlib").Path(__file__).with_name("recipes.json")).read_text(encoding="utf-8")
)["recipes"]


GUIDES: dict[str, dict] = json.loads(
    (__import__("pathlib").Path(__file__).with_name("guides.json")).read_text(encoding="utf-8")
)["guides"]


def guide_named(topic: str) -> dict | None:
    """취미 가이드 사전에서 찾음: 제목에 그 주제 낱말이 들어 있으면 ('부천필하모닉 오케스트라 …' → 클래식 음악 듣기)."""
    return next(({"name": n, **g} for n, g in GUIDES.items() if any(k in topic for k in g["keys"])), None)


def recipe_named(dish: str) -> dict | None:
    """일반 요리법 사전에서 찾음: 이름이 같거나, 이름에 그 요리 낱말이 들어 있으면 ('어남선생 김치찌개' → 김치찌개)."""
    name = dish.strip()
    if name in RECIPES:
        return RECIPES[name]
    return next((r for r in RECIPES.values() if any(k in name for k in r.get("keys", []))), None)


class FakeAI:
    """네트워크 없음. 회차 정보는 episode_samples.json 의 시연 샘플만 (sample 표시), 나머지는 '못 찾음'."""

    name = "fake"

    def __init__(self) -> None:
        self.calls = 0

    def find_episode(self, title: str, channel: str, air_date: str, themes: list[str]) -> Found:
        self.calls += 1
        s = next((v for k, v in SAMPLES["episodes"].items() if title.startswith(k)), None)
        if not s:
            return Found(matched=False, model=self.name)
        src = [{"url": "", "title": "시연 샘플 (방송 내용 아님)"}]
        return Found(
            matched=True,
            places=[{**p, "sources": src} for p in s.get("places", [])],
            dishes=[{**d, "sources": src} for d in s.get("dishes", [])],
            sources=src,
            model=self.name,
        )

    def ask_episode(self, title: str, channel: str, air_date: str, question: str, kind: str) -> Answer:
        """가짜: 검색 안 함 → 늘 '못 찾음' (화면은 편성표 사실로만 답함)."""
        self.calls += 1
        return Answer(matched=False, model=self.name)

    def recipe(self, dish: str, servings: int) -> Recipe:
        self.calls += 1
        n = max(1, servings)
        r = recipe_named(dish)
        if r:  # 일반 요리법 사전 (2인분 기준 → 인원수만큼)
            ing = [{"name": a, "amount": scale_amount(b, n / 2)} for a, b in r["ingredients"]]
            return Recipe(
                dish=dish,
                servings=n,
                ingredients=ing,
                steps=list(r["steps"]),
                shopping=[i["name"] for i in ing],
                general=True,
                cook=list(r.get("cook", [])),
            )
        # 사전에 없는 음식: 빈 틀('주재료·손질해요')로 채우지 않고 없다고 답함 (12/11 사용자: 그게 전부는 아니잖아)
        return Recipe(dish=dish, servings=n, ingredients=[], steps=[], shopping=[], general=True)

    def hobby_guide(self, topic: str) -> Guide:
        self.calls += 1
        g = SAMPLES.get("hobbies", {}).get(topic)
        if g:
            return Guide(
                topic=topic, steps=list(g["steps"]), prep=list(g["prep"]), record_tip=g["record_tip"]
            )
        g = guide_named(topic)  # 제목에 낱말이 있으면 그 가이드 (guides.json)
        if g:
            return Guide(
                topic=g["name"], steps=list(g["steps"]), prep=list(g["prep"]), record_tip=g["record_tip"]
            )
        # 모르는 주제: 빈 틀('○○ 기초 방송 한 편 보기')을 만들지 않고 비워 둠 → features.hobby 가 '아직 없어요'로 알림
        return Guide(topic=topic, steps=[], prep=[], record_tip="")


_FRAC = {"½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3}
_NUM = re.compile(r"^(\d+(?:\.\d+)?|[½¼¾⅓⅔])")


def scale_amount(amount: str, k: float) -> str:
    """'300g' × 1.5 → '450g', '½모' × 2 → '1모', '⅓개' × 2 → '⅔개'. 앞 숫자가 없으면 그대로 ('적당량')."""
    m = _NUM.match(amount)
    if not m or k == 1:
        return amount
    v = (_FRAC.get(m.group(1)) or float(m.group(1))) * k
    whole, part = int(v + 1e-6), round(v - int(v + 1e-6), 2)
    frac = {0.25: "¼", 0.5: "½", 0.75: "¾", 0.33: "⅓", 0.67: "⅔"}.get(part)
    if part == 0:
        txt = str(whole)
    elif frac:
        txt = f"{whole if whole else ''}{frac}"
    else:
        txt = f"{v:.1f}"
    return txt + amount[m.end() :]


# ---------------------------------------------------------------- 진짜 (Claude)


class CostCap(Exception):
    """이번 실행 상한(ZONE_SEARCH_CAP_USD)에 닿음."""


class ZoneGate:
    """데이터 담당 ClaudeAdapter 가 부르는 gate 모양(before·after·begin_item)만 맞춘 ZONE 용 문지기.
    유료 스위치(ALLOW_PAID_LLM)·상한을 지키고, 쓴 금액만 셈 (기록은 zone_episodes.cost_usd 에)."""

    def __init__(self, cap: float):
        self.cap = cap
        self.spent = 0.0
        self.last = 0.0
        self.calls = 0

    def begin_item(self, n: int = 1) -> None:
        pass

    def before(self, worst_case: float) -> None:
        from ..data.enrich.budget import PaidLlmDisabled

        if not settings.allow_paid_llm:
            raise PaidLlmDisabled("ALLOW_PAID_LLM 이 꺼져 있음 — backend/.env 에서 사람이 직접 켜야 함")
        if self.spent + worst_case > self.cap:
            raise CostCap(f"상한 ${self.cap:.2f} (쓴 금액 ${self.spent:.4f})")

    def after(self, rec: Any) -> float:
        cost = rec.cost
        self.spent += cost
        self.last += cost
        self.calls += 1
        return cost


EPISODE_SCHEMA = {
    "type": "object",
    "properties": {
        "matched": {"type": "boolean"},
        "places": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "region": {"type": "string"},
                    "kind": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["name", "region", "kind", "note"],
                "additionalProperties": False,
            },
        },
        "dishes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "recipe_url": {"type": "string"}},
                "required": ["name", "recipe_url"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["matched", "places", "dishes"],
    "additionalProperties": False,
}

RECIPE_SCHEMA = {
    "type": "object",
    "properties": {
        "ingredients": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "amount": {"type": "string"}},
                "required": ["name", "amount"],
                "additionalProperties": False,
            },
        },
        "steps": {"type": "array", "items": {"type": "string"}},
        "shopping": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["ingredients", "steps", "shopping"],
    "additionalProperties": False,
}

GUIDE_SCHEMA = {
    "type": "object",
    "properties": {
        "steps": {"type": "array", "items": {"type": "string"}},
        "prep": {"type": "array", "items": {"type": "string"}},
        "record_tip": {"type": "string"},
    },
    "required": ["steps", "prep", "record_tip"],
    "additionalProperties": False,
}

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "matched": {"type": "boolean"},
        "answer": {"type": "string"},
        "names": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["matched", "answer", "names"],
    "additionalProperties": False,
}
ASK_WHAT = {
    "who": "나온 사람(출연자·가수·배우·진행자)",
    "song": "나온 노래(곡 이름과 부른 사람)",
    "animal": "나온 동물(종류·이름)",
    "story": "방송 내용(줄거리)",
    "food": "나온 음식",
    "place": "나온 장소",
    "other": "질문의 답",
}

WANT = {"travel": "나온 장소(마을·시장·식당·명소)", "food": "나온 음식", "culture": "나온 유적·전시·공연장"}


class ClaudeAI:
    """검색은 회차당 한 번 (episode.py 가 저장해 모두가 같이 씀). 레시피·가이드는 검색 없이 Haiku."""

    def __init__(self, gate: ZoneGate | None = None):
        from ..data.enrich.llm import ClaudeAdapter

        self.gate = gate or ZoneGate(env.search_cap_usd)
        self.llm = ClaudeAdapter(self.gate, judge_model=env.ai_model, search_model=env.search_model)
        self.name = f"claude:{env.search_model}"

    def _json(self, prompt: str, schema: dict) -> dict:
        raw = self.llm.ask_json(prompt, schema)
        try:
            return json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {}

    def find_episode(self, title: str, channel: str, air_date: str, themes: list[str]) -> Found:
        self.gate.last = 0.0
        want = ", ".join(WANT[t] for t in themes if t in WANT) or "나온 장소와 음식"
        res = self.llm.search(
            f"TV 방송 '{title}' ({channel}, {air_date} 방송) 이 회차에 {want}을 방송사 회차 소개나 기사에서 찾아 주세요. "
            "다른 회차나 다른 프로그램 내용은 쓰지 말고, 이 회차라는 근거가 없으면 찾지 못했다고 쓰세요."
        )
        if not res.sources:
            return Found(matched=False, cost_usd=self.gate.last, model=self.name)
        got = self._json(
            "아래 검색 결과에서 이 회차 정보만 정리하세요. 검색 결과에 없는 이름은 절대 넣지 마세요.\n"
            f"프로그램: {title} / 방송일: {air_date}\n"
            "matched = 검색 결과가 이 프로그램의 이 방송일 회차를 가리키면 true.\n"
            "places.kind 는 마을·시장·식당·명소·유적·전시 중 하나. region 은 '전남 여수'처럼 시도+시군.\n"
            "dishes.recipe_url 은 방송사가 레시피를 공개한 주소가 검색 결과에 있을 때만, 없으면 빈 글자.\n\n"
            f"검색 결과:\n{res.text}",
            EPISODE_SCHEMA,
        )
        src = [{"url": s.uri, "title": s.title} for s in res.sources]

        def backed(name: str) -> list[dict]:  # 이름이 '근거 있는 문장'에 나올 때만 (데이터 담당과 같은 규칙)
            return [{"url": s.uri, "title": s.title} for s in res.evidence_for(name)]

        places = [{**p, "sources": backed(p["name"])} for p in got.get("places", []) if p.get("name")]
        dishes = [{**d, "sources": backed(d["name"])} for d in got.get("dishes", []) if d.get("name")]
        return Found(
            matched=bool(got.get("matched")),
            places=[p for p in places if p["sources"]],
            dishes=[d for d in dishes if d["sources"]],
            sources=src,
            cost_usd=self.gate.last,
            model=self.name,
        )

    def ask_episode(self, title: str, channel: str, air_date: str, question: str, kind: str) -> Answer:
        """화면 속 질문 하나: 그 회차 웹 검색 → 근거 문장에 나온 이름만 남김. 이름 하나라도 근거가 없으면 답을 버림."""
        self.gate.last = 0.0
        res = self.llm.search(
            f"TV 방송 '{title}' ({channel}, {air_date} 방송) 이 회차를 보던 시청자의 질문: \"{question}\". "
            f"방송사 회차 소개·기사·출연 정보에서 {ASK_WHAT.get(kind, ASK_WHAT['other'])}을 찾아 주세요. "
            "다른 회차나 다른 프로그램 내용은 쓰지 말고, 이 회차(줄거리는 이 프로그램)라는 근거가 없으면 찾지 못했다고 쓰세요."
        )
        if not res.sources:
            return Answer(matched=False, cost_usd=self.gate.last, model=self.name)
        got = self._json(
            "아래 검색 결과만 보고 시청자 질문에 답하세요. 검색 결과에 없는 내용·이름은 절대 쓰지 마세요.\n"
            f"프로그램: {title} / 방송일: {air_date} / 질문: {question}\n"
            "matched = 검색 결과가 이 프로그램(가능하면 이 방송일 회차)을 가리키고 답이 있으면 true.\n"
            "answer = 어르신께 TV 가 읽어 줄 한두 문장, 존댓말(~예요/~해요). 모르면 빈 글자.\n"
            "names = answer 에 나온 사람·노래·장소·음식·동물 이름 전부 (검색 결과에 적힌 그대로).\n\n"
            f"검색 결과:\n{res.text}",
            ANSWER_SCHEMA,
        )
        names = [n.strip() for n in got.get("names", []) if isinstance(n, str) and n.strip()]
        backed = {n: res.evidence_for(n) for n in names}
        text = str(got.get("answer", "")).strip()
        ok = bool(got.get("matched")) and bool(text) and all(backed.values())
        if kind != "story" and not names:
            ok = False  # 이름을 묻는 질문인데 이름이 없으면 답이 아님
        src = [{"url": x.uri, "title": x.title} for v in backed.values() for x in v] or [
            {"url": x.uri, "title": x.title} for x in res.sources[:3]
        ]
        return Answer(
            matched=ok,
            answer=text if ok else "",
            names=names if ok else [],
            sources=list({d["url"]: d for d in src}.values()) if ok else [],
            cost_usd=self.gate.last,
            model=self.name,
        )

    def recipe(self, dish: str, servings: int) -> Recipe:
        got = self._json(
            f"'{dish}' 집에서 만드는 일반 요리법을 {servings}인분으로 정리하세요. 시니어가 읽기 쉽게 짧은 문장으로. "
            "재료는 분량을 꼭 쓰고, shopping 은 장 볼 재료 이름만. 특정 방송의 레시피라고 말하지 마세요.",
            RECIPE_SCHEMA,
        )
        return Recipe(
            dish=dish,
            servings=servings,
            ingredients=list(got.get("ingredients", [])),
            steps=list(got.get("steps", [])),
            shopping=list(got.get("shopping", [])),
            general=True,
        )

    def hobby_guide(self, topic: str) -> Guide:
        got = self._json(
            f"시니어가 '{topic}'을 처음 시작할 때의 단계별 계획(4~6단계), 준비물, 활동 기록 요령 한 줄을 정리하세요. "
            "무리하지 않는 쉬운 말로. 특정 상품·가게 이름은 쓰지 마세요.",
            GUIDE_SCHEMA,
        )
        return Guide(
            topic=topic,
            steps=list(got.get("steps", [])),
            prep=list(got.get("prep", [])),
            record_tip=str(got.get("record_tip", "")),
        )


def make_ai() -> ZoneAI:
    return ClaudeAI() if env.real("ai") and env.ai == "claude" else FakeAI()


# ---------------------------------------------------------------- 좌표


class Geocoder(Protocol):
    def locate(self, name: str, region: str) -> tuple[float, float] | None: ...


class FakeGeocoder:
    """시연 샘플 좌표(episode_samples.json 의 regions, 시군청 근처 대략값)만. 없으면 None."""

    def locate(self, name: str, region: str) -> tuple[float, float] | None:
        for key in (region, region.split(" ")[0] if region else ""):
            if key and key in SAMPLES["regions"]:
                lat, lng = SAMPLES["regions"][key]
                return float(lat), float(lng)
        return None


class NominatimGeocoder:
    """OpenStreetMap Nominatim. 이용 규칙: 초당 1번, 앱 이름이 든 User-Agent, 결과 저장 시 출처 표시(ODbL)."""

    URL = "https://nominatim.openstreetmap.org/search"

    def __init__(self) -> None:
        from ..data.sources.http import PoliteClient

        self.http = PoliteClient(interval_s=1.1, timeout_s=10.0, user_agent="lg-zone-preview/0.1")

    def locate(self, name: str, region: str) -> tuple[float, float] | None:
        for q in (f"{region} {name}".strip(), region):
            if not q:
                continue
            try:
                rows: Any = self.http.get_json(
                    self.URL, {"q": q, "format": "json", "countrycodes": "kr", "limit": "1"}
                )
            except SourceError:
                return None
            if isinstance(rows, list) and rows:
                return float(rows[0]["lat"]), float(rows[0]["lon"])
        return None


def make_geocoder() -> Geocoder:
    return NominatimGeocoder() if env.real("geocoder") else FakeGeocoder()


# ---------------------------------------------------------------- 공연 일정


class Concerts(Protocol):
    def search(self, artist: str, start: date, days: int) -> list[Concert]: ...


class FakeConcerts:
    """KOPIS 를 안 켠 상태(ZONE_CONCERTS=fake) 표시. 일정은 받아 둔 스냅샷 → 시연 샘플 순서로 features 가 채운다."""

    def search(self, artist: str, start: date, days: int) -> list[Concert]:
        return []


# 시니어가 많이 찾는 가수 후보 (KOPIS 스냅샷을 받을 때 이 순서로 묻고, 일정이 있는 분만 남김).
# 인기 순위 자료가 아니라 시연 후보 목록이다. 앞쪽일수록 기본 가수로 먼저 뽑힘.
SENIOR_SINGERS = (
    "임영웅", "송가인", "이찬원", "장윤정", "영탁", "박서진", "손태진", "장민호", "김연자", "진성",
    "남진", "주현미", "조용필", "정동원", "김호중", "양지은", "홍지윤", "안성훈", "박지현", "김다현",
    "설운도", "태진아", "나태주", "김용빈", "진해성",
)  # fmt: skip
SNAPSHOT_PATH = __import__("pathlib").Path(__file__).with_name("concerts_snapshot.json")


def _overlaps(c: Concert, start: date, days: int) -> bool:
    try:
        first, last = (date.fromisoformat(x.replace(".", "-")) for x in (c.start, c.end))
    except ValueError:
        return False
    return first <= start + timedelta(days=days - 1) and start <= last


class SnapshotConcerts:
    """사용자 PC 에서 실제 KOPIS 로 받아 둔 일정(concerts_snapshot.json). 키가 없는 서버(AWS 등)에서도 진짜 일정."""

    def __init__(self, path=SNAPSHOT_PATH) -> None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        self.fetched: str = raw.get("fetched", "")
        self.by_artist: dict[str, list[Concert]] = {
            a: [Concert(**c) for c in cs] for a, cs in (raw.get("artists") or {}).items()
        }

    def search(self, artist: str, start: date, days: int) -> list[Concert]:
        return [c for c in self.by_artist.get(artist, []) if _overlaps(c, start, days)]

    def artists(self, start: date, days: int) -> list[str]:
        """그 기간에 공연이 잡힌 가수 (파일 순서 = 후보 순서)."""
        return [a for a in self.by_artist if self.search(a, start, days)]


class DemoConcerts:
    """시연 샘플: 실제 일정이 하나도 없을 때만. 응답 sample=true·source=sample 로 표시하고 예매처는 지어내지 않음."""

    def search(self, artist: str, start: date, days: int) -> list[Concert]:
        if not artist:
            return []
        sat = start + timedelta(days=(5 - start.weekday()) % 7)
        if (sat - start).days < 5:  # 너무 붙으면 다음 주 토요일 (D-day 가 보이게)
            sat += timedelta(days=7)
        if (sat - start).days >= days:
            sat = start + timedelta(days=max(days - 2, 0))
        return [
            Concert(
                id=f"SAMPLE-{artist}",
                title=f"{artist} 콘서트",
                venue="서울 공연장",
                area="서울",
                start=sat.strftime("%Y.%m.%d"),
                end=(sat + timedelta(days=1)).strftime("%Y.%m.%d"),
                cast=artist,
                times="토요일 오후 3시, 일요일 오후 2시",
            )
        ]


def _confirmed_show(d: ET.Element, artist: str, start: date, end: date) -> bool:
    title, cast = d.findtext("prfnm", "").strip(), d.findtext("prfcast", "").strip()
    if not title or not d.findtext("fcltynm", "").strip():
        return False
    # 제목 검색은 동명이인·부분 일치도 포함한다. 출연진이 명시된 경우 그 명단을 우선한다.
    if not re.search(rf"(?<![가-힣a-zA-Z]){re.escape(artist)}(?![가-힣a-zA-Z])", cast or title):
        return False
    dates = [d.findtext(field, "").strip() for field in ("prfpdfrom", "prfpdto")]
    if not all(re.fullmatch(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}", value) for value in dates):
        return False
    try:
        first, last = (date.fromisoformat(value.replace(".", "-")) for value in dates)
    except ValueError:
        return False
    return first <= last and first <= end and start <= last


def _active_show(db: ET.Element) -> bool:
    state = "".join(db.findtext("prfstate", "").split())
    return state in {"", "01", "02", "공연예정", "공연중"}


class KopisConcerts:
    """KOPIS Open API: 공연목록(pblprfr, 기간 최대 31일·한 쪽 최대 100건) → 상세(pblprfr/{id})의 출연진·예매처(relates)."""

    BASE = "https://www.kopis.or.kr/openApi/restful/pblprfr"

    def __init__(self) -> None:
        from ..data.sources.http import urllib_opener

        self.key = env.kopis_api_key.get_secret_value().strip()
        self.open = urllib_opener

    def _xml(self, url: str, params: dict[str, str]) -> ET.Element:
        q = urllib.parse.urlencode({"service": self.key, **params})
        try:
            root = ET.fromstring(self.open(f"{url}?{q}", {"User-Agent": "lg-zone-preview/0.1"}, 3.0))
            if root.tag != "dbs" or root.find(".//error") is not None:
                raise SourceError("KOPIS 응답 오류")
            return root
        except (OSError, ET.ParseError) as e:  # 키 값은 오류 글자에 안 남김
            raise SourceError(f"KOPIS 요청 실패: {type(e).__name__}") from None

    def search(self, artist: str, start: date, days: int) -> list[Concert]:
        if not self.key:
            raise SourceError("공연 일정을 확인하지 못했어요.")
        # 같은 이름을 선택한 직후에는 추천 때 검증한 상세를 다시 내려받지 않는다.
        return list(self._cached_search(artist, start, min(days, 31), int(monotonic() // 300)))

    @cached_property
    def _cached_search(self):
        return lru_cache(maxsize=128)(self._search)

    def _search(self, artist: str, start: date, days: int, bucket: int) -> tuple[Concert, ...]:
        end = start + timedelta(days=days - 1)
        root = self._xml(
            self.BASE,
            {
                "stdate": start.strftime("%Y%m%d"),
                "eddate": end.strftime("%Y%m%d"),
                "cpage": "1",
                "rows": "100",
                "shprfnm": artist,
            },
        )
        out: list[Concert] = []
        failed = False
        seen: set[str] = set()
        for db in root.findall("db"):
            pid = db.findtext("mt20id", "").strip()
            if not _active_show(db) or not re.fullmatch(r"PF[0-9]+", pid) or pid in seen:
                continue
            if len(seen) >= 10:
                break
            seen.add(pid)
            try:
                d = self._xml(f"{self.BASE}/{pid}", {}).find("db")
            except SourceError:
                failed = True
                continue
            if d is None or d.findtext("mt20id") != pid:
                failed = True
                continue
            if not _active_show(d) or not _confirmed_show(d, artist, start, end):
                continue
            sellers = [
                {"name": r.findtext("relatenm", "") or "예매처", "url": r.findtext("relateurl", "")}
                for r in d.findall("relates/relate")
                if r.findtext("relateurl")
            ]
            out.append(
                Concert(
                    id=d.findtext("mt20id", ""),
                    title=d.findtext("prfnm", ""),
                    venue=d.findtext("fcltynm", ""),
                    area=d.findtext("area", ""),
                    start=d.findtext("prfpdfrom", "").strip(),
                    end=d.findtext("prfpdto", "").strip(),
                    cast=d.findtext("prfcast", ""),
                    times=d.findtext("dtguidance", ""),
                    price=d.findtext("pcseguidance", ""),
                    sellers=sellers,
                    poster=d.findtext("poster", ""),
                )
            )
        if failed and not out:
            raise SourceError("공연 상세를 확인하지 못했어요.")
        return tuple(out)


@lru_cache(maxsize=1)
def _kopis() -> KopisConcerts:
    return KopisConcerts()


def make_concerts() -> Concerts:
    return _kopis() if env.real("concerts") else FakeConcerts()


@lru_cache(maxsize=1)
def snapshot_concerts() -> SnapshotConcerts:
    return SnapshotConcerts()
