// Capture browser GPS coordinates into hidden latitude/longitude fields
document.addEventListener("DOMContentLoaded", function () {
  const locateBtn = document.getElementById("use-location-btn");
  const latInput = document.getElementById("latitude");
  const lngInput = document.getElementById("longitude");
  const statusEl = document.getElementById("geo-status");

  if (!locateBtn) return;

  locateBtn.addEventListener("click", function () {
    if (!navigator.geolocation) {
      statusEl.textContent = "Geolocation is not supported by your browser.";
      statusEl.className = "geo-status err";
      return;
    }

    statusEl.textContent = "Getting your location...";
    statusEl.className = "geo-status";

    navigator.geolocation.getCurrentPosition(
      function (position) {
        const lat = position.coords.latitude.toFixed(6);
        const lng = position.coords.longitude.toFixed(6);
        latInput.value = lat;
        lngInput.value = lng;
        statusEl.textContent = `GPS captured (${lat}, ${lng})`;
        statusEl.className = "geo-status ok";
      },
      function () {
        statusEl.textContent = "Could not get GPS location. Please type the address above.";
        statusEl.className = "geo-status err";
      },
      { enableHighAccuracy: true, timeout: 10000 }
    );
  });
});
