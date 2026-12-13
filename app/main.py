"""MotoCompass API + static app.

REST:  POST /api/rides                 {name}        -> {code, memberId, token}
       POST /api/rides/{code}/join     {name}        -> {code, memberId, token}
WS:    /ws/{code}?member=…&token=…
       client -> {"type":"loc","lat":…,"lon":…,"speedKmh":…} | {"type":"sos","on":true} | {"type":"leave"}
       server -> {"type":"state","members":[…],"alerts":[…]}   (after every change and every 15 s)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from app.rooms import RoomError, RoomStore

STATIC = Path(__file__).resolve().parent.parent / "static"
SWEEP_SECONDS = 15
MIN_UPDATE_SECONDS = 1.0  # location updates faster than this are ignored
JOIN_LIMIT = 20  # create/join requests per IP…
JOIN_WINDOW = 600  # …per 10 minutes

store = RoomStore()
sockets: dict[str, dict[str, WebSocket]] = defaultdict(dict)  # code -> member id -> socket
_hits: dict[str, deque[float]] = defaultdict(deque)


class NameIn(BaseModel):
    name: str = Field(min_length=1, max_length=24)

    @field_validator("name")
    @classmethod
    def clean(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("Name is required")
        return v


def _limit(request: Request) -> None:
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    q = _hits[ip]
    while q and now - q[0] > JOIN_WINDOW:
        q.popleft()
    if len(q) >= JOIN_LIMIT:
        raise HTTPException(429, "Too many attempts. Please wait a few minutes.")
    q.append(now)


async def broadcast(code: str) -> None:
    room = store.rooms.get(code)
    if room is None:
        return
    message = json.dumps(room.state(store.clock()))
    for member_id, ws in list(sockets.get(code, {}).items()):
        try:
            await ws.send_text(message)
        except Exception:  # noqa: BLE001 - a dead socket is dropped, the others still get the update
            sockets[code].pop(member_id, None)


async def _sweeper() -> None:
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        store.sweep()
        for code in list(sockets):
            if code not in store.rooms:
                sockets.pop(code, None)
                continue
            await broadcast(code)  # keeps "stopped for N min" / "no location" alerts current


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    task = asyncio.create_task(_sweeper())
    yield
    task.cancel()


app = FastAPI(title="MotoCompass", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; "
        "connect-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    # OpenStreetMap tiles require a Referer from browsers (tile usage policy), so send the origin.
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(self), camera=(), microphone=()"
    return response


@app.exception_handler(RoomError)
async def room_error(_request: Request, exc: RoomError) -> JSONResponse:
    return JSONResponse({"detail": exc.detail}, status_code=exc.status)


def _ticket(code: str, member) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return {"code": code, "memberId": member.id, "token": member.token}


@app.post("/api/rides", status_code=201)
def create_ride(body: NameIn, request: Request) -> dict[str, str]:
    _limit(request)
    room, member = store.create(body.name)
    return _ticket(room.code, member)


@app.post("/api/rides/{code}/join", status_code=201)
def join_ride(code: str, body: NameIn, request: Request) -> dict[str, str]:
    _limit(request)
    room = store.get(code)
    member = room.add(body.name, store.clock())
    return _ticket(room.code, member)


@app.get("/api/health")
def health() -> dict[str, object]:
    return {"ok": True, "rides": len(store.rooms)}


def _num(value: object, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if low <= value <= high else None


@app.websocket("/ws/{code}")
async def ride_socket(ws: WebSocket, code: str, member: str = "", token: str = "") -> None:
    try:
        room = store.get(code)
        me = room.authenticate(member, token)
    except RoomError:
        # Accept first so the browser sees the close code and can go back to the start screen.
        await ws.accept()
        await ws.close(code=4403)
        return
    await ws.accept()
    code = room.code
    old = sockets[code].get(me.id)
    if old is not None:  # same rider on a second tab: the newest connection wins
        with contextlib.suppress(Exception):
            await old.close(code=4409)
    sockets[code][me.id] = ws
    me.online = True
    await broadcast(code)
    last_loc = 0.0
    try:
        while True:
            try:
                msg = json.loads(await ws.receive_text())
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            if kind == "loc":
                now = store.clock()
                lat, lon = _num(msg.get("lat"), -90, 90), _num(msg.get("lon"), -180, 180)
                if lat is None or lon is None or now - last_loc < MIN_UPDATE_SECONDS:
                    continue
                last_loc = now
                room.update_location(me, lat, lon, _num(msg.get("speedKmh"), 0, 400), now)
            elif kind == "sos":
                me.sos = bool(msg.get("on"))
                room.touch(store.clock())
            elif kind == "leave":
                room.remove(me.id)
                sockets[code].pop(me.id, None)
                await broadcast(code)
                await ws.close()
                return
            else:
                continue
            await broadcast(code)
    except WebSocketDisconnect:
        pass
    finally:
        if sockets.get(code, {}).get(me.id) is ws:
            sockets[code].pop(me.id, None)
            if me.id in room.members:
                me.online = False
            await broadcast(code)


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
