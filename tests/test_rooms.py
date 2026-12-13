import pytest

from app import rooms as R
from app.geo import distance_m


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


def test_distance_bengaluru_to_mysuru_is_about_125_km():
    d = distance_m(12.9716, 77.5946, 12.2958, 76.6394)
    assert 120_000 < d < 130_000


def test_codes_are_unambiguous_and_unique():
    store = R.RoomStore()
    codes = {store.create("A")[0].code for _ in range(50)}
    assert len(codes) == 50
    assert all(len(c) == 6 and not set(c) & set("01IO") for c in codes)


def test_first_rider_leads_and_leadership_passes_on():
    clock = Clock()
    store = R.RoomStore(clock)
    room, a = store.create("Asha")
    b = room.add("Bala", clock())
    assert a.leader and not b.leader
    room.remove(a.id)
    assert b.leader


def test_member_limit():
    store = R.RoomStore()
    room, _ = store.create("A")
    for i in range(R.MAX_MEMBERS - 1):
        room.add(f"R{i}", 0)
    with pytest.raises(R.RoomError) as e:
        room.add("one more", 0)
    assert e.value.status == 409


def test_token_is_checked():
    store = R.RoomStore()
    room, a = store.create("A")
    assert room.authenticate(a.id, a.token) is a
    with pytest.raises(R.RoomError):
        room.authenticate(a.id, "wrong")


def test_idle_rooms_are_deleted():
    clock = Clock()
    store = R.RoomStore(clock)
    room, _ = store.create("A")
    clock.t += R.ROOM_IDLE_SECONDS + 1
    assert store.sweep() == 1
    with pytest.raises(R.RoomError):
        store.get(room.code)


def test_stopped_behind_sos_and_signal_alerts():
    clock = Clock()
    store = R.RoomStore(clock)
    room, lead = store.create("Lead")
    b = room.add("Bala", clock())
    lead.online = b.online = True
    room.update_location(lead, 12.9716, 77.5946, 40, clock())
    room.update_location(b, 12.9716, 77.5946, 40, clock())
    assert room.alerts(clock()) == []

    # Leader rides 3 km away; Bala stays put for 6 minutes (small GPS jitter only).
    clock.t += 360
    room.update_location(lead, 12.9986, 77.5946, 45, clock())
    room.update_location(b, 12.97162, 77.59461, 0, clock())
    texts = [a["text"] for a in room.alerts(clock())]
    assert any("Bala has stopped for 6 min" == t for t in texts)
    assert any(t.startswith("Bala is 3.0 km from Lead") for t in texts)

    b.sos = True
    assert room.alerts(clock())[0] == {"level": "sos", "member": b.id, "text": "Bala pressed SOS"}

    clock.t += R.SIGNAL_LOST_SECONDS + 60
    room.update_location(lead, 12.9990, 77.5946, 45, clock())
    assert any("Bala: no location for" in a["text"] for a in room.alerts(clock()))


def test_state_never_exposes_tokens():
    store = R.RoomStore()
    room, a = store.create("A")
    assert a.token not in str(room.state(0))
