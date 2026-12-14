# System Evaluation & Test Plan

This test plan covers end-to-end functional, AI detection, hardware fault-engine, and workflow verification tests for the **Smart Public Infrastructure Management Platform**.

## Reference Thresholds & Rules
- **Fault Engine (`fault_engine.py`):**
  - `LUX_MIN = 20.0`, `LUX_HIGH = 30.0`
  - `CURRENT_MIN = 0.05 A`, `CURRENT_ON_MIN = 0.15 A`, `CURRENT_MAX = 1.50 A`
- **Heartbeat Monitor (`app.py`):** Checks every `10s`; marks poles `Offline` if `last_heartbeat` is older than `30s`.
- **YOLOv8 Pothole Detector (`detect.py` / `.env`):** `POTHOLE_CONF_THRESHOLD = 0.4`, `STRICT_VALIDATION = true`, `RATE_LIMIT_PER_HOUR = 5`.
- **Auto-Verification (`app.py`):**
  - **Streetlights:** `VERIFY_CONSECUTIVE_READINGS = 3` normal readings while ticket is `Repaired` -> `Verified`.
  - **Potholes:** After-repair photo passes YOLOv8 with no pothole detected -> `Verified`.
- **Allowed Ticket Transitions:** `Detected` -> `Assigned` (Admin) -> `In Progress` -> `Repaired` (Technician) -> `Verified` (System / Admin).

---

## 1. Streetlight Fault Detection Test Cases

| ID | Fault Type | Preconditions | Test Input / Steps | Expected Result | Status |
|----|-----------|---------------|--------------------|-----------------|--------|
| **TC-SL-01** | Healthy Pole (`OK`) | `POLE-001` registered in `poles`, Flask + Mosquitto running | Run `python simulate_pole.py --pole POLE-001 --fault none --mqtt --count 1` (`lamp_cmd=1, lux=85.0, current=0.45, is_daytime=false`) | `sensor_readings` inserts row with `fault_type=NULL`; `poles.status='OK'`; `poles.last_heartbeat` updated; no ticket created. | Pending |
| **TC-SL-02** | Lamp Failure (`LAMP_FAILURE`) | `POLE-001` is `OK` with no open ticket | Run `python simulate_pole.py --pole POLE-001 --fault lamp_failure --mqtt --count 1` (`lamp_cmd=1, lux=4.0, current=0.01`) | `evaluate()` returns `LAMP_FAILURE`; `poles.status='Faulty'`; new `streetlight` complaint created (`status='Detected'`, `source='sensor'`); `ticket_history` logs `None -> Detected (sensor)`. | Pending |
| **TC-SL-03** | Wiring / Power Fault (`WIRING_POWER_FAULT`) | `POLE-002` is `OK` with no open ticket | Run `python simulate_pole.py --pole POLE-002 --fault wiring --mqtt --count 1` (`lamp_cmd=1, lux=12.0, current=2.40`) | `evaluate()` returns `WIRING_POWER_FAULT` (`current > CURRENT_MAX`); `poles.status='Faulty'`; new complaint created with `fault_type='WIRING_POWER_FAULT'`. | Pending |
| **TC-SL-04** | Stuck-ON Fault (`STUCK_ON`) | `POLE-003` is `OK` with no open ticket | Run `python simulate_pole.py --pole POLE-003 --fault stuck_on --mqtt --count 1` (`lamp_cmd=0, lux=85.0, current=0.45`) | `evaluate()` returns `STUCK_ON` (OFF/daytime with `lux >= 30.0` and `current >= 0.05`); `poles.status='Faulty'`; new complaint created with `fault_type='STUCK_ON'`. | Pending |
| **TC-SL-05** | Offline Pole (`POLE_OFFLINE`) | `POLE-001` has `last_heartbeat` recorded and no open ticket | Run `python simulate_pole.py --pole POLE-001 --fault offline --mqtt` (sends 1 heartbeat then waits 35s) | After `30s`, `heartbeat_monitor_loop` marks `POLE-001` as `Offline` and opens one `POLE_OFFLINE` ticket (`changed_by_role='system'`). | Pending |
| **TC-SL-06** | Duplicate Fault Suppression | `POLE-001` already has an open (`Detected`/`Assigned`/`In Progress`/`Repaired`) ticket | Send another `lamp_failure` reading for `POLE-001` | New reading is stored in `sensor_readings`, `poles.last_heartbeat` updates, and **no duplicate complaint** is inserted. | Pending |
| **TC-SL-07** | HTTP Fallback & Token Security | Flask running; `DEVICE_TOKEN` set in `.env` | Send `POST /api/pole/POLE-001/reading` **without** `X-Device-Token`, then **with** valid `X-Device-Token` | Missing/wrong token returns `401 Unauthorized`; valid token processes reading identically to MQTT (`201 Created`). | Pending |

---

## 2. YOLOv8 Pothole Detection Test Cases

| ID | Image Category | Preconditions | Test Input / Steps | Expected Result | Status |
|----|---------------|---------------|--------------------|-----------------|--------|
| **TC-AI-01** | Valid Clear Pothole Image | `STRICT_VALIDATION=true`, `POTHOLE_CONF_THRESHOLD=0.4`, trained `models/best.pt` loaded | Submit `/citizen` form with `category='pothole'` and a clear daytime pothole photo (`.jpg`/`.png`, <= 5 MB) | YOLOv8 detects pothole (`confidence >= 0.4`); annotated image saved to `static/detected/`; ticket created (`status='Detected'`, `detected=TRUE`); `success.html` shows prominent `#<id>` and `"Track this complaint"` button. | Pending |
| **TC-AI-02** | Invalid / Non-Pothole Image | `STRICT_VALIDATION=true` | Submit `/citizen` form with `category='pothole'` and an unrelated image (e.g., smooth road, selfie, indoor object) | No pothole found; HTTP `422`; uploaded image deleted from disk; error `"No pothole detected, please upload a clearer photo of the road damage"` shown; attempt logged in `rejected_reports`. | Pending |
| **TC-AI-03** | Blurry / Out-of-Focus Road Image | `STRICT_VALIDATION=true` | Submit `/citizen` form with a motion-blurred or low-resolution road image | If `confidence < 0.4`, strict mode rejects cleanly with `422` and logs to `rejected_reports`; switching `STRICT_VALIDATION=false` in `.env` allows ticket creation flagged `Needs manual review`. | Pending |
| **TC-AI-04** | Night / Low-Light Road Image | `STRICT_VALIDATION=true` | Submit `/citizen` form with a dark/headlight-lit pothole image | Model either detects obvious pothole above `0.4` or rejects low-confidence dark frame with clear re-upload prompt (`422`) without crashing; metrics recorded in `evaluate.py`. | Pending |
| **TC-AI-05** | Upload Security & Spoofed File | `/citizen` open | Try uploading `.txt`/`.exe` renamed to `.jpg`, a `0`-byte file, or an image `> 5 MB` | `save_uploaded_image()` rejects mismatched/invalid bytes via Pillow `verify()` with `400`/`413` before touching YOLOv8 or DB. | Pending |
| **TC-AI-06** | Per-Phone Rate Limit | `RATE_LIMIT_PER_HOUR=5` | Submit 6 pothole reports within 1 hour using the same phone number | Requests 1-5 are processed; the 6th returns HTTP `429` (`Too many submissions from this phone number`). | Pending |

---

## 3. Full Ticket Workflow & Repair Verification Test Cases

| ID | Workflow Stage | Preconditions | Test Input / Steps | Expected Result | Status |
|----|---------------|---------------|--------------------|-----------------|--------|
| **TC-WF-01** | QR Code Pre-Fill | `POLE-001` exists; admin logged in | Download QR from `/admin/poles` (`Download QR` or `/admin/poles/qr-sheet`), scan/visit `/report?pole=POLE-001` | Complaint form pre-selects `category='streetlight'`, `pole_id`, `location`, `latitude`, `longitude`, and shows `"Pre-filled for POLE-001"`. | Pending |
| **TC-WF-02** | Admin Assignment (`Detected -> Assigned`) | Ticket `#id` in `Detected` status; active technician `tech1` exists | Log in at `/admin/login`; assign `#id` to `tech1` on `/admin` | Ticket moves to `Assigned`, `assigned_to` set, `ticket_history` records `Detected -> Assigned (admin)`, and notification row created for `tech1`. | Pending |
| **TC-WF-03** | Technician Role Enforcement | Logged in as `tech1` on `/technician` | Attempt direct POST to `/admin/update/<id>` or submit `status='Verified'` on `/technician/update/<id>` | Admin route redirects/denies access (`login_required` checks `role='admin'`); technician route rejects `Verified` with flash error. | Pending |
| **TC-WF-04** | Technician Progress & Repair (`Assigned -> In Progress -> Repaired`) | Ticket `#id` assigned to `tech1` | On `/technician`, update `#id` to `In Progress`; then upload after-repair photo + remark and mark `Repaired` | `In Progress` logged in `ticket_history`; marking `Repaired` without photo/remark is rejected; valid submission sets `repaired_at` and runs verification. | Pending |
| **TC-WF-05** | Pothole AI Repair Verification (Pass & Fail) | Pothole ticket in `In Progress` | (a) Upload after-repair photo still containing pothole; (b) Upload clean patched-road photo | (a) Reverts to `In Progress` (`Pothole still detected after repair`) and creates `admin_notifications` alert. (b) Auto-transitions `Repaired -> Verified`, sets `verified_at`, logs `system`. | Pending |
| **TC-WF-06** | Streetlight Telemetry Verification (Pass & Fail) | Streetlight ticket on `POLE-001` in `Repaired` | (a) Send 1 fault reading; (b) After re-marking `Repaired`, send `3` consecutive healthy readings (`fault=None`) | (a) Reverts to `In Progress` and alerts admin. (b) On the 3rd normal reading (`healthy_streak == 3`), ticket moves `Repaired -> Verified`, `POLE-001` becomes `OK`, `verified_at` recorded. | Pending |
| **TC-WF-07** | Citizen Live Tracking & Mobile UI | Ticket `#id` exists | Open `/track?q=<id>` on desktop/mobile (`<= 600px` width) while updating ticket status | `/track` polls `/api/track` every `10s`, displays technician name, timeline, side-by-side Before/After photos, stacked mobile cards, and `"Fixed and verified"` alert when `Verified`. | Pending |
