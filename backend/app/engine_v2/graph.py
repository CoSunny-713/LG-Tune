"""5: 출연자 그래프와 개인화 페이지랭크.

series_people(어느 시리즈에 어떤 역할로 나왔나)로 사람과 시리즈를 잇는 이분 그래프를 만든다.
사람끼리 직접 잇지 않고 시리즈를 사이에 둔다(출연자가 수백 명인 시리즈에서 간선이 폭발하지 않게).
좋아하는 사람(취향표의 인물 값이 큰 사람)에서 출발해 '사람 → 같이 나온 시리즈 → 같이 나온 사람'으로 퍼뜨린 점수가
'좋아할 만한 인물' 점수다 (개인화 페이지랭크: 매 걸음 restart 확률로 출발한 사람으로 되돌아감).
"""

from collections import defaultdict
from dataclasses import dataclass, field

from . import config


@dataclass
class Graph:
    person_series: dict[str, list[tuple[str, float]]] = field(default_factory=dict)
    series_person: dict[str, list[tuple[str, float]]] = field(default_factory=dict)


def build_graph(links: list[tuple[str, str, str]]) -> Graph:
    """links = (series_key, 사람 이름, 역할). 역할마다 간선 무게가 다르다 (config.GRAPH_ROLE_WEIGHT)."""
    ps: dict[str, list[tuple[str, float]]] = defaultdict(list)
    sp: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for series, person, role in links:
        w = config.GRAPH_ROLE_WEIGHT.get(role, config.GRAPH_ROLE_DEFAULT)
        ps[person].append((series, w))
        sp[series].append((person, w))
    return Graph(dict(ps), dict(sp))


def personalized_pagerank(graph: Graph, seeds: dict[str, float]) -> dict[str, float]:
    """seeds(사람 → 무게)에서 출발한 개인화 페이지랭크. 합이 1 인 사람별 점수."""
    total = sum(v for n, v in seeds.items() if n in graph.person_series and v > 0)
    if total <= 0:
        return {}
    restart_vec = {n: v / total for n, v in seeds.items() if n in graph.person_series and v > 0}
    x = dict(restart_vec)
    r = config.GRAPH_RESTART
    for _ in range(config.GRAPH_ITERATIONS):
        series_mass: dict[str, float] = defaultdict(float)
        dangling = 0.0
        for person, mass in x.items():
            edges = graph.person_series.get(person)
            if not edges:
                dangling += mass
                continue
            tot = sum(w for _, w in edges)
            for s, w in edges:
                series_mass[s] += mass * w / tot
        nxt: dict[str, float] = defaultdict(float)
        for s, mass in series_mass.items():
            edges = graph.series_person[s]
            tot = sum(w for _, w in edges)
            for person, w in edges:
                nxt[person] += (1 - r) * mass * w / tot
        for person, v in restart_vec.items():  # 되돌아가는 몫 (+ 갈 곳 없는 몫)
            nxt[person] += (r + (1 - r) * dangling) * v
        x = dict(nxt)
    return x


def graph_scores(graph: Graph, taste_cast: dict[str, float]) -> dict[str, float]:
    """좋아하는 사람은 그대로 두고, 그래프로 새로 잡힌 사람에게 0~GRAPH_WEIGHT 점수.
    가장 높게 퍼진 새 사람이 GRAPH_WEIGHT(가정), 나머지는 그에 비례."""
    seeds = {n: v for n, v in taste_cast.items() if v > 0}
    ppr = personalized_pagerank(graph, seeds)
    new = {n: v for n, v in ppr.items() if n not in seeds and v > 0}
    top = max(new.values(), default=0.0)
    return {n: config.GRAPH_WEIGHT * v / top for n, v in new.items()} if top > 0 else {}


def explain(graph: Graph, seeds: dict[str, float], person: str) -> tuple[str, str] | None:
    """그 사람이 왜 잡혔나: (출발한 사람, 함께 나온 시리즈) — 출발한 사람 무게 × 두 간선 무게가 가장 큰 경로."""
    best: tuple[float, str, str] | None = None
    for series, w1 in graph.person_series.get(person, []):
        for seed, w2 in graph.series_person.get(series, []):
            if seed in seeds and seed != person:
                score = seeds[seed] * w1 * w2
                if best is None or score > best[0]:
                    best = (score, seed, series)
    return (best[1], best[2]) if best else None
