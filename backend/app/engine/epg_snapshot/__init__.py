"""시연용 실제 편성표 스냅샷 (U+tv, 2026-11-29~12-02, 26채널). 출처·수집 규칙은 JSON 의 _출처, 만드는 법은 build.py.

공통 샘플(data/sample)은 그대로 두고, 그 위에 덮어 쓴다: 스냅샷 채널의 가짜 방송(샘플)은 스냅샷 기간만큼 지우고
진짜 방송을 넣는다. 채널은 번호·이름을 U+ 기준으로 고치고 없는 채널은 더한다.
LG채널도 샘플의 지어낸 LG채널 콘텐츠를 빼고 실제 LG채널 목록으로 바꾼다 (LG VOD 샘플은 실제 출처가 없어 그대로 둠).
테스트·compare 는 지금처럼 공통 샘플만 쓴다 (open_session 기본값 with_epg=False).
팀이 수집한 편성표가 이미 들어 있는 DB(샘플·스냅샷에 없는 채널이 있음)에는 덮지 않는다 (D92): 같은 채널·같은 날의
수집 방송을 스냅샷이 지워 두 출처가 섞이는 것을 막는다.
"""

import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...models.db import Channel, LgContent, PlanItem, PlanVersion, Program
from ...models.sample import SAMPLE_DIR

SNAPSHOT = Path(__file__).with_name("uplus_20261129_20261202.json")
_PROGRAM_FIELDS = {c.name for c in Program.__table__.columns}


def read_snapshot(path: Path = SNAPSHOT) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def has_snapshot(session: Session, path: Path = SNAPSHOT) -> bool:
    """이미 넣었는가 (스냅샷 첫 방송 id 가 DB 에 있으면 넣은 것으로 봄)."""
    first = read_snapshot(path)["programs"][0]["id"]
    return session.get(Program, first) is not None


def has_other_epg(session: Session, path: Path = SNAPSHOT) -> bool:
    """샘플에도 스냅샷에도 없는 채널이 있는가 = 다른 편성표(팀 수집본 등)를 넣은 DB."""
    ours = {c["id"] for c in read_snapshot(path)["channels"]}
    ours |= {c["id"] for c in json.loads((SAMPLE_DIR / "channels.json").read_text(encoding="utf-8"))}
    return session.scalar(select(Channel.id).where(Channel.id.not_in(ours)).limit(1)) is not None


def apply_snapshot(session: Session, path: Path = SNAPSHOT) -> dict[str, int]:
    """스냅샷을 DB 에 덮어 쓴다. 이미 있거나 다른 편성표가 들어 있으면 아무것도 안 함. 넣은 채널·방송 수를 돌려준다."""
    if has_snapshot(session, path) or has_other_epg(session, path):
        return {"channels": 0, "programs": 0, "removed": 0, "lg_contents": 0}
    data = read_snapshot(path)
    programs = [
        Program(
            **{
                **{k: v for k, v in p.items() if k in _PROGRAM_FIELDS},
                "start": datetime.fromisoformat(p["start"]),
                "end": datetime.fromisoformat(p["end"]),
            }
        )
        for p in data["programs"]
    ]
    ids = {c["id"] for c in data["channels"]}
    first, last = min(p.start for p in programs), max(p.end for p in programs)
    removed = session.execute(
        delete(Program).where(Program.channel_id.in_(ids), Program.start >= first, Program.start < last)
    ).rowcount
    # 지운 가짜 방송을 가리키던 저장된 하루표는 버림 (다음 GET 때 진짜 편성표로 다시 짬)
    days = sorted({p.start.date().isoformat() for p in programs})
    session.execute(delete(PlanItem).where(PlanItem.date.in_(days)))
    session.execute(delete(PlanVersion).where(PlanVersion.date.in_(days)))
    have = {c.id: c for c in session.scalars(select(Channel))}
    for c in data["channels"]:
        if c["id"] in have:
            have[c["id"]].number, have[c["id"]].name = c["number"], c["name"]
        else:
            session.add(Channel(**c))
    session.add_all(programs)
    lgs = data.get("lg_contents", [])
    if lgs:
        session.execute(delete(LgContent).where(LgContent.source == "LG채널"))
        session.add_all(LgContent(**c) for c in lgs)
    session.commit()
    return {"channels": len(ids), "programs": len(programs), "removed": removed or 0, "lg_contents": len(lgs)}
