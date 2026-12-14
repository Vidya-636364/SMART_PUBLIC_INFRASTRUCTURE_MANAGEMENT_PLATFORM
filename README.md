# Smart Public Infrastructure Management Platform

A full-stack public infrastructure monitoring and complaint management platform built with **Flask**, **MySQL**, **YOLOv8**, **MQTT (Mosquitto)**, and **ESP32** hardware. It automates pothole verification, streetlight fault detection, technician repair dispatch, proof-of-repair verification, live Leaflet mapping, and QR-based citizen reporting.

---

## Key Features
- **Citizen Portal (`/citizen`, `/report?pole=POLE-001`):** Mobile-friendly complaint submission with image upload (PNG/JPG/JPEG, max 5 MB), browser GPS capture, per-phone rate limiting (`RATE_LIMIT_PER_HOUR`), QR pre-fill per pole, and a prominent ticket ID + `"Track this complaint"` confirmation page.
- **Live Citizen Tracking (`/track`, `/api/track`):** Search by ticket ID or phone number with 10-second auto-refresh showing technician assignment, before/after repair photos, full status timeline, and a `"Fixed and verified"` notice once closed.
- **YOLOv8 Pothole Verification (`detect.py`, `/admin/scan`):** Validates uploaded pothole photos (`STRICT_VALIDATION=true` rejects invalid/unclear uploads and logs to `rejected_reports`), saves annotated images to `static/detected/`, and verifies technician after-repair road photos automatically.
- **Streetlight Fault Engine & Heartbeat Monitor (`fault_engine.py`, `app.py`):** Evaluates `lamp_cmd`, `lux`, `current`, and `is_daytime` to detect `LAMP_FAILURE`, `WIRING_POWER_FAULT`, `STUCK_ON`, and `POLE_OFFLINE` (after 30s without telemetry), preventing duplicate open tickets and auto-verifying repairs after `VERIFY_CONSECUTIVE_READINGS` (default `3`) healthy readings.
- **MQTT & HTTP Ingestion (`mqtt_client.py`, `app.py`):** Subscribes to `poles/+/telemetry`, publishes relay commands to `poles/<pole_code>/command`, and keeps `POST /api/pole/<pole_code>/reading` + `POST /api/sensor` protected with `X-Device-Token`.
- **Admin Dashboard, Map & QR Tools (`/admin`, `/admin/map`, `/admin/poles`):** Summary KPIs, ticket assignment, manual verification override, Chart.js analytics, 5-second auto-refreshing Leaflet OpenStreetMap dashboard, pole management, per-pole QR PNG downloads, and a printable QR poster sheet (`/admin/poles/qr-sheet`).
- **Technician Portal (`/technician`, `/technician/map`):** Role-protected task list, assignment alerts, Google Maps navigation links, status progression (`Assigned -> In Progress -> Repaired`), and required remark + after-repair photo upload.

---

## Tech Stack
- **Frontend:** HTML, CSS, JavaScript, Leaflet + OpenStreetMap CDN, Chart.js CDN
- **Backend:** Python 3.10+, Flask (`app.py`)
- **Database:** MySQL (`mysql-connector-python`, `database/schema.sql`, `database/migration.sql`)
- **AI / Vision:** YOLOv8 (`ultralytics`, `Pillow`), QR generation (`qrcode`)
- **IoT / Hardware:** ESP32 (`hardware/esp32_pole/esp32_pole.ino`), Arduino Uno (`hardware/arduino_code/streetlight.ino`), Mosquitto MQTT (`paho-mqtt`)

---

## Project Structure
```text
Smart_Public_Infrastructure/
├── app.py                              # Flask routes, repair verification, heartbeat thread
├── init_db.py                          # Creates/migrates MySQL tables & seeds initial accounts/poles
├── fault_engine.py                     # Streetlight fault rules (LAMP_FAILURE, WIRING_POWER_FAULT, STUCK_ON)
├── mqtt_client.py                      # Background MQTT client (poles/+/telemetry & command publish)
├── detect.py                           # YOLOv8 pothole detection helper
├── simulate_pole.py                    # Pole simulator for HTTP and --mqtt testing
├── serial_bridge.py                    # Optional Arduino Uno COM-port bridge -> /api/sensor
├── evaluate.py                         # Evaluates YOLO accuracy/precision/recall, faults & timings -> CSV
├── test_plan.md                        # System evaluation test cases
├── train_pothole.ipynb                 # Google Colab notebook for training YOLOv8n on pothole data
├── requirements.txt                    # Python dependencies
├── .env.example                        # Template for environment variables
├── database/
│   ├── schema.sql                      # Full MySQL schema (InnoDB, utf8mb4)
│   └── migration.sql                   # Idempotent schema upgrade script
├── hardware/
│   ├── esp32_pole/esp32_pole.ino       # ESP32 MQTT firmware (LDR + ACS712 + Relay)
│   └── arduino_code/streetlight.ino    # Legacy Arduino Uno LDR serial monitor sketch
├── models/                             # Place trained YOLOv8 weights at models/best.pt
├── static/                             # css/style.css, js/ (citizen, track, admin, admin_map), detected/
├── templates/                          # Jinja2 templates for citizen, admin, and technician portals
└── uploads/                            # Citizen & repair image uploads (served via /uploads/<filename>)
```

---

## Setup Instructions (Windows)

### 1. Python Virtual Environment
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure `.env`
Copy `.env.example` to `.env` and fill in your credentials (never commit `.env`):
```powershell
Copy-Item .env.example .env
```
Example `.env`:
```env
DB_HOST=localhost
DB_USER=root
DB_PASSWORD=your_mysql_password
DB_NAME=smart_infrastructure
SECRET_KEY=replace_with_a_long_random_hex_string
ADMIN_USERNAME=admin
ADMIN_PASSWORD=your_admin_password
TECH_PASSWORD=your_technician_password
DEVICE_TOKEN=replace_with_a_random_device_token
MQTT_HOST=127.0.0.1
MQTT_PORT=1883
MQTT_USER=
MQTT_PASSWORD=
STRICT_VALIDATION=true
POTHOLE_CONF_THRESHOLD=0.4
RATE_LIMIT_PER_HOUR=5
VERIFY_CONSECUTIVE_READINGS=3
```

### 3. MySQL Database Setup
1. Start MySQL Server on Windows (or open **MySQL Workbench** and verify your connection).
2. Run `init_db.py` to execute [database/schema.sql](database/schema.sql) and [database/migration.sql](database/migration.sql), and seed default admin, technicians (`tech1`, `tech2`), and sample poles (`POLE-001`, `POLE-002`, `POLE-003`):
   ```powershell
   .\venv\Scripts\python.exe init_db.py
   ```
   *(If `ADMIN_PASSWORD` or `TECH_PASSWORD` is left blank in `.env`, `init_db.py` generates strong random initial passwords and prints them once in the terminal.)*

### 4. Install & Start Mosquitto MQTT Broker (Windows)
1. Download the Windows x64 installer from [mosquitto.org/download](https://mosquitto.org/download/) and install to `C:\Program Files\mosquitto`.
2. Start the broker (choose one):
   - **Windows Service** (run PowerShell as Administrator):
     ```powershell
     net start mosquitto
     ```
   - **Foreground terminal (verbose logs):**
     ```powershell
     & "C:\Program Files\mosquitto\mosquitto.exe" -v
     ```
3. Verify MQTT traffic in another terminal:
   ```powershell
   & "C:\Program Files\mosquitto\mosquitto_sub.exe" -h 127.0.0.1 -p 1883 -t "poles/#" -v
   ```
   *(Note: To allow an external ESP32 over LAN on Mosquitto 2.x, configure `listener 1883` and `allow_anonymous true` or username/password in `mosquitto.conf`, and permit TCP port 1883 in Windows Firewall.)*

### 5. YOLOv8 Pothole Model (`models/best.pt`)
1. Open [train_pothole.ipynb](train_pothole.ipynb) in Google Colab (`T4 GPU`) to train `yolov8n` on a Roboflow pothole dataset (`50` epochs, `imgsz=640`).
2. Save the resulting weights to `models/best.pt`.
3. If `models/best.pt` is absent, `detect.py` falls back to `yolov8n.pt` with a warning so the platform stays runnable.

---

## ESP32 Hardware Wiring (`hardware/esp32_pole/esp32_pole.ino`)

> **Safety Notice:** Use a low-voltage DC LED lamp only (5V-12V DC). Never wire mains AC without isolated industrial hardware.

Because the ESP32 ADC pins (`0-3.3 V` max) cannot safely accept the 5 V ACS712 output (`~2.5 V` at `0 A`, up to `4.5 V` under load), **use a 10k + 10k resistor voltage divider** on `ACS712 OUT`.

| ESP32 Pin | Connected To | Notes |
|-----------|-------------|-------|
| `3.3V` | LDR leg 1 | 3.3 V divider supply |
| `GPIO 34` (ADC1) | LDR leg 2 + `10k Ohm` to `GND` | Light level (`lux` approximation) |
| `GPIO 35` (ADC1) | Midpoint of `ACS712 OUT --- [10k] --- GPIO 35 --- [10k] --- GND` | Scales 0-5 V safely to 0-2.5 V |
| `GPIO 26` | Relay `IN` | Drives relay control input (`active LOW` default) |
| `VIN (5V)` | ACS712 `VCC` + Relay `VCC` | 5 V sensor & relay supply |
| `GND` | Common `GND` | Shared ground across ESP32, LDR divider, ACS712, Relay, DC Lamp (-) |
| Lamp Series Loop | DC Supply (+) -> Relay `COM`/`NO` -> `ACS712 IP+/IP-` -> LED Lamp (+) | Current flows through ACS712 when lamp is ON |

Before flashing in Arduino IDE:
1. Install **PubSubClient** by Nick O'Leary via Library Manager.
2. Edit `WIFI_SSID`, `WIFI_PASSWORD`, `MQTT_BROKER` (your PC's LAN IPv4), and `POLE_CODE` (e.g. `POLE-001`) at the top of `esp32_pole.ino`.
3. Upload and monitor Serial at `115200` baud.

---

## Running the Application
Start Flask (with `use_reloader=False` so the heartbeat monitor and MQTT client threads start once):
```powershell
.\venv\Scripts\python.exe app.py
```
Open `http://127.0.0.1:5000/` in your browser.

---

## Default Logins
Credentials are configured in `.env` and hashed in MySQL by `init_db.py`:
- **Citizen Portal (no login):** `http://127.0.0.1:5000/citizen` (or `/report?pole=POLE-001`)
- **Ticket Tracker (no login):** `http://127.0.0.1:5000/track`
- **Admin Login:** `http://127.0.0.1:5000/admin/login`
  - **Username:** `ADMIN_USERNAME` from `.env` (default `admin`)
  - **Password:** `ADMIN_PASSWORD` from `.env`
- **Technician Login:** `http://127.0.0.1:5000/technician/login`
  - **Usernames:** `tech1` (`Ramesh Kumar`), `tech2` (`Santosh Naik`)
  - **Password:** `TECH_PASSWORD` from `.env`

---

## Simulator Commands (Testing Without Hardware)

### Pole Telemetry Simulator (`simulate_pole.py`)
```powershell
# MQTT mode (Mosquitto + app.py running):
.\venv\Scripts\python.exe simulate_pole.py --pole POLE-001 --fault none --mqtt --count 1
.\venv\Scripts\python.exe simulate_pole.py --pole POLE-001 --fault lamp_failure --mqtt --count 1
.\venv\Scripts\python.exe simulate_pole.py --pole POLE-002 --fault wiring --mqtt --count 1
.\venv\Scripts\python.exe simulate_pole.py --pole POLE-003 --fault stuck_on --mqtt --count 1
.\venv\Scripts\python.exe simulate_pole.py --pole POLE-001 --fault offline --mqtt

# HTTP fallback mode (requires DEVICE_TOKEN in .env):
.\venv\Scripts\python.exe simulate_pole.py --pole POLE-001 --fault lamp_failure --count 1
```

### Legacy Arduino Serial Bridge (`serial_bridge.py`)
```powershell
# Simulated LDR readings -> POST /api/sensor (uses DEVICE_TOKEN from .env):
.\venv\Scripts\python.exe serial_bridge.py --simulate --count 4

# Real Arduino Uno on COM3:
.\venv\Scripts\python.exe serial_bridge.py --port COM3
```

---

## System Evaluation (`test_plan.md` & `evaluate.py`)
1. Follow [test_plan.md](test_plan.md) for manual & functional test cases covering all fault types, AI edge cases, and ticket verification.
2. Run the automated evaluation script:
   ```powershell
   # Place labelled road images in test_images\pothole\ and test_images\non_pothole\
   .\venv\Scripts\python.exe evaluate.py --images-dir test_images --output evaluation_results.csv
   ```
   This prints a summary table and writes `evaluation_results.csv` with pothole accuracy/precision/recall/F1, fault detection accuracy, fault-to-ticket creation latency, and repair verification timing.
