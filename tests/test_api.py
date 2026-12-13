import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.fixture(autouse=True)
def fresh_state():
    main.store.rooms.clear()
    main.sockets.clear()
    main._hits.clear()
    yield


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c


def ws_url(t):
    return f"/ws/{t['code']}?member={t['memberId']}&token={t['token']}"


def test_create_join_and_share_location(client):
    a = client.post("/api/rides", json={"name": "Asha"}).json()
    b = client.post(f"/api/rides/{a['code'].lower()}/join", json={"name": " Bala  "}).json()
    assert a["code"] == b["code"]

    with client.websocket_connect(ws_url(a)) as wa, client.websocket_connect(ws_url(b)) as wb:
        wa.receive_json()  # state after Asha connected
        wa.send_json({"type": "loc", "lat": 12.97, "lon": 77.59, "speedKmh": 42.4})
        # Bala sees Asha's position.
        for _ in range(5):
            state = wb.receive_json()
            asha = next(m for m in state["members"] if m["name"] == "Asha")
            if asha["lat"] is not None:
                break
        assert asha["lat"] == 12.97 and asha["speedKmh"] == 42.4 and asha["leader"] is True
        names = {m["name"] for m in state["members"]}
        assert names == {"Asha", "Bala"}  # name was tidied
        assert "token" not in str(state)


def test_sos_reaches_everyone(client):
    a = client.post("/api/rides", json={"name": "Asha"}).json()
    b = client.post(f"/api/rides/{a['code']}/join", json={"name": "Bala"}).json()
    with client.websocket_connect(ws_url(a)) as wa, client.websocket_connect(ws_url(b)) as wb:
        wb.send_json({"type": "sos", "on": True})
        for _ in range(6):
            state = wa.receive_json()
            if state["alerts"]:
                break
        assert state["alerts"][0]["text"] == "Bala pressed SOS"


def test_bad_token_is_refused(client):
    a = client.post("/api/rides", json={"name": "Asha"}).json()
    with client.websocket_connect(f"/ws/{a['code']}?member={a['memberId']}&token=nope") as ws:
        msg = ws.receive()
        assert msg["type"] == "websocket.close" and msg["code"] == 4403


def test_invalid_coordinates_are_ignored(client):
    a = client.post("/api/rides", json={"name": "Asha"}).json()
    with client.websocket_connect(ws_url(a)) as ws:
        ws.receive_json()
        ws.send_json({"type": "loc", "lat": 123, "lon": 77})
        ws.send_text("not json")
        ws.send_json({"type": "sos", "on": True})
        state = ws.receive_json()
        assert state["members"][0]["lat"] is None
        assert state["alerts"][0]["level"] == "sos"


def test_leave_removes_the_rider(client):
    a = client.post("/api/rides", json={"name": "Asha"}).json()
    b = client.post(f"/api/rides/{a['code']}/join", json={"name": "Bala"}).json()
    with client.websocket_connect(ws_url(a)) as wa:
        wa.receive_json()
        with client.websocket_connect(ws_url(b)) as wb:
            wb.receive_json()
            wb.send_json({"type": "leave"})
        for _ in range(5):
            state = wa.receive_json()
            if len(state["members"]) == 1:
                break
        assert [m["name"] for m in state["members"]] == ["Asha"]


def test_validation_and_unknown_ride(client):
    assert client.post("/api/rides", json={"name": "   "}).status_code == 422
    assert client.post("/api/rides", json={"name": "x" * 25}).status_code == 422
    r = client.post("/api/rides/ZZZZZZ/join", json={"name": "Bala"})
    assert r.status_code == 404 and r.json()["detail"] == "No ride with that code."


def test_join_attempts_are_rate_limited(client):
    codes = [client.post("/api/rides/ZZZZZZ/join", json={"name": "x"}).status_code for _ in range(main.JOIN_LIMIT + 1)]
    assert codes[-1] == 429


def test_page_and_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200 and "MotoCompass" in r.text
    assert "geolocation=(self)" in r.headers["permissions-policy"]
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert client.get("/static/vendor/leaflet/leaflet.js").status_code == 200
