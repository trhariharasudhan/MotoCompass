# MotoCompass

Live location sharing for **private group bike rides**. Start a ride, share the 6-letter code with your
group, and everyone sees everyone on one map — with alerts when someone stops, falls behind or presses SOS.

<img src="docs/ride.webp" alt="Ride screen with an SOS alert and a 'fell behind' alert" width="320">

(The map tiles come from OpenStreetMap; the screenshot was taken offline, so the map is blank.)

## Features

* **Ride rooms** — no accounts. Start a ride, share the code or link (`/?ride=CODE`), friends join with a name.
* **Live map** — every rider's position, speed and "last seen", updated every ~2 seconds. Tap a rider to jump to them.
* **Safety alerts** for the whole group:
  * **SOS** button (asks for confirmation; phones vibrate for the others),
  * a rider has **stopped** for 5+ minutes,
  * a rider is **2+ km behind** the ride leader (the person who started the ride),
  * a rider's phone has sent **no location** for 3+ minutes.
* Rejoins automatically after a reload or lost connection; keeps the screen awake while riding (where supported).

## Privacy

* Only people with the code can join a ride. Each rider gets a private token; the code alone can't impersonate anyone.
* Only each rider's **latest** position is kept, **in memory** — nothing is written to disk, no history, no tracking.
* A ride is deleted after 12 hours without activity. *Leave* removes you immediately.

## Run it

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # Windows: .venv\Scripts\pip
.venv/bin/uvicorn app.main:app --reload
# open http://localhost:8000
```

Location sharing needs **HTTPS** on phones (browsers only allow GPS on secure pages), so for a real ride
deploy it — `Dockerfile` and `fly.toml` are included (`fly launch --copy-config`, then `fly deploy`).
Run one instance: rides live in the server's memory.

## How it works

* **Backend** — FastAPI. `POST /api/rides` and `POST /api/rides/{code}/join` give you a ticket; the ride runs over
  one WebSocket per rider (`/ws/{code}`). The server broadcasts the group state after every change and every 15 s.
* **Frontend** — plain JavaScript + Leaflet (bundled, no CDN), strict Content-Security-Policy.
* **Safety rules** — `app/rooms.py` (`Room.alerts`), thresholds at the top of the file.

## Tests

```bash
pytest -q    # 16 tests: rooms, alerts, tokens, WebSocket flow, validation, rate limits, headers
ruff check app tests
```

Also checked in two Chrome windows with simulated GPS: join by link, live positions, the
"3.0 km behind" alert, SOS reaching the other rider, and rejoin after reload.

## Limits (v0.1)

* One server instance (no Redis yet), so it suits small groups and a single region.
* Background tracking on phones depends on the browser — keep the page open while riding. A native app would fix this.

MIT licensed. Made by [Hari Hara Sudhan](https://trhariharasudhanportfolio.vercel.app/).
