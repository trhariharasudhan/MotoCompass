"""Ride rooms, kept in memory only.

A room is a private group: you get in with its 6-letter code. Each rider's LAST position is kept,
nothing older, and only while the room is in use; an idle room is deleted after ROOM_IDLE_SECONDS.
Nothing is written to disk.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field

from app.geo import distance_m

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
CODE_LENGTH = 6
MAX_ROOMS = 500
MAX_MEMBERS = 20
ROOM_IDLE_SECONDS = 12 * 3600

# Safety thresholds (per room defaults).
STOP_RADIUS_M = 40  # moved less than this…
STOP_SECONDS = 5 * 60  # …for this long = "stopped"
BEHIND_M = 2_000  # this far from the leader = "fell behind"
SIGNAL_LOST_SECONDS = 3 * 60  # no update for this long = "lost signal"

COLORS = ["#6244c5", "#e11d48", "#0891b2", "#16a34a", "#d97706", "#7c3aed", "#db2777", "#2563eb", "#65a30d", "#ea580c"]


class RoomError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass
class Member:
    id: str
    name: str
    color: str
    token: str
    leader: bool = False
    lat: float | None = None
    lon: float | None = None
    speed_kmh: float | None = None
    updated: float | None = None
    # Where the rider was when they last moved more than STOP_RADIUS_M, and when.
    anchor_lat: float | None = None
    anchor_lon: float | None = None
    anchor_since: float | None = None
    sos: bool = False
    online: bool = False

    def public(self, now: float) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "color": self.color,
            "leader": self.leader,
            "lat": self.lat,
            "lon": self.lon,
            "speedKmh": self.speed_kmh,
            "secondsAgo": None if self.updated is None else round(now - self.updated),
            "sos": self.sos,
            "online": self.online,
        }


@dataclass
class Room:
    code: str
    created: float
    last_activity: float
    members: dict[str, Member] = field(default_factory=dict)

    def touch(self, now: float) -> None:
        self.last_activity = now

    def add(self, name: str, now: float) -> Member:
        if len(self.members) >= MAX_MEMBERS:
            raise RoomError(409, f"This ride already has {MAX_MEMBERS} riders.")
        member = Member(
            id=secrets.token_hex(4),
            name=name,
            color=COLORS[len(self.members) % len(COLORS)],
            token=secrets.token_urlsafe(16),
            leader=not self.members,
        )
        self.members[member.id] = member
        self.touch(now)
        return member

    def authenticate(self, member_id: str, token: str) -> Member:
        m = self.members.get(member_id)
        if m is None or not secrets.compare_digest(m.token, token):
            raise RoomError(403, "Not a member of this ride.")
        return m

    def update_location(self, m: Member, lat: float, lon: float, speed_kmh: float | None, now: float) -> None:
        m.lat, m.lon, m.updated = lat, lon, now
        m.speed_kmh = None if speed_kmh is None else round(max(0.0, min(speed_kmh, 400.0)), 1)
        if m.anchor_lat is None or distance_m(m.anchor_lat, m.anchor_lon or 0, lat, lon) > STOP_RADIUS_M:
            m.anchor_lat, m.anchor_lon, m.anchor_since = lat, lon, now
        self.touch(now)

    def remove(self, member_id: str) -> None:
        m = self.members.pop(member_id, None)
        if m and m.leader and self.members:
            next(iter(self.members.values())).leader = True  # the next rider leads

    def leader(self) -> Member | None:
        return next((m for m in self.members.values() if m.leader), None)

    def alerts(self, now: float) -> list[dict[str, object]]:
        """Safety alerts for the whole group, worst first."""
        out: list[dict[str, object]] = []
        lead = self.leader()
        for m in self.members.values():
            if m.sos:
                out.append({"level": "sos", "member": m.id, "text": f"{m.name} pressed SOS"})
            if m.updated is None:
                continue
            if m.online and now - m.updated > SIGNAL_LOST_SECONDS:
                mins = int((now - m.updated) // 60)
                out.append({"level": "warn", "member": m.id, "text": f"{m.name}: no location for {mins} min"})
                continue
            if m.anchor_since is not None and now - m.anchor_since > STOP_SECONDS and not m.sos:
                mins = int((now - m.anchor_since) // 60)
                out.append({"level": "info", "member": m.id, "text": f"{m.name} has stopped for {mins} min"})
            if lead and lead is not m and lead.lat is not None and m.lat is not None:
                gap = distance_m(lead.lat, lead.lon or 0, m.lat, m.lon or 0)
                if gap > BEHIND_M:
                    out.append({"level": "warn", "member": m.id, "text": f"{m.name} is {gap / 1000:.1f} km from {lead.name}"})
        order = {"sos": 0, "warn": 1, "info": 2}
        return sorted(out, key=lambda a: order[str(a["level"])])

    def state(self, now: float) -> dict[str, object]:
        return {
            "type": "state",
            "code": self.code,
            "members": [m.public(now) for m in self.members.values()],
            "alerts": self.alerts(now),
        }


class RoomStore:
    def __init__(self, clock=time.time) -> None:
        self.rooms: dict[str, Room] = {}
        self.clock = clock

    def _new_code(self) -> str:
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            if code not in self.rooms:
                return code

    def sweep(self) -> int:
        """Delete idle rooms. Returns how many were removed."""
        now = self.clock()
        dead = [c for c, r in self.rooms.items() if now - r.last_activity > ROOM_IDLE_SECONDS]
        for c in dead:
            del self.rooms[c]
        return len(dead)

    def create(self, name: str) -> tuple[Room, Member]:
        self.sweep()
        if len(self.rooms) >= MAX_ROOMS:
            raise RoomError(503, "Too many rides right now. Please try again later.")
        now = self.clock()
        room = Room(code=self._new_code(), created=now, last_activity=now)
        self.rooms[room.code] = room
        return room, room.add(name, now)

    def get(self, code: str) -> Room:
        room = self.rooms.get(code.upper())
        if room is None:
            raise RoomError(404, "No ride with that code.")
        return room
