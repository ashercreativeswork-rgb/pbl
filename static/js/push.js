/* "Turn on alerts": subscribes this device to browser push notifications.
   Hidden when the browser can't do push or the server has no VAPID keys. */
(function () {
  const btn = document.getElementById("push-btn");
  if (!btn || !("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) return;

  const b64ToBytes = (b64) => {
    const pad = "=".repeat((4 - (b64.length % 4)) % 4);
    const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  };
  const post = (url, body) => fetch(url, {
    method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
    body: JSON.stringify(body || {}),
  });

  function show(on, text) {
    btn.classList.remove("hidden");
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.classList.toggle("push-on", on);
    const label = text || (on ? "Alerts on" : "Turn on alerts");
    btn.querySelector(".push-label").textContent = label;
    btn.setAttribute("aria-label", label);
  }

  async function init() {
    let key;
    try {
      const res = await fetch("/api/push/key", { credentials: "same-origin" });
      key = await res.json();
    } catch (e) { return; }
    if (!key.enabled) return;
    const reg = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
    let sub = await reg.pushManager.getSubscription();
    if (sub && Notification.permission === "granted") {
      post("/api/push/subscribe", sub.toJSON());   // re-link to whoever is signed in now
      show(true);
    } else if (Notification.permission === "denied") {
      show(false, "Alerts blocked");
      btn.title = "Notifications are blocked for this site in your browser settings.";
    } else {
      show(false);
    }

    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        sub = await reg.pushManager.getSubscription();
        if (sub && btn.getAttribute("aria-pressed") === "true") {
          await post("/api/push/unsubscribe", { endpoint: sub.endpoint });
          await sub.unsubscribe();
          show(false);
          return;
        }
        const perm = await Notification.requestPermission();
        if (perm !== "granted") { show(false, perm === "denied" ? "Alerts blocked" : "Turn on alerts"); return; }
        sub = sub || await reg.pushManager.subscribe({
          userVisibleOnly: true, applicationServerKey: b64ToBytes(key.public_key) });
        const res = await post("/api/push/subscribe", sub.toJSON());
        if (!res.ok) throw new Error("server refused");
        show(true);
        post("/api/push/test");
      } catch (e) {
        show(false, "Alerts unavailable");
        btn.title = "This browser couldn't turn on notifications. On iPhone, add AquaPriority to your Home Screen first.";
      } finally {
        btn.disabled = false;
      }
    });
  }
  init();
})();
