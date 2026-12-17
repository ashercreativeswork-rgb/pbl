/* AquaPriority shared map helpers (Leaflet + OpenStreetMap).
 *
 * window.AQUA_MAP comes from the server: {tileUrl, attribution, center, depot}.
 * Exposes window.AquaMaps with small building blocks used by the portals.
 */
(function () {
  "use strict";
  const CFG = window.AQUA_MAP || {};
  const hasLeaflet = typeof window.L !== "undefined";

  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function createMap(el, opts) {
    if (!hasLeaflet || !el) return null;
    const map = L.map(el, Object.assign({ zoomControl: true, scrollWheelZoom: false },
      opts || {})).setView(CFG.center || [12.87, 74.843], (opts && opts.zoom) || 13);
    L.tileLayer(CFG.tileUrl, { maxZoom: 19, attribution: CFG.attribution }).addTo(map);
    // Enable wheel zoom only after the user clicks the map (page scroll stays usable).
    map.once("focus", () => map.scrollWheelZoom.enable());
    // Containers that start hidden need a size recalculation once visible.
    setTimeout(() => map.invalidateSize(), 200);
    return map;
  }

  function depotMarker(map) {
    if (!map || !CFG.depot) return null;
    return L.marker([CFG.depot.lat, CFG.depot.lng], {
      icon: L.divIcon({ className: "", html: '<div class="depot-icon" style="width:26px;height:22px">D</div>',
        iconSize: [26, 22], iconAnchor: [13, 11] }),
      title: CFG.depot.name,
    }).bindPopup("<strong>" + esc(CFG.depot.name) + "</strong><br>Tanker depot").addTo(map);
  }

  function tankerIcon(label, live) {
    return L.divIcon({ className: "",
      html: '<div class="tanker-icon' + (live ? " live" : "") + '" style="width:30px;height:30px">' +
        esc(label) + "</div>", iconSize: [30, 30], iconAnchor: [15, 15] });
  }

  function destIcon() {
    return L.divIcon({ className: "", html: '<div class="dest-icon" style="width:22px;height:22px"></div>',
      iconSize: [22, 22], iconAnchor: [11, 22] });
  }

  function priorityColor(score) {
    const l = level(score);
    return ["#8a9ca9", "#2c7a52", "#e0a100", "#d9661f", "#c2362d"][l];
  }

  /* Priority band 0-4 shared by map markers and the tank gauge. */
  function level(score) {
    if (score == null) return 0;
    if (score >= 15) return 4;
    if (score >= 10) return 3;
    if (score >= 6) return 2;
    return 1;
  }

  /* Tank gauge: priority score drawn as a water level (full at 20). */
  function gauge(score) {
    if (score == null) return '<span class="muted">—</span>';
    const fill = Math.max(6, Math.min(100, Math.round(score / 20 * 100)));
    return '<span class="score"><span class="gauge lvl-' + level(score) + '" style="--fill:' + fill +
      '%" aria-hidden="true"></span>' + esc(score) + '</span>';
  }

  function drawRoute(map, coords, opts) {
    if (!map || !coords || coords.length < 2) return null;
    const estimate = opts && opts.estimate;
    return L.polyline(coords, Object.assign({
      color: "#0a6e7a", weight: 5, opacity: 0.85,
      dashArray: estimate ? "8 8" : null,
    }, opts || {})).addTo(map);
  }

  function fit(map, layersOrPoints, maxZoom) {
    if (!map) return;
    const pts = [];
    (layersOrPoints || []).forEach((x) => {
      if (!x) return;
      if (Array.isArray(x) && typeof x[0] === "number") pts.push(x);
      else if (x.getBounds) { const b = x.getBounds(); if (b.isValid()) { pts.push(b.getNorthWest()); pts.push(b.getSouthEast()); } }
      else if (x.getLatLng) pts.push(x.getLatLng());
    });
    if (pts.length === 1) map.setView(pts[0], maxZoom || 15);
    else if (pts.length) map.fitBounds(L.latLngBounds(pts), { padding: [30, 30], maxZoom: maxZoom || 16 });
  }

  function navUrl(lat, lng) {
    // Opens turn-by-turn navigation in the driver's phone (Google Maps app or web).
    return "https://www.google.com/maps/dir/?api=1&destination=" + lat + "," + lng + "&travelmode=driving";
  }

  async function getJSON(url, options) {
    const res = await fetch(url, Object.assign({ credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" } }, options || {}));
    let body = {};
    try { body = await res.json(); } catch (e) { /* non-JSON */ }
    if (!res.ok) { const err = new Error(body.error || ("Request failed (" + res.status + ")")); err.body = body; throw err; }
    return body;
  }

  /* Location picker: click/drag a pin, search an address, or use GPS.
   * onChange({lat, lng, address}) fires whenever the pin moves. */
  function locationPicker(opts) {
    const map = createMap(opts.mapEl, { scrollWheelZoom: false });
    if (!map) return null;
    depotMarker(map);
    let marker = null;
    let current = null;

    async function setPoint(lat, lng, address, pan) {
      current = { lat: +lat.toFixed(6), lng: +lng.toFixed(6), address: address || null };
      if (!marker) {
        marker = L.marker([lat, lng], { draggable: true, icon: destIcon() }).addTo(map);
        marker.on("dragend", () => { const p = marker.getLatLng(); setPoint(p.lat, p.lng, null, false); });
      } else marker.setLatLng([lat, lng]);
      if (pan) map.setView([lat, lng], 16);
      if (!address) {
        try {
          const r = await getJSON("/api/geo/reverse?lat=" + current.lat + "&lng=" + current.lng);
          if (r.address && current && current.lat === +lat.toFixed(6)) current.address = r.address;
        } catch (e) { /* address is optional */ }
      }
      opts.onChange && opts.onChange(current);
    }

    map.on("click", (e) => setPoint(e.latlng.lat, e.latlng.lng, null, false));

    if (opts.searchBtn && opts.searchInput) {
      const run = async () => {
        const q = opts.searchInput.value.trim();
        if (q.length < 3) return;
        opts.resultsEl.innerHTML = "<li>Searching…</li>";
        opts.resultsEl.classList.remove("hidden");
        try {
          const data = await getJSON("/api/geo/search?q=" + encodeURIComponent(q));
          if (!data.results.length) { opts.resultsEl.innerHTML = "<li>No matches. Try a landmark, or tap the map.</li>"; return; }
          opts.resultsEl.innerHTML = data.results.map((r, i) =>
            '<li tabindex="0" data-i="' + i + '">' + esc(r.label) + "</li>").join("");
          opts.resultsEl.querySelectorAll("li[data-i]").forEach((li) => {
            const pick = () => { const r = data.results[+li.dataset.i]; opts.resultsEl.classList.add("hidden"); setPoint(r.lat, r.lng, r.label, true); };
            li.addEventListener("click", pick);
            li.addEventListener("keydown", (e) => { if (e.key === "Enter") pick(); });
          });
        } catch (e) { opts.resultsEl.innerHTML = "<li>" + esc(e.message) + "</li>"; }
      };
      opts.searchBtn.addEventListener("click", run);
      opts.searchInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); run(); } });
    }

    if (opts.gpsBtn) {
      opts.gpsBtn.addEventListener("click", () => {
        if (!navigator.geolocation) { alert("Location is not available on this device."); return; }
        opts.gpsBtn.disabled = true;
        navigator.geolocation.getCurrentPosition(
          (p) => { opts.gpsBtn.disabled = false; setPoint(p.coords.latitude, p.coords.longitude, null, true); },
          (err) => { opts.gpsBtn.disabled = false; alert("Couldn't get your location: " + err.message); },
          { enableHighAccuracy: true, timeout: 15000 });
      });
    }

    return {
      map,
      get value() { return current; },
      clear() { if (marker) { map.removeLayer(marker); marker = null; } current = null; opts.onChange && opts.onChange(null); },
      centreOn(lat, lng) { if (lat != null) map.setView([lat, lng], 15); },
    };
  }

  /* Shares the device GPS for one delivery every ~15 s while active. */
  function gpsSharer(deliveryId, onUpdate, onError) {
    let watchId = null;
    let lastSent = 0;
    function start() {
      if (!navigator.geolocation) { onError && onError(new Error("GPS not available on this device")); return false; }
      watchId = navigator.geolocation.watchPosition(async (p) => {
        const now = Date.now();
        if (now - lastSent < 15000) return;
        lastSent = now;
        try {
          const r = await getJSON("/api/deliveries/" + deliveryId + "/location", { method: "POST",
            body: JSON.stringify({ lat: p.coords.latitude, lng: p.coords.longitude }) });
          onUpdate && onUpdate({ lat: p.coords.latitude, lng: p.coords.longitude }, r);
        } catch (e) { onError && onError(e); }
      }, (err) => onError && onError(err), { enableHighAccuracy: true, maximumAge: 10000, timeout: 20000 });
      return true;
    }
    function stop() { if (watchId != null) navigator.geolocation.clearWatch(watchId); watchId = null; }
    return { start, stop, get active() { return watchId != null; } };
  }

  /* Stored times are UTC "YYYY-MM-DD HH:MM:SS"; show local, short. */
  function when(value) {
    if (!value) return "—";
    const d = new Date(String(value).replace(" ", "T") + "Z");
    if (Number.isNaN(d.getTime())) return esc(value);
    const today = new Date().toDateString() === d.toDateString();
    const time = d.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
    return (today ? "Today" : d.toLocaleDateString("en-IN", { day: "numeric", month: "short" })) + ", " + time;
  }

  /* Heatmap layer (no plug-in): each point is stamped as a soft blurred
     disc into a canvas's alpha channel; overlapping discs add up; then
     every pixel's alpha is coloured through a teal -> yellow -> red ramp
     (the same technique as simpleheat / Leaflet.heat). */
  function heatLayer(points, options) {
    const opts = Object.assign({ radiusM: 350, minRadiusPx: 14, maxRadiusPx: 70, blur: 0.85, opacity: 0.8 }, options || {});
    const STOPS = [[0.0, [10, 110, 122, 0]], [0.25, [10, 110, 122, 1]], [0.55, [245, 180, 0, 1]],
      [0.8, [217, 102, 31, 1]], [1.0, [194, 54, 45, 1]]];
    const ramp = new Uint8ClampedArray(256 * 4);
    for (let i = 0; i < 256; i++) {
      const t = i / 255;
      let k = 0;
      while (k < STOPS.length - 2 && t > STOPS[k + 1][0]) k++;
      const [t0, c0] = STOPS[k], [t1, c1] = STOPS[k + 1];
      const f = Math.min(1, Math.max(0, (t - t0) / (t1 - t0)));
      for (let ch = 0; ch < 3; ch++) ramp[i * 4 + ch] = c0[ch] + (c1[ch] - c0[ch]) * f;
    }
    const Layer = L.Layer.extend({
      onAdd(map) {
        this._map = map;
        this._canvas = L.DomUtil.create("canvas", "aqua-heat leaflet-zoom-hide");
        this._canvas.style.pointerEvents = "none";
        this._canvas.style.opacity = opts.opacity;
        map.getPanes().overlayPane.appendChild(this._canvas);
        map.on("moveend zoomend resize", this._draw, this);
        this._draw();
      },
      onRemove(map) {
        L.DomUtil.remove(this._canvas);
        map.off("moveend zoomend resize", this._draw, this);
      },
      setPoints(p) { points = p || []; if (this._map) this._draw(); return this; },
      _draw() {
        const map = this._map, canvas = this._canvas, size = map.getSize();
        L.DomUtil.setPosition(canvas, map.containerPointToLayerPoint([0, 0]));
        canvas.width = size.x; canvas.height = size.y;
        const ctx = canvas.getContext("2d");
        ctx.clearRect(0, 0, size.x, size.y);
        if (!points.length) return;
        // Radius follows the ground distance, within readable pixel limits.
        const c = map.getCenter();
        const east = map.latLngToContainerPoint([c.lat, c.lng + opts.radiusM / (111320 * Math.cos(c.lat * Math.PI / 180))]);
        const px = map.latLngToContainerPoint(c);
        const r = Math.max(opts.minRadiusPx, Math.min(opts.maxRadiusPx, Math.abs(east.x - px.x)));
        const stamp = document.createElement("canvas");
        stamp.width = stamp.height = r * 2;
        const sctx = stamp.getContext("2d");
        const g = sctx.createRadialGradient(r, r, r * (1 - opts.blur), r, r, r);
        g.addColorStop(0, "rgba(0,0,0,1)"); g.addColorStop(1, "rgba(0,0,0,0)");
        sctx.fillStyle = g; sctx.fillRect(0, 0, r * 2, r * 2);
        points.forEach(([lat, lng, w]) => {
          const p = map.latLngToContainerPoint([lat, lng]);
          if (p.x < -r || p.y < -r || p.x > size.x + r || p.y > size.y + r) return;
          ctx.globalAlpha = Math.min(1, Math.max(0.08, w == null ? 0.5 : w));
          ctx.drawImage(stamp, p.x - r, p.y - r);
        });
        const img = ctx.getImageData(0, 0, size.x, size.y), px4 = img.data;
        for (let i = 3; i < px4.length; i += 4) {
          const a = px4[i];
          if (!a) continue;
          const j = a * 4;
          px4[i - 3] = ramp[j]; px4[i - 2] = ramp[j + 1]; px4[i - 1] = ramp[j + 2];
          px4[i] = Math.min(255, 40 + a);
        }
        ctx.putImageData(img, 0, 0);
      },
    });
    return new Layer();
  }

  window.AquaMaps = { heatLayer, when, createMap, depotMarker, tankerIcon, destIcon, priorityColor, level, gauge, drawRoute,
    fit, navUrl, locationPicker, gpsSharer, getJSON, esc, available: hasLeaflet };
})();
