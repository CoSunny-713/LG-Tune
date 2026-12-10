"""폰 리모컨 예비 중계 (WebSocket /api/zones/relay) — 팀원 중계 서버가 꺼졌을 때 쓰는 대비책.

같은 방(room)에 붙은 화면끼리 받은 글을 그대로 넘긴다. 뜻은 안 따지고 모양만 본다.
  TV 확인 화면  : ws://<주소>/api/zones/relay?room=demo&role=tv
  폰 리모컨     : ws://<주소>/api/zones/relay?room=demo&role=remote
넘기는 글(어느 쪽이든 JSON 객체 하나):
  {"tvRemote": "up"}                                 버튼 (TVRemote.press 와 같은 이름)
  {"tvSay": "홈 화면 보여줘"} · {"tvVoice": {...}}      음성 결과 (voice-test 가 BroadcastChannel 로 보내던 것과 같은 모양)
  {"type": "remote.press", "data": {"button": "ok"}}   팀원 리모컨 앱 모양도 그대로 통과
방에 누가 들어오고 나갈 때마다 모두에게 {"type": "relay.peers", "data": {"tv": n, "remote": n}}.
저장·학습 없음. 서버 한 대 안에서만 동작 (여러 대로 늘리면 방이 나뉨).
"""

import json
import re
from collections import defaultdict
from contextlib import suppress

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter()

DEFAULT_ROOM = "demo"
MAX_BYTES = 262144  # 버튼·음성·보낸 글(buddy.note)은 몇 KB, 폰이 보낸 줄인 사진(buddy.photo)이 100KB 안팎. 넘으면 버림
MAX_PER_ROOM = 20
MAX_ROOMS = 200

_rooms: dict[str, dict[WebSocket, str]] = defaultdict(dict)


def clean_room(room: str | None) -> str:
    """방 이름은 글자·숫자·-_ 만, 32자까지. 비면 기본 방."""
    room = re.sub(r"[^\w-]", "", room or "")[:32]
    return room or DEFAULT_ROOM


def _peers(room: str) -> str:
    roles = list(_rooms[room].values())
    data = {"tv": roles.count("tv"), "remote": roles.count("remote")}
    return json.dumps({"type": "relay.peers", "data": data})


async def _send_all(room: str, text: str, skip: WebSocket | None = None) -> None:
    for ws in list(_rooms.get(room, {})):
        if ws is skip:
            continue
        with suppress(WebSocketDisconnect, RuntimeError):  # 막 끊긴 쪽은 자기 finally 에서 빠짐
            await ws.send_text(text)


@router.websocket("/relay")
async def relay(ws: WebSocket, room: str | None = None, role: str | None = None) -> None:
    room = clean_room(room)
    role = "tv" if role == "tv" else "remote"
    full = len(_rooms) >= MAX_ROOMS if room not in _rooms else len(_rooms[room]) >= MAX_PER_ROOM
    if full:
        await ws.close(code=1013)  # 꽉 참
        return
    await ws.accept()
    _rooms[room][ws] = role
    await _send_all(room, _peers(room))
    try:
        while True:
            frame = await ws.receive()
            if frame["type"] == "websocket.disconnect":
                break
            text = frame.get("text")  # 바이너리는 버림
            if not text or len(text.encode()) > MAX_BYTES:
                continue
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            if isinstance(msg, dict):
                await _send_all(room, text, skip=ws)
    except WebSocketDisconnect:
        pass
    finally:
        _rooms[room].pop(ws, None)
        if _rooms[room]:
            await _send_all(room, _peers(room))
        else:
            _rooms.pop(room, None)
