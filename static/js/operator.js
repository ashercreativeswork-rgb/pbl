/**
 * Tanker Operator Portal client-side controller (owned by Mayur / W3).
 * Consumes API.md §Operator portal endpoints:
 *   - GET  /api/deliveries/assigned
 *   - POST /api/deliveries/<id>/status
 *   - POST /api/deliveries/<id>/confirm
 */
(() => {
  "use strict";

  const STATUS_LABELS = {
    prioritized: "Ready to go",
    dispatched: "Left depot",
    en_route: "On the way",
    fulfilled: "Delivered",
  };

  let allDeliveries = [];
  let currentFilter = "all";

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

  function statusLabel(status) {
    return STATUS_LABELS[status] || status || "Unknown";
  }

  function setVisibleSection(prefix, activeKey) {
    const keys = ["loading", "error", "empty", "list", "table-wrap"];
    for (const key of keys) {
      const el = $(`${prefix}-${key}`);
      if (!el) continue;
      el.classList.toggle("hidden", key !== activeKey);
    }
  }

  function showGlobalAlert(message, type = "info") {
    const box = $("operator-alert");
    if (!box) return;
    box.className = `alert alert-${type}`;
    box.textContent = message;
  }

  function clearGlobalAlert() {
    const box = $("operator-alert");
    if (!box) return;
    box.className = "alert hidden";
    box.textContent = "";
  }

  // ---------- Accessible inline validation ----------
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

  function setInputError(input, errEl, message) {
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

  function validateActualVolume(rawValue, allocatedMax) {
    const str = String(rawValue ?? "").trim();
    if (!str) return "Actual delivered volume (L) is required.";
    if (!/^-?\d+$/.test(str)) return "Actual delivered volume must be a whole number.";
    const num = Number.parseInt(str, 10);
    if (num <= 0) return "Actual volume must be greater than 0 L.";
    if (num > allocatedMax) {
      return `Actual volume (${num.toLocaleString()} L) cannot exceed allocated (${allocatedMax.toLocaleString()} L).`;
    }
    return "";
  }

  function validateConfirmedBy(rawValue) {
    const str = String(rawValue ?? "").trim();
    if (str.length < 2) return "Recipient name must be at least 2 characters.";
    if (str.length > 120) return "Recipient name must be 120 characters or fewer.";
    return "";
  }

  // ---------- Multi-stop trips ----------
  function tripStops(d) {
    if (d.trip_id == null) return [];
    return allDeliveries.filter((x) => x.trip_id === d.trip_id)
      .sort((a, b) => (a.stop_seq || 0) - (b.stop_seq || 0));
  }

  function tripBadge(d) {
    const stops = tripStops(d);
    if (stops.length < 2) return "";
    return `<span class="badge badge-trip" title="One tanker load shared by ${stops.length} homes">` +
      `Trip #${escapeHtml(d.trip_id)} · stop ${escapeHtml(d.stop_seq)} of ${stops.length}</span>`;
  }

  function tripNavUrl(d) {
    // Google Maps directions through every stop still to visit, in order.
    const left = tripStops(d).filter((x) => x.status !== "fulfilled" && x.dest_lat != null);
    if (left.length < 2) return null;
    const last = left[left.length - 1];
    const via = left.slice(0, -1).map((x) => `${x.dest_lat},${x.dest_lng}`).join("|");
    return "https://www.google.com/maps/dir/?api=1&destination=" + last.dest_lat + "," + last.dest_lng +
      "&waypoints=" + encodeURIComponent(via) + "&travelmode=driving";
  }

  // ---------- Proof of delivery helpers ----------
  function currentPosition() {
    return new Promise((resolve) => {
      if (!("geolocation" in navigator)) return resolve(null);
      navigator.geolocation.getCurrentPosition(
        (p) => resolve({ lat: p.coords.latitude, lng: p.coords.longitude, accuracy_m: p.coords.accuracy }),
        () => resolve(null),
        { enableHighAccuracy: true, timeout: 12000, maximumAge: 30000 });
    });
  }

  function shrinkPhoto(file, maxSide = 1280, quality = 0.72) {
    // Resize on the phone so a 4 MB camera photo becomes ~150 KB of JPEG.
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        const scale = Math.min(1, maxSide / Math.max(img.width, img.height));
        const canvas = document.createElement("canvas");
        canvas.width = Math.round(img.width * scale);
        canvas.height = Math.round(img.height * scale);
        canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
        URL.revokeObjectURL(url);
        let q = quality, out = canvas.toDataURL("image/jpeg", q);
        while (out.length > 560000 && q > 0.35) { q -= 0.12; out = canvas.toDataURL("image/jpeg", q); }
        resolve(out);
      };
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("That file isn't a photo.")); };
      img.src = url;
    });
  }

  // ---------- Route & transition rendering ----------
  function renderRoutePanel(d) {
    const active = d.status !== "fulfilled";
    const hasDest = d.dest_lat != null && d.dest_lng != null;
    const sharing = sharers[d.id] && sharers[d.id].active;
    const dist = d.route_distance_km != null
      ? `<span class="badge badge-blue">${escapeHtml(d.route_distance_km)} km${d.route_duration_min != null ? ` · ~${Math.round(d.route_duration_min)} min` : ""}</span>`
      : "";
    const actions = active && hasDest ? `
        <div class="row" style="gap:var(--space-2);margin-top:var(--space-2);">
          <a class="btn btn-primary btn-sm" target="_blank" rel="noopener"
             href="${AquaMaps.navUrl(d.dest_lat, d.dest_lng)}">Start navigation</a>
          ${tripNavUrl(d) ? `<a class="btn btn-secondary btn-sm" target="_blank" rel="noopener" href="${tripNavUrl(d)}">Navigate whole trip</a>` : ""}
          <button type="button" class="btn btn-secondary btn-sm op-share-btn ${sharing ? "share-on" : ""}"
                  data-id="${escapeHtml(d.id)}">${sharing ? "Sharing live location ✓" : "Share live location"}</button>
          <button type="button" class="btn btn-secondary btn-sm op-reroute-btn" data-id="${escapeHtml(d.id)}">Recalculate route</button>
          ${d.recipient_phone ? `<a class="btn btn-ghost btn-sm" href="tel:${escapeHtml(d.recipient_phone)}">Call resident</a>` : ""}
        </div>
        <div class="small muted" id="op-progress-${escapeHtml(d.id)}" aria-live="polite" style="margin-top:6px;"></div>` : "";
    return `
      <div class="route-panel">
        <div class="row" style="justify-content:space-between;">
          <strong style="font-size:13px;">${d.stop_seq > 1 && tripStops(d).length > 1 ? "From the previous stop to" : "Route to"} ${escapeHtml(d.address || d.locality)}</strong>
          ${dist}
        </div>
        ${d.route_provider ? `<div class="provider-note">Routing: ${escapeHtml(d.route_provider)}</div>` : ""}
        ${active && hasDest ? `<div class="map map-sm" id="op-map-${escapeHtml(d.id)}" style="margin-top:var(--space-2);"></div>` : ""}
        ${actions}
      </div>
    `;
  }

  // ---------- Maps & live location ----------
  const sharers = {};   // deliveryId -> AquaMaps.gpsSharer (survives re-render)
  const maps = {};      // deliveryId -> {map, tanker}

  function initCardMaps() {
    if (!window.AquaMaps || !AquaMaps.available) return;
    Object.keys(maps).forEach((id) => { try { maps[id].map.remove(); } catch (e) { /* gone */ } delete maps[id]; });
    allDeliveries.forEach((d) => {
      const el = $(`op-map-${d.id}`);
      if (!el) return;
      const map = AquaMaps.createMap(el);
      AquaMaps.depotMarker(map);
      const fitList = [];
      const line = AquaMaps.drawRoute(map, d.route_geometry,
        { estimate: (d.route_provider || "").startsWith("estimate") });
      if (line) fitList.push(line);
      const dest = L.marker([d.dest_lat, d.dest_lng], { icon: AquaMaps.destIcon() })
        .bindPopup(escapeHtml(d.address || d.locality)).addTo(map);
      fitList.push(dest);
      let tanker = null;
      if (d.tanker_lat != null) {
        tanker = L.marker([d.tanker_lat, d.tanker_lng], { icon: AquaMaps.tankerIcon("T", true) }).addTo(map);
        fitList.push(tanker);
      }
      AquaMaps.fit(map, fitList);
      maps[d.id] = { map, tanker, line };
    });
  }

  function onPosition(id, pos, progress) {
    const m = maps[id];
    if (m) {
      if (!m.tanker) m.tanker = L.marker([pos.lat, pos.lng], { icon: AquaMaps.tankerIcon("T", true) }).addTo(m.map);
      else m.tanker.setLatLng([pos.lat, pos.lng]);
    }
    const el = $(`op-progress-${id}`);
    if (el && progress && progress.remaining_km != null) {
      el.textContent = `${progress.remaining_km} km to destination` +
        (progress.eta_min != null ? ` · ETA ~${Math.max(1, Math.round(progress.eta_min))} min` : "");
    }
  }

  function startSharing(id) {
    if (sharers[id] && sharers[id].active) return;
    const s = AquaMaps.gpsSharer(id, (pos, r) => onPosition(id, pos, r), (err) => {
      showGlobalAlert("Location sharing problem: " + (err.message || err), "error");
    });
    if (s.start()) sharers[id] = s;
  }

  function stopSharing(id) {
    if (sharers[id]) { sharers[id].stop(); delete sharers[id]; }
  }

  async function reroute(id, btn) {
    btn.disabled = true;
    const original = btn.textContent;
    btn.textContent = "Recalculating...";
    const go = async (body) => {
      try {
        await AquaMaps.getJSON(`/api/deliveries/${id}/reroute`, { method: "POST", body: JSON.stringify(body || {}) });
        showGlobalAlert(`Route for delivery #${id} recalculated from your position.`, "success");
        await loadDeliveries();
      } catch (e) {
        showGlobalAlert(e.message, "error");
        btn.disabled = false; btn.textContent = original;
      }
    };
    if (navigator.geolocation) {
      navigator.geolocation.getCurrentPosition(
        (p) => go({ lat: p.coords.latitude, lng: p.coords.longitude }),
        () => go({}), { enableHighAccuracy: true, timeout: 10000 });
    } else go({});
  }

  function transitionControlModel(status, confirmedBy) {
    const isPrioritized = status === "prioritized";
    const isDispatched = status === "dispatched";
    const isEnRoute = status === "en_route";
    const isFulfilled = status === "fulfilled";

    return [
      {
        target: "dispatched",
        label: "Leave depot now",
        enabled: isPrioritized,
        primary: isPrioritized,
        hint: isPrioritized
          ? "Starts location sharing so the resident can follow you."
          : isDispatched
          ? "Completed"
          : isEnRoute
          ? "Already en route"
          : "Completed",
      },
      {
        target: "en_route",
        label: "I'm on the way",
        enabled: isDispatched,
        primary: isDispatched,
        hint: isPrioritized
          ? "Disabled: dispatch tanker first"
          : isDispatched
          ? "Tap once you're out of the depot and driving."
          : isEnRoute
          ? "Currently en route"
          : "Completed",
      },
      {
        target: "confirm_focus",
        label: "Confirm delivery",
        enabled: isEnRoute || (isFulfilled && !confirmedBy),
        primary: isEnRoute,
        hint: isPrioritized
          ? "Disabled: dispatch & mark en route first"
          : isDispatched
          ? "Disabled: mark en route before confirming"
          : isEnRoute
          ? "Enter the litres handed over and who received them."
          : confirmedBy
          ? "Confirmed & fulfilled"
          : "Record confirmation below",
      },
    ];
  }

  function renderDeliveryCard(d) {
    const partialBadge = d.partial
      ? `<span class="badge badge-yellow">Partial (${formatNumber(d.allocated_volume_l)} / ${formatNumber(d.planned_volume_l)} L)</span>`
      : "";

    const controls = transitionControlModel(d.status, d.confirmed_by);
    const nStops = tripStops(d).length;
    if (nStops > 1 && d.status === "prioritized") {
      controls[0].hint = `Leaves with all ${nStops} stops of trip #${d.trip_id} loaded.`;
    }
    const buttonsHtml = controls
      .filter((btn) => btn.enabled)
      .map((btn) => {
        const cls = btn.primary ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm";
        const disabledAttr = btn.enabled ? "" : "disabled";
        return `
          <div class="transition-step">
            <button type="button"
                    class="${cls} op-stage-btn"
                    data-id="${escapeHtml(d.id)}"
                    data-target="${escapeHtml(btn.target)}"
                    ${disabledAttr}>
              ${escapeHtml(btn.label)}
            </button>
            <span class="transition-hint">${escapeHtml(btn.hint)}</span>
          </div>
        `;
      })
      .join("");

    const showConfirmForm = d.status === "en_route" || (d.status === "fulfilled" && !d.confirmed_by);
    const confirmFormHtml = showConfirmForm
      ? `
        <form class="confirm-panel op-confirm-form"
              id="confirm-form-${escapeHtml(d.id)}"
              data-id="${escapeHtml(d.id)}"
              data-allocated="${escapeHtml(d.allocated_volume_l)}"
              novalidate>
          <div class="row" style="justify-content:space-between;margin-bottom:var(--space-3);">
            <strong style="font-size:14px;">What you handed over</strong>
            <span class="muted small">Max allocated: ${formatNumber(d.allocated_volume_l)} L</span>
          </div>
          <div class="grid grid-2" style="gap:var(--space-3);">
            <div class="field mb-0">
              <label for="actual-vol-${escapeHtml(d.id)}">Litres handed over <span aria-hidden="true">*</span></label>
              <input class="input confirm-volume-input"
                     type="number"
                     id="actual-vol-${escapeHtml(d.id)}"
                     name="actual_volume_l"
                     min="1"
                     max="${escapeHtml(d.allocated_volume_l)}"
                     step="1"
                     inputmode="numeric"
                     value="${escapeHtml(d.allocated_volume_l)}"
                     required
                     aria-invalid="false"
                     data-error="err-actual-vol-${escapeHtml(d.id)}">
              <div class="field-error" id="err-actual-vol-${escapeHtml(d.id)}"></div>
            </div>
            <div class="field mb-0">
              <label for="confirmed-by-${escapeHtml(d.id)}">Received by (name) <span aria-hidden="true">*</span></label>
              <input class="input confirm-name-input"
                     type="text"
                     id="confirmed-by-${escapeHtml(d.id)}"
                     name="confirmed_by"
                     minlength="2"
                     maxlength="120"
                     placeholder="${d.recipient_name ? `e.g. ${escapeHtml(d.recipient_name)}` : "Recipient full name"}"
                     required
                     aria-invalid="false"
                     data-error="err-confirmed-by-${escapeHtml(d.id)}">
              <div class="field-error" id="err-confirmed-by-${escapeHtml(d.id)}"></div>
            </div>
          </div>
          <div class="field mb-0" style="margin-top:var(--space-3);">
            <label for="pod-photo-${escapeHtml(d.id)}">Photo of the handover <span class="muted small">(optional)</span></label>
            <input class="input pod-photo-input" type="file" accept="image/*" capture="environment"
                   id="pod-photo-${escapeHtml(d.id)}" data-error="err-photo-${escapeHtml(d.id)}">
            <div class="small muted">The tank, the meter or the filled drums. Shrunk on your phone before it's sent.</div>
            <img class="pod-preview hidden" id="pod-preview-${escapeHtml(d.id)}" alt="Photo to send">
            <div class="field-error" id="err-photo-${escapeHtml(d.id)}"></div>
          </div>
          <div class="field mb-0 pod-reason hidden" id="pod-reason-wrap-${escapeHtml(d.id)}" style="margin-top:var(--space-3);">
            <label for="pod-reason-${escapeHtml(d.id)}">Why are you confirming from here? <span aria-hidden="true">*</span></label>
            <input class="input pod-reason-input" type="text" maxlength="200"
                   id="pod-reason-${escapeHtml(d.id)}" placeholder="e.g. Lane too narrow, handed over at the main road"
                   data-error="err-reason-${escapeHtml(d.id)}">
            <div class="field-error" id="err-reason-${escapeHtml(d.id)}"></div>
          </div>
          <p class="small muted mb-0" style="margin-top:var(--space-2);">Your phone's location is checked against the drop point when you save.</p>
          <div class="row" style="justify-content:flex-end;margin-top:var(--space-3);">
            <button type="submit" class="btn btn-primary btn-sm confirm-submit-btn">
              Save and close job
            </button>
          </div>
        </form>
      `
      : "";

    const fulfilledBanner =
      d.status === "fulfilled" && d.confirmed_by
        ? `
          <div class="alert alert-success mt-0" style="margin-top:var(--space-3);margin-bottom:0;">
            Fulfilled: <strong>${formatNumber(d.actual_volume_l)} L</strong> delivered and confirmed by
            <strong>${escapeHtml(d.confirmed_by)}</strong>
            ${d.delivered_at ? ` at ${AquaMaps.when(d.delivered_at)}` : ""}.
          </div>
        `
        : "";

    return `
      <article class="delivery-card" data-delivery-id="${escapeHtml(d.id)}">
        <div class="delivery-head">
          <div class="row" style="gap:var(--space-2);">
            <strong>Delivery #${escapeHtml(d.id)}</strong>
            <span class="badge">Request #${escapeHtml(d.request_id)}</span>
            <span class="badge badge-blue">${escapeHtml(d.locality)}${d.ward ? ` (${escapeHtml(d.ward)})` : ""}</span>
            ${partialBadge}
            ${tripBadge(d)}
          </div>
          <span class="status-pill status-${escapeHtml(d.status)}">${escapeHtml(statusLabel(d.status))}</span>
        </div>

        <div class="delivery-metrics">
          <div class="metric-box">
            <div class="k">Tanker</div>
            <div class="v">${escapeHtml(d.tanker_reg)} (${formatNumber(d.capacity_l)} L)</div>
          </div>
          <div class="metric-box">
            <div class="k">Litres to deliver</div>
            <div class="v">${formatNumber(d.allocated_volume_l)} L</div>
          </div>
          <div class="metric-box">
            <div class="k">Household needs</div>
            <div class="v">${formatNumber(d.planned_volume_l)} L</div>
          </div>
          <div class="metric-box">
            <div class="k">Recipient</div>
            <div class="v">${escapeHtml(d.recipient_name || "Resident")}${d.vulnerability && d.vulnerability !== "none" ? `<div class="small muted">${escapeHtml(d.vulnerability)}</div>` : ""}</div>
          </div>
        </div>

        ${renderRoutePanel(d)}

        <div class="transition-bar" aria-label="Status controls for delivery ${escapeHtml(d.id)}">
          ${buttonsHtml}
        </div>

        ${confirmFormHtml}
        ${fulfilledBanner}
      </article>
    `;
  }

  function renderStats() {
    const total = allDeliveries.length;
    const ready = allDeliveries.filter((d) => d.status === "prioritized").length;
    const active = allDeliveries.filter(
      (d) => d.status === "dispatched" || d.status === "en_route"
    ).length;
    const fulfilled = allDeliveries.filter((d) => d.status === "fulfilled").length;

    $("op-stat-total").textContent = String(total);
    $("op-stat-ready").textContent = String(ready);
    $("op-stat-active").textContent = String(active);
    $("op-stat-fulfilled").textContent = String(fulfilled);
  }

  function renderDeliveries() {
    const filtered = allDeliveries.filter((d) => {
      if (currentFilter === "active") return d.status !== "fulfilled";
      if (currentFilter === "fulfilled") return d.status === "fulfilled";
      return true;
    });

    const container = $("deliveries-list");
    if (!filtered.length) {
      container.innerHTML = "";
      setVisibleSection("deliveries", "empty");
    } else {
      container.innerHTML = filtered.map(renderDeliveryCard).join("");
      wireCardActions(container);
      setVisibleSection("deliveries", "list");
      initCardMaps();
    }

    renderSummaryTable(filtered);
  }

  function renderSummaryTable(rows) {
    if (!rows.length) {
      $("summary-tbody").innerHTML = "";
      setVisibleSection("summary", "empty");
      return;
    }

    $("summary-tbody").innerHTML = rows
      .map((d) => {
        const actualText =
          d.actual_volume_l !== null && d.actual_volume_l !== undefined
            ? `${formatNumber(d.actual_volume_l)} L`
            : "—";
        const distText =
          d.route_distance_km !== null && d.route_distance_km !== undefined
            ? `${escapeHtml(d.route_distance_km)} km`
            : "—";
        return `
          <tr>
            <th scope="row" class="mono">#${escapeHtml(d.id)}</th>
            <td class="mono">#${escapeHtml(d.request_id)}</td>
            <td>${escapeHtml(d.locality)}</td>
            <td class="mono">${escapeHtml(d.tanker_reg)}</td>
            <td>${formatNumber(d.allocated_volume_l)} L</td>
            <td>${actualText}</td>
            <td>${distText}</td>
            <td><span class="status-pill status-${escapeHtml(d.status)}">${escapeHtml(statusLabel(d.status))}</span></td>
            <td>${d.confirmed_by ? escapeHtml(d.confirmed_by) : "—"}</td>
          </tr>
        `;
      })
      .join("");

    setVisibleSection("summary", "table-wrap");
  }

  function wireCardActions(container) {
    container.querySelectorAll(".op-share-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = Number.parseInt(btn.dataset.id, 10);
        if (sharers[id] && sharers[id].active) {
          stopSharing(id);
          btn.classList.remove("share-on"); btn.textContent = "Share live location";
        } else {
          startSharing(id);
          btn.classList.add("share-on"); btn.textContent = "Sharing live location ✓";
        }
      });
    });
    container.querySelectorAll(".op-reroute-btn").forEach((btn) => {
      btn.addEventListener("click", () => reroute(Number.parseInt(btn.dataset.id, 10), btn));
    });
    container.querySelectorAll(".op-stage-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = Number.parseInt(btn.dataset.id, 10);
        const target = btn.dataset.target;
        if (!id || !target) return;

        if (target === "confirm_focus") {
          const volInput = $(`actual-vol-${id}`);
          volInput?.focus();
          volInput?.scrollIntoView({ behavior: "smooth", block: "center" });
          return;
        }

        await transitionDeliveryStatus(id, target, btn);
      });
    });

    container.querySelectorAll(".op-confirm-form").forEach((form) => {
      const id = Number.parseInt(form.dataset.id, 10);
      const allocatedMax = Number.parseInt(form.dataset.allocated, 10);
      const volInput = form.querySelector(".confirm-volume-input");
      const nameInput = form.querySelector(".confirm-name-input");
      const volErr = $(`err-actual-vol-${id}`);
      const nameErr = $(`err-confirmed-by-${id}`);

      const touched = new WeakSet();
      const photoInput = form.querySelector(".pod-photo-input");
      const photoErr = $(`err-photo-${id}`);
      const preview = $(`pod-preview-${id}`);
      const reasonWrap = $(`pod-reason-wrap-${id}`);
      const reasonInput = form.querySelector(".pod-reason-input");
      const reasonErr = $(`err-reason-${id}`);
      let photoData = null;

      photoInput?.addEventListener("change", async () => {
        photoData = null;
        preview.classList.add("hidden");
        setInputError(photoInput, photoErr, "");
        const file = photoInput.files && photoInput.files[0];
        if (!file) return;
        try {
          photoData = await shrinkPhoto(file);
          preview.src = photoData;
          preview.classList.remove("hidden");
        } catch (err) {
          setInputError(photoInput, photoErr, err.message);
        }
      });

      volInput?.addEventListener("blur", () => {
        touched.add(volInput);
        setInputError(volInput, volErr, validateActualVolume(volInput.value, allocatedMax));
      });
      volInput?.addEventListener("input", () => {
        if (!touched.has(volInput) && !volInput.classList.contains("invalid")) return;
        const msg = validateActualVolume(volInput.value, allocatedMax);
        if (!msg) setInputError(volInput, volErr, "");
      });

      nameInput?.addEventListener("blur", () => {
        touched.add(nameInput);
        setInputError(nameInput, nameErr, validateConfirmedBy(nameInput.value));
      });
      nameInput?.addEventListener("input", () => {
        if (!touched.has(nameInput) && !nameInput.classList.contains("invalid")) return;
        const msg = validateConfirmedBy(nameInput.value);
        if (!msg) setInputError(nameInput, nameErr, "");
      });

      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        clearGlobalAlert();

        const volMsg = validateActualVolume(volInput.value, allocatedMax);
        const nameMsg = validateConfirmedBy(nameInput.value);
        setInputError(volInput, volErr, volMsg);
        setInputError(nameInput, nameErr, nameMsg);

        if (volMsg) {
          volInput.focus();
          return;
        }
        if (nameMsg) {
          nameInput.focus();
          return;
        }

        const reasonShown = !reasonWrap.classList.contains("hidden");
        if (reasonShown && reasonInput.value.trim().length < 5) {
          setInputError(reasonInput, reasonErr, "Give a short reason (5+ characters).");
          reasonInput.focus();
          return;
        }

        const submitBtn = form.querySelector(".confirm-submit-btn");
        const originalText = submitBtn.textContent;
        submitBtn.disabled = true;
        submitBtn.textContent = "Checking location...";

        try {
          const pos = await currentPosition();
          submitBtn.textContent = "Saving...";
          const resp = await fetch(`/api/deliveries/${id}/confirm`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Accept: "application/json",
            },
            body: JSON.stringify({
              actual_volume_l: Number.parseInt(volInput.value.trim(), 10),
              confirmed_by: nameInput.value.trim(),
              ...(pos || {}),
              photo: photoData,
              override_reason: reasonShown ? reasonInput.value.trim() : undefined,
            }),
          });
          const data = await resp.json().catch(() => ({}));

          if (!resp.ok) {
            if (data.field === "actual_volume_l") {
              setInputError(volInput, volErr, data.error || "Invalid volume.");
              volInput.focus();
            } else if (data.field === "confirmed_by") {
              setInputError(nameInput, nameErr, data.error || "Invalid recipient name.");
              nameInput.focus();
            } else if (data.field === "location") {
              reasonWrap.classList.remove("hidden");
              setInputError(reasonInput, reasonErr, data.error);
              reasonInput.focus();
            } else if (data.field === "photo") {
              setInputError(photoInput, photoErr, data.error);
            }
            showGlobalAlert(data.error || "Failed to confirm delivery.", "error");
            return;
          }

          showGlobalAlert(
            `Delivery #${id} confirmed fulfilled (${formatNumber(data.delivery.actual_volume_l)} L by ${data.delivery.confirmed_by}).`,
            "success"
          );
          stopSharing(id);
          await loadDeliveries();
        } catch (err) {
          showGlobalAlert(
            err?.message || "Network error confirming delivery.",
            "error"
          );
        } finally {
          submitBtn.disabled = false;
          submitBtn.textContent = originalText;
        }
      });
    });
  }

  // ---------- API actions ----------
  async function transitionDeliveryStatus(deliveryId, targetStatus, buttonEl) {
    clearGlobalAlert();
    const originalText = buttonEl.textContent;
    buttonEl.disabled = true;
    buttonEl.textContent = "Updating...";

    try {
      const resp = await fetch(`/api/deliveries/${deliveryId}/status`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: JSON.stringify({ status: targetStatus }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showGlobalAlert(data.error || "Unable to update delivery status.", "error");
        await loadDeliveries();
        return;
      }

      showGlobalAlert(
        `Delivery #${deliveryId} updated to ${statusLabel(data.delivery.status)}.`,
        "success"
      );
      if (targetStatus === "dispatched") startSharing(deliveryId);
      if (targetStatus === "fulfilled") stopSharing(deliveryId);
      await loadDeliveries();
    } catch (err) {
      showGlobalAlert(
        err?.message || "Network error updating delivery status.",
        "error"
      );
      buttonEl.disabled = false;
      buttonEl.textContent = originalText;
    }
  }

  async function loadDeliveries() {
    setVisibleSection("deliveries", "loading");
    setVisibleSection("summary", "loading");

    try {
      const resp = await fetch("/api/deliveries/assigned", {
        headers: { Accept: "application/json" },
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.error || `HTTP ${resp.status}`);
      }

      allDeliveries = Array.isArray(data.deliveries) ? data.deliveries : [];
      renderStats();
      renderDeliveries();
    } catch (err) {
      const msg = err?.message || "Unable to fetch assigned deliveries.";
      $("deliveries-error-msg").textContent = `Failed to load deliveries: ${msg}`;
      $("summary-error-msg").textContent = `Failed to load delivery summary: ${msg}`;
      setVisibleSection("deliveries", "error");
      setVisibleSection("summary", "error");
    }
  }

  // ---------- Init ----------
  document.addEventListener("DOMContentLoaded", () => {
    $("refresh-deliveries-btn")?.addEventListener("click", () => {
      clearGlobalAlert();
      loadDeliveries();
    });
    $("retry-deliveries-btn")?.addEventListener("click", loadDeliveries);
    $("retry-summary-btn")?.addEventListener("click", loadDeliveries);

    document.querySelectorAll(".filter-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        currentFilter = btn.dataset.filter || "all";
        document.querySelectorAll(".filter-btn").forEach((b) => {
          b.classList.toggle("active", b === btn);
        });
        renderDeliveries();
      });
    });

    loadDeliveries();
  });
})();
