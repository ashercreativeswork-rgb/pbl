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

  window.AquaMaps = { when, createMap, depotMarker, tankerIcon, destIcon, priorityColor, level, gauge, drawRoute,
    fit, navUrl, locationPicker, gpsSharer, getJSON, esc, available: hasLeaflet };
})();
