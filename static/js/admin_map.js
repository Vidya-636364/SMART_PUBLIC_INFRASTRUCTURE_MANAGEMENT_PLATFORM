// Live Leaflet map (OpenStreetMap) + Chart.js analytics polling /api/map-data every 5s
document.addEventListener("DOMContentLoaded", function () {
  const mapEl = document.getElementById("admin-map");
  if (!mapEl) return;

  const map = L.map("admin-map").setView([13.2152, 74.7434], 15);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap contributors",
  }).addTo(map);

  const markersLayer = L.layerGroup().addTo(map);
  let hasFittedBounds = false;

  let typeStatusChart = null;
  let historyChart = null;
  let workloadChart = null;

  function esc(v) {
    return String(v ?? "").replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function poleColor(status) {
    if (status === "Faulty") return "#dc3545";
    if (status === "Offline") return "#6c757d";
    return "#198754";
  }

  function potholeIcon(status) {
    const bg = status === "Verified" ? "#198754" : "#fd7e14";
    return L.divIcon({
      className: "pothole-marker-wrap",
      html: `<div class="pothole-marker" style="background:${bg};">P</div>`,
      iconSize: [26, 26],
      iconAnchor: [13, 13],
    });
  }

  function updateSummary(summary) {
    document.getElementById("stat-total-poles").textContent = summary.total_poles ?? 0;
    document.getElementById("stat-faulty-poles").textContent = summary.faulty_poles ?? 0;
    document.getElementById("stat-offline-poles").textContent = summary.offline_poles ?? 0;
    document.getElementById("stat-open-tickets").textContent = summary.open_tickets ?? 0;
    document.getElementById("stat-avg-repair").textContent =
      summary.avg_repair_time_min === null || summary.avg_repair_time_min === undefined
        ? "-"
        : summary.avg_repair_time_min + " min";
  }

  function renderMarkers(poles, potholes) {
    markersLayer.clearLayers();
    const bounds = [];

    poles.forEach(function (p) {
      if (p.latitude === null || p.longitude === null) return;
      const color = poleColor(p.status);
      const ticketLink = p.open_ticket_id
        ? `<a href="/admin/complaint/${p.open_ticket_id}">View Ticket #${p.open_ticket_id} (${esc(p.open_ticket_status)})</a>`
        : `<a href="/admin/poles">Manage Pole</a>`;

      const popupHtml = `
        <strong>${esc(p.pole_code)}</strong> (${esc(p.location)})<br>
        Status: <b>${esc(p.status)}</b><br>
        Last heartbeat: ${esc(p.last_heartbeat || "Never")}<br>
        Fault type: ${esc(p.open_fault_type || "None")}<br>
        ${ticketLink}
      `;

      const marker = L.circleMarker([p.latitude, p.longitude], {
        radius: 10,
        color: "#ffffff",
        weight: 2,
        fillColor: color,
        fillOpacity: 0.9,
      }).bindPopup(popupHtml);
      markersLayer.addLayer(marker);
      bounds.push([p.latitude, p.longitude]);
    });

    potholes.forEach(function (ph) {
      if (ph.latitude === null || ph.longitude === null) return;
      const popupHtml = `
        <strong>Pothole Ticket #${ph.id}</strong><br>
        Status: <b>${esc(ph.status)}</b><br>
        Fault type: ${esc(ph.fault_type)}<br>
        Location: ${esc(ph.location || "-")}<br>
        <a href="/admin/complaint/${ph.id}">View Ticket #${ph.id}</a>
      `;
      const marker = L.marker([ph.latitude, ph.longitude], {
        icon: potholeIcon(ph.status),
      }).bindPopup(popupHtml);
      markersLayer.addLayer(marker);
      bounds.push([ph.latitude, ph.longitude]);
    });

    if (!hasFittedBounds && bounds.length > 0) {
      map.fitBounds(bounds, { padding: [30, 30], maxZoom: 16 });
      hasFittedBounds = true;
    }
  }

  function renderCharts(analytics) {
    if (typeof Chart === "undefined") return;

    const statuses = ["Detected", "Assigned", "In Progress", "Repaired", "Verified"];
    const statusColors = ["#dc3545", "#ffc107", "#0d6efd", "#0dcaf0", "#198754"];
    const categories = ["pothole", "streetlight", "other"];
    const byType = analytics.by_type_status || {};

    const typeDatasets = statuses.map(function (st, idx) {
      return {
        label: st,
        data: categories.map(function (c) {
          return (byType[c] && byType[c][st]) || 0;
        }),
        backgroundColor: statusColors[idx],
      };
    });

    if (typeStatusChart) {
      typeStatusChart.data.datasets = typeDatasets;
      typeStatusChart.update();
    } else {
      typeStatusChart = new Chart(document.getElementById("chart-type-status"), {
        type: "bar",
        data: { labels: ["Pothole", "Streetlight", "Other"], datasets: typeDatasets },
        options: { responsive: true, scales: { x: { stacked: true }, y: { stacked: true, beginAtZero: true } } },
      });
    }

    const hist = analytics.fault_history || [];
    const hLabels = hist.map((r) => r.day);
    const hPotholes = hist.map((r) => r.potholes);
    const hLights = hist.map((r) => r.streetlights);

    if (historyChart) {
      historyChart.data.labels = hLabels;
      historyChart.data.datasets[0].data = hPotholes;
      historyChart.data.datasets[1].data = hLights;
      historyChart.update();
    } else {
      historyChart = new Chart(document.getElementById("chart-fault-history"), {
        type: "line",
        data: {
          labels: hLabels,
          datasets: [
            { label: "Potholes", data: hPotholes, borderColor: "#fd7e14", backgroundColor: "#fd7e14", tension: 0.25 },
            { label: "Streetlights", data: hLights, borderColor: "#0f62fe", backgroundColor: "#0f62fe", tension: 0.25 },
          ],
        },
        options: { responsive: true, scales: { y: { beginAtZero: true } } },
      });
    }

    const work = analytics.technician_workload || [];
    const wLabels = work.map((w) => w.name);
    const wOpen = work.map((w) => w.open_count);
    const wDone = work.map((w) => w.completed_count);

    if (workloadChart) {
      workloadChart.data.labels = wLabels;
      workloadChart.data.datasets[0].data = wOpen;
      workloadChart.data.datasets[1].data = wDone;
      workloadChart.update();
    } else {
      workloadChart = new Chart(document.getElementById("chart-tech-workload"), {
        type: "bar",
        data: {
          labels: wLabels,
          datasets: [
            { label: "Open", data: wOpen, backgroundColor: "#ffc107" },
            { label: "Completed (Verified)", data: wDone, backgroundColor: "#198754" },
          ],
        },
        options: { responsive: true, scales: { y: { beginAtZero: true } } },
      });
    }
  }

  async function refreshMapData() {
    const statusEl = document.getElementById("map-status");
    try {
      const res = await fetch("/api/map-data");
      if (res.status === 401) {
        window.location = "/admin/login";
        return;
      }
      if (!res.ok) throw new Error("Failed to fetch map data");
      const data = await res.json();

      updateSummary(data.summary || {});
      renderMarkers(data.poles || [], data.potholes || []);
      renderCharts(data.analytics || {});
      statusEl.textContent = `Last updated: ${new Date().toLocaleTimeString()} (poles: ${(data.poles || []).length}, potholes: ${(data.potholes || []).length})`;
    } catch (err) {
      statusEl.textContent = "Unable to refresh live map data.";
    }
  }

  refreshMapData();
  setInterval(refreshMapData, 5000);
});
