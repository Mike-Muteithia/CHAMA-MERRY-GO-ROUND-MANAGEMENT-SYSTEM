(function () {
  const STORAGE_KEY = "chama_offline_contrib_queue_v1";

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(function () {});
  }

  function getQueue() {
    try {
      return JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
    } catch (e) {
      return [];
    }
  }

  function saveQueue(items) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(items));
    renderOfflineState();
  }

  function generateUUID() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (c) {
      const r = (Math.random() * 16) | 0;
      const v = c === "x" ? r : (r & 0x3) | 0x8;
      return v.toString(16);
    });
  }

  function renderOfflineState() {
    const banner = document.getElementById("offline-global-banner");
    const countBadge = document.getElementById("offline-queue-count");
    const syncBtn = document.getElementById("sync-now-btn");
    const queue = getQueue();

    if (banner) {
      if (!navigator.onLine || queue.length > 0) {
        banner.classList.remove("d-none");
      } else {
        banner.classList.add("d-none");
      }
    }
    if (countBadge) {
      countBadge.textContent = queue.length;
    }
    if (syncBtn) {
      syncBtn.disabled = !navigator.onLine || queue.length === 0;
    }
  }

  async function syncQueue() {
    const queue = getQueue();
    if (!navigator.onLine || queue.length === 0) return;

    const csrfMeta = document.querySelector('meta[name="csrf-token"]');
    const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";

    try {
      const resp = await fetch("/api/contributions/sync", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify({ items: queue }),
      });

      if (!resp.ok) return;
      const data = await resp.json();

      const doneUUIDs = new Set([
        ...(data.synced || []).map((x) => x.client_offline_uuid),
        ...(data.duplicates || []).map((x) => x.client_offline_uuid),
      ]);

      const remaining = queue.filter((item) => !doneUUIDs.has(item.client_offline_uuid));
      saveQueue(remaining);

      const statusBox = document.getElementById("offline-sync-feedback");
      if (statusBox) {
        statusBox.classList.remove("d-none");
        statusBox.textContent =
          `Sync complete: ${(data.synced || []).length} uploaded, ` +
          `${(data.duplicates || []).length} duplicates skipped, ` +
          `${(data.errors || []).length} errors.`;
      }
      if ((data.synced || []).length > 0) {
        setTimeout(() => window.location.reload(), 1200);
      }
    } catch (e) {
      renderOfflineState();
    }
  }

  // Intercept Treasurer Contribution Form ONLY when offline
  const form = document.getElementById("contribution-entry-form");
  if (form) {
    form.addEventListener("submit", function (evt) {
      if (navigator.onLine) return; // Normal server POST when online

      evt.preventDefault();
      const fd = new FormData(form);
      const memberId = fd.get("member_id");
      const amount = fd.get("amount");
      if (!memberId || !amount) {
        alert("Select a member and enter an amount first.");
        return;
      }

      const entry = {
        client_offline_uuid: generateUUID(),
        cycle_id: fd.get("cycle_id"),
        period_number: fd.get("period_number"),
        member_id: memberId,
        amount: amount,
        payment_method: fd.get("payment_method") || "CASH",
        mpesa_ref: fd.get("mpesa_ref") || "",
        saved_at: new Date().toISOString(),
      };

      const queue = getQueue();
      queue.push(entry);
      saveQueue(queue);

      const feedback = document.getElementById("offline-sync-feedback");
      if (feedback) {
        feedback.classList.remove("d-none");
        feedback.textContent =
          `Saved offline (LOCAL-SYNC-PENDING). Queue count: ${queue.length}. Will auto-sync when online.`;
      }
    });
  }

  const syncBtn = document.getElementById("sync-now-btn");
  if (syncBtn) {
    syncBtn.addEventListener("click", syncQueue);
  }

  window.addEventListener("online", function () {
    renderOfflineState();
    syncQueue();
  });
  window.addEventListener("offline", renderOfflineState);
  document.addEventListener("DOMContentLoaded", renderOfflineState);
})();
