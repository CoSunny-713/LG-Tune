"""AI 호출 비용 출력 (D81) — usage_log 를 종류·모델별로 더하고 단가표(usage_prices.toml)를 곱한다.

    cd backend
    uv run python -m app.engine.usage_cost                      # 전체 기간
    uv run python -m app.engine.usage_cost --since 2026-11-30   # 그날부터 (UTC 날짜)
    uv run python -m app.engine.usage_cost --db data/mymode.db --prices 내단가.toml
    (--db 는 SQLite 파일 경로나 PostgreSQL 주소. 안 주면 기록이 쌓이는 DB)

- 단가표에 없는 모델·숫자가 빈 줄은 '단가 없음' (0원으로 치지 않음, 합계에서 빠짐)
- 캐시에서 꺼낸 TTS 는 요금 0 — '아낀 글자'로 따로 보여 줌
- 토큰을 못 받은 LLM 호출(시간 초과·오류)은 비용에 못 넣고 건수만 알림
- 합계는 통화별로 따로. 원화는 단가표에 krw_per_usd 를 넣었을 때만
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, inspect, select

from ..models.db import ConversationTurn, UsageLog, close_engine, is_url, make_engine

DEFAULT_PRICES = Path(__file__).with_name("usage_prices.toml")
PRICE_KEYS = {"llm": ("input_per_mtok", "output_per_mtok"), "stt": ("per_minute",), "tts": ("per_mchars",)}
KIND_NAME = {"stt": "STT (말→글자)", "llm": "LLM", "tts": "TTS (글자→말)"}


def _is_num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def has_price(p: dict[str, Any]) -> bool:
    """이 줄로 비용을 계산할 수 있나 (그 종류의 단가 칸이 전부 숫자 + 통화)."""
    keys = PRICE_KEYS.get(p.get("kind", ""))
    return bool(keys) and bool(p.get("currency")) and all(_is_num(p.get(k)) for k in keys)


@dataclass
class PriceTable:
    prices: list[dict[str, Any]]
    krw_per_usd: float = 0.0

    def find(self, kind: str, model: str) -> dict[str, Any] | None:
        for p in self.prices:
            if p.get("kind") == kind and p.get("model") == model:
                return p
        return None


def load_prices(path: str | Path) -> PriceTable:
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    rate = raw.get("krw_per_usd", 0)
    return PriceTable(list(raw.get("price", [])), float(rate) if _is_num(rate) else 0.0)


def row_cost(p: dict[str, Any], row: dict[str, Any]) -> float | None:
    """한 줄의 비용. 계산할 값이 없으면 None (예: 토큰을 못 받은 LLM 호출)."""
    kind = row["kind"]
    if kind == "llm":
        i, o = row["input_tokens"], row["output_tokens"]
        if i is None or o is None:
            return None
        pi, po = p["input_per_mtok"], p["output_per_mtok"]
        over = p.get("long_over_tokens")
        if _is_num(over) and i > over and _is_num(p.get("long_input_per_mtok")):
            pi, po = p["long_input_per_mtok"], p.get("long_output_per_mtok", po)
        return (i * pi + o * po) / 1_000_000
    if kind == "stt":
        return None if row["audio_seconds"] is None else row["audio_seconds"] / 60 * p["per_minute"]
    if kind == "tts":
        return None if row["chars"] is None else row["chars"] / 1_000_000 * p["per_mchars"]
    return None


@dataclass
class Group:
    kind: str
    model: str
    calls: int = 0
    cached_calls: int = 0
    unknown_calls: int = 0  # 단가는 있는데 양을 몰라 비용에 못 넣은 호출
    audio_seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    chars: int = 0
    cached_chars: int = 0  # 캐시 덕에 안 만든 글자
    price: dict[str, Any] | None = None
    cost: float | None = None  # None = 단가 없음
    currency: str = ""


@dataclass
class Report:
    groups: list[Group] = field(default_factory=list)
    totals: dict[str, float] = field(default_factory=dict)  # 통화 → 합계
    krw_per_usd: float = 0.0
    first: str = ""
    last: str = ""
    commands: int | None = None  # 음성 명령 수 (conversation_turns, 기간 조건 없을 때만)


def _read(db: str | Path, since: date | None, until: date | None) -> tuple[list[dict[str, Any]], int | None]:
    if not is_url(db) and not Path(db).exists():
        return [], None
    engine = make_engine(db)
    try:
        tables = set(inspect(engine).get_table_names())
        if "usage_log" not in tables:
            return [], None
        u = UsageLog.__table__
        q = select(u)
        if since:
            q = q.where(u.c.at >= datetime.combine(since, datetime.min.time()))
        if until:
            q = q.where(u.c.at < datetime.combine(until + timedelta(days=1), datetime.min.time()))
        with engine.connect() as con:
            rows = [dict(r) for r in con.execute(q.order_by(u.c.at, u.c.id)).mappings()]
            commands = None
            if not since and not until and "conversation_turns" in tables:
                t = ConversationTurn.__table__
                commands = con.scalar(select(func.count()).select_from(t).where(t.c.role == "user"))
        return rows, commands
    finally:
        close_engine(engine)


def report(
    db: str | Path, prices: str | Path = DEFAULT_PRICES, since: date | None = None, until: date | None = None
) -> Report:
    table = load_prices(prices)
    rows, commands = _read(db, since, until)
    rep = Report(krw_per_usd=table.krw_per_usd, commands=commands)
    if rows:
        rep.first, rep.last = str(rows[0]["at"])[:16], str(rows[-1]["at"])[:16]
    groups: dict[tuple[str, str], Group] = {}
    for r in rows:
        g = groups.get((r["kind"], r["model"]))
        if g is None:
            p = table.find(r["kind"], r["model"])
            g = groups[r["kind"], r["model"]] = Group(r["kind"], r["model"], price=p)
            if p is not None and has_price(p):
                g.cost, g.currency = 0.0, p["currency"]
        g.calls += 1
        if r["cached"]:
            g.cached_calls += 1
            g.cached_chars += r["chars"] or 0
            continue  # 캐시 = 실제 호출 없음
        g.audio_seconds += r["audio_seconds"] or 0
        g.input_tokens += r["input_tokens"] or 0
        g.output_tokens += r["output_tokens"] or 0
        g.chars += r["chars"] or 0
        if g.cost is not None:
            c = row_cost(g.price, r)
            if c is None:
                g.unknown_calls += 1
            else:
                g.cost += c
    order = {"stt": 0, "llm": 1, "tts": 2}
    rep.groups = sorted(groups.values(), key=lambda g: (order.get(g.kind, 9), g.model))
    for g in rep.groups:
        if g.cost is not None:
            rep.totals[g.currency] = rep.totals.get(g.currency, 0.0) + g.cost
    return rep


def _money(v: float, currency: str) -> str:
    return f"{v:,.6f} {currency}" if 0 < v < 0.01 else f"{v:,.4f} {currency}"


def _unit(g: Group) -> str:
    p = g.price
    cur = p["currency"]
    if g.kind == "llm":
        return f"입력 {p['input_per_mtok']:g} · 출력 {p['output_per_mtok']:g} {cur}/100만 토큰"
    if g.kind == "stt":
        return f"{p['per_minute']:g} {cur}/분"
    return f"{p['per_mchars']:g} {cur}/100만 자"


def _amount(g: Group) -> str:
    if g.kind == "llm":
        return f"입력 {g.input_tokens:,} · 출력 {g.output_tokens:,} 토큰"
    if g.kind == "stt":
        return f"오디오 {g.audio_seconds:,.1f}초"
    return f"{g.chars:,}자 (소리 {g.audio_seconds:,.1f}초)"


def render(rep: Report) -> str:
    if not rep.groups:
        return "기록이 없어요 (usage_log 가 비었거나 아직 AI 호출이 없었음)."
    out = [f"AI 호출 비용 — 기록 {rep.first} ~ {rep.last} (UTC)", ""]
    notes: list[str] = []
    for g in rep.groups:
        cost = "단가 없음" if g.cost is None else _money(g.cost, g.currency)
        real = g.calls - g.cached_calls
        out += [
            f"[{KIND_NAME.get(g.kind, g.kind)}] {g.model}",
            f"  호출 {real:,}번"
            + (f" (+ 캐시 {g.cached_calls:,}번, {g.cached_chars:,}자 안 만듦)" if g.cached_calls else ""),
            f"  양   {_amount(g)}",
            *([] if g.cost is None else [f"  단가 {_unit(g)}"]),
            f"  비용 {cost}",
            "",
        ]
        if g.cost is None:
            why = "단가표에 줄이 없음" if g.price is None else "단가표에 숫자가 비어 있음 (확인 필요)"
            notes.append(f"- {g.kind} {g.model}: {why} → 합계에서 빠짐")
        elif g.unknown_calls:
            what = "토큰을" if g.kind == "llm" else "양을"
            notes.append(
                f"- {g.kind} {g.model}: {what} 못 받은 호출 {g.unknown_calls}건은 비용에 못 넣음 (시간 초과·오류)"
            )
        if g.price and g.cost is not None and g.price.get("checked"):
            notes.append(
                f"- {g.kind} {g.model} 단가 출처: {g.price.get('source', '')} (확인 {g.price['checked']})"
            )
    out.append("합계")
    if not rep.totals:
        out.append("  단가가 있는 호출이 없어요")
    for cur, total in rep.totals.items():
        line = f"  {_money(total, cur)}"
        if cur == "USD" and rep.krw_per_usd > 0:
            line += f" ≈ {total * rep.krw_per_usd:,.1f}원 (1 USD = {rep.krw_per_usd:,.0f}원으로 계산)"
        out.append(line)
    if rep.commands is not None:
        llm_calls = sum(g.calls for g in rep.groups if g.kind == "llm")
        out += [
            "",
            f"음성 명령 {rep.commands:,}건 중 LLM 호출 {llm_calls:,}번 (나머지는 규칙으로 끝 — 요금 0)",
        ]
    if notes:
        out += ["", "알아 둘 것", *notes]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AI 호출(STT·LLM·TTS) 사용량 × 단가 = 비용")
    ap.add_argument("--db", help="DB 파일 경로 또는 PostgreSQL 주소 (기본: 기록이 쌓이는 DB)")
    ap.add_argument("--prices", default=str(DEFAULT_PRICES), help="단가표 TOML")
    ap.add_argument("--since", type=date.fromisoformat, help="이 날부터 (YYYY-MM-DD, UTC)")
    ap.add_argument("--until", type=date.fromisoformat, help="이 날까지")
    a = ap.parse_args(argv)
    db = a.db
    if not db:
        from .usage import _db_path

        db = _db_path()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔 한글
    print(render(report(db, a.prices, a.since, a.until)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
