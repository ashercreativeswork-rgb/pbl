/* AquaPriority — admin dashboard front-end (Deon / W4).
 * Fetches /api/admin/* and renders every section with
 * loading / empty / error states (WORKSTREAMS §3).
 */
"use strict";

// ---------- helpers -------------------------------------------------------
const $ = (id) => document.getElementById(id);

const ALLOCATABLE = ["requested", "prioritized", "partial"];

// Status pill colours live in tokens.css; 'allocated' has no dedicated
// token, so it reuses the prioritized (blue) pill with its own label.
const PILL_CLASS = {
  requested: "status-requested",
  prioritized: "status-prioritized",
  allocated: "status-allocated",
  partial: "status-partial",
  dispatched: "status-dispatched",
  en_route: "status-en_route",
  fulfilled: "status-fulfilled",
  cancelled: "status-cancelled",
  submitted: "status-requested",
  rerouted: "status-prioritized",
  available: "status-fulfilled",
  assigned: "status-dispatched",
  maintenance: "status-cancelled",
  receipt_confirmed: "status-fulfilled",
  disputed: "status-cancelled",
  verified: "status-fulfilled",
  unverified: "status-requested",
  rejected: "status-cancelled",
};
const PILL_LABEL = {
  requested: "Received",
  prioritized: "Waiting",
  allocated: "Tanker assigned",
  partial: "Partly covered",
  dispatched: "Tanker left",
  en_route: "On the way",
  fulfilled: "Delivered",
  cancelled: "Cancelled",
  submitted: "Submitted",
  rerouted: "Rerouted",
  receipt_confirmed: "Resident confirmed",
  disputed: "Disputed",
  verified: "Verified",
  unverified: "Verification removed",
  rejected: "Rejected",
};

function esc(value) {
  return String(value == null ? "" : value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function pill(status, kind) {
  const cls = PILL_CLASS[status] || "status-requested";
  const label = (kind === "delivery" && status === "prioritized" ? "Ready to go" : PILL_LABEL[status]) ||
    String(status || "unknown").replaceAll("_", " ");
  return `<span class="status-pill ${cls}">${esc(label)}</span>`;
}

function litres(value) {
  if (value == null) return "—";
  return Number(value).toLocaleString("en-IN") + " L";
}

/* Stored times are UTC "YYYY-MM-DD HH:MM:SS"; show them in local time. */
function when(value) {
  if (!value) return "—";
  const d = new Date(String(value).replace(" ", "T") + "Z");
  if (Number.isNaN(d.getTime())) return esc(value);
  const today = new Date().toDateString() === d.toDateString();
  const time = d.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
  return `<span title="${esc(value)} UTC" style="white-space:nowrap">${today ? "Today" : d.toLocaleDateString("en-IN", { day: "numeric", month: "short" })}, ${time}</span>`;
}

/** Toggle a section between loading / empty / error / data states. */
function setState(section, kind, title, detail, onRetry) {
  const state = $(section + "-state");
  const table = $(section + "-table");
  if (!state) return;
  state.classList.remove("hidden");
  if (table) table.classList.add("hidden");

  let html = "";
  if (kind === "loading") {
    html = `<div class="spinner"></div>
            <div class="state-title">${esc(title)}</div>`;
  } else {
    const icon = kind === "empty" ? "🗂️" : "⚠️";
    html = `<div class="state-icon">${icon}</div>
            <div class="state-title">${esc(title)}</div>`;
    if (detail) html += `<div>${esc(detail)}</div>`;
    if (kind === "error" && onRetry) {
      html += `<button class="btn btn-secondary btn-sm" type="button"
                 data-retry="${esc(section)}">Retry</button>`;
    }
  }
  state.innerHTML = html;
  if (kind === "error" && onRetry) {
    const btn = state.querySelector(`[data-retry="${section}"]`);
    if (btn) btn.addEventListener("click", onRetry);
  }
}

function showTable(section) {
  const state = $(section + "-state");
  const table = $(section + "-table");
  if (state) state.classList.add("hidden");
  if (table) table.classList.remove("hidden");
}

/** Show/hide an alert box; empty message hides it. */
function showAlert(elementId, kind, message) {
  const el = $(elementId);
  if (!el) return;
  if (!message) {
    el.classList.add("hidden");
    el.innerHTML = "";
    return;
  }
  el.className = "alert alert-" + kind;
  el.textContent = message;
}

async function getJSON(url, options) {
  const res = await fetch(url, options);
  let body = null;
  try {
    body = await res.json();
  } catch (_) {
    /* non-JSON error body */
  }
  if (!res.ok) {
    const err = new Error(
      (body && body.error) || `Request failed (HTTP ${res.status})`);
    err.field = body && body.field;
    throw err;
  }
  return body;
}

// ---------- stats row -----------------------------------------------------
async function loadStats() {
  try {
    const stats = await getJSON("/api/admin/stats");
    document.querySelectorAll("[data-stat]").forEach((el) => {
      const value = stats[el.dataset.stat];
      el.textContent = value == null
        ? "—"
        : Number(value).toLocaleString("en-IN");
    });
  } catch (err) {
    document.querySelectorAll("[data-stat]").forEach((el) => {
      el.textContent = "—";
    });
    showAlert("page-alert", "error", "Could not load stats: " + err.message);
  }
}

// ---------- ranked board (max heap order) ---------------------------------
let boardRows = [];

async function loadBoard() {
  setState("board", "loading", "Loading ranked requests…");
  try {
    const data = await getJSON("/api/admin/requests");
    boardRows = data.requests || [];
    const showClosed = $("board-closed") && $("board-closed").checked;
    const visible = boardRows.filter((r) => showClosed || !["fulfilled", "cancelled"].includes(r.status));
    if (!visible.length) {
      setState("board", "empty", boardRows.length ? "Nobody is waiting" : "No requests yet",
        boardRows.length ? "Every request has been served or cancelled."
          : "New requests from residents appear here, most urgent first.");
      refreshManualOptions();
      return;
    }
    $("board-body").innerHTML = visible.map((r, i) => `
      <tr>
        <td>${i + 1}</td>
        <td class="mono">#${r.id}${trustBadges(r)}</td>
        <td>${esc(r.locality)}${r.address ? `<div class="small muted">${esc(r.address)}</div>` : ""}</td>
        <td>${litres(r.required_volume_l)}<div class="small muted">${esc(r.vulnerability)}</div></td>
        <td>${Number(r.wait_hours) < 1 ? "under 1 h" : Number(r.wait_hours).toFixed(1) + " h"}</td>
        <td>${Number(r.severity).toFixed(1)}</td>
        <td>${AquaMaps.gauge(r.priority_score == null ? null : Number(r.priority_score).toFixed(1))}</td>
        <td>${pill(r.status)}</td>
        <td class="nowrap">${ALLOCATABLE.includes(r.status)
          ? `<button class="btn btn-secondary btn-sm" type="button"
               data-pick="${r.id}">Allocate</button>` : ""}
          ${["requested", "prioritized", "partial"].includes(r.status) ? `
          <button class="btn btn-ghost btn-sm" type="button" data-verify="${r.id}" data-on="${r.verified ? 1 : 0}">${r.verified ? "Unverify" : "Verify"}</button>
          <button class="btn btn-ghost btn-sm btn-danger-text" type="button" data-reject="${r.id}">Reject</button>` : ""}</td>
      </tr>`).join("");
    showTable("board");
    $("board-body").querySelectorAll("[data-verify]").forEach((btn) => btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await getJSON(`/api/admin/requests/${btn.dataset.verify}/verify`, { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ verified: btn.dataset.on !== "1" }) });
        await Promise.all([loadBoard(), loadAudit()]);
      } catch (err) { showAlert("page-alert", "error", err.message); btn.disabled = false; }
    }));
    $("board-body").querySelectorAll("[data-reject]").forEach((btn) => btn.addEventListener("click", async () => {
      const id = btn.dataset.reject;
      const reason = window.prompt(`Why reject request #${id}? The resident will see this. (e.g. duplicate of #12, nobody at this address)`);
      if (!reason) return;
      btn.disabled = true;
      try {
        await getJSON(`/api/admin/requests/${id}/reject`, { method: "POST",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason }) });
        showAlert("page-alert", "success", `Request #${id} rejected. The resident has been told why.`);
        await Promise.all([loadStats(), loadBoard(), loadQueue(), loadAudit(), loadMap()]);
      } catch (err) { showAlert("page-alert", "error", err.message); btn.disabled = false; }
    }));
    $("board-body").querySelectorAll("[data-pick]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("manual-request").value = btn.dataset.pick;
        showAlert("page-alert", "info",
          `Request #${btn.dataset.pick} selected — pick a tanker below.`);
        $("manual-tanker").focus();
      });
    });
    refreshManualOptions();
  } catch (err) {
    setState("board", "error", "Couldn't load the ranked board",
      err.message, loadBoard);
  }
}

/** Rebuild the manual-allocation request dropdown from the board. */
function refreshManualOptions() {
  const sel = $("manual-request");
  if (!sel) return;
  const current = sel.value;
  const options = boardRows.filter((r) => ALLOCATABLE.includes(r.status));
  sel.innerHTML = `<option value="">— select a pending request —</option>` +
    options.map((r) =>
      `<option value="${r.id}">#${r.id} · ${esc(r.locality)} · ` +
      `${litres(r.required_volume_l)}</option>`).join("");
  if (current && options.some((r) => String(r.id) === current)) {
    sel.value = current;
  }
}

// ---------- FIFO intake queue ---------------------------------------------
async function loadQueue() {
  setState("queue", "loading", "Loading intake queue…");
  try {
    const data = await getJSON("/api/admin/queue");
    const rows = data.queue || [];
    if (!rows.length) {
      setState("queue", "empty", "Queue is empty",
        "New submissions enter at the tail and leave in arrival order.");
      return;
    }
    $("queue-body").innerHTML = rows.map((r, i) => `
      <tr>
        <td>${i + 1}</td>
        <td class="mono">#${r.id}</td>
        <td>${esc(r.locality)}</td>
        <td class="small">${when(r.created_at)}</td>
        <td>${pill(r.status)}</td>
      </tr>`).join("");
    showTable("queue");
  } catch (err) {
    setState("queue", "error", "Couldn't load the intake queue",
      err.message, loadQueue);
  }
}

// ---------- audit trail (linked list) --------------------------------------
async function loadAudit() {
  setState("audit", "loading", "Loading audit trail…");
  try {
    const data = await getJSON("/api/admin/audit?limit=25");
    const rows = data.events || [];
    if (!rows.length) {
      setState("audit", "empty", "No events yet",
        "Submissions, allocations and delivery updates are appended here.");
      return;
    }
    $("audit-body").innerHTML = rows.map((e) => `
      <tr>
        <td class="small">${when(e.created_at)}</td>
        <td>${pill(e.event)}</td>
        <td class="mono">${e.request_id ? "#" + e.request_id : "—"}</td>
        <td class="small">${esc(e.detail || "")}</td>
      </tr>`).join("");
    showTable("audit");
  } catch (err) {
    setState("audit", "error", "Couldn't load the audit trail",
      err.message, loadAudit);
  }
}

// ---------- fleet ----------------------------------------------------------
async function loadFleet() {
  setState("fleet", "loading", "Loading fleet…");
  try {
    const data = await getJSON("/api/admin/fleet");
    const rows = data.tankers || [];
    if (!rows.length) {
      setState("fleet", "empty", "No tankers registered",
        "Seed data registers 3 tankers (3,000 / 6,000 / 10,000 L).");
      $("manual-tanker").innerHTML =
        `<option value="">— no tankers available —</option>`;
      return;
    }
    if ($("fleet-count")) $("fleet-count").textContent = `${rows.length} tanker${rows.length === 1 ? "" : "s"}`;
    const opOptions = (sel) => `<option value="">— none —</option>` + operators
      .filter((o) => o.active).map((o) => `<option value="${o.id}"${o.id === sel ? " selected" : ""}>${esc(o.full_name)}</option>`).join("");
    $("fleet-body").innerHTML = rows.map((t) => `
      <tr>
        <td class="mono">${esc(t.reg_no)}${t.driver_name ? `<div class="small muted">${esc(t.driver_name)}</div>` : ""}</td>
        <td class="nowrap">${litres(t.capacity_l)}</td>
        <td>
          <select class="input fleet-operator" data-id="${t.id}" aria-label="Operator for ${esc(t.reg_no)}">
            ${opOptions(t.operator_id)}
          </select>
        </td>
        <td>
          <select class="input fleet-status" data-id="${t.id}"
                  data-prev="${esc(t.status)}"
                  aria-label="Status for ${esc(t.reg_no)}">
            ${["available", "assigned", "maintenance"].map((s) =>
              `<option value="${s}"${s === t.status ? " selected" : ""}>` +
              `${s}</option>`).join("")}
          </select>
        </td>
      </tr>`).join("");
    showTable("fleet");
    $("fleet-body").querySelectorAll(".fleet-status").forEach((sel) => {
      sel.addEventListener("change", () => patchTankerStatus(sel));
    });
    $("fleet-body").querySelectorAll(".fleet-operator").forEach((sel) => {
      sel.addEventListener("change", async () => {
        sel.disabled = true;
        try {
          const data = await getJSON(`/api/admin/fleet/${sel.dataset.id}`, {
            method: "PATCH", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ operator_id: sel.value ? Number(sel.value) : null }) });
          showAlert("fleet-alert", "success",
            `${data.tanker.reg_no} → ${data.tanker.operator_name || "no operator"}.`);
        } catch (err) { showAlert("fleet-alert", "error", err.message); }
        finally { sel.disabled = false; }
      });
    });

    // manual-allocation tanker dropdown: available tankers only
    const tankerSel = $("manual-tanker");
    const picked = tankerSel.value;
    const available = rows.filter((t) => t.status === "available");
    tankerSel.innerHTML = available.length
      ? `<option value="">— select an available tanker —</option>` +
        available.map((t) =>
          `<option value="${t.id}">${esc(t.reg_no)} · ` +
          `${litres(t.capacity_l)}</option>`).join("")
      : `<option value="">— no tankers available —</option>`;
    if (picked && available.some((t) => String(t.id) === picked)) {
      tankerSel.value = picked;
    }
  } catch (err) {
    setState("fleet", "error", "Couldn't load the fleet",
      err.message, loadFleet);
  }
}

async function patchTankerStatus(sel) {
  const prev = sel.dataset.prev;
  const next = sel.value;
  if (next === prev) return;
  sel.disabled = true;
  showAlert("fleet-alert", "error", "");
  try {
    const data = await getJSON(`/api/admin/fleet/${sel.dataset.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: next }),
    });
    sel.dataset.prev = data.tanker.status;
    showAlert("fleet-alert", "success",
      `${data.tanker.reg_no} → ${data.tanker.status}.`);
    loadStats();
  } catch (err) {
    sel.value = prev; // revert on failure
    showAlert("fleet-alert", "error", err.message);
  } finally {
    sel.disabled = false;
  }
}

/** Verified tick, possible-duplicate flag and rejection reason for a request. */
function trustBadges(r) {
  const out = [];
  if (r.verified) out.push('<span class="badge badge-green" title="Checked by the water office">Verified</span>');
  if (r.duplicate_of) out.push(`<span class="badge badge-amber" title="Another account asked for almost the same spot in the last 24 h">Possible duplicate of #${r.duplicate_of}</span>`);
  if (r.reject_reason) out.push(`<span class="badge badge-red" title="${esc(r.reject_reason)}">Rejected</span>`);
  return out.length ? `<div class="trust-badges">${out.join(" ")}</div>` : "";
}

// ---------- delivery monitor ----------------------------------------------
/** Proof of delivery at a glance: where it was confirmed, photo, resident's answer. */
function proofCell(d) {
  const p = d.proof;
  if (!p) return d.status === "fulfilled" ? '<span class="muted">none</span>' : "";
  const parts = [];
  if (p.on_site) parts.push(`<span class="badge badge-green" title="${p.distance_m != null ? Math.round(p.distance_m) + " m from the pin" : ""}">On site</span>`);
  else if (p.override_reason) parts.push(`<span class="badge badge-amber" title="${esc(p.override_reason)}">Off site${p.distance_m != null ? ` · ${Math.round(p.distance_m)} m` : ""}</span><div class="muted">${esc(p.override_reason)}</div>`);
  if (p.has_photo) parts.push(`<a href="/api/deliveries/${d.id}/proof/photo" target="_blank" rel="noopener">Photo</a>`);
  if (p.resident_response === "confirmed") parts.push('<span class="badge badge-green">Resident: received</span>');
  if (p.resident_response === "disputed") parts.push(`<span class="badge badge-red" title="${esc(p.resident_note || "")}">Disputed</span><div class="muted">${esc(p.resident_note || "")}</div>`);
  return parts.join(" ");
}

async function loadDeliveries() {
  setState("deliveries", "loading", "Loading deliveries…");
  try {
    const data = await getJSON("/api/admin/deliveries");
    const rows = data.deliveries || [];
    if (!rows.length) {
      setState("deliveries", "empty", "No deliveries yet",
        "Allocated tankers appear here with route and timestamps.");
      return;
    }
    $("deliveries-body").innerHTML = rows.map((d) => `
      <tr>
        <td class="mono">#${d.id}</td>
        <td class="mono">#${d.request_id}</td>
        <td class="mono">${esc(d.tanker_reg)}</td>
        <td>${litres(d.planned_volume_l)}</td>
        <td>${litres(d.allocated_volume_l)}${d.partial
          ? ' <span class="badge badge-yellow">partial</span>' : ""}</td>
        <td class="small">${d.route_distance_km != null
          ? `${Number(d.route_distance_km).toFixed(1)} km${d.route_duration_min != null ? `, ~${Math.round(d.route_duration_min)} min` : ""}<div class="muted">to ${esc(d.locality || "")}</div>` +
            (d.trip_size > 1 ? `<span class="badge badge-trip">Trip #${d.trip_id} · stop ${d.stop_seq}/${d.trip_size}</span>` : "")
          : "—"}</td>
        <td>${pill(d.status, "delivery")}</td>
        <td class="small">${when(d.assigned_at)}</td>
        <td class="small">${when(d.delivered_at)}</td>
        <td class="small">${proofCell(d)}</td>
        <td>${["prioritized", "dispatched", "en_route"].includes(d.status)
          ? `<button class="btn btn-danger btn-sm" type="button" data-cancel="${d.id}">Cancel</button>` : ""}</td>
      </tr>`).join("");
    showTable("deliveries");
    $("deliveries-body").querySelectorAll("[data-cancel]").forEach((b) => b.addEventListener("click", async () => {
      const reason = window.prompt(`Why cancel delivery #${b.dataset.cancel}? (e.g. tanker breakdown)`);
      if (!reason) return;
      b.disabled = true;
      try {
        await getJSON(`/api/admin/deliveries/${b.dataset.cancel}/cancel`, { method: "POST",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason }) });
        showAlert("page-alert", "success", `Delivery #${b.dataset.cancel} cancelled. The tanker is free and the request is back in the queue.`);
        await Promise.all([loadStats(), loadBoard(), loadQueue(), loadFleet(), loadDeliveries(), loadAudit(), loadMap()]);
      } catch (err) { showAlert("page-alert", "error", err.message); b.disabled = false; }
    }));
  } catch (err) {
    setState("deliveries", "error", "Couldn't load deliveries",
      err.message, loadDeliveries);
  }
}

// ---------- allocation ------------------------------------------------------
/** Render the {allocations, partial} response — partials are explicit. */
function renderAllocResult(data) {
  const box = $("alloc-result");
  const allocs = data.allocations || [];
  const partials = data.partial || [];
  box.classList.remove("hidden");
  if (!allocs.length && !partials.length) {
    box.className = "alert alert-info";
    box.textContent = "Nothing to allocate — no pending requests or " +
      "no available tankers.";
    return;
  }
  let html = `<div class="state-title">Allocation result</div>`;
  html += allocs.map((a) => {
    const covered = `${litres(a.allocated_l)} of ${litres(a.planned_l)} covered`;
    const pending = a.fulfilled
      ? "" : ` · <strong>${litres(a.pending_l)} pending</strong>`;
    const route = a.route_path
      ? ` · <span class="mono small">${esc(a.route_path)}` +
        (a.route_distance_km != null
          ? ` (${Number(a.route_distance_km).toFixed(1)} km)` : "") +
        `</span>`
      : "";
    return `<div>• Request #${a.request_id} → ` +
      `<span class="mono">${esc(a.tanker_reg)}</span>: ` +
      `${covered}${pending}${route}</div>`;
  }).join("");
  const trips = (data.trips || []).filter((t) => t.stops > 1);
  if (trips.length) {
    html += `<div style="margin-top:6px;"><strong>Shared loads:</strong> ` + trips.map((t) =>
      `${esc(t.tanker_reg)} carries ${litres(t.load_l)} of ${litres(t.capacity_l)} to ${t.stops} homes` +
      ` (${Number(t.route_km).toFixed(1)} km, ~${Math.round(t.route_min)} min)`).join("; ") + `</div>`;
  }
  if (partials.length) {
    html += `<div style="color:#b26a00;"><strong>⚠ ${partials.length}` +
      ` request(s) still pending</strong> — they stay on the ranked ` +
      `board for re-allocation.</div>`;
  }
  box.className = "alert alert-info";
  box.innerHTML = html;
}

const FIELD_ERROR_BOX = {
  request_id: "manual-request-error",
  tanker_id: "manual-tanker-error",
};

async function postAllocate(payload, button) {
  const originalLabel = button.textContent;
  button.disabled = true;
  button.textContent = "Allocating…";
  ["auto-error", "manual-request-error", "manual-tanker-error"]
    .forEach((id) => { $(id).textContent = ""; });
  showAlert("page-alert", "error", "");
  try {
    const data = await getJSON("/api/admin/allocate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    renderAllocResult(data);
    showAlert("page-alert", "success",
      `Allocation saved: ${(data.trips || []).length} tanker trip(s) covering ` +
      `${data.allocations.length} request(s).`);
    await Promise.all([
      loadStats(), loadBoard(), loadQueue(), loadFleet(), loadDeliveries(),
      loadAudit(), loadMap(),
    ]);
  } catch (err) {
    const boxId = err.field && FIELD_ERROR_BOX[err.field];
    if (boxId) {
      $(boxId).textContent = err.message;
    } else if (payload.mode === "auto") {
      $("auto-error").textContent = err.message;
    } else {
      showAlert("page-alert", "error", err.message);
    }
  } finally {
    button.textContent = originalLabel;
    button.disabled = false;
  }
}

function wireAllocationControls() {
  $("btn-auto").addEventListener("click", () => {
    postAllocate({ mode: "auto" }, $("btn-auto"));
  });

  $("btn-manual").addEventListener("click", () => {
    const requestSel = $("manual-request");
    const tankerSel = $("manual-tanker");
    let ok = true;
    $("manual-request-error").textContent = "";
    $("manual-tanker-error").textContent = "";
    if (!requestSel.value) {
      $("manual-request-error").textContent =
        "Select a request to allocate.";
      ok = false;
    }
    if (!tankerSel.value) {
      $("manual-tanker-error").textContent =
        "Select an available tanker.";
      ok = false;
    }
    if (!ok) return;
    postAllocate({
      mode: "manual",
      request_id: Number(requestSel.value),
      tanker_id: Number(tankerSel.value),
    }, $("btn-manual"));
  });
}

// ---------- CSV report export ----------------------------------------------
async function exportCsv() {
  const errorBox = $("report-error");
  const from = $("report-from").value;
  const to = $("report-to").value;
  errorBox.textContent = "";
  if (from && to && from > to) {
    errorBox.textContent = "From date must be on or before To date.";
    return;
  }
  const btn = $("btn-csv");
  const originalLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Exporting…";
  try {
    const params = new URLSearchParams();
    if (from) params.set("from", from);
    if (to) params.set("to", to);
    const qs = params.toString();
    const res = await fetch("/api/admin/report" + (qs ? "?" + qs : ""));
    if (!res.ok) {
      let message = `Export failed (HTTP ${res.status})`;
      try {
        const body = await res.json();
        if (body && body.error) message = body.error;
      } catch (_) {
        /* non-JSON error body */
      }
      throw new Error(message);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "aquapriority-report.csv";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
  } catch (err) {
    errorBox.textContent = err.message;
  } finally {
    btn.textContent = originalLabel;
    btn.disabled = false;
  }
}

// ---------- Add Tanker Modal -----------------------------------------------
function showAddTankerModal() {
  $("tanker-operator").innerHTML = `<option value="">— none —</option>` + operators
    .filter((o) => o.active).map((o) => `<option value="${o.id}">${esc(o.full_name)}</option>`).join("");
  $("card-add-tanker").classList.remove("hidden");
  $("tanker-reg").focus();
  clearTankerFormErrors();
}
function hideAddTankerModal() {
  $("card-add-tanker").classList.add("hidden");
  clearTankerForm();
}
function clearTankerForm() {
  ["tanker-reg", "tanker-capacity", "tanker-driver", "tanker-base"].forEach(id => $(id).value = "");
  $("tanker-base").value = "depot";
}
function clearTankerFormErrors() {
  ["tanker-reg-error", "tanker-capacity-error", "tanker-save-error"].forEach(id => $(id).textContent = "");
}

async function saveTanker() {
  clearTankerFormErrors();
  const reg_no = $("tanker-reg").value.trim();
  const capacity_l = parseInt($("tanker-capacity").value, 10);
  const driver_name = $("tanker-driver").value.trim() || null;
  const base_node = $("tanker-base").value.trim() || "depot";

  let ok = true;
  if (!reg_no) {
    $("tanker-reg-error").textContent = "Registration number is required.";
    ok = false;
  }
  if (!capacity_l || capacity_l <= 0) {
    $("tanker-capacity-error").textContent = "Capacity must be a positive number.";
    ok = false;
  }
  if (!ok) return;

  const btn = $("btn-save-tanker");
  const originalLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Saving…";

  try {
    const data = await getJSON("/api/admin/fleet", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reg_no, capacity_l, driver_name, base_node,
        operator_id: $("tanker-operator").value ? Number($("tanker-operator").value) : null }),
    });
    showAlert("page-alert", "success", `Tanker ${data.tanker.reg_no} added.`);
    hideAddTankerModal();
    await Promise.all([loadStats(), loadFleet(), loadDeliveries(), loadMap()]);
  } catch (err) {
    if (err.field === "reg_no") {
      $("tanker-reg-error").textContent = err.message;
    } else if (err.field === "capacity_l") {
      $("tanker-capacity-error").textContent = err.message;
    } else {
      $("tanker-save-error").textContent = err.message;
    }
  } finally {
    btn.textContent = originalLabel;
    btn.disabled = false;
  }
}

function wireAddTankerControls() {
  $("btn-add-tanker").addEventListener("click", showAddTankerModal);
  $("btn-cancel-tanker").addEventListener("click", hideAddTankerModal);
  $("btn-save-tanker").addEventListener("click", saveTanker);
}

// ---------- operators ------------------------------------------------------
let operators = [];

async function loadOperators() {
  setState("ops", "loading", "Loading operators…");
  try {
    const data = await getJSON("/api/admin/operators");
    operators = data.operators || [];
    if (!operators.length) {
      setState("ops", "empty", "No operators yet",
        "Add a driver account above, then assign it to a tanker in the Fleet table.");
      return;
    }
    $("ops-body").innerHTML = operators.map((o) => `
      <tr>
        <td>${esc(o.full_name)}</td>
        <td class="mono">${esc(o.username)}</td>
        <td>${esc(o.phone || "—")}</td>
        <td>${o.active ? '<span class="badge badge-green">active</span>' : '<span class="badge">disabled</span>'}</td>
        <td><button class="btn btn-secondary btn-sm op-toggle" data-id="${o.id}" data-active="${o.active ? 1 : 0}" type="button">
          ${o.active ? "Disable" : "Enable"}</button></td>
      </tr>`).join("");
    showTable("ops");
    $("ops-body").querySelectorAll(".op-toggle").forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        await getJSON(`/api/admin/operators/${b.dataset.id}`, { method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ active: b.dataset.active !== "1" }) });
        await loadOperators(); loadFleet();
      } catch (err) { showAlert("ops-alert", "error", err.message); b.disabled = false; }
    }));
  } catch (err) {
    setState("ops", "error", "Couldn't load operators", err.message, loadOperators);
  }
}

async function createOperator(e) {
  e.preventDefault();
  const body = {
    full_name: $("op-full_name").value.trim(), username: $("op-username").value.trim(),
    password: $("op-password").value, phone: $("op-phone").value.trim(),
  };
  try {
    await getJSON("/api/admin/operators", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    showAlert("ops-alert", "success", `Operator ${body.username} created. Assign them a tanker in the Fleet table.`);
    $("op-form").reset();
    await loadOperators(); loadFleet();
  } catch (err) { showAlert("ops-alert", "error", err.message); }
}

// ---------- live map -------------------------------------------------------
let adminMap = null;
let mapLayer = null;
let mapData = null;
let mapFitted = false;

async function loadMap() {
  if (!window.AquaMaps || !AquaMaps.available || !$("admin-map")) return;
  if (!adminMap) {
    adminMap = AquaMaps.createMap($("admin-map"), { zoom: 13 });
    mapLayer = L.layerGroup().addTo(adminMap);
    adminMap.on("click", onMapClickMove);
  }
  try { mapData = await getJSON("/api/admin/map"); }
  catch (err) { $("move-hint").textContent = "Map data unavailable: " + err.message; return; }
  mapLayer.clearLayers();
  const fitList = [];
  const d = mapData.depot;
  L.marker([d.lat, d.lng], { icon: L.divIcon({ className: "",
    html: '<div class="depot-icon" style="width:26px;height:22px">D</div>', iconSize: [26, 22], iconAnchor: [13, 11] }) })
    .bindPopup(`<strong>${esc(d.name)}</strong><br>Depot`).addTo(mapLayer);
  fitList.push([d.lat, d.lng]);
  mapData.localities.forEach((l) => {
    if (l.lat == null) return;
    L.circleMarker([l.lat, l.lng], { radius: 3, color: "#5b7182", weight: 1, fillColor: "#fff", fillOpacity: 1 })
      .bindTooltip(esc(l.name), { permanent: true, direction: "right", className: "loc-label", offset: [4, 0] })
      .addTo(mapLayer);
  });
  mapData.deliveries.forEach((del) => {
    const line = AquaMaps.drawRoute(mapLayer, del.route_geometry, { weight: 4,
      color: del.status === "prioritized" ? "#78909c" : "#1565c0",
      estimate: (del.route_provider || "").startsWith("estimate") });
    if (line) line.bindPopup(`Delivery #${del.id} · ${esc(del.tanker_reg)} → ${esc(del.locality)}<br>` +
      `${del.route_distance_km ?? "?"} km · ~${del.route_duration_min != null ? Math.round(del.route_duration_min) : "?"} min · ${esc(del.status)}`);
  });
  mapData.requests.forEach((r) => {
    const m = L.circleMarker([r.lat, r.lng], { radius: 9, weight: 2, color: "#fff",
      fillColor: AquaMaps.priorityColor(r.priority_score), fillOpacity: 0.95 })
      .bindPopup(`<strong>Request #${r.id}</strong> · ${esc(r.locality)}<br>` +
        `Priority ${r.priority_score ?? "—"} · ${litres(r.required_volume_l)}<br>` +
        `${esc(r.vulnerability)} · ${esc(r.status)}` +
        (r.address ? `<br><span class="small">${esc(r.address)}</span>` : "") +
        (r.exact ? "" : `<br><em class="small">approximate (locality centre)</em>`))
      .addTo(mapLayer);
    fitList.push([r.lat, r.lng]);
  });
  mapData.tankers.forEach((t) => {
    const live = t.current_lat != null && t.location_updated_at;
    const lat = live ? t.current_lat : t.base_lat;
    const lng = live ? t.current_lng : t.base_lng;
    if (lat == null) return;
    L.marker([lat, lng], { icon: AquaMaps.tankerIcon(String(Math.round(t.capacity_l / 1000)) + "k", !!live) })
      .bindPopup(`<strong>${esc(t.reg_no)}</strong> · ${litres(t.capacity_l)}<br>${esc(t.status)}` +
        `${t.operator_name ? " · " + esc(t.operator_name) : ""}` +
        (live ? `<br>GPS ${esc(t.location_updated_at)} UTC` : "<br>at base"))
      .addTo(mapLayer);
    fitList.push([lat, lng]);
  });
  if (!mapFitted) { AquaMaps.fit(adminMap, fitList, 14); mapFitted = true; }
  fillMoveTargets();
}

function fillMoveTargets() {
  const sel = $("move-target");
  const keep = sel.value;
  sel.innerHTML = `<option value="">— pick a locality or tanker base —</option>` +
    `<optgroup label="Localities">` + mapData.localities.map((l) =>
      `<option value="loc:${l.id}">${esc(l.name)}</option>`).join("") + `</optgroup>` +
    `<optgroup label="Tanker bases">` + mapData.tankers.map((t) =>
      `<option value="tanker:${t.id}">${esc(t.reg_no)}</option>`).join("") + `</optgroup>`;
  sel.value = keep;
  // Keep a "Location saved." / error message; only prompt while a target is picked.
  if (sel.value) $("move-hint").textContent = "Now click the correct spot on the map.";
}

async function onMapClickMove(e) {
  const target = $("move-target").value;
  if (!target) return;
  const [kind, id] = target.split(":");
  const lat = +e.latlng.lat.toFixed(6), lng = +e.latlng.lng.toFixed(6);
  try {
    if (kind === "loc") {
      await getJSON(`/api/admin/localities/${id}`, { method: "PATCH",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lat, lng }) });
    } else {
      await getJSON(`/api/admin/fleet/${id}`, { method: "PATCH",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ base_lat: lat, base_lng: lng }) });
    }
    $("move-target").value = "";
    $("move-hint").textContent = "Location saved.";
    loadMap();
  } catch (err) { $("move-hint").textContent = err.message; }
}

// ---------- shortage heatmap ------------------------------------------------
let heat = null;

async function loadHeatmap() {
  const days = $("heat-range").value;
  const panel = $("heat-panel");
  if (!days || !adminMap) {
    if (heat) { adminMap.removeLayer(heat); heat = null; }
    panel.classList.add("hidden");
    return;
  }
  try {
    const data = await getJSON(`/api/admin/heatmap?days=${days}`);
    if (!heat) heat = AquaMaps.heatLayer(data.points).addTo(adminMap);
    else heat.setPoints(data.points);
    panel.classList.remove("hidden");
    const span = { 7: "7 days", 30: "30 days", 90: "90 days", 365: "year" }[days];
    $("heat-summary").textContent = data.count
      ? `${data.count} request${data.count === 1 ? "" : "s"} in the last ${span}. Where shortages come up most:`
      : `No requests in the last ${span}.`;
    $("heat-list").innerHTML = data.localities.map((l) =>
      `<li><strong>${esc(l.name)}</strong> · ${l.requests} request${l.requests === 1 ? "" : "s"}, ${litres(l.litres)}</li>`).join("");
  } catch (err) {
    $("heat-summary").textContent = "Heatmap unavailable: " + err.message;
    panel.classList.remove("hidden");
  }
}

// ---------- boot -----------------------------------------------------------
document.addEventListener("DOMContentLoaded", () => {
  refreshManualOptions();
  wireAllocationControls();
  wireAddTankerControls();
  $("btn-csv").addEventListener("click", exportCsv);
  $("op-form").addEventListener("submit", createOperator);
  $("board-closed").addEventListener("change", loadBoard);
  $("btn-auto-top").addEventListener("click", () => $("btn-auto").click());
  // Highlight the section in view in the rail.
  const railLinks = [...document.querySelectorAll(".rail a")];
  if ("IntersectionObserver" in window) {
    const io = new IntersectionObserver((entries) => {
      entries.forEach((e) => {
        if (!e.isIntersecting) return;
        railLinks.forEach((a) => a.classList.toggle("on", a.getAttribute("href") === "#" + e.target.id));
      });
    }, { rootMargin: "-90px 0px -60% 0px" });
    railLinks.forEach((a) => { const t = document.querySelector(a.getAttribute("href")); if (t) io.observe(t); });
  }
  $("heat-range").addEventListener("change", loadHeatmap);
  $("move-target").addEventListener("change", () => {
    $("move-hint").textContent = $("move-target").value ? "Now click the correct spot on the map." : "";
  });
  setInterval(() => { if (!document.hidden) { loadMap(); loadStats(); } }, 20000);
  loadOperators().then(loadFleet);
  Promise.all([
    loadStats(), loadBoard(), loadQueue(), loadDeliveries(),
    loadAudit(), loadMap(),
  ]).catch(() => {
    /* every loader already renders its own error state */
  });
});
