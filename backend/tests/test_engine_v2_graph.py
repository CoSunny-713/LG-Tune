"""출연자 그래프·개인화 페이지랭크 (네트워크 없음)."""

from app.engine_v2 import config
from app.engine_v2.graph import build_graph, explain, graph_scores, personalized_pagerank

LINKS = [
    ("title:a", "가수A", "host"),
    ("title:a", "가수B", "regular"),  # A 와 같은 시리즈
    ("title:b", "가수B", "regular"),
    ("title:b", "가수C", "regular"),  # B 를 거쳐 A → C (두 걸음)
    ("title:z", "먼사람", "regular"),  # 떨어진 시리즈
    ("title:g", "가수A", "guest"),
    ("title:g", "게스트", "guest"),
]


def test_cohost_scores_higher_than_two_hop_and_unrelated_is_absent():
    g = build_graph(LINKS)
    scores = graph_scores(g, {"가수A": 1.0})
    assert "가수A" not in scores  # 출발한 사람은 그대로 둠
    assert scores["가수B"] > scores["가수C"] > 0  # 같은 시리즈 > 한 다리 건너
    assert "먼사람" not in scores  # 이어지지 않은 사람은 점수 없음
    assert max(scores.values()) == config.GRAPH_WEIGHT


def test_role_weight_makes_guest_edges_weaker():
    g = build_graph(LINKS)
    scores = graph_scores(g, {"가수A": 1.0})
    assert scores["가수B"] > scores["게스트"]  # 고정 출연 간선이 게스트 간선보다 무거움


def test_pagerank_is_a_distribution_and_ignores_unknown_seeds():
    g = build_graph(LINKS)
    ppr = personalized_pagerank(g, {"가수A": 1.0})
    assert abs(sum(ppr.values()) - 1.0) < 1e-6
    assert personalized_pagerank(g, {"없는사람": 1.0}) == {}
    assert graph_scores(g, {}) == {}


def test_more_seed_weight_pulls_scores_toward_its_neighbors():
    g = build_graph(LINKS)
    only_a = personalized_pagerank(g, {"가수A": 1.0})
    both = personalized_pagerank(g, {"가수A": 1.0, "가수C": 3.0})
    assert both["가수B"] > only_a["가수B"]  # C 쪽 이웃인 B 도 더 올라감


def test_explain_gives_seed_and_shared_series():
    g = build_graph(LINKS)
    assert explain(g, {"가수A": 1.0}, "가수B") == ("가수A", "title:a")
    assert explain(g, {"가수A": 1.0}, "먼사람") is None
