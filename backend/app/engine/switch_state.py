"""전환 상태 (D90) — '바꾸라고 했다'와 '실제로 바뀌었다'를 따로 적는다.

엔진은 전환 명령(SwitchCommand)마다 번호표(switch_id)를 붙이고, TV(C)가 결과를 알려 준다.
- requested 엔진이 명령을 냄 (TV 가 아직 안 보냄)
- sent      TV 가 셋톱·앱에 보냄. 받았다는 응답만으로는 confirmed 가 아님
- confirmed 실제 채널이 목표 채널인 걸 봄 (본 채널을 같이 보내야 함)
- failed    못 바꿈 (오류, 또는 본 채널이 목표와 다름)
- unknown   보낸 뒤 SWITCH_CONFIRM_SEC 가 지나도 확인이 없음 — 바뀌었는지 모름. 성공으로 치지 않음

같은 번호표는 한 번만 실행한다 (sent 뒤로는 같은 전환을 다시 내지 않음 → 몰아서·거듭 바꾸지 않음).
어르신마다 '지금 전환' 하나만 기억한다. 새 전환이 오면 앞의 것을 대신하고, 앞 전환의 늦은 결과는 버린다 (본 채널만 참고로 남김).
저장은 senior_settings(key=switch) — 표를 새로 만들지 않음. 시연은 시뮬레이션이라 TV 가 confirmed 를 바로 보내면 된다.
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..contracts.rest import ScheduleItem, SwitchCommand, SwitchState
from ..models.db import Channel, LgContent, PlanItem, Program, SeniorSetting
from . import config

KEY = "switch"
PLAN = "plan"  # 하루표(추천)의 번호표 머리. ZONE 은 그 ZONE 의 ref
DONE = ("sent", "confirmed", "failed", "unknown")  # 이 뒤로는 같은 전환을 다시 내지 않음

SAY = {
    "failed": "채널을 바꾸지 못했어요.",
    "unknown": "채널이 바뀌었는지 확인하지 못했어요.",
}


def switch_id(scope: str, program_id: str, start: datetime) -> str:
    """같은 편성표의 같은 칸이면 언제 물어도 같은 값."""
    return f"{scope}|{program_id}|{start:%Y%m%dT%H%M}"


def id_of(scope: str, item: ScheduleItem) -> str:
    """LG 채널·VOD 는 정해진 방송 시각이 없어(ZONE 에서는 물을 때마다 '지금부터') 날짜까지만 본다."""
    if item.channel_id in ("LG채널", "LG VOD"):
        return f"{scope}|{item.program_id}|{item.start:%Y%m%d}"
    return switch_id(scope, item.program_id, item.start)


def _row(session: Session, senior_id: str) -> SeniorSetting | None:
    return session.scalars(
        select(SeniorSetting).where(SeniorSetting.senior_id == senior_id, SeniorSetting.key == KEY)
    ).first()


def _load(session: Session, senior_id: str) -> dict[str, Any]:
    row = _row(session, senior_id)
    return dict(row.value) if row else {}


def _save(session: Session, senior_id: str, value: dict[str, Any]) -> None:
    row = _row(session, senior_id)
    if row is None:
        row = SeniorSetting(senior_id=senior_id, key=KEY)
        session.add(row)
    row.value = dict(value)
    session.flush()


def _t(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


def status_at(v: dict[str, Any], at: datetime) -> str | None:
    """보낸 뒤 확인이 없이 SWITCH_CONFIRM_SEC 가 지났으면 unknown."""
    s = v.get("status")
    sent = _t(v.get("sent_at"))
    if s == "sent" and sent and at >= sent + timedelta(seconds=config.SWITCH_CONFIRM_SEC):
        return "unknown"
    return s


def status_of(session: Session, senior_id: str, sid: str, at: datetime) -> str | None:
    """이 번호표의 상태. 지금 전환이 아니면 None."""
    v = _load(session, senior_id)
    return status_at(v, at) if v.get("id") == sid else None


def request(
    session: Session, senior_id: str, sw: SwitchCommand, sid: str, at: datetime, fresh: bool = False
) -> SwitchCommand:
    """명령에 번호표를 붙이고 '지금 전환'으로 적는다. 같은 번호표면 상태를 그대로 둠 (다시 requested 로 안 돌림).
    fresh = TV 를 새로 켬 → 같은 칸이어도 처음부터 (꺼지기 전의 결과는 지금 화면과 상관없음)."""
    v = _load(session, senior_id)
    if fresh or v.get("id") != sid:
        _save(
            session,
            senior_id,
            {
                "id": sid,
                "status": "requested",
                "channel_id": sw.channel_id,
                "program_id": sw.program_id,
                "requested_at": at.isoformat(),
                "seen_channel": v.get("seen_channel"),
                "seen_at": v.get("seen_at"),
            },
        )
    return sw.model_copy(update={"switch_id": sid})


def see(session: Session, senior_id: str, channel_id: str | None, at: datetime) -> None:
    """실제로 틀려 있는 채널을 봄 (TV 가 알려 줌). 지금 전환의 목표와 같으면 confirmed."""
    if not channel_id:
        return
    v = _load(session, senior_id)
    if v.get("seen_channel") == channel_id and v.get("status") != "sent":
        return  # 바뀐 게 없으면 안 씀 (1분마다 부르는 GET)
    v["seen_channel"], v["seen_at"] = channel_id, at.isoformat()
    if v.get("status") in ("requested", "sent") and v.get("channel_id") == channel_id:
        v["status"] = "confirmed"
    _save(session, senior_id, v)


def state(session: Session, senior_id: str, at: datetime, stale: bool = False) -> SwitchState:
    v = _load(session, senior_id)
    s = status_at(v, at)
    return SwitchState(
        senior_id=senior_id,
        at=at,
        switch_id=v.get("id"),
        status=s,
        target_channel_id=v.get("channel_id"),
        program_id=v.get("program_id"),
        seen_channel_id=v.get("seen_channel"),
        seen_at=_t(v.get("seen_at")),
        stale=stale,
        text=SAY.get(s or "", ""),
    )


def report(
    session: Session, senior_id: str, sid: str, status: str, at: datetime, channel_id: str | None
) -> SwitchState:
    """TV 가 알려 준 결과. 지금 전환이 아닌 번호표(앞 전환의 늦은 결과)는 상태를 안 바꾸고 본 채널만 남김 (stale).
    confirmed 는 본 채널이 목표와 같을 때만 — 채널 없이 오면 sent 로, 다른 채널이면 failed 로 적는다."""
    v = _load(session, senior_id)
    if channel_id:
        v["seen_channel"], v["seen_at"] = channel_id, at.isoformat()
    if v.get("id") != sid:
        if channel_id:
            _save(session, senior_id, v)
        return state(session, senior_id, at, stale=True)
    if status == "confirmed":
        if not channel_id:
            status = "sent"
        elif channel_id != v.get("channel_id"):
            status = "failed"
    if v.get("status") != "confirmed" or status == "failed":  # 확인된 뒤 늦게 온 sent 는 무시
        if status == "sent" and v.get("status") != "sent":
            v["sent_at"] = at.isoformat()
        v["status"] = status
    _save(session, senior_id, v)
    return state(session, senior_id, at)


# ── 전환 직전 다시 보기 ──


def still_airs(session: Session, item: ScheduleItem) -> bool:
    """이 칸을 지금 편성으로 다시 봄. 방송이 편성에서 빠졌거나(결방), 시작이 밀렸거나, 시간이 잘못됐으면 False.
    LG 데이터가 붙어 '시청 불가'(미가입) 값이 오면 여기 한 줄을 더하면 됨 — 지금은 그 데이터가 없어 안 봄."""
    if item.end <= item.start:
        return False
    p = session.get(Program, item.program_id)
    if p is not None:
        return p.end > p.start and p.start <= item.start < p.end
    return session.get(LgContent, item.program_id) is not None


def stale_ahead(session: Session, senior_id: str, day_iso: str, at: datetime) -> bool:
    """저장된 하루표의 아직 시작 안 한 칸 가운데 편성이 바뀐 게 있나 (결방·시간 변경)."""
    rows = session.scalars(
        select(PlanItem).where(PlanItem.senior_id == senior_id, PlanItem.date == day_iso, PlanItem.start > at)
    )
    for x in rows:
        p = session.get(Program, x.program_id)
        if p is None:
            if session.get(LgContent, x.program_id) is None:
                return True
        elif x.end is None or not (p.start <= x.start < p.end):
            return True
    return False


def playing(session: Session, channel_id: str | None, at: datetime) -> dict[str, Any] | None:
    """그 채널에서 지금 하는 방송 (실제로 틀려 있는 것). 채널을 모르면 None."""
    if not channel_id:
        return None
    ch = session.get(Channel, channel_id)
    p = session.scalars(
        select(Program).where(Program.channel_id == channel_id, Program.start <= at, Program.end > at)
    ).first()
    return {
        "channel_id": channel_id,
        "channel_number": ch.number if ch else None,
        "program_id": p.id if p else None,
        "title": p.title if p else None,
    }
