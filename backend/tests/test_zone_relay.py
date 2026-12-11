"""폰 리모컨 예비 중계 (app/zone/relay.py): 같은 방끼리만 그대로 전달, 모양이 이상한 건 버림."""

import json

from fastapi.testclient import TestClient

from app.main import app
from app.zone import relay

URL = "/api/zones/relay"


def _peers(ws):
    """방 인원 알림(relay.peers)을 받는다."""
    m = json.loads(ws.receive_text())
    assert m["type"] == "relay.peers"
    return m["data"]


def test_forwards_to_same_room_only():
    with TestClient(app) as c, c.websocket_connect(f"{URL}?room=a&role=tv") as tv:
        assert _peers(tv) == {"tv": 1, "remote": 0}
        with c.websocket_connect(f"{URL}?room=b&role=tv") as other:
            assert _peers(other) == {"tv": 1, "remote": 0}
            with c.websocket_connect(f"{URL}?room=a&role=remote") as phone:
                assert _peers(phone) == {"tv": 1, "remote": 1}
                assert _peers(tv) == {"tv": 1, "remote": 1}  # TV 도 폰이 붙은 걸 앎

                phone.send_text(json.dumps({"tvRemote": "up"}))
                assert json.loads(tv.receive_text()) == {"tvRemote": "up"}

                # 팀원 리모컨 앱 모양도 그대로 넘김
                press = {"type": "remote.press", "data": {"button": "ok"}}
                phone.send_text(json.dumps(press))
                assert json.loads(tv.receive_text()) == press

                # 다른 방(other)에서 보낸 건 a 방에 안 옴, 보낸 쪽에도 되돌아오지 않음
                other.send_text(json.dumps({"tvRemote": "down"}))
                tv.send_text(json.dumps({"from": "tv"}))
                assert json.loads(phone.receive_text()) == {"from": "tv"}
            # 폰이 나가면: TV 가 다음에 받는 건 인원 알림 (other 의 down 이 새지 않았다는 뜻)
            assert _peers(tv) == {"tv": 1, "remote": 0}


def test_drops_bad_messages():
    with (
        TestClient(app) as c,
        c.websocket_connect(f"{URL}?room=x&role=tv") as tv,
        c.websocket_connect(f"{URL}?room=x") as phone,
    ):
        _peers(tv)
        _peers(tv)
        _peers(phone)
        phone.send_text("JSON 아님")
        phone.send_text(json.dumps([1, 2]))  # 객체가 아님
        phone.send_text(json.dumps({"tvSay": "가" * relay.MAX_BYTES}))  # 너무 큼
        phone.send_text(json.dumps({"tvSay": "홈 화면 보여줘"}))
        assert json.loads(tv.receive_text()) == {"tvSay": "홈 화면 보여줘"}  # 앞의 셋은 버려짐


def test_room_name_is_cleaned():
    assert relay.clean_room(None) == relay.DEFAULT_ROOM
    assert relay.clean_room("") == relay.DEFAULT_ROOM
    assert relay.clean_room("거실 TV!") == "거실TV"
    assert len(relay.clean_room("a" * 200)) == 32


def test_remote_page_served():
    with TestClient(app) as c:
        r = c.get("/api/zones/demo1/voice/remote")
        assert r.status_code == 200
        assert "/api/zones/relay" in r.text
        assert "/api/zones/relay" in c.get("/api/zones/demo1/voice/tv").text  # TV 화면도 같은 중계에 붙음
        phone = c.get(
            "/api/zones/demo1/voice/phone"
        )  # 말하기·받은 글·사진 보내기 폰 리모컨 (빌드본을 한 장으로)
        assert phone.status_code == 200 and "./assets/" not in phone.text
        assert "buddy.note" in phone.text and '"/api/zones/relay"' in phone.text


def test_tv_photos_served():
    """확인 화면 사진(img/*.jpg)은 TV 페이지 옆 주소로 나가고, 이상한 이름은 404."""
    with TestClient(app) as c:
        r = c.get("/api/zones/demo1/voice/img/palace.jpg")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and len(r.content) > 10_000
        assert c.get("/api/zones/demo1/voice/img/nope.jpg").status_code == 404
        assert c.get("/api/zones/demo1/voice/img/..%2Fflows.js").status_code == 404
        assert c.get("/api/zones/demo1/voice/img/Palace.JPG").status_code == 404
