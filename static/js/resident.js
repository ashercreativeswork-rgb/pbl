/**
 * Resident Portal client-side controller (owned by Mayur / W3).
 * Consumes API.md §Resident portal endpoints:
 *   - GET  /api/requests/mine
 *   - POST /api/requests
 *   - GET  /api/requests/<id>
 */
(() => {
  "use strict";

  const VALID_VULNERABILITIES = new Set([
    "none",
    "elderly",
    "children",
    "medical",
    "institution",
  ]);

  const TRACKER_STEPS = [
    { key: "requested", label: "Received" },
    { key: "prioritized", label: "In the queue" },
    { key: "allocated", label: "Tanker assigned" },
    { key: "en_route", label: "On the way" },
    { key: "fulfilled", label: "Delivered" },
  ];

  const STATUS_LABELS = {
    requested: "Received",
    prioritized: "In the queue",
    allocated: "Tanker assigned",
    partial: "Partly covered",
    dispatched: "Tanker left",
    en_route: "On the way",
    fulfilled: "Delivered",
    cancelled: "Withdrawn",
  };
  const CLOSED = ["fulfilled", "cancelled"];

  let allRequests = [];
  let currentFilter = "all";
  let selectedRequestId = null;

  // ---------- DOM helpers ----------
  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatNumber(n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    return Number(n).toLocaleString("en-IN");
  }

  function statusPillClass(status) {
    return `status-${status || "requested"}`;
  }

  function statusLabel(status) {
    return STATUS_LABELS[status] || status || "Unknown";
  }

  function setVisibleSection(prefix, activeKey) {
    const keys = ["loading", "error", "empty", "list", "content", "table-wrap"];
    for (const key of keys) {
      const el = $(`${prefix}-${key}`);
      if (!el) continue;
      el.classList.toggle("hidden", key !== activeKey);
    }
  }

  function showFormAlert(message, type = "info") {
    const box = $("form-alert");
    if (!box) return;
    box.className = `alert alert-${type}`;
    box.textContent = message;
  }

  function clearFormAlert() {
    const box = $("form-alert");
    if (!box) return;
    box.className = "alert hidden";
    box.textContent = "";
  }

  // ---------- Accessible inline validation ----------
  const touchedFields = new WeakSet();

  function linkErrorDescribedBy(input, show) {
    const errorId = input.dataset.error;
    if (!errorId) return;
    const existing = (input.getAttribute("aria-describedby") || "")
      .split(/\s+/)
      .filter((id) => id && id !== errorId);
    if (show) existing.push(errorId);
    if (existing.length) input.setAttribute("aria-describedby", existing.join(" "));
    else input.removeAttribute("aria-describedby");
  }

  function setFieldError(fieldName, message) {
    const input = $(fieldName);
    const errEl = $(`err-${fieldName}`);
    if (!input || !errEl) return;

    if (message) {
      input.classList.add("invalid");
      input.setAttribute("aria-invalid", "true");
      linkErrorDescribedBy(input, true);
      errEl.textContent = message;
    } else {
      input.classList.remove("invalid");
      input.setAttribute("aria-invalid", "false");
      linkErrorDescribedBy(input, false);
      errEl.textContent = "";
    }
  }

  function validateFieldValue(name, rawValue) {
    const str = String(rawValue ?? "").trim();

    if (name === "locality") {
      if (!str && !(picker && picker.value)) {
        return "Mark your location on the map, or choose your locality.";
      }
      return "";
    }

    if (name === "vulnerability") {
      if (!VALID_VULNERABILITIES.has(str)) {
        return "Please choose a valid vulnerability category.";
      }
      return "";
    }

    const intLimits = {
      household_size: [1, 500, "Household size"],
      required_volume_l: [100, 50000, "Required volume (L)"],
      days_without_supply: [0, 365, "Days without supply"],
      storage_remaining_l: [0, 100000, "Storage remaining (L)"],
    };

    const spec = intLimits[name];
    if (!spec) return "";
    const [minVal, maxVal, label] = spec;

    if (!str) return `${label} is required.`;
    if (!/^-?\d+$/.test(str)) return `${label} must be a whole number.`;
    const num = Number.parseInt(str, 10);
    if (num < minVal || num > maxVal) {
      return `${label} must be between ${minVal.toLocaleString()} and ${maxVal.toLocaleString()}.`;
    }
    return "";
  }

  function initFormValidation() {
    const form = $("shortage-form");
    if (!form) return;

    const controls = form.querySelectorAll("input, select");
    controls.forEach((control) => {
      control.setAttribute("aria-invalid", "false");

      control.addEventListener("blur", () => {
        touchedFields.add(control);
        const msg = validateFieldValue(control.name, control.value);
        setFieldError(control.name, msg);
      });

      const handleUpdate = () => {
        if (!touchedFields.has(control) && !control.classList.contains("invalid")) {
          return;
        }
        const msg = validateFieldValue(control.name, control.value);
        if (!msg || control.tagName === "SELECT") {
          setFieldError(control.name, msg);
        }
      };

      control.addEventListener("input", handleUpdate);
      control.addEventListener("change", handleUpdate);
    });
  }

  // ---------- 5-step tracker HTML ----------
  function trackerStepState(status) {
    // Returns [currentIndex, allDone]
    switch (status) {
      case "requested":
        return [0, false];
      case "prioritized":
      case "partial":
        return [1, false];
      case "allocated":
        return [2, false];
      case "dispatched":
      case "en_route":
        return [3, false];
      case "fulfilled":
        return [4, true];
      default:
        return [0, false];
    }
  }

  function renderTrackerHtml(status) {
    const [currentIdx, allDone] = trackerStepState(status);
    const items = TRACKER_STEPS.map((step, idx) => {
      let cls = "step";
      let marker = String(idx + 1);
      if (allDone || idx < currentIdx) {
        cls += " done";
        marker = "✓";
      } else if (idx === currentIdx) {
        cls += " current";
      }
      return `
        <div class="${cls}">
          <span class="dot" aria-hidden="true">${marker}</span>
          <div class="label">${escapeHtml(step.label)}</div>
        </div>
      `;
    });
    return `<div class="tracker" aria-label="Request progress">${items.join("")}</div>`;
  }

  function renderStats() {
    const total = allRequests.length;
    const active = allRequests.filter((r) => !CLOSED.includes(r.status));
    const fulfilled = allRequests.filter((r) => r.status === "fulfilled").length;
    const ranks = active
      .map((r) => r.rank)
      .filter((rank) => typeof rank === "number" && rank > 0);
    const bestRank = ranks.length ? `#${Math.min(...ranks)}` : "None";

    $("stat-total").textContent = String(total);
    $("stat-active").textContent = String(active.length);
    $("stat-best-rank").textContent = bestRank;
    $("stat-fulfilled").textContent = String(fulfilled);
  }

  function renderActiveList() {
    const active = allRequests.filter((r) => !CLOSED.includes(r.status));
    const container = $("active-list");
    if (!active.length) {
      container.innerHTML = "";
      setVisibleSection("active", "empty");
      return;
    }

    container.innerHTML = active
      .map((req) => {
        const selectedCls = req.id === selectedRequestId ? " is-selected" : "";
        const rankBadge = req.rank
          ? `<span class="badge badge-blue">#${escapeHtml(req.rank)} in the city queue</span>`
          : "";
        const scoreBadge = req.priority_score != null && window.AquaMaps
          ? `<span title="Urgency score">${AquaMaps.gauge(Number(req.priority_score).toFixed(1))}</span>`
          : "";
        const canWithdraw = ["requested", "prioritized"].includes(req.status);

        return `
          <article class="req-item${selectedCls}" data-request-id="${escapeHtml(req.id)}">
            <div class="req-meta">
              <div class="row" style="gap:var(--space-2);">
                ${scoreBadge}
                <strong>${escapeHtml(req.address || req.locality)}</strong>
                ${rankBadge}
              </div>
              <span class="status-pill ${statusPillClass(req.status)}">${escapeHtml(statusLabel(req.status))}</span>
            </div>

            <div class="muted small mb-3">
              Request #${escapeHtml(req.id)}, ${escapeHtml(req.locality)}. Needs <strong>${formatNumber(req.required_volume_l)} L</strong>
              for ${escapeHtml(req.household_size)} people, ${escapeHtml(req.days_without_supply)} days without water.
            </div>

            ${renderTrackerHtml(req.status)}

            <div class="row" style="justify-content:flex-end;margin-top:var(--space-3);">
              ${canWithdraw ? `<button type="button" class="btn btn-ghost btn-sm withdraw-btn" data-id="${escapeHtml(req.id)}">Withdraw</button>` : ""}
              <button type="button" class="btn btn-secondary btn-sm view-detail-btn" data-id="${escapeHtml(req.id)}">
                Track on map
              </button>
            </div>
          </article>
        `;
      })
      .join("");

    container.querySelectorAll(".view-detail-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = Number.parseInt(btn.dataset.id, 10);
        if (id) loadRequestDetail(id, true);
      });
    });
    container.querySelectorAll(".withdraw-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!window.confirm("Withdraw this request? Use this if you no longer need water.")) return;
        btn.disabled = true;
        try {
          await AquaMaps.getJSON(`/api/requests/${btn.dataset.id}/cancel`, { method: "POST", body: "{}" });
          showFormAlert(`Request #${btn.dataset.id} withdrawn.`, "success");
          await loadMyRequests();
        } catch (e) { showFormAlert(e.message, "error"); btn.disabled = false; }
      });
    });

    setVisibleSection("active", "list");
  }

  function renderHistoryTable() {
    const filtered = allRequests.filter((r) => {
      if (currentFilter === "active") return r.status !== "fulfilled";
      if (currentFilter === "fulfilled") return r.status === "fulfilled";
      return true;
    });

    if (!filtered.length) {
      $("history-tbody").innerHTML = "";
      setVisibleSection("history", "empty");
      return;
    }

    $("history-tbody").innerHTML = filtered
      .map((req) => {
        const rankText = req.rank ? `#${req.rank}` : "—";
        const scoreText =
          req.priority_score !== null && req.priority_score !== undefined
            ? req.priority_score
            : "—";
        return `
          <tr>
            <th scope="row" class="mono">#${escapeHtml(req.id)}</th>
            <td>${escapeHtml(req.locality)}</td>
            <td>${formatNumber(req.required_volume_l)} L</td>
            <td>${escapeHtml(req.days_without_supply)} d</td>
            <td>${escapeHtml(req.vulnerability)}</td>
            <td class="mono">${escapeHtml(scoreText)}</td>
            <td>${escapeHtml(rankText)}</td>
            <td><span class="status-pill ${statusPillClass(req.status)}">${escapeHtml(statusLabel(req.status))}</span></td>
            <td class="muted small">${AquaMaps.when(req.created_at)}</td>
            <td>
              <button type="button" class="btn btn-secondary btn-sm history-detail-btn" data-id="${escapeHtml(req.id)}">
                Details
              </button>
            </td>
          </tr>
        `;
      })
      .join("");

    $("history-tbody").querySelectorAll(".history-detail-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = Number.parseInt(btn.dataset.id, 10);
        if (id) loadRequestDetail(id, true);
      });
    });

    setVisibleSection("history", "table-wrap");
  }

  function renderRequestDetail(payload) {
    const req = payload.request;
    const rank = payload.rank;
    const deliveries = payload.deliveries || [];

    const deliveryHtml = deliveries.length
      ? deliveries
          .map((d) => {
            const partialBadge = d.partial
              ? `<span class="badge badge-yellow">Partial (${formatNumber(d.allocated_volume_l)} / ${formatNumber(d.planned_volume_l)} L)</span>`
              : "";

            const confirmedBlock = d.confirmed_by
              ? `<div class="alert alert-success mt-0" style="margin-top:var(--space-3);margin-bottom:0;">
                   Delivered <strong>${formatNumber(d.actual_volume_l)} L</strong> ·
                   Confirmed by <strong>${escapeHtml(d.confirmed_by)}</strong>
                   ${d.delivered_at ? ` at ${AquaMaps.when(d.delivered_at)}` : ""}
                 </div>
                 <div class="proof-box" id="proof-${escapeHtml(d.id)}"></div>`
              : "";

            return `
              <div class="req-item" style="margin-top:var(--space-3);">
                <div class="req-meta">
                  <div class="row" style="gap:var(--space-2);">
                    <strong>Delivery #${escapeHtml(d.id)}</strong>
                    <span class="badge badge-blue">Tanker ${escapeHtml(d.tanker_reg)} (${formatNumber(d.capacity_l)} L)</span>
                    ${partialBadge}
                  </div>
                  <span class="status-pill ${statusPillClass(d.status)}">${escapeHtml((d.status === "prioritized" ? "Ready to go" : d.status === "cancelled" ? "Cancelled" : statusLabel(d.status)))}</span>
                </div>
                <div class="muted small">
                  Allocated: <strong>${formatNumber(d.allocated_volume_l)} L</strong> ·
                  Planned: ${formatNumber(d.planned_volume_l)} L
                  ${d.driver_name ? ` · Operator: ${escapeHtml(d.driver_name)}` : ""}
                </div>
                ${d.route_distance_km != null ? `<div class="small" style="margin-top:6px;">Route: <strong>${escapeHtml(d.route_distance_km)} km</strong>${d.route_duration_min != null ? ` · about <strong>${Math.round(d.route_duration_min)} min</strong> drive` : ""} <span class="provider-note">(${escapeHtml(d.route_provider || "")})</span></div>` : ""}
                ${confirmedBlock}
              </div>
            `;
          })
          .join("")
      : `<div class="alert alert-info mb-0">
           No tanker yet. You're in the city queue, and your place improves the longer you wait.
         </div>`;

    $("detail-content").innerHTML = `
      <div class="req-meta">
        <div class="row" style="gap:var(--space-2);">
          <strong>Request #${escapeHtml(req.id)} · ${escapeHtml(req.locality)}</strong>
          ${rank ? `<span class="badge badge-blue">Queue place #${escapeHtml(rank)}</span>` : ""}
        </div>
        <span class="status-pill ${statusPillClass(req.status)}">${escapeHtml(statusLabel(req.status))}</span>
      </div>

      <div class="mb-4">${req.status === "cancelled" ? (req.reject_reason
        ? `<div class="alert alert-error mb-0">The water office closed this request: ${escapeHtml(req.reject_reason)}. If this is a mistake, call the water office or send a new request.</div>`
        : '<div class="alert alert-info mb-0">You withdrew this request.</div>') : renderTrackerHtml(req.status)}</div>

      <div class="detail-grid">
        <div class="detail-kv">
          <div class="k">Priority score</div>
          <div class="v">${req.priority_score !== null ? escapeHtml(req.priority_score) : "Pending"}</div>
        </div>
        <div class="detail-kv">
          <div class="k">Queue place</div>
          <div class="v">${rank ? `#${escapeHtml(rank)}` : req.status === "cancelled" ? "Withdrawn" : ["fulfilled", "delivered"].includes(req.status) ? "Delivered" : "—"}</div>
        </div>
        <div class="detail-kv">
          <div class="k">Severity (0–10)</div>
          <div class="v">${escapeHtml(req.severity)}</div>
        </div>
        <div class="detail-kv">
          <div class="k">Water needed</div>
          <div class="v">${formatNumber(req.required_volume_l)} L</div>
        </div>
        <div class="detail-kv">
          <div class="k">Storage left</div>
          <div class="v">${formatNumber(req.storage_remaining_l)} L</div>
        </div>
        <div class="detail-kv">
          <div class="k">Ward population</div>
          <div class="v">${formatNumber(req.population_served)}</div>
        </div>
      </div>

      <h3 style="font-size:15px;margin-bottom:var(--space-2);">Live map</h3>
      <div class="row mb-2" id="track-status" aria-live="polite"></div>
      <div id="track-map" class="map"></div>
      <div class="map-legend"><span><i style="background:#c2362d"></i>Your delivery point</span>
        <span><i style="background:#f5b400;outline:2px solid #0b2538"></i>Tanker, live</span><span><i style="background:#0a6e7a"></i>Planned route</span></div>

      <h3 style="font-size:15px;margin:var(--space-4) 0 var(--space-2);">Assigned deliveries</h3>
      ${deliveryHtml}
    `;

    setVisibleSection("detail", "content");
    startTracking(req.id);
  }

  // ---------- Proof of delivery: what the driver recorded, and your answer ----------
  function renderProof(d) {
    const box = $(`proof-${d.id}`);
    if (!box || d.status !== "fulfilled") return;
    const p = d.proof || {};
    const where = p.on_site
      ? `<span class="badge badge-green">Confirmed at your drop point</span>`
      : p.override_reason
      ? `<span class="badge badge-amber">Confirmed away from your pin: ${escapeHtml(p.override_reason)}</span>`
      : "";
    const photo = p.has_photo
      ? `<a href="/api/deliveries/${d.id}/proof/photo" target="_blank" rel="noopener">
           <img class="pod-preview" src="/api/deliveries/${d.id}/proof/photo" alt="Driver's photo of the handover" loading="lazy"></a>`
      : "";
    let answer;
    if (p.resident_response === "confirmed") {
      answer = `<p class="small mb-0"><strong>You confirmed you received it.</strong> Thank you.</p>`;
    } else if (p.resident_response === "disputed") {
      answer = `<p class="small mb-0"><strong>You reported a problem:</strong> ${escapeHtml(p.resident_note || "")}. The city office has been told.</p>`;
    } else {
      answer = `
        <p class="small" style="margin:var(--space-2) 0;">Did you get ${formatNumber(d.actual_volume_l)} L?</p>
        <div class="row" style="gap:var(--space-2);">
          <button type="button" class="btn btn-primary btn-sm" data-receipt="confirmed" data-id="${d.id}">Yes, I received it</button>
          <button type="button" class="btn btn-secondary btn-sm" data-receipt="disputed" data-id="${d.id}">Something's wrong</button>
        </div>
        <div class="dispute-form hidden" id="dispute-${d.id}" style="margin-top:var(--space-2);">
          <label class="small" for="dispute-note-${d.id}">What went wrong?</label>
          <input class="input" id="dispute-note-${d.id}" maxlength="300" placeholder="e.g. Only half the water came">
          <button type="button" class="btn btn-secondary btn-sm" data-receipt="send-dispute" data-id="${d.id}" style="margin-top:var(--space-2);">Report problem</button>
          <div class="field-error" id="dispute-err-${d.id}"></div>
        </div>`;
    }
    const html = `<div class="row" style="gap:var(--space-2);margin-top:var(--space-2);">${where}</div>${photo}${answer}`;
    if (box.dataset.rendered === html) return;   // keep focus/typing across refreshes
    box.dataset.rendered = html;
    box.innerHTML = html;
    box.querySelectorAll("[data-receipt]").forEach((btn) => btn.addEventListener("click", () => onReceipt(btn)));
  }

  async function onReceipt(btn) {
    const id = btn.dataset.id;
    const kind = btn.dataset.receipt;
    if (kind === "disputed") {
      $(`dispute-${id}`).classList.remove("hidden");
      $(`dispute-note-${id}`).focus();
      return;
    }
    const body = kind === "confirmed" ? { response: "confirmed" }
      : { response: "disputed", note: $(`dispute-note-${id}`).value.trim() };
    btn.disabled = true;
    try {
      const res = await fetch(`/api/deliveries/${id}/receipt`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(body) });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const err = $(`dispute-err-${id}`);
        if (err && kind !== "confirmed") err.textContent = data.error || "Couldn't send that.";
        else alert(data.error || "Couldn't send that.");
        return;
      }
      if (selectedRequestId) refreshTracking(selectedRequestId, false);
    } finally {
      btn.disabled = false;
    }
  }

  // ---------- Live tracking map ----------
  let trackTimer = null;
  let trackMap = null;
  let trackLayers = [];

  function stopTracking() {
    if (trackTimer) clearInterval(trackTimer);
    trackTimer = null;
  }

  async function refreshTracking(reqId, firstLoad) {
    if (!window.AquaMaps || !AquaMaps.available) return;
    const el = $("track-map");
    if (!el) return stopTracking();
    let data;
    try { data = await AquaMaps.getJSON(`/api/requests/${reqId}/tracking`); }
    catch (e) { $("track-status").textContent = "Live map unavailable: " + e.message; return; }
    if (!trackMap || trackMap.getContainer() !== el) {
      trackMap = AquaMaps.createMap(el);
      AquaMaps.depotMarker(trackMap);
      trackLayers = [];
    }
    trackLayers.forEach((l) => trackMap.removeLayer(l));
    trackLayers = [];
    const dest = data.destination;
    const fitList = [];
    if (dest.lat != null) {
      const m = L.marker([dest.lat, dest.lng], { icon: AquaMaps.destIcon() })
        .bindPopup(escapeHtml(dest.address || dest.locality)).addTo(trackMap);
      trackLayers.push(m); fitList.push(m);
    }
    let statusHtml = "";
    let live = false;
    (data.deliveries || []).forEach((d) => {
      if (d.status === "fulfilled") return;
      // A later stop's stored route is the leg from the previous stop; only
      // draw it once the tanker is heading to this home.
      const line = d.stops_before > 0 ? null : AquaMaps.drawRoute(trackMap, d.route_geometry,
        { estimate: (d.route_provider || "").startsWith("estimate") });
      if (line) { trackLayers.push(line); fitList.push(line); }
      if (d.stops_before > 0) {
        statusHtml += `<span class="badge badge-trip">The tanker drops water at ${d.stops_before} ` +
          `home${d.stops_before > 1 ? "s" : ""} nearby before yours</span> `;
      }
      if (d.tanker_position && d.stops_before > 0) {
        live = true;
        const t = L.marker([d.tanker_position.lat, d.tanker_position.lng],
          { icon: AquaMaps.tankerIcon("T", true) }).bindPopup("Tanker " + escapeHtml(d.tanker_reg)).addTo(trackMap);
        trackLayers.push(t); fitList.push(t);
        statusHtml += `<span class="eta-chip">Tanker ${escapeHtml(d.tanker_reg)}: ${d.remaining_km} km away</span> `;
      } else if (d.tanker_position) {
        live = true;
        const t = L.marker([d.tanker_position.lat, d.tanker_position.lng],
          { icon: AquaMaps.tankerIcon("T", true) }).bindPopup("Tanker " + escapeHtml(d.tanker_reg)).addTo(trackMap);
        trackLayers.push(t); fitList.push(t);
        statusHtml += `<span class="eta-chip">Tanker ${escapeHtml(d.tanker_reg)}: ${d.remaining_km} km away${d.eta_min != null ? ` · ETA ~${Math.max(1, Math.round(d.eta_min))} min` : ""}</span> `;
      } else if (d.status === "dispatched" || d.status === "en_route") {
        statusHtml += `<span class="badge badge-blue">Tanker ${escapeHtml(d.tanker_reg)} is on the way (waiting for GPS)</span> `;
      } else {
        statusHtml += `<span class="badge">Tanker ${escapeHtml(d.tanker_reg)} assigned${d.route_duration_min ? ` · ~${Math.round(d.route_duration_min)} min drive once it leaves` : ""}</span> `;
      }
    });
    $("track-status").innerHTML = statusHtml || '<span class="muted small">No tanker on the way yet.</span>';
    (data.deliveries || []).forEach((d) => renderProof(d));
    if (firstLoad) AquaMaps.fit(trackMap, fitList);
    const active = ["allocated", "partial", "dispatched", "en_route", "prioritized", "requested"].includes(data.status);
    if (!active || !el.isConnected) stopTracking();
    return live;
  }

  function startTracking(reqId) {
    stopTracking();
    refreshTracking(reqId, true);
    trackTimer = setInterval(() => {
      if (document.hidden) return;
      refreshTracking(reqId, false);
    }, 20000);
  }

  // ---------- Location picker ----------
  let picker = null;
  function initPicker() {
    if (!window.AquaMaps || !AquaMaps.available || !$("loc-map")) return;
    picker = AquaMaps.locationPicker({
      mapEl: $("loc-map"),
      searchInput: $("loc-search"), searchBtn: $("loc-search-btn"),
      resultsEl: $("loc-results"), gpsBtn: $("loc-gps-btn"),
      onChange: (v) => {
        $("loc-selected").innerHTML = v
          ? `Delivery point: <strong>${escapeHtml(v.address || (v.lat + ", " + v.lng))}</strong>`
          : "";
        setFieldError("locality", "");
      },
    });
    const sel = $("locality");
    const centre = () => {
      const o = sel.options[sel.selectedIndex];
      if (o && o.dataset.lat && o.dataset.lat !== "None" && !(picker && picker.value)) {
        picker.centreOn(parseFloat(o.dataset.lat), parseFloat(o.dataset.lng));
      }
    };
    sel.addEventListener("change", centre);
    centre();
  }

  // ---------- API calls ----------
  async function loadMyRequests() {
    setVisibleSection("active", "loading");
    setVisibleSection("history", "loading");

    try {
      const resp = await fetch("/api/requests/mine", {
        headers: { Accept: "application/json" },
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }

      allRequests = Array.isArray(data.requests) ? data.requests : [];
      renderStats();
      renderActiveList();
      renderHistoryTable();

      if (allRequests.length) {
        const targetId = allRequests.some((r) => r.id === selectedRequestId)
          ? selectedRequestId
          : allRequests[0].id;
        loadRequestDetail(targetId, false);
      } else {
        selectedRequestId = null;
        setVisibleSection("detail", "empty");
      }
    } catch (err) {
      const msg = err?.message || "Unable to fetch requests.";
      $("active-error-msg").textContent = `Failed to load active requests: ${msg}`;
      $("history-error-msg").textContent = `Failed to load history: ${msg}`;
      setVisibleSection("active", "error");
      setVisibleSection("history", "error");
    }
  }

  async function loadRequestDetail(reqId, scrollToCard) {
    selectedRequestId = reqId;
    renderActiveList();
    setVisibleSection("detail", "loading");

    if (scrollToCard) {
      $("detail-card").scrollIntoView({ behavior: "smooth", block: "start" });
    }

    try {
      const resp = await fetch(`/api/requests/${reqId}`, {
        headers: { Accept: "application/json" },
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }
      renderRequestDetail(data);
    } catch (err) {
      $("detail-error-msg").textContent =
        err?.message || "Could not load request details.";
      setVisibleSection("detail", "error");
    }
  }

  async function handleFormSubmit(event) {
    event.preventDefault();
    clearFormAlert();

    const form = event.currentTarget;
    const fieldOrder = [
      "locality",
      "household_size",
      "required_volume_l",
      "days_without_supply",
      "storage_remaining_l",
      "vulnerability",
    ];

    let firstInvalidField = null;
    for (const name of fieldOrder) {
      const control = $(name);
      if (control) touchedFields.add(control);
      const errMsg = validateFieldValue(name, control ? control.value : "");
      setFieldError(name, errMsg);
      if (errMsg && !firstInvalidField) {
        firstInvalidField = control;
      }
    }

    if (firstInvalidField) {
      showFormAlert("Please correct the highlighted fields before submitting.", "error");
      firstInvalidField.focus();
      return;
    }

    const pin = picker && picker.value;
    const payload = {
      locality: $("locality").value.trim(),
      ...(pin ? { lat: pin.lat, lng: pin.lng, address: pin.address || undefined } : {}),
      household_size: Number.parseInt($("household_size").value.trim(), 10),
      required_volume_l: Number.parseInt($("required_volume_l").value.trim(), 10),
      days_without_supply: Number.parseInt($("days_without_supply").value.trim(), 10),
      storage_remaining_l: Number.parseInt($("storage_remaining_l").value.trim(), 10),
      vulnerability: $("vulnerability").value.trim(),
    };

    const submitBtn = $("submit-request-btn");
    const originalLabel = submitBtn.textContent;
    submitBtn.disabled = true;
    submitBtn.textContent = "Submitting & Ranking...";

    try {
      const resp = await fetch("/api/requests", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));

      if (!resp.ok) {
        if (data.field) {
          setFieldError(data.field, data.error || "Invalid value.");
          $(data.field)?.focus();
        }
        showFormAlert(data.error || "Could not submit shortage request.", "error");
        return;
      }

      const created = data.request;
      selectedRequestId = created?.id || null;
      showFormAlert(
        `Request #${created.id} submitted for ${created.locality} — prioritized with score ${created.priority_score}${created.rank ? ` (Rank #${created.rank})` : ""}.`,
        "success"
      );

      // Clear volume input so user doesn't accidentally double-submit identical request
      $("required_volume_l").value = "";
      setFieldError("required_volume_l", "");
      await loadMyRequests();
      if (created?.id) loadRequestDetail(created.id, true);
    } catch (err) {
      showFormAlert(
        err?.message || "Network error while submitting request.",
        "error"
      );
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = originalLabel;
    }
  }

  // ---------- Event wiring ----------
  document.addEventListener("DOMContentLoaded", () => {
    initFormValidation();
    initPicker();

    const form = $("shortage-form");
    if (form) form.addEventListener("submit", handleFormSubmit);

    $("refresh-all-btn")?.addEventListener("click", loadMyRequests);
    $("retry-requests-btn")?.addEventListener("click", loadMyRequests);
    $("retry-history-btn")?.addEventListener("click", loadMyRequests);
    $("retry-detail-btn")?.addEventListener("click", () => {
      if (selectedRequestId) loadRequestDetail(selectedRequestId, false);
    });

    document.querySelectorAll(".filter-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        currentFilter = btn.dataset.filter || "all";
        document.querySelectorAll(".filter-btn").forEach((b) => {
          b.classList.toggle("active", b === btn);
        });
        renderHistoryTable();
      });
    });

    loadMyRequests();
  });
})();
