// Poll /api/sensor/latest every 5 seconds and render Streetlight Status cards
document.addEventListener("DOMContentLoaded", function () {
  const grid = document.getElementById("streetlight-grid");
  if (!grid) return;

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  async function loadStreetlightStatus() {
    try {
      const response = await fetch("/api/sensor/latest");
      if (!response.ok) {
        throw new Error("Failed to fetch streetlight readings");
      }
      const data = await response.json();
      const readings = data.readings || [];

      if (readings.length === 0) {
        grid.innerHTML = '<p class="hint" style="margin:0;">No streetlight readings received yet.</p>';
        return;
      }

      grid.innerHTML = readings
        .map(function (item) {
          const isFault = String(item.status).toUpperCase() === "FAULT";
          const cardClass = isFault ? "light-fault" : "light-ok";
          const badgeClass = isFault ? "light-badge-fault" : "light-badge-ok";
          const label = isFault ? "FAULT" : "OK";

          return `
            <div class="light-card ${cardClass}">
              <div class="light-header">
                <span class="light-title">${escapeHtml(item.light_id)}</span>
                <span class="status-pill ${badgeClass}">${label}</span>
              </div>
              <div class="light-meta">LDR value: ${escapeHtml(item.ldr_value)}</div>
              <div class="light-meta">Last reading: ${escapeHtml(item.created_at || "-")}</div>
            </div>
          `;
        })
        .join("");
    } catch (err) {
      grid.innerHTML = `<p class="hint" style="margin:0;">Unable to load streetlight status.</p>`;
    }
  }

  // Initial load + poll every 5 seconds
  loadStreetlightStatus();
  setInterval(loadStreetlightStatus, 5000);
});
