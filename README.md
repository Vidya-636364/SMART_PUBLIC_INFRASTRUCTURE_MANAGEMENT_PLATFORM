# Smart Public Infrastructure Management Platform

A beginner-friendly web platform for reporting, tracking, and managing public infrastructure issues (road potholes and faulty streetlights) using Flask, MySQL, YOLOv8, and Arduino Uno.

## Features
- **Citizen Portal (`/`):** Submit road, streetlight, or other complaints with a photo (PNG/JPG/JPEG, max 5 MB), location text, and optional browser GPS coordinates (`Use my location`).
- **Complaint Tracking (`/track`):** Citizens can search by complaint ID or phone number to view status updates, timestamps, and thumbnails.
- **Admin Dashboard (`/admin`):** Session-protected dashboard with summary cards, category/status/source filters, inline status updates (`Pending` -> `In Progress` -> `Resolved`), and a live **Streetlight Status** panel polling `/api/sensor/latest` every 5 seconds.
- **AI Pothole Detection (`detect.py`, `/admin/scan`):** Automatically checks uploaded pothole photos with YOLOv8 (`conf=0.4`), saves annotated images to `static/detected/`, marks citizen complaints as `Pothole verified` or `Needs manual review`, and lets admins scan road images at `/admin/scan` to auto-create `source='AI'` complaints.
- **Streetlight Monitoring (`streetlight.ino`, `serial_bridge.py`):** Reads LDR values from an Arduino Uno over USB serial (or `--simulate` mode) and posts readings to `/api/sensor`, automatically creating a `source='sensor'` complaint on `FAULT` without duplicating open tickets.

---

## Tech Stack
- **Frontend:** HTML, CSS, JavaScript (`templates/`, `static/css/style.css`, `static/js/`)
- **Backend:** Python 3.10+, Flask (`app.py`)
- **Database:** MySQL (`mysql-connector-python`, configured via `.env` with `python-dotenv`)
- **AI / Computer Vision:** YOLOv8 (`ultralytics`, `Pillow`)
- **Hardware & Serial Bridge:** Arduino Uno (`hardware/arduino_code/streetlight.ino`), `pyserial`, `requests`

---

## Project Structure
```text
Smart_Public_Infrastructure/
├── app.py                              # Flask server, routes, MySQL helpers, upload validation
├── init_db.py                          # Runs database/schema.sql and seeds default admin
├── detect.py                           # YOLOv8 pothole detection helper
├── serial_bridge.py                    # Reads Arduino COM port (or --simulate) -> POST /api/sensor
├── train_pothole.ipynb                 # Google Colab notebook to train YOLOv8n on Roboflow data
├── requirements.txt                    # Python dependencies
├── .env.example                        # Environment variable template
├── database/
│   └── schema.sql                      # MySQL database & table definitions (InnoDB, utf8mb4)
├── hardware/
│   └── arduino_code/
│       └── streetlight.ino             # Arduino Uno sketch (LDR on A0, LED on pin 8)
├── models/
│   └── best.pt                         # Place trained YOLOv8 weights here
├── static/
│   ├── css/style.css                   # Shared responsive stylesheet
│   ├── js/citizen.js                   # Geolocation helper for citizen form
│   ├── js/admin.js                     # 5-second polling for Streetlight Status panel
│   └── detected/                       # Annotated YOLOv8 output images
├── templates/                          # Jinja2 HTML templates
└── uploads/                            # Citizen & scanner image uploads
```

---

## Setup Instructions (Windows)

### 1. Create and Activate Virtual Environment
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure Environment Variables (`.env`)
Copy `.env.example` to `.env`:
```powershell
Copy-Item .env.example .env
```
Open `.env` and fill in your values:
```env
DB_HOST=localhost
DB_USER=root
DB_PASSWORD=your_mysql_password
DB_NAME=smart_infrastructure
SECRET_KEY=replace_with_a_long_random_string
ADMIN_USERNAME=admin
ADMIN_PASSWORD=your_admin_password
```

### 3. Create the MySQL Database & Seed Default Admin
Make sure MySQL Server is running, then initialize the database:
```powershell
python init_db.py
```
`init_db.py` executes [database/schema.sql](database/schema.sql) to create the `smart_infrastructure` database and tables (`complaints`, `sensor_readings`, `admins`) and creates the admin account with a hashed password (`werkzeug.security`).

*(Optional)* To run the SQL manually in **MySQL Workbench**:
1. Open `database/schema.sql` via **File -> Open SQL Script...** and execute it.
2. Still run `python init_db.py` once afterward so the default admin user is inserted.

### 4. Run the Flask Application
```powershell
python app.py
```
Open `http://127.0.0.1:5000/` in your browser.

---

## Default Admin Login
- **URL:** `http://127.0.0.1:5000/admin/login`
- **Username:** Value of `ADMIN_USERNAME` in `.env` (default: `admin`)
- **Password:** Value of `ADMIN_PASSWORD` in `.env`. If `ADMIN_PASSWORD` was left blank when running `python init_db.py`, `init_db.py` generates a random initial password and prints it once in the terminal.

---

## Training & Placing the YOLOv8 Model
1. Open [train_pothole.ipynb](train_pothole.ipynb) in **Google Colab** (`T4 GPU`).
2. Follow the instructions inside the notebook to download a YOLOv8-format pothole dataset from **Roboflow Universe**, train `yolov8n` for 50 epochs (`imgsz=640`), and download `best.pt`.
3. Place the downloaded file at `models/best.pt` and restart `python app.py`.
4. If `models/best.pt` is missing, `detect.py` prints a warning and falls back to `yolov8n.pt` so the app continues running without crashing.

---

## Hardware Wiring & Serial Bridge

### Arduino Uno Wiring (`hardware/arduino_code/streetlight.ino`)
- **LDR Voltage Divider:** `5V --- [LDR] --- A0 --- [10k Ohm Resistor] --- GND`
- **Streetlight LED:** `Pin 8 --- [220 Ohm Resistor] --- LED (+) --- LED (-) --- GND`
- Upload `hardware/arduino_code/streetlight.ino` in the Arduino IDE (at `9600` baud). Adjust `DARK_THRESHOLD` (default `400`) after checking Serial Monitor values in light vs. dark, then close the Serial Monitor before starting `serial_bridge.py`.

### Running the Serial Bridge
In a second terminal (with `venv` activated and `app.py` running):
- **With Arduino Uno connected** (replace `COM3` with your Uno's COM port):
  ```powershell
  python serial_bridge.py --port COM3
  ```
- **Without hardware (simulation mode):**
  ```powershell
  python serial_bridge.py --simulate
  ```
