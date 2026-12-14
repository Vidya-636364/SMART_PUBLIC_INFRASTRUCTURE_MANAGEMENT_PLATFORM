"""
Pothole & Streetlight Defect Management - Flask backend (SQLite)

Run:   python app.py
Open:  http://localhost:5000

What it does
  1. Receives streetlight readings from the ESP32 (or simulator.py) and applies fault rules.
  2. Receives citizen reports (photo + location). Potholes are checked with YOLOv8.
  3. Creates a ticket for every confirmed problem and moves it through
     Detected -> Assigned -> In Progress -> Repaired -> Verified.
  4. Verifies streetlight repairs automatically from sensor readings.
"""
import math
import os
import smtplib
import sqlite3
import threading
import uuid

from datetime import datetime, timezone
from email.message import EmailMessage
from functools import wraps

from flask import (Flask, g, jsonify, redirect, render_template, render_template_string,
                   request, session, url_for)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("INFRA_DB", os.path.join(BASE_DIR, "infra.db"))
UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads")
MODEL_PATH = os.path.join(BASE_DIR, "models", "pothole.pt")  # put your trained YOLOv8 weights here
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp"}

# ---- Fault-rule thresholds: tune these after testing with your hardware ----
LIGHT_MIN = 20       # light below this while the lamp is ON means "no light" (scale 0-100)
CURRENT_MIN = 0.05   # amps; at or below this, no current is flowing
CURRENT_MAX = 1.0    # amps; above this, a short circuit or wiring problem
OFFLINE_AFTER = 30   # seconds without a reading means the pole is offline
DUP_RADIUS_M = 25    # reports of a pothole closer than this (metres) are treated as the same pothole
ADMIN_PASSWORD = os.environ.get("INFRA_ADMIN_PASSWORD", "admin123")  # change before the final demo

FLOW = ["Detected", "Assigned", "In Progress", "Repaired", "Verified"]

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024  # 8 MB uploads
app.secret_key = os.environ.get("INFRA_SECRET", "smvitm-mini-project-secret")
os.makedirs(UPLOAD_DIR, exist_ok=True)


# ------------------------------------------------------------------ database
SCHEMA = """
CREATE TABLE IF NOT EXISTS poles (
    id        TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    lat       REAL,
    lng       REAL,
    lamp_state TEXT,
    light     REAL,
    current   REAL,
    fault     TEXT,
    last_seen TEXT
);
CREATE TABLE IF NOT EXISTS tickets (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    category    TEXT NOT NULL,          -- 'streetlight' or 'pothole'
    source      TEXT NOT NULL,          -- 'sensor' or 'citizen'
    pole_id     TEXT,
    fault_type  TEXT NOT NULL,
    description TEXT,
    lat         REAL,
    lng         REAL,
    photo       TEXT,
    ai_check    TEXT,
    status      TEXT NOT NULL,
    assigned_to TEXT,
    priority    TEXT NOT NULL DEFAULT 'Medium',
    report_count INTEGER NOT NULL DEFAULT 1,
    technician_id INTEGER,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS technicians (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    name  TEXT NOT NULL UNIQUE,
    email TEXT,
    pin   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notifications (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    technician_id INTEGER NOT NULL,
    ticket_id     INTEGER NOT NULL,
    message       TEXT NOT NULL,
    is_read       INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id   INTEGER NOT NULL,
    photo       TEXT,
    description TEXT,
    lat         REAL,
    lng         REAL,
    ai_check    TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ticket_events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL,
    status    TEXT NOT NULL,
    note      TEXT,
    at        TEXT NOT NULL
);
"""

# The poles in your project area. Edit names and coordinates here, then restart the server:
# the database is updated on startup and your tickets are kept.
# Replace None with the real latitude and longitude of each pole (Google Maps: press and
# hold on the spot, or right-click on a laptop, and copy the two numbers). The map in
# phase 2 needs them.
SEED_POLES = [
    ("P1", "Pole 1 - Bantakal Road", None, None),
    ("P2", "Pole 2 - Shirva Road", None, None),
    ("P3", "Pole 3 - College Gate Road", None, None),
]


# Technicians: (name, email, PIN). Add each technician's real email to get an email copy of every task.
# Technicians log in at /tech with their name and PIN. Edit here and restart; tickets are kept.
SEED_TECHNICIANS = [("Ramesh", None, "1234"), ("Santosh", None, "1234"), ("John", None, "1234")]


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=15)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.executescript(SCHEMA)
    # Upgrade databases made before priority and duplicate reports existed
    cols = [r[1] for r in db.execute("PRAGMA table_info(tickets)")]
    if "priority" not in cols:
        db.execute("ALTER TABLE tickets ADD COLUMN priority TEXT NOT NULL DEFAULT 'Medium'")
    if "report_count" not in cols:
        db.execute("ALTER TABLE tickets ADD COLUMN report_count INTEGER NOT NULL DEFAULT 1")
    if "technician_id" not in cols:
        db.execute("ALTER TABLE tickets ADD COLUMN technician_id INTEGER")
    db.execute("""INSERT INTO reports (ticket_id, photo, description, lat, lng, ai_check, created_at)
                   SELECT id, photo, description, lat, lng, ai_check, created_at FROM tickets
                   WHERE source='citizen' AND id NOT IN (SELECT ticket_id FROM reports)""")
    for t in db.execute("SELECT id, category, fault_type, report_count FROM tickets").fetchall():
        db.execute("UPDATE tickets SET priority=? WHERE id=?", (priority_for(t[1], t[2], t[3]), t[0]))
    # Remove duplicate open sensor tickets left by older versions, then forbid new ones.
    # The database itself now guarantees one open sensor ticket per pole and fault type,
    # even when several browser requests arrive at the same moment.
    db.execute(
        """DELETE FROM tickets WHERE source='sensor' AND status!='Verified' AND id NOT IN
           (SELECT MIN(id) FROM tickets WHERE source='sensor' AND status!='Verified'
            GROUP BY pole_id, fault_type)"""
    )
    db.execute("DELETE FROM ticket_events WHERE ticket_id NOT IN (SELECT id FROM tickets)")
    db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS one_open_sensor_ticket
           ON tickets (pole_id, fault_type) WHERE source='sensor' AND status!='Verified'"""
    )
    db.executemany(
        """INSERT INTO poles (id, name, lat, lng) VALUES (?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET name=excluded.name, lat=excluded.lat, lng=excluded.lng""",
        SEED_POLES,
    )
    db.executemany(
        """INSERT INTO technicians (name, email, pin) VALUES (?, ?, ?)
           ON CONFLICT(name) DO UPDATE SET email=excluded.email, pin=excluded.pin""",
        SEED_TECHNICIANS,
    )
    db.commit()
    db.close()


# ------------------------------------------------------------------- helpers
def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse(ts):
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def age_seconds(ts):
    return (datetime.now(timezone.utc) - parse(ts)).total_seconds()


def _num(value):
    """Convert to float, keeping None as None."""
    return None if value is None else float(value)


def detect_fault(lamp_state, light, current):
    """Return the fault name, or None if the pole looks healthy.

    light   : 0-100, higher means brighter (convert the raw LDR value on the ESP32)
    current : amps from the current sensor, or None if you only use the LDR
    """
    if lamp_state == "ON":
        if current is not None and current > CURRENT_MAX:
            return "Wiring/power fault"
        if light is not None and light < LIGHT_MIN:
            return "Lamp failure"
    else:  # commanded OFF
        if current is not None and current > CURRENT_MIN:
            return "Stuck-ON fault"
    return None


def pole_state(p):
    if not p["last_seen"] or age_seconds(p["last_seen"]) > OFFLINE_AFTER:
        return "offline"
    return "faulty" if p["fault"] else "ok"


def log_event(db, ticket_id, status, note=""):
    db.execute(
        "INSERT INTO ticket_events (ticket_id, status, note, at) VALUES (?, ?, ?, ?)",
        (ticket_id, status, note, now()),
    )


LEVELS = ["Low", "Medium", "High"]


def priority_for(category, fault_type, count):
    """Potholes: more reports mean higher priority. Streetlights: safety risk of the fault, plus reports."""
    if category == "pothole":
        level = (count >= 2) + (count >= 4)
    else:
        level = {"Wiring/power fault": 2, "Lamp failure": 1, "Pole offline": 1, "Stuck-ON fault": 0}.get(fault_type, 1)
        level = min(2, level + (count - 1) // 2)
    return LEVELS[level]


def distance_m(lat1, lng1, lat2, lng2):
    p = math.pi / 180
    a = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lng2 - lng1) * p / 2) ** 2
    return 12742000 * math.asin(math.sqrt(a))


def find_duplicate(db, category, lat, lng, pole_id):
    """Return the id of an open ticket that this citizen report repeats, or None."""
    if category == "pothole":
        best = None
        if lat is None or lng is None:
            return None
        for t in db.execute("SELECT id, lat, lng FROM tickets WHERE category='pothole' AND status!='Verified' AND lat IS NOT NULL"):
            d = distance_m(lat, lng, t["lat"], t["lng"])
            if d <= DUP_RADIUS_M and (best is None or d < best[0]):
                best = (d, t["id"])
        return best[1] if best else None
    if pole_id:
        r = db.execute("SELECT id FROM tickets WHERE category='streetlight' AND pole_id=? AND status!='Verified' ORDER BY id LIMIT 1",
                       (pole_id,)).fetchone()
        return r["id"] if r else None
    return None


def store_report(db, tid, photo, description, lat, lng, ai_check):
    db.execute("INSERT INTO reports (ticket_id, photo, description, lat, lng, ai_check, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (tid, photo, description, lat, lng, ai_check, now()))


def attach_report(db, tid, photo, description, lat, lng, ai_check):
    """Add a repeated report to an existing ticket and raise its priority."""
    t = db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    n = t["report_count"] + 1
    pr = priority_for(t["category"], t["fault_type"], n)
    db.execute("UPDATE tickets SET report_count=?, priority=?, updated_at=? WHERE id=?", (n, pr, now(), tid))
    store_report(db, tid, photo, description, lat, lng, ai_check)
    log_event(db, tid, t["status"], f"Repeated report {n} added; priority {pr}")
    if t["category"] == "pothole" and t["status"] == "Repaired":
        set_status(db, tid, "In Progress", "New citizen report after repair")
    return n, pr


def task_message(db, tid):
    t = db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    pole = db.execute("SELECT name FROM poles WHERE id=?", (t["pole_id"],)).fetchone() if t["pole_id"] else None
    where = pole["name"] if pole else (f"{t['lat']:.5f}, {t['lng']:.5f}" if t["lat"] is not None else "location not given")
    link = f" Map: https://www.google.com/maps?q={t['lat']},{t['lng']}" if t["lat"] is not None else ""
    todo = "A pothole has to be repaired" if t["category"] == "pothole" else f"A streetlight fault ({t['fault_type']}) has to be repaired"
    return f"New task #{tid} assigned to you. {todo} at {where}. Priority: {t['priority']} ({t['report_count']} report(s)).{link}"


def send_email(to, subject, body):
    """Optional email copy. Set INFRA_SMTP_USER and INFRA_SMTP_PASS (a Gmail app password) to turn it on."""
    user, password = os.environ.get("INFRA_SMTP_USER"), os.environ.get("INFRA_SMTP_PASS")
    if not (to and user and password):
        return

    def run():
        try:
            m = EmailMessage()
            m["From"], m["To"], m["Subject"] = user, to, subject
            m.set_content(body)
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as smtp:
                smtp.login(user, password)
                smtp.send_message(m)
        except Exception as error:  # a failed email must never break the assignment
            print("Email not sent:", error)
    threading.Thread(target=run, daemon=True).start()


def tech_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("tech"):
            if request.path.startswith("/api/"):
                return jsonify(error="Technician login required"), 401
            return redirect(url_for("tech_login"))
        return f(*args, **kwargs)
    return wrapper


def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("admin"):
            if request.path.startswith("/api/"):
                return jsonify(error="Admin login required"), 401
            return redirect(url_for("admin_login"))
        return f(*args, **kwargs)
    return wrapper


def create_ticket(db, category, source, fault_type, pole_id=None, description="",
                  lat=None, lng=None, photo=None, ai_check=None):
    t = now()
    cur = db.execute(
        """INSERT INTO tickets (category, source, pole_id, fault_type, description, lat, lng,
                                photo, ai_check, status, priority, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Detected', ?, ?, ?)""",
        (category, source, pole_id, fault_type, description, lat, lng, photo, ai_check,
         priority_for(category, fault_type, 1), t, t),
    )
    log_event(db, cur.lastrowid, "Detected", f"Ticket created ({source})")
    return cur.lastrowid


def set_status(db, ticket_id, status, note="", assigned_to=None):
    if assigned_to is not None:
        db.execute(
            "UPDATE tickets SET status=?, assigned_to=?, updated_at=? WHERE id=?",
            (status, assigned_to, now(), ticket_id),
        )
    else:
        db.execute("UPDATE tickets SET status=?, updated_at=? WHERE id=?", (status, now(), ticket_id))
    log_event(db, ticket_id, status, note)


def check_offline(db):
    """Create a 'Pole offline' ticket when a pole stops sending data."""
    for p in db.execute("SELECT * FROM poles WHERE last_seen IS NOT NULL").fetchall():
        if age_seconds(p["last_seen"]) > OFFLINE_AFTER:
            already = db.execute(
                "SELECT 1 FROM tickets WHERE pole_id=? AND fault_type='Pole offline' AND status!='Verified'",
                (p["id"],),
            ).fetchone()
            if not already:
                try:
                    create_ticket(db, "streetlight", "sensor", "Pole offline", p["id"],
                                  f"No data received for more than {OFFLINE_AFTER} seconds",
                                  p["lat"], p["lng"])
                except sqlite3.IntegrityError:
                    pass  # another request created it a moment ago
    db.commit()


def ticket_dict(row, db):
    d = dict(row)
    d["photos"] = [r[0] for r in db.execute("SELECT photo FROM reports WHERE ticket_id=? AND photo IS NOT NULL ORDER BY id", (row["id"],))]
    idx = FLOW.index(row["status"])
    d["next_status"] = FLOW[idx + 1] if idx + 1 < len(FLOW) else None
    # Streetlight tickets tied to a pole are closed by sensors, not by a button
    d["auto_verify"] = row["category"] == "streetlight" and row["pole_id"] is not None
    if row["pole_id"]:
        pole = db.execute("SELECT name FROM poles WHERE id=?", (row["pole_id"],)).fetchone()
        d["pole_name"] = pole["name"] if pole else row["pole_id"]
    return d


# ------------------------------------------------------------ pothole model
_model = None


def detect_pothole(image_path):
    """Return (found, confidence). (None, None) means the AI check could not run."""
    global _model
    if not os.path.exists(MODEL_PATH):
        return None, None
    try:
        from ultralytics import YOLO
    except ImportError:
        return None, None
    if _model is None:
        _model = YOLO(MODEL_PATH)
    result = _model.predict(image_path, conf=0.25, verbose=False)[0]
    # The dataset has two classes ('Pothole' and a rare 'object'); count only potholes
    confs = [float(b.conf) for b in result.boxes if result.names[int(b.cls)].lower() == "pothole"]
    if not confs:
        return False, 0.0
    return True, max(confs)


# ----------------------------------------------------------------- web page
LOGIN_PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>Admin login</title>
<body style="font:16px system-ui;max-width:360px;margin:15vh auto;padding:0 16px"><h1 style="font-size:1.4rem">Admin login</h1>
<form method=post><p><label>Password<br><input type=password name=password autofocus style="width:100%;padding:8px"></label></p>
<p style="color:#b3261e">{{ error }}</p><button style="padding:8px 16px">Log in</button></form><p><a href="/">Citizen portal</a></p>"""


@app.get("/")
def index():
    return render_template("citizen.html")


@app.get("/admin")
@admin_required
def admin():
    return render_template("admin.html")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    error = ""
    if request.method == "POST":
        if request.form.get("password") == ADMIN_PASSWORD:
            session["admin"] = True
            return redirect(url_for("admin"))
        error = "Wrong password"
    return render_template_string(LOGIN_PAGE, error=error)


@app.get("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


TECH_LOGIN = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>Technician login</title>
<body style="font:16px system-ui;max-width:360px;margin:15vh auto;padding:0 16px"><h1 style="font-size:1.4rem">Technician login</h1>
<form method=post><p><label>Name<br><select name=tech style="width:100%;padding:8px">{% for t in techs %}<option value="{{ t.id }}">{{ t.name }}</option>{% endfor %}</select></label></p>
<p><label>PIN<br><input type=password name=pin style="width:100%;padding:8px"></label></p>
<p style="color:#b3261e">{{ error }}</p><button style="padding:8px 16px">Log in</button></form><p><a href="/">Citizen portal</a></p>"""


@app.route("/tech/login", methods=["GET", "POST"])
def tech_login():
    db, error = get_db(), ""
    if request.method == "POST":
        t = db.execute("SELECT id FROM technicians WHERE id=? AND pin=?", (request.form.get("tech"), request.form.get("pin"))).fetchone()
        if t:
            session["tech"] = t["id"]
            return redirect(url_for("tech_page"))
        error = "Wrong PIN"
    return render_template_string(TECH_LOGIN, techs=db.execute("SELECT id, name FROM technicians ORDER BY name").fetchall(), error=error)


@app.get("/tech/logout")
def tech_logout():
    session.pop("tech", None)
    return redirect(url_for("tech_login"))


@app.get("/tech")
@tech_required
def tech_page():
    return render_template("tech.html")


@app.get("/api/my/tasks")
@tech_required
def my_tasks():
    db, me = get_db(), session["tech"]
    name = db.execute("SELECT name FROM technicians WHERE id=?", (me,)).fetchone()["name"]
    rows = db.execute("SELECT * FROM tickets WHERE technician_id=? AND status!='Verified' ORDER BY CASE priority WHEN 'High' THEN 0 WHEN 'Medium' THEN 1 ELSE 2 END, id DESC", (me,)).fetchall()
    msgs = db.execute("SELECT id, message, created_at, is_read FROM notifications WHERE technician_id=? ORDER BY id DESC LIMIT 20", (me,)).fetchall()
    return jsonify(name=name, tasks=[ticket_dict(r, db) for r in rows], messages=[dict(m) for m in msgs])


@app.post("/api/my/messages/read")
@tech_required
def my_messages_read():
    db = get_db()
    db.execute("UPDATE notifications SET is_read=1 WHERE technician_id=?", (session["tech"],))
    db.commit()
    return jsonify(ok=True)


@app.patch("/api/my/tickets/<int:tid>")
@tech_required
def my_update(tid):
    db = get_db()
    t = db.execute("SELECT * FROM tickets WHERE id=? AND technician_id=?", (tid, session["tech"])).fetchone()
    if t is None:
        return jsonify(error="Task not found"), 404
    new = (request.get_json(silent=True) or {}).get("status")
    if (t["status"], new) not in [("Assigned", "In Progress"), ("In Progress", "Repaired")]:
        return jsonify(error="You can start assigned work and mark work in progress as repaired"), 400
    set_status(db, tid, new, "Updated by technician")
    db.commit()
    return jsonify(ticket_id=tid, status=new)


@app.get("/api/technicians")
@admin_required
def list_technicians():
    return jsonify([dict(t) for t in get_db().execute("SELECT id, name FROM technicians ORDER BY name")])


@app.get("/api/public/poles")
def public_poles():
    return jsonify([dict(p) for p in get_db().execute("SELECT id, name FROM poles ORDER BY id")])


@app.get("/api/track/<int:tid>")
def track(tid):
    t = get_db().execute("SELECT id, fault_type, status, priority, report_count, updated_at FROM tickets WHERE id=?", (tid,)).fetchone()
    if t is None:
        return jsonify(error="No ticket with that number"), 404
    return jsonify(dict(t))


# --------------------------------------------------- streetlight readings API
@app.post("/api/readings")
def readings():
    """ESP32 sends: {"pole_id": "P1", "lamp_state": "ON", "light": 80, "current": 0.35}"""
    data = request.get_json(silent=True) or {}
    pole_id = str(data.get("pole_id", "")).strip()
    lamp = str(data.get("lamp_state", "")).upper()
    if not pole_id or lamp not in ("ON", "OFF"):
        return jsonify(error="pole_id and lamp_state (ON or OFF) are required"), 400
    try:
        light = _num(data.get("light"))
        current = _num(data.get("current"))
    except (TypeError, ValueError):
        return jsonify(error="light and current must be numbers"), 400

    db = get_db()
    pole = db.execute("SELECT * FROM poles WHERE id=?", (pole_id,)).fetchone()
    if pole is None:
        return jsonify(error=f"Unknown pole '{pole_id}'"), 404

    fault = detect_fault(lamp, light, current)
    db.execute(
        "UPDATE poles SET lamp_state=?, light=?, current=?, fault=?, last_seen=? WHERE id=?",
        (lamp, light, current, fault, now(), pole_id),
    )

    # The pole is sending data again, so a repaired 'offline' ticket is verified
    for t in db.execute(
        "SELECT id FROM tickets WHERE pole_id=? AND fault_type='Pole offline' AND status='Repaired'",
        (pole_id,),
    ).fetchall():
        set_status(db, t["id"], "Verified", "Pole is sending data again (auto-verified)")

    if fault:
        open_t = db.execute(
            "SELECT id, status FROM tickets WHERE pole_id=? AND fault_type=? AND status!='Verified'",
            (pole_id, fault),
        ).fetchone()
        if open_t is None:
            try:
                create_ticket(db, "streetlight", "sensor", fault, pole_id,
                              f"light={light}, current={current}, lamp commanded {lamp}",
                              pole["lat"], pole["lng"])
            except sqlite3.IntegrityError:
                pass  # a parallel reading already created this ticket
        elif open_t["status"] == "Repaired":
            set_status(db, open_t["id"], "In Progress", "Verification failed: fault is still present")
    else:
        for t in db.execute(
            "SELECT id FROM tickets WHERE pole_id=? AND category='streetlight' AND status='Repaired'",
            (pole_id,),
        ).fetchall():
            set_status(db, t["id"], "Verified", "Sensor readings are normal (auto-verified)")

    db.commit()
    return jsonify(pole_id=pole_id, fault=fault, result="fault detected" if fault else "ok")


@app.get("/api/poles")
@admin_required
def list_poles():
    db = get_db()
    check_offline(db)
    out = []
    for p in db.execute("SELECT * FROM poles ORDER BY id").fetchall():
        d = dict(p)
        d["state"] = pole_state(p)
        d["seconds_ago"] = int(age_seconds(p["last_seen"])) if p["last_seen"] else None
        out.append(d)
    return jsonify(out)


# ------------------------------------------------------- citizen reports API
@app.post("/api/report")
def report():
    """Multipart form: category, description, lat, lng, pole_id (streetlight), photo."""
    category = request.form.get("category", "pothole")
    if category not in ("pothole", "streetlight"):
        return jsonify(error="category must be 'pothole' or 'streetlight'"), 400
    description = request.form.get("description", "").strip()
    try:
        lat = _num(request.form.get("lat") or None)
        lng = _num(request.form.get("lng") or None)
    except ValueError:
        return jsonify(error="lat and lng must be numbers"), 400
    if category == "pothole" and (lat is None or lng is None):
        return jsonify(error="Location is required for potholes. Tap 'Use my location' or type the latitude and longitude."), 400

    photo = request.files.get("photo")
    filename = None
    if photo and photo.filename:
        ext = os.path.splitext(photo.filename)[1].lower()
        if ext not in ALLOWED_EXT:
            return jsonify(error="Photo must be a JPG, PNG or WEBP image"), 400
        filename = f"{uuid.uuid4().hex}{ext}"
        photo.save(os.path.join(UPLOAD_DIR, filename))
    if category == "pothole" and filename is None:
        return jsonify(error="A photo is required to report a pothole"), 400

    db = get_db()
    ai_check = None
    pole_id = None
    if category == "pothole":
        found, conf = detect_pothole(os.path.join(UPLOAD_DIR, filename))
        if found is False:
            os.remove(os.path.join(UPLOAD_DIR, filename))
            return jsonify(error="No pothole was found in this photo. Please retake it closer to the road."), 422
        ai_check = f"Pothole confirmed ({conf:.0%})" if found else "AI check not run (model not loaded)"
        fault_type = "Pothole"
    else:
        fault_type = "Streetlight not working"
        pole_id = request.form.get("pole_id") or None
        if pole_id:
            pole = db.execute("SELECT * FROM poles WHERE id=?", (pole_id,)).fetchone()
            if pole is None:
                return jsonify(error=f"Unknown pole '{pole_id}'"), 404
            lat, lng = pole["lat"], pole["lng"]

    dup = find_duplicate(db, category, lat, lng, pole_id)
    if dup:
        n, pr = attach_report(db, dup, filename, description, lat, lng, ai_check)
        db.commit()
        return jsonify(ticket_id=dup, duplicate=True, reports=n, priority=pr,
                       message=f"This problem was already reported nearby. Your report was added to ticket #{dup}, which now has {n} reports and {pr} priority."), 200
    tid = create_ticket(db, category, "citizen", fault_type, pole_id, description,
                        lat, lng, filename, ai_check)
    store_report(db, tid, filename, description, lat, lng, ai_check)
    db.commit()
    return jsonify(ticket_id=tid, duplicate=False, message=f"Report received. Your ticket number is #{tid}."), 201


# --------------------------------------------------------------- tickets API
@app.get("/api/tickets")
@admin_required
def list_tickets():
    db = get_db()
    check_offline(db)
    rows = db.execute("SELECT * FROM tickets ORDER BY (status='Verified'), CASE priority WHEN 'High' THEN 0 WHEN 'Medium' THEN 1 ELSE 2 END, id DESC").fetchall()
    return jsonify([ticket_dict(r, db) for r in rows])


@app.get("/api/tickets/<int:tid>")
@admin_required
def get_ticket(tid):
    db = get_db()
    row = db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if row is None:
        return jsonify(error="Ticket not found"), 404
    d = ticket_dict(row, db)
    d["history"] = [dict(e) for e in db.execute(
        "SELECT status, note, at FROM ticket_events WHERE ticket_id=? ORDER BY id", (tid,))]
    return jsonify(d)


@app.patch("/api/tickets/<int:tid>")
@admin_required
def update_ticket(tid):
    """Move a ticket one step forward: {"status": "Assigned", "assigned_to": "Ravi"}"""
    data = request.get_json(silent=True) or {}
    db = get_db()
    t = db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if t is None:
        return jsonify(error="Ticket not found"), 404

    idx = FLOW.index(t["status"])
    if idx + 1 >= len(FLOW):
        return jsonify(error="This ticket is already verified"), 400
    new = data.get("status")
    if new != FLOW[idx + 1]:
        return jsonify(error=f"The next status must be '{FLOW[idx + 1]}'"), 400

    if new == "Verified" and ticket_dict(t, db)["auto_verify"]:
        return jsonify(error="Streetlight repairs are verified automatically from sensor readings"), 409

    tech = None
    if new == "Assigned" and data.get("technician_id"):
        tech = db.execute("SELECT * FROM technicians WHERE id=?", (data["technician_id"],)).fetchone()
        if tech is None:
            return jsonify(error="Unknown technician"), 404
    assigned = tech["name"] if tech else ((data.get("assigned_to") or "").strip() or t["assigned_to"])
    if new == "Assigned" and not assigned:
        return jsonify(error="Choose a technician to assign this ticket"), 400

    set_status(db, tid, new, data.get("note", ""), assigned if new == "Assigned" else None)
    if tech:
        db.execute("UPDATE tickets SET technician_id=? WHERE id=?", (tech["id"], tid))
        msg = task_message(db, tid)
        db.execute("INSERT INTO notifications (technician_id, ticket_id, message, created_at) VALUES (?, ?, ?, ?)",
                   (tech["id"], tid, msg, now()))
        db.commit()
        send_email(tech["email"], f"New task #{tid}: {t['fault_type']}", msg)
        return jsonify(ticket_id=tid, status=new, message=f"Task sent to {tech['name']}. It appears in their technician portal at once.")
    db.commit()
    return jsonify(ticket_id=tid, status=new)


@app.get("/api/stats")
@admin_required
def stats():
    db = get_db()
    check_offline(db)
    open_count = db.execute("SELECT COUNT(*) FROM tickets WHERE status!='Verified'").fetchone()[0]
    states = [pole_state(p) for p in db.execute("SELECT * FROM poles").fetchall()]
    durations = [
        (parse(r["updated_at"]) - parse(r["created_at"])).total_seconds() / 60
        for r in db.execute("SELECT created_at, updated_at FROM tickets WHERE status='Verified'")
    ]
    return jsonify(
        open_tickets=open_count,
        poles_faulty=states.count("faulty"),
        poles_offline=states.count("offline"),
        poles_total=len(states),
        mean_time_to_repair_min=round(sum(durations) / len(durations), 1) if durations else None,
    )


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)