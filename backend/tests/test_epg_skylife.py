"""스카이라이프 편성표로 U+ 스냅샷에 출연진 채우기: 제목·시각이 맞는 방송에만, 출처 없는 출연진은 안 만든다."""

import json

from app.engine.epg_snapshot.skylife import SKYLIFE_NAMES, enrich, parse, split_cast


def sky_day(programs_by_channel: dict[str, list[dict]]) -> list[dict]:
    """스카이라이프 응답 모양 (분류 → 채널 → 방송)."""
    return [
        {
            "code": "4003",
            "channels": [
                {"id": str(i), "name": name, "programs": progs}
                for i, (name, progs) in enumerate(programs_by_channel.items())
            ],
        }
    ]


def sky(name: str, start: str, end: str, cast: str | None) -> dict:
    return {"name": name, "startTime": start, "endTime": end, "cast": cast, "mainCategory": "연예/오락"}


def uplus(pid: str, ch: str, title: str, start: str) -> dict:
    return {"id": pid, "channel_id": ch, "title": title, "start": start, "cast": [], "cast_roles": {}}


def test_split_cast_cleans_names():
    assert split_cast("송가인, 이찬원,,송가인") == ["송가인", "이찬원"]
    assert split_cast(None) == [] and split_cast("") == []
    assert split_cast("김씨 외") == ["김씨"]  # '외'·'등' 은 이름이 아님


def test_parse_groups_by_channel_name():
    raw = sky_day({"KBS1": [sky("가요무대", "20261130220000", "20261130230000", "김동건")]})
    got = parse(raw)
    assert got["KBS1"][0]["title"] == "가요무대" and got["KBS1"][0]["cast"] == ["김동건"]
    assert got["KBS1"][0]["start"].hour == 22
    assert parse({"error": "x"}) == {}  # 모양이 다르면 빈 결과 (지어내지 않음)


def test_enrich_fills_cast_only_when_title_and_time_match():
    snap = {
        "_출처": {},
        "programs": [
            uplus("a", "KBS1", "가요무대", "2026-11-30T22:00:00"),  # 맞음
            uplus("b", "KBS1", "전국노래자랑", "2026-11-30T12:10:00"),  # 시각 맞고 제목 다름 → 안 채움
            uplus("c", "KBS1", "6시 내고향", "2026-11-30T18:00:00"),  # 제목 맞고 시각 너무 다름 → 안 채움
            uplus("d", "GUGAK", "국악한마당", "2026-11-30T10:00:00"),  # 스카이라이프에 없는 채널
        ],
    }
    raw = sky_day(
        {
            "KBS1": [
                sky("가요무대 (재)", "20261130220500", "20261130230000", "김동건,송가인"),
                sky("동물농장", "20261130121000", "20261130130000", "신동엽"),
                sky("6시 내고향", "20261130060000", "20261130070000", "누군가"),
            ]
        }
    )
    stats = enrich(snap, [raw])
    by_id = {p["id"]: p for p in snap["programs"]}
    assert by_id["a"]["cast"] == ["김동건", "송가인"] and by_id["a"]["cast_basis"] == "skylife"
    assert by_id["a"]["cast_roles"] == {}  # 역할은 출처가 없어 비움 (엔진은 무게 1.0)
    for pid in "bcd":
        assert by_id[pid]["cast"] == [] and "cast_basis" not in by_id[pid]
    assert stats["filled"] == 1 and stats["matched"] == 1
    assert "출연진" in snap["_출처"]


def test_enrich_keeps_existing_cast():
    snap = {"_출처": {}, "programs": [uplus("a", "KBS1", "가요무대", "2026-11-30T22:00:00")]}
    snap["programs"][0]["cast"] = ["원래"]
    enrich(snap, [sky_day({"KBS1": [sky("가요무대", "20261130220000", "20261130230000", "새사람")]})])
    assert snap["programs"][0]["cast"] == ["원래"]


def test_all_mapped_channels_exist_in_snapshot():
    from app.engine.epg_snapshot import read_snapshot

    ids = {c["id"] for c in read_snapshot()["channels"]}
    assert set(SKYLIFE_NAMES) <= ids


def test_enriched_snapshot_cast_has_source():
    """스냅샷에 출연진이 있으면 반드시 스카이라이프 근거가 붙어 있다 (지어낸 출연진 없음)."""
    from app.engine.epg_snapshot import SNAPSHOT

    data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    for p in data["programs"]:
        if p["cast"]:
            assert p.get("cast_basis") == "skylife", p["id"]
