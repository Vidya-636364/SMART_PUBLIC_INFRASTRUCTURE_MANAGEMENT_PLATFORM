// Auto-refresh /track results every 10 seconds from /api/track
document.addEventListener("DOMContentLoaded", function () {
  const container = document.getElementById("track-results");
  if (!container) return;

  const query = container.dataset.query || "";
  if (!query) return;

  const syncLabel = document.getElementById("track-sync-status");

  function esc(v) {
    return String(v ?? "").replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function statusClass(st) {
    return "status-" + String(st || "").replace(/\s+/g, "-");
  }

  function renderResults(complaints) {
    if (!complaints || complaints.length === 0) {
      container.innerHTML = `<p class="subtitle" style="margin-top: 16px;">No complaints found matching "${esc(query)}".</p>`;
      return;
    }

    const rowsHtml = complaints
      .map(function (item) {
        const photos = [];
        if (item.image_url) {
          photos.push(`
            <div class="photo-slot">
              <span class="hint">Before</span>
              <a href="${esc(item.image_url)}" target="_blank">
                <img src="${esc(item.image_url)}" alt="Before repair photo" class="thumb">
              </a>
            </div>`);
        }
        if (item.repair_image_url) {
          photos.push(`
            <div class="photo-slot">
              <span class="hint">After</span>
              <a href="${esc(item.repair_image_url)}" target="_blank">
                <img src="${esc(item.repair_image_url)}" alt="After repair photo" class="thumb">
              </a>
            </div>`);
        }
        const photoBlock = photos.length ? photos.join("") : '<span class="hint">No photo</span>';

        const verifiedBanner =
          item.status === "Verified"
            ? `<div class="alert alert-success" style="margin: 8px 0 0; padding: 8px 10px; font-size: 0.86rem;" role="status">
                 <strong>Fixed and verified</strong> &mdash; your reported issue has been resolved and closed.
               </div>`
            : "";

        const timelineItems = (item.history || [])
          .map(function (ev) {
            const fromPart = ev.old_status ? `<span class="hint">(from ${esc(ev.old_status)})</span>` : "";
            return `
              <li class="timeline-item">
                <strong>${esc(ev.new_status)}</strong> ${fromPart}
                <div class="hint">by ${esc(ev.changed_by_role)} &bull; ${esc(ev.changed_at || "")}</div>
              </li>`;
          })
          .join("");

        return `
          <tr>
            <td data-label="ID">#${item.id}</td>
            <td data-label="Category">
              <strong>${esc(item.category ? item.category.charAt(0).toUpperCase() + item.category.slice(1) : "")}</strong>
              ${item.fault_type ? `<br><span class="hint">${esc(item.fault_type)}</span>` : ""}
              ${item.pole_code ? `<br><span class="hint">Pole: ${esc(item.pole_code)}</span>` : ""}
            </td>
            <td data-label="Details">
              ${esc(item.description)}
              ${item.location ? `<br><span class="hint">${esc(item.location)}</span>` : ""}
              ${item.technician_name ? `<br><span class="hint">Technician: <strong>${esc(item.technician_name)}</strong></span>` : ""}
              ${item.tech_note ? `<br><span class="hint">Remark: ${esc(item.tech_note)}</span>` : ""}
            </td>
            <td data-label="Photos">
              <div class="photo-pair">${photoBlock}</div>
            </td>
            <td data-label="Status &amp; Timeline">
              <span class="status-pill ${statusClass(item.status)}">${esc(item.status)}</span>
              ${verifiedBanner}
              ${item.repaired_at ? `<div class="hint">Repaired: ${esc(item.repaired_at)}</div>` : ""}
              ${item.verified_at ? `<div class="hint">Verified: ${esc(item.verified_at)}</div>` : ""}
              ${timelineItems ? `<ul class="timeline">${timelineItems}</ul>` : ""}
            </td>
            <td data-label="Date">${esc(item.created_at || "")}</td>
          </tr>`;
      })
      .join("");

    container.innerHTML = `
      <div class="table-wrap">
        <table class="data-table mobile-cards">
          <thead>
            <tr>
              <th>ID</th>
              <th>Category</th>
              <th>Details</th>
              <th>Photos</th>
              <th>Status &amp; Timeline</th>
              <th>Date</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>`;
  }

  async function refreshTrack() {
    try {
      const res = await fetch("/api/track?q=" + encodeURIComponent(query));
      if (!res.ok) return;
      const data = await res.json();
      renderResults(data.complaints || []);
      if (syncLabel) {
        syncLabel.textContent = `Auto-refreshing every 10s (last checked ${new Date().toLocaleTimeString()})`;
      }
    } catch (e) {
      // Keep existing rendered content if transient network error occurs
    }
  }

  setInterval(refreshTrack, 10000);
});
