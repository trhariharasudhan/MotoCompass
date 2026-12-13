/* MotoCompass client: start / join a ride, share GPS over a WebSocket, draw everyone on the map. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const TICKET_KEY = "motocompass.ticket";
  let ticket = null;
  let ws = null;
  let map = null;
  const markers = new Map();
  let follow = true;
  let fitted = false;
  let watchId = null;
  let lastSent = 0;
  let myPos = null;
  let retry = 0;
  let seenSos = new Set();
  let wakeLock = null;

  // ---------------- start screen
  function saveTicket(t) {
    ticket = t;
    try {
      localStorage.setItem(TICKET_KEY, JSON.stringify(t));
    } catch (_e) {
      /* private mode: works for this tab only */
    }
  }
  function loadTicket() {
    try {
      return JSON.parse(localStorage.getItem(TICKET_KEY) || "null");
    } catch (_e) {
      return null;
    }
  }
  function clearTicket() {
    ticket = null;
    try {
      localStorage.removeItem(TICKET_KEY);
    } catch (_e) {
      /* ignore */
    }
  }

  async function post(url, body) {
    const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Please check the details and try again.");
    return data;
  }

  $("createForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      saveTicket(await post("/api/rides", { name: $("createName").value }));
      startRide();
    } catch (err) {
      $("startError").textContent = err.message;
    }
  });
  $("joinForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const code = $("joinCode").value.trim().toUpperCase();
    try {
      saveTicket(await post(`/api/rides/${encodeURIComponent(code)}/join`, { name: $("joinName").value }));
      startRide();
    } catch (err) {
      $("startError").textContent = err.message;
    }
  });

  // ---------------- ride screen
  function startRide() {
    $("start").hidden = true;
    $("ride").hidden = false;
    $("shareBtn").textContent = ticket.code;
    history.replaceState(null, "", `/?ride=${ticket.code}`);
    if (!map) {
      map = L.map("map", { zoomControl: false }).setView([12.97, 77.59], 12); // Bengaluru until GPS arrives
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap contributors",
      }).addTo(map);
      map.on("dragstart", () => setFollow(false));
    }
    connect();
    startGps();
    keepAwake();
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const q = new URLSearchParams({ member: ticket.memberId, token: ticket.token });
    ws = new WebSocket(`${proto}://${location.host}/ws/${ticket.code}?${q}`);
    ws.onopen = () => {
      retry = 0;
      if (myPos) sendLoc(myPos, true);
    };
    ws.onmessage = (e) => {
      const msg = JSON.parse(e.data);
      if (msg.type === "state") draw(msg);
    };
    ws.onclose = (e) => {
      if (!ticket) return;
      if (e.code === 4403) {
        // The ride ended (server restarted or idle for 12 h): back to the start screen.
        clearTicket();
        location.href = "/";
        return;
      }
      if (e.code === 4409) {
        setStatus("This ride is open in another tab.");
        return;
      }
      setStatus("Connection lost — reconnecting…");
      setTimeout(connect, Math.min(15000, 1000 * 2 ** retry++));
    };
  }

  function send(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
  }
  function sendLoc(pos, force) {
    const now = Date.now();
    if (!force && now - lastSent < 2000) return; // every 2 s is plenty and saves battery
    lastSent = now;
    const c = pos.coords;
    send({ type: "loc", lat: c.latitude, lon: c.longitude, speedKmh: c.speed == null ? null : c.speed * 3.6 });
  }

  function startGps() {
    if (!("geolocation" in navigator)) {
      setStatus("This browser can't share location.");
      return;
    }
    watchId = navigator.geolocation.watchPosition(
      (pos) => {
        myPos = pos;
        setStatus(`Sharing your location · ±${Math.round(pos.coords.accuracy)} m`);
        sendLoc(pos, false);
      },
      (err) => setStatus(err.code === 1 ? "Location permission denied — allow it in the browser to share your position." : "Waiting for GPS…"),
      { enableHighAccuracy: true, maximumAge: 5000, timeout: 20000 },
    );
  }

  async function keepAwake() {
    try {
      if ("wakeLock" in navigator) wakeLock = await navigator.wakeLock.request("screen");
    } catch (_e) {
      /* not supported or denied: fine */
    }
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && ticket && !wakeLock) keepAwake();
  });

  function setStatus(text) {
    $("status").textContent = text;
  }
  function setFollow(on) {
    follow = on;
    $("followBtn").classList.toggle("on", on);
    $("followBtn").setAttribute("aria-pressed", String(on));
  }

  function ago(s) {
    if (s == null) return "no location yet";
    if (s < 60) return "live";
    return `${Math.round(s / 60)} min ago`;
  }

  function draw(state) {
    const seen = new Set();
    const pts = [];
    $("riders").textContent = "";
    for (const m of state.members) {
      seen.add(m.id);
      const li = document.createElement("li");
      if (!m.online) li.classList.add("off");
      const dot = document.createElement("span");
      dot.className = "dot";
      dot.style.background = m.color;
      li.appendChild(dot);
      const speed = m.speedKmh != null && m.secondsAgo != null && m.secondsAgo < 60 ? ` · ${Math.round(m.speedKmh)} km/h` : "";
      li.appendChild(document.createTextNode(`${m.name}${m.leader ? " ★" : ""}${m.id === ticket.memberId ? " (you)" : ""} · ${ago(m.secondsAgo)}${speed}`));
      li.addEventListener("click", () => {
        if (m.lat != null) {
          setFollow(false);
          map.setView([m.lat, m.lon], 15);
        }
      });
      $("riders").appendChild(li);

      if (m.lat == null) continue;
      pts.push([m.lat, m.lon]);
      let mk = markers.get(m.id);
      if (!mk) {
        mk = L.circleMarker([m.lat, m.lon], { radius: 9, weight: 3, color: "#fff", fillOpacity: 1 }).addTo(map);
        mk.bindTooltip("", { permanent: true, direction: "right", className: "rider-label", offset: [8, 0] });
        markers.set(m.id, mk);
      }
      mk.setLatLng([m.lat, m.lon]);
      mk.setStyle({ fillColor: m.sos ? "#e11d48" : m.color, radius: m.sos ? 13 : 9 });
      mk.setTooltipContent(m.name);
    }
    for (const [id, mk] of markers) {
      if (!seen.has(id)) {
        mk.remove();
        markers.delete(id);
      }
    }
    if (pts.length && !fitted) {
      fitted = true;
      map.fitBounds(pts, { padding: [60, 60], maxZoom: 15 });
    } else if (follow && myPos) {
      map.panTo([myPos.coords.latitude, myPos.coords.longitude]);
    }

    $("alerts").textContent = "";
    const sosNow = new Set();
    for (const a of state.alerts.slice(0, 4)) {
      const div = document.createElement("div");
      div.className = `alert ${a.level}`;
      div.textContent = a.text;
      $("alerts").appendChild(div);
      if (a.level === "sos") sosNow.add(a.member);
    }
    // Buzz once when someone NEW presses SOS (not on every update).
    for (const id of sosNow) if (!seenSos.has(id) && id !== ticket.memberId && navigator.vibrate) navigator.vibrate([400, 200, 400]);
    seenSos = sosNow;
    const me = state.members.find((m) => m.id === ticket.memberId);
    $("sosBtn").setAttribute("aria-pressed", String(Boolean(me && me.sos)));
    $("sosBtn").textContent = me && me.sos ? "Cancel SOS" : "SOS";
  }

  $("sosBtn").addEventListener("click", () => {
    const on = $("sosBtn").getAttribute("aria-pressed") !== "true";
    if (on && !confirm("Send an SOS alert to everyone in this ride?")) return;
    send({ type: "sos", on });
  });
  $("followBtn").addEventListener("click", () => setFollow(!follow));
  $("leaveBtn").addEventListener("click", () => {
    if (!confirm("Leave this ride? Your location will stop being shared.")) return;
    send({ type: "leave" });
    if (watchId != null) navigator.geolocation.clearWatch(watchId);
    clearTicket();
    location.href = "/";
  });
  $("shareBtn").addEventListener("click", async () => {
    const url = `${location.origin}/?ride=${ticket.code}`;
    const text = `Join my ride on MotoCompass — code ${ticket.code}`;
    try {
      if (navigator.share) await navigator.share({ title: "MotoCompass", text, url });
      else {
        await navigator.clipboard.writeText(`${text}: ${url}`);
        setStatus("Ride link copied.");
      }
    } catch (_e) {
      /* user cancelled */
    }
  });

  // ---------------- boot: rejoin the ride you were in, or prefill a shared code
  const params = new URLSearchParams(location.search);
  const shared = (params.get("ride") || "").toUpperCase();
  const saved = loadTicket();
  if (saved && (!shared || shared === saved.code)) {
    ticket = saved;
    startRide();
  } else if (shared) {
    $("joinCode").value = shared;
    $("joinName").focus();
  }
})();
