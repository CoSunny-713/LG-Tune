"""학습 없는 그래프 점수: 개인화 PageRank (Personalized PageRank, 랜덤 워크 + 다시 시작).

그래프 (어르신 1명 기준, 하루표 짤 때마다 새로 만듦 — 수십 개 마디라 가벼움):
  어르신 ─(본 무게)─ 시리즈 ─ 장르 / 채널 / 시각(0~23시) / 출연자
  어르신 ─(관심사)─ 가상 시청 ─ 장르  /  어르신 ─(관심사)─ 시리즈
      ← 관심사 선 무게 합 = 1 - 기록 비중 (시청 기록이 늘 더 큼, 11/29 결정). 관심사 장르를 어르신에 바로 이으면
        본 시리즈(장르·채널·시각으로 나뉨)보다 4배 진하게 퍼져서, 채널·시각을 모르는 가상 시청 하나로 넣음
- 어르신 마디에서 출발해 선을 따라 걷다가 확률 GRAPH_RESTART 로 어르신에게 돌아옴 → 마디마다 머문 비율(π)
- 잎 계산엔 마디마다 '가상 선' GRAPH_LEAF_PRIOR 를 더함: 관심사로만 이어진 장르처럼 선이 거의 없는 마디가
  처음 보는 방송에 π 를 통째로 몰아주면 관심사가 기록을 이기게 됨 (테스트로 잡힘)
- 본 시리즈는 π 그대로. 처음 보는 방송은 '잎' 하나 더 단 것처럼 특징 마디(장르·채널·시각·출연자)의 π 로 셈
  (그래프에 잎 하나 더해도 다른 값은 거의 안 바뀜 → 다시 안 돌려도 됨)
- 출연자가 비면(실제 편성표) 출연자 마디만 없음. 특징 종류마다 무게 1 을 나눠 가져서, 한 종류가 비어도 다른 선이 커지지 않음
- 시리즈 선 무게는 엔진 취향표와 같은 규칙: weigh_logs 무게(신호 세기·반감기) × 끝난 이유, '다음에'는 뺌
"""

from collections import defaultdict
from dataclasses import dataclass, field

from .. import config
from ..genres import genres_of
from .base import CAST, CHANNEL, GENRE, HOUR, SERIES, SLOT, Item

Node = tuple[str, str]
USER: Node = ("user", "")
KIND_NAME = {GENRE: "장르", CHANNEL: "채널", HOUR: "시간대", CAST: "출연자", SLOT: "채널·시간대"}


def _feature_edges(features: list[tuple[str, str]]) -> dict[Node, float]:
    """특징 종류마다 무게 1 을 그 종류 안에서 똑같이 나눔 (장르 2개면 0.5씩)."""
    by_kind: dict[str, list[str]] = defaultdict(list)
    for kind, value in features:
        if value not in by_kind[kind]:
            by_kind[kind].append(value)
    return {(k, v): 1.0 / len(vs) for k, vs in by_kind.items() for v in vs}


@dataclass
class PprScorer:
    name: str = "ppr"
    pi: dict[Node, float] = field(default_factory=dict)
    adj: dict[Node, dict[Node, float]] = field(default_factory=dict)
    ref: float = 1.0  # 정규화 기준 = 시리즈 마디 중 가장 큰 π

    # ───────── 만들기 ─────────

    @classmethod
    def build(cls, weighted, seed: dict, past_programs, history_share: float) -> "PprScorer | None":
        """weighted: preference.weigh_logs 결과. past_programs 는 지금 안 씀(자리만, 학습 모델이 쓸 수 있음)."""
        user_edges: dict[Node, float] = defaultdict(float)
        series_feats: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for w in weighted:
            log = w.log
            if log.feedback == "next":
                continue
            user_edges[(SERIES, log.series_key)] += w.weight * config.END_REASON_WEIGHT.get(
                log.end_reason or "completed", 1.0
            )
            series_feats[log.series_key] += (
                [(GENRE, g) for g in genres_of(log)]
                + [(CAST, c) for c in log.cast or []]
                + [(CHANNEL, log.channel_id), (HOUR, str(log.started_at.hour))]
                + [(SLOT, f"{log.channel_id}@{log.started_at.hour}")]
            )
        seed_edges: dict[Node, float] = {}
        for g in (
            seed.get("genres") or []
        ):  # 관심사 장르 = '채널·시각 모르는 가상 시청' 하나 (아래 interest 마디)
            seed_edges[("interest", g)] = 1.0
        for s in seed.get("series") or []:
            seed_edges[(SERIES, s)] = 1.0
        log_total, seed_total = sum(user_edges.values()), sum(seed_edges.values())
        if log_total <= 0 and seed_total <= 0:
            return None
        share = history_share if log_total > 0 else 0.0
        share = share if seed_total > 0 else 1.0
        adj: dict[Node, dict[Node, float]] = defaultdict(lambda: defaultdict(float))

        def link(a: Node, b: Node, w: float) -> None:
            if w > 0:
                adj[a][b] += w
                adj[b][a] += w

        for node, w in user_edges.items():
            link(USER, node, share * w / log_total)
        for node, w in seed_edges.items():
            link(USER, node, (1 - share) * w / seed_total)
        for (
            kind,
            g,
        ) in seed_edges:  # 가상 시청: 장르 1 + 모르는 채널·시각·채널×시각 3 → 본 시리즈와 같은 깊이로 퍼짐
            if kind == "interest":
                link(("interest", g), (GENRE, g), 1.0)
                link(("interest", g), ("unknown", g), 3.0)
        for key, feats in series_feats.items():
            counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
            for kind, value in feats:
                counts[kind][value] += 1
            for kind, values in counts.items():  # 종류마다 무게 1 을 본 횟수 비율로
                total = sum(values.values())
                for value, c in values.items():
                    link((SERIES, key), (kind, value), c / total)
        scorer = cls(adj={a: dict(b) for a, b in adj.items()})
        scorer.pi = scorer._pagerank()
        scorer.ref = max((v for (k, _), v in scorer.pi.items() if k == SERIES), default=0.0) or 1.0
        return scorer

    def _pagerank(self) -> dict[Node, float]:
        alpha = config.GRAPH_RESTART
        deg = {a: sum(b.values()) for a, b in self.adj.items()}
        pi = {USER: 1.0}
        for _ in range(config.GRAPH_ITERS):
            nxt: dict[Node, float] = defaultdict(float)
            nxt[USER] += alpha
            for a, mass in pi.items():
                if not deg.get(a):
                    nxt[USER] += (1 - alpha) * mass  # 막다른 마디 → 어르신에게 돌아감
                    continue
                share = (1 - alpha) * mass / deg[a]
                for b, w in self.adj[a].items():
                    nxt[b] += share * w
            pi = nxt
        return dict(pi)

    # ───────── 점수 ─────────

    def raw(self, item: Item) -> float:
        node = (SERIES, item.series) if item.series else None
        if node is not None and self.pi.get(node, 0.0) > 0:
            return self.pi[node]
        alpha = config.GRAPH_RESTART
        total = 0.0
        for f, w in _feature_edges(item.features()).items():
            pf = self.pi.get(f, 0.0)
            if pf > 0:
                deg = sum(self.adj[f].values()) + w + config.GRAPH_LEAF_PRIOR  # 선 적은 마디가 몰아주지 않게
                total += (1 - alpha) * pf * w / deg
        return total

    def score(self, item: Item) -> float:
        x = self.raw(item) / self.ref
        return min(1.0, x**config.GRAPH_GAMMA) if x > 0 else 0.0

    def why(self, item: Item) -> str | None:
        """가장 크게 이어 준 길: 본 시리즈면 그 시리즈, 아니면 특징 하나 + 그 특징으로 이어진 가장 많이 본 시리즈."""
        if item.series and self.adj.get(USER, {}).get((SERIES, item.series), 0.0) > 0:
            return f"자주 보신 '{item.series}'"
        best = max(
            ((self.pi.get(f, 0.0) * w, f) for f, w in _feature_edges(item.features()).items()),
            default=(0.0, None),
        )
        if best[1] is None or best[0] <= 0:
            return None
        kind, value = best[1]
        via = max(
            (s for s in self.adj.get(best[1], {}) if s[0] == SERIES),
            key=lambda s: self.adj[USER].get(s, 0.0),
            default=None,
        )
        label = f"{value}시" if kind == HOUR else value.replace("@", " ") + "시" if kind == SLOT else value
        if via is None or self.adj[USER].get(via, 0.0) <= 0:
            return f"관심사 {KIND_NAME[kind]} '{label}'"
        return f"자주 보신 '{via[1]}'와 같은 {KIND_NAME[kind]}({label})"
