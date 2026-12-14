"""
Smart Public Infrastructure Management Platform
Flask backend configured with MySQL (.env) and citizen complaint submission.
"""

from datetime import datetime
from functools import wraps
import hmac
import io
import math
import os
import re
import secrets
import threading
from urllib.parse import quote

from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from markupsafe import escape
import mysql.connector
from PIL import Image, UnidentifiedImageError
import qrcode
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash
from werkzeug.utils import secure_filename

from detect import detect_pothole
from fault_engine import evaluate as evaluate_pole_reading
from mqtt_client import publish_command, start_mqtt_client

# Load environment variables from .env
load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg"}
ALLOWED_CATEGORIES = {"pothole", "streetlight", "other"}
ALLOWED_STATUSES = ("Detected", "Assigned", "In Progress", "Repaired", "Verified")
ALLOWED_POLE_STATUSES = ("OK", "Faulty", "Offline")
ALLOWED_SOURCES = {"citizen", "AI", "sensor"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB upload size limit

# Make sure uploads folder exists
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app = Flask(__name__)
secret_key = os.getenv("SECRET_KEY")
if not secret_key:
    print("[WARNING] SECRET_KEY is not set in .env; using a temporary random key for this session.")
    secret_key = secrets.token_hex(32)
app.config["SECRET_KEY"] = secret_key
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = MAX_IMAGE_BYTES

# MySQL connection settings from .env
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_NAME = os.getenv("DB_NAME", "smart_infrastructure")
DEVICE_TOKEN = os.getenv("DEVICE_TOKEN", "")
HEARTBEAT_INTERVAL_SEC = 10
HEARTBEAT_TIMEOUT_SEC = 30
STRICT_VALIDATION = os.getenv("STRICT_VALIDATION", "true").strip().lower() in ("1", "true", "yes", "on")
POTHOLE_CONF_THRESHOLD = float(os.getenv("POTHOLE_CONF_THRESHOLD", "0.4"))
RATE_LIMIT_PER_HOUR = int(os.getenv("RATE_LIMIT_PER_HOUR", "5"))
VERIFY_CONSECUTIVE_READINGS = max(1, int(os.getenv("VERIFY_CONSECUTIVE_READINGS", "3")))


def get_db():
    """Return a MySQL connection for the current request (stored on flask.g)."""
    if "db" not in g:
        g.db = mysql.connector.connect(
            host=DB_HOST,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
        )
    return g.db


def get_cursor():
    """Return a dictionary=True cursor so rows can be accessed by column name."""
    return get_db().cursor(dictionary=True)


@app.teardown_appcontext
def close_db(exception=None):
    """Close the MySQL connection automatically at the end of each request."""
    db = g.pop("db", None)
    if db is not None and db.is_connected():
        if exception is not None:
            db.rollback()
        db.close()


def is_allowed_image(filename):
    """Return True if filename has an allowed image extension (png/jpg/jpeg)."""
    if "." not in filename:
        return False
    ext = filename.rsplit(".", 1)[1].lower()
    return ext in ALLOWED_EXTENSIONS


def parse_optional_coord(value, min_val, max_val):
    """Convert optional coordinate string to a finite float within [min_val, max_val]."""
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    num = float(cleaned)
    if not math.isfinite(num) or not (min_val <= num <= max_val):
        raise ValueError("Coordinate out of range")
    return num


def save_uploaded_image(image):
    """Validate extension, size, dimensions, and real image bytes, then save into uploads/.

    Returns:
        tuple[str | None, str | None, str | None, int]:
            (relative_path, full_path, error_message, http_status)
    """
    if not image or not image.filename or not is_allowed_image(image.filename):
        return None, None, "Only PNG, JPG, and JPEG images are allowed.", 400

    image.stream.seek(0, os.SEEK_END)
    file_size = image.stream.tell()
    image.stream.seek(0)
    if file_size == 0:
        return None, None, "Uploaded image file is empty.", 400
    if file_size > MAX_IMAGE_BYTES:
        return None, None, "Uploaded image is too large. Maximum allowed size is 5 MB.", 400

    ext = image.filename.rsplit(".", 1)[1].lower()

    # Verify actual image headers/bytes, pixel bounds, and matching format using Pillow
    try:
        with Image.open(image.stream) as img:
            img_format = (img.format or "").upper()
            width, height = img.size
            img.verify()
        if img_format not in {"PNG", "JPEG"}:
            return None, None, "Uploaded file is not a valid PNG or JPEG image.", 400
        if width <= 0 or height <= 0 or (width * height) > 25_000_000:
            return None, None, "Uploaded image dimensions exceed the allowed limit.", 400
        expected_exts = {"PNG": {"png"}, "JPEG": {"jpg", "jpeg"}}[img_format]
        if ext not in expected_exts:
            return None, None, "Image file extension does not match its actual image format.", 400
    except (UnidentifiedImageError, OSError, ValueError, ImportError, Image.DecompressionBombError):
        return None, None, "Uploaded file is not a valid PNG or JPEG image.", 400
    finally:
        image.stream.seek(0)

    safe_name = secure_filename(image.filename)
    if not safe_name or "." not in safe_name:
        safe_name = f"upload.{ext}"

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    unique_filename = f"{timestamp}_{safe_name}"
    full_save_path = os.path.join(app.config["UPLOAD_FOLDER"], unique_filename)
    image.save(full_save_path)
    saved_rel_path = os.path.join("uploads", unique_filename).replace("\\", "/")
    return saved_rel_path, full_save_path, None, 200


@app.after_request
def add_security_headers(response):
    """Attach baseline HTTP security headers to every response."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.errorhandler(RequestEntityTooLarge)
def handle_large_file(_err):
    """Show a friendly validation error when an uploaded image exceeds 5 MB."""
    msg = "Uploaded image is too large. Maximum allowed size is 5 MB."
    if request.path.startswith("/admin/scan"):
        return render_template("admin_scan.html", result=None, error=msg, location=""), 413
    if request.path.startswith("/technician/update") or request.path.startswith("/tech/update"):
        flash(msg, "error")
        return redirect(url_for("technician_home"))
    return render_template("index.html", error=msg, form_data={}, poles=[]), 413


@app.route("/", methods=["GET"])
def home():
    """Render the landing page with Citizen, Technician, and Admin cards."""
    counts = {s: 0 for s in ALLOWED_STATUSES}
    counts["total"] = 0
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT status, COUNT(*) AS cnt
            FROM complaints
            GROUP BY status
            """
        )
        for row in cursor.fetchall():
            if row["status"] in counts:
                counts[row["status"]] = row["cnt"]
            counts["total"] += row["cnt"]
    except mysql.connector.Error:
        pass
    finally:
        if cursor is not None:
            cursor.close()

    return render_template("landing.html", counts=counts, statuses=ALLOWED_STATUSES)


@app.route("/citizen", methods=["GET"])
@app.route("/report", methods=["GET"])
def citizen_form():
    """Render the citizen complaint form (supports ?pole=POLE-001 QR pre-fill)."""
    pole_code = (request.args.get("pole") or "").strip().upper()
    poles = []
    selected_pole = None
    form_data = {}
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        poles = load_poles_list(cursor)
        if pole_code:
            cursor.execute(
                "SELECT id, pole_code, location, latitude, longitude FROM poles WHERE pole_code = %s",
                (pole_code,),
            )
            selected_pole = cursor.fetchone()
            if selected_pole:
                form_data = {
                    "category": "streetlight",
                    "pole_id": str(selected_pole["id"]),
                    "location": selected_pole["location"] or "",
                    "latitude": str(selected_pole["latitude"]) if selected_pole["latitude"] is not None else "",
                    "longitude": str(selected_pole["longitude"]) if selected_pole["longitude"] is not None else "",
                }
    except mysql.connector.Error:
        pass
    finally:
        if cursor is not None:
            cursor.close()
    return render_template(
        "index.html",
        error=None,
        form_data=form_data,
        poles=poles,
        selected_pole=selected_pole,
    )


@app.route("/uploads/<filename>", methods=["GET"])
def uploaded_file(filename):
    """Serve uploaded complaint images safely from the uploads folder."""
    safe_name = secure_filename(filename)
    if not safe_name or safe_name != filename or not is_allowed_image(safe_name):
        return jsonify(error="Invalid image filename"), 400
    return send_from_directory(app.config["UPLOAD_FOLDER"], safe_name)


def search_complaints_with_history(cursor, clean_query):
    """Look up complaints by ID or phone along with pole, technician name, and timeline."""
    if clean_query.isdigit():
        sql = """
            SELECT c.id, c.category, c.fault_type, c.description, c.location,
                   c.image_path, c.repair_image_path, c.status, c.tech_note,
                   c.repaired_at, c.verified_at, c.created_at,
                   p.pole_code, t.name AS technician_name
            FROM complaints c
            LEFT JOIN poles p ON c.pole_id = p.id
            LEFT JOIN technicians t ON c.assigned_to = t.id
            WHERE c.id = %s OR c.phone = %s
            ORDER BY c.created_at DESC, c.id DESC
        """
        cursor.execute(sql, (int(clean_query), clean_query))
    else:
        sql = """
            SELECT c.id, c.category, c.fault_type, c.description, c.location,
                   c.image_path, c.repair_image_path, c.status, c.tech_note,
                   c.repaired_at, c.verified_at, c.created_at,
                   p.pole_code, t.name AS technician_name
            FROM complaints c
            LEFT JOIN poles p ON c.pole_id = p.id
            LEFT JOIN technicians t ON c.assigned_to = t.id
            WHERE c.phone = %s
            ORDER BY c.created_at DESC, c.id DESC
        """
        cursor.execute(sql, (clean_query,))

    complaints = attach_image_filename(cursor.fetchall())
    histories = fetch_histories_map(cursor, [c["id"] for c in complaints])
    for item in complaints:
        item["history"] = histories.get(item["id"], [])
    return complaints


@app.route("/track", methods=["GET", "POST"])
def track_complaints():
    """Search complaints by complaint ID or phone number and render status timelines."""
    raw_query = request.form.get("q") if request.method == "POST" else request.args.get("q")
    query = (raw_query or "").strip()
    clean_query = query.lstrip("#").strip()

    complaints = []
    searched = bool(clean_query)
    error = None

    if searched:
        cursor = None
        try:
            conn = get_db()
            cursor = conn.cursor(dictionary=True)
            complaints = search_complaints_with_history(cursor, clean_query)
        except mysql.connector.Error as err:
            error = f"Database error: could not search complaints ({err})."
        finally:
            if cursor is not None:
                cursor.close()

    return render_template(
        "track.html",
        query=query,
        complaints=complaints,
        searched=searched,
        error=error,
        statuses=ALLOWED_STATUSES,
    )


@app.route("/api/track", methods=["GET"])
def api_track_complaints():
    """Return tracked complaint status, technician, photos, and timeline as JSON."""
    query = (request.args.get("q") or "").strip()
    clean_query = query.lstrip("#").strip()
    if not clean_query:
        return jsonify(query=query, complaints=[]), 200

    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        rows = search_complaints_with_history(cursor, clean_query)
        serialized = []
        for item in rows:
            serialized.append(
                {
                    "id": int(item["id"]),
                    "category": item["category"],
                    "fault_type": item.get("fault_type"),
                    "description": item.get("description") or "",
                    "location": item.get("location") or "",
                    "pole_code": item.get("pole_code"),
                    "technician_name": item.get("technician_name"),
                    "tech_note": item.get("tech_note"),
                    "status": item["status"],
                    "image_url": item.get("image_url"),
                    "repair_image_url": item.get("repair_image_url"),
                    "created_at": str(item["created_at"]) if item.get("created_at") is not None else None,
                    "repaired_at": str(item["repaired_at"]) if item.get("repaired_at") is not None else None,
                    "verified_at": str(item["verified_at"]) if item.get("verified_at") is not None else None,
                    "history": [
                        {
                            "old_status": ev.get("old_status"),
                            "new_status": ev.get("new_status"),
                            "changed_by_role": ev.get("changed_by_role"),
                            "changed_at": str(ev["changed_at"]) if ev.get("changed_at") is not None else None,
                        }
                        for ev in item.get("history", [])
                    ],
                }
            )
        return jsonify(query=query, complaints=serialized), 200
    except mysql.connector.Error as err:
        return jsonify(error=f"Database error: {err}"), 500
    finally:
        if cursor is not None:
            cursor.close()


@app.route("/submit", methods=["POST"])
def submit_complaint():
    """Validate citizen complaint form, save image, insert into MySQL, log history."""
    name = (request.form.get("name") or "").strip()
    phone = (request.form.get("phone") or "").strip()
    category = (request.form.get("category") or "").strip().lower()
    description = (request.form.get("description") or "").strip()
    location = (request.form.get("location") or "").strip()
    lat_raw = request.form.get("latitude")
    lng_raw = request.form.get("longitude")
    pole_id_raw = (request.form.get("pole_id") or "").strip()
    fault_type_raw = (request.form.get("fault_type") or "").strip()

    form_data = {
        "name": name,
        "phone": phone,
        "category": category,
        "description": description,
        "location": location,
        "latitude": lat_raw or "",
        "longitude": lng_raw or "",
        "pole_id": pole_id_raw,
        "fault_type": fault_type_raw,
    }

    def render_form_error(msg, code=400):
        poles = []
        c = None
        try:
            c = get_db().cursor(dictionary=True)
            poles = load_poles_list(c)
        except mysql.connector.Error:
            pass
        finally:
            if c is not None:
                c.close()
        return render_template("index.html", error=msg, form_data=form_data, poles=poles), code

    # Validate required text inputs and column lengths
    if not name or not phone or not description or not location:
        return render_form_error("Please fill in your name, phone, description, and location.")

    if len(name) > 100 or len(phone) > 20 or len(location) > 255:
        return render_form_error("Name (max 100), phone (max 20), or location (max 255) is too long.")

    if category not in ALLOWED_CATEGORIES:
        return render_form_error("Please choose a valid category (pothole, streetlight, or other).")

    # Validate optional GPS coordinates
    try:
        latitude = parse_optional_coord(lat_raw, -90.0, 90.0)
        longitude = parse_optional_coord(lng_raw, -180.0, 180.0)
    except ValueError:
        return render_form_error("Invalid GPS coordinates received.")

    pole_id = None
    if pole_id_raw:
        try:
            pole_id = int(pole_id_raw)
        except ValueError:
            return render_form_error("Invalid pole selected.")

    default_faults = {"pothole": "Pothole", "streetlight": "Streetlight Fault", "other": "Other"}
    fault_type = fault_type_raw[:50] if fault_type_raw else default_faults[category]

    # Validate uploaded image (required for strict pothole validation)
    image = request.files.get("image")
    if category == "pothole" and STRICT_VALIDATION and (not image or not image.filename):
        return render_form_error("Please upload a photo of the road damage for pothole verification.")

    # Check per-phone hourly rate limit and validate pole_id before running AI detection
    conn = None
    cursor = None
    pole_row = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM complaints
                 WHERE phone = %s AND created_at >= (NOW() - INTERVAL 1 HOUR)) +
                (SELECT COUNT(*) FROM rejected_reports
                 WHERE phone = %s AND created_at >= (NOW() - INTERVAL 1 HOUR)) AS recent_count
            """,
            (phone, phone),
        )
        rate_row = cursor.fetchone() or {}
        if (rate_row.get("recent_count") or 0) >= RATE_LIMIT_PER_HOUR:
            return render_form_error(
                f"Too many submissions from this phone number (limit {RATE_LIMIT_PER_HOUR}/hour). Please try again later.",
                429,
            )

        if pole_id is not None:
            cursor.execute("SELECT id, latitude, longitude FROM poles WHERE id = %s", (pole_id,))
            pole_row = cursor.fetchone()
            if not pole_row:
                return render_form_error("Selected pole does not exist.")
            if latitude is None and longitude is None:
                latitude = pole_row["latitude"]
                longitude = pole_row["longitude"]
    except mysql.connector.Error as err:
        return render_form_error(f"Database error: could not validate request ({err}).", 500)
    finally:
        if cursor is not None:
            cursor.close()

    # Validate and save uploaded image (if provided)
    saved_image_path = None
    full_save_path = None
    if image and image.filename:
        saved_image_path, full_save_path, err_msg, err_code = save_uploaded_image(image)
        if err_msg:
            return render_form_error(err_msg, err_code)

    # Run YOLOv8 pothole detection automatically for pothole complaints
    detected = False
    confidence = None
    if category == "pothole" and full_save_path:
        found = False
        conf = 0.0
        annotated_path = None
        ai_error = None
        try:
            found, conf, annotated_path = detect_pothole(full_save_path, conf_threshold=POTHOLE_CONF_THRESHOLD)
        except Exception as err:
            ai_error = str(err)
            print(f"[AI Warning] Pothole detection skipped: {err}")

        if found and (conf or 0.0) >= POTHOLE_CONF_THRESHOLD:
            detected = True
            confidence = conf
            if annotated_path:
                saved_image_path = annotated_path
        elif STRICT_VALIDATION:
            # Delete uploaded and annotated files so rejected photos are not kept on disk
            for path_to_del in (full_save_path, annotated_path):
                if path_to_del and os.path.exists(path_to_del):
                    try:
                        os.remove(path_to_del)
                    except OSError:
                        pass

            reason = (
                f"AI detection failed ({ai_error})"
                if ai_error
                else f"No pothole detected (confidence {float(conf or 0.0):.2f} < {POTHOLE_CONF_THRESHOLD:.2f})"
            )[:255]

            rej_conn = None
            rej_cursor = None
            try:
                rej_conn = get_db()
                rej_cursor = rej_conn.cursor(dictionary=True)
                rej_cursor.execute(
                    "INSERT INTO rejected_reports (phone, reason) VALUES (%s, %s)",
                    (phone, reason),
                )
                rej_conn.commit()
            except mysql.connector.Error as err:
                if rej_conn is not None and rej_conn.is_connected():
                    rej_conn.rollback()
                print(f"[DB Warning] Could not log rejected report: {err}")
            finally:
                if rej_cursor is not None:
                    rej_cursor.close()

            return render_form_error(
                "No pothole detected, please upload a clearer photo of the road damage",
                422,
            )
        else:
            # Manual review mode (STRICT_VALIDATION=false): keep photo and open ticket
            detected = False
            confidence = conf

    # Insert complaint into MySQL using %s placeholders
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)

        sql = """
            INSERT INTO complaints
                (name, phone, category, fault_type, description, location, latitude, longitude,
                 image_path, status, source, detected, confidence, pole_id)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        values = (
            name,
            phone,
            category,
            fault_type,
            description,
            location,
            latitude,
            longitude,
            saved_image_path,
            "Detected",
            "citizen",
            detected,
            confidence,
            pole_id,
        )
        cursor.execute(sql, values)
        complaint_id = cursor.lastrowid
        log_ticket_history(cursor, complaint_id, None, "Detected", "citizen")
        conn.commit()
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        return render_form_error(f"Database error: could not save complaint ({err}).", 500)
    finally:
        if cursor is not None:
            cursor.close()

    return (
        render_template(
            "success.html",
            complaint_id=complaint_id,
            category=category,
            status="Detected",
        ),
        201,
    )


def login_required(view):
    """Redirect unauthenticated users to admin login (or 401 JSON for /api/*)."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("role") != "admin" or not session.get("admin_id"):
            if request.path.startswith("/api/"):
                return jsonify(error="Admin login required"), 401
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapped


def is_valid_device_token():
    """Verify X-Device-Token header against DEVICE_TOKEN from .env in constant time."""
    provided_token = (request.headers.get("X-Device-Token") or "").strip()
    return bool(DEVICE_TOKEN) and hmac.compare_digest(provided_token, DEVICE_TOKEN)


def technician_required(view):
    """Redirect unauthenticated users to the technician sign-in page."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("role") != "technician" or not session.get("technician_id"):
            return redirect(url_for("technician_login"))
        return view(*args, **kwargs)
    return wrapped


tech_login_required = technician_required


def admin_filter_kwargs():
    """Preserve active admin filter query parameters across POST redirects."""
    raw = {
        "category": (request.args.get("category") or "").strip(),
        "status": (request.args.get("status") or "").strip(),
        "source": (request.args.get("source") or "").strip(),
    }
    return {k: v for k, v in raw.items() if v}


def _resolve_image_url(path_value):
    """Return browser URL and basename for an uploaded or detected image path."""
    if not path_value:
        return None, None
    name = os.path.basename(path_value)
    if path_value.startswith("static/"):
        return name, "/" + path_value.lstrip("/")
    return name, url_for("uploaded_file", filename=name)


def attach_image_filename(rows):
    """Attach image_url and repair_image_url for /uploads/ or /static/detected/ paths."""
    for row in rows:
        row["image_filename"], row["image_url"] = _resolve_image_url(row.get("image_path"))
        row["repair_image_filename"], row["repair_image_url"] = _resolve_image_url(
            row.get("repair_image_path")
        )
    return rows


def load_poles_list(cursor):
    """Return poles ordered by pole_code for dropdowns and selection."""
    cursor.execute("SELECT id, pole_code, location, status FROM poles ORDER BY pole_code ASC")
    return cursor.fetchall()


def log_ticket_history(cursor, complaint_id, old_status, new_status, changed_by_role):
    """Insert one status-transition row into ticket_history."""
    cursor.execute(
        """
        INSERT INTO ticket_history (complaint_id, old_status, new_status, changed_by_role)
        VALUES (%s, %s, %s, %s)
        """,
        (complaint_id, old_status, new_status, changed_by_role),
    )


def notify_admin(cursor, complaint_id, pole_id, message):
    """Insert an alert into admin_notifications for admin review."""
    cursor.execute(
        """
        INSERT INTO admin_notifications (complaint_id, pole_id, message)
        VALUES (%s, %s, %s)
        """,
        (complaint_id, pole_id, message),
    )


def fetch_histories_map(cursor, complaint_ids):
    """Return {complaint_id: [history_rows...]} using %s placeholders."""
    if not complaint_ids:
        return {}
    placeholders = ", ".join(["%s"] * len(complaint_ids))
    cursor.execute(
        f"""
        SELECT id, complaint_id, old_status, new_status, changed_by_role, changed_at
        FROM ticket_history
        WHERE complaint_id IN ({placeholders})
        ORDER BY changed_at ASC, id ASC
        """,
        tuple(complaint_ids),
    )
    grouped = {}
    for row in cursor.fetchall():
        grouped.setdefault(row["complaint_id"], []).append(row)
    return grouped


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    """Authenticate an admin against the MySQL admins table."""
    if session.get("admin_id"):
        return redirect(url_for("admin_dashboard"))

    error = None
    username = ""
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        cursor = None
        try:
            conn = get_db()
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                "SELECT id, username, password_hash FROM admins WHERE username = %s",
                (username,),
            )
            admin = cursor.fetchone()
            if admin and check_password_hash(admin["password_hash"], password):
                session.clear()
                session["role"] = "admin"
                session["admin_id"] = admin["id"]
                session["admin_username"] = admin["username"]
                return redirect(url_for("admin_dashboard"))
            error = "Invalid username or password."
        except mysql.connector.Error as err:
            error = f"Database error: could not log in ({err})."
            return render_template("admin_login.html", error=error, username=username), 500
        finally:
            if cursor is not None:
                cursor.close()

        return render_template("admin_login.html", error=error, username=username), 401

    return render_template("admin_login.html", error=error, username=username)


@app.route("/admin/logout", methods=["GET"])
def admin_logout():
    """Clear admin session and redirect to login."""
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin", methods=["GET"])
@login_required
def admin_dashboard():
    """Render admin summary cards, status timelines, and filtered complaints."""
    category = (request.args.get("category") or "").strip().lower()
    status = (request.args.get("status") or "").strip()
    source = (request.args.get("source") or "").strip()

    filters = {
        "category": category if category in ALLOWED_CATEGORIES else "",
        "status": status if status in ALLOWED_STATUSES else "",
        "source": source if source in ALLOWED_SOURCES else "",
    }

    summary = {
        "total": 0,
        "detected_count": 0,
        "assigned_count": 0,
        "in_progress_count": 0,
        "repaired_count": 0,
        "verified_count": 0,
    }
    complaints = []
    technicians = []
    rejected_reports = []
    admin_alerts = []
    error = None

    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)

        # Summary counts across all 5 workflow statuses
        cursor.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN status = 'Detected' THEN 1 ELSE 0 END), 0) AS detected_count,
                COALESCE(SUM(CASE WHEN status = 'Assigned' THEN 1 ELSE 0 END), 0) AS assigned_count,
                COALESCE(SUM(CASE WHEN status = 'In Progress' THEN 1 ELSE 0 END), 0) AS in_progress_count,
                COALESCE(SUM(CASE WHEN status = 'Repaired' THEN 1 ELSE 0 END), 0) AS repaired_count,
                COALESCE(SUM(CASE WHEN status = 'Verified' THEN 1 ELSE 0 END), 0) AS verified_count
            FROM complaints
            """
        )
        row = cursor.fetchone()
        if row:
            summary = row

        # Available active technicians for task assignment dropdown
        cursor.execute(
            "SELECT id, name, username, phone FROM technicians WHERE is_active = TRUE ORDER BY name ASC"
        )
        technicians = cursor.fetchall()

        # Recent AI-rejected pothole reports for admin review
        cursor.execute(
            """
            SELECT id, phone, reason, created_at
            FROM rejected_reports
            ORDER BY created_at DESC, id DESC
            LIMIT 25
            """
        )
        rejected_reports = cursor.fetchall()

        # Unread admin verification-failure alerts
        cursor.execute(
            """
            SELECT id, complaint_id, pole_id, message, created_at
            FROM admin_notifications
            WHERE is_read = FALSE
            ORDER BY created_at DESC, id DESC
            LIMIT 20
            """
        )
        admin_alerts = cursor.fetchall()

        # Filtered complaints using parameterized %s clauses
        clauses = []
        params = []
        if filters["category"]:
            clauses.append("c.category = %s")
            params.append(filters["category"])
        if filters["status"]:
            clauses.append("c.status = %s")
            params.append(filters["status"])
        if filters["source"]:
            clauses.append("c.source = %s")
            params.append(filters["source"])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT c.id, c.name, c.phone, c.category, c.fault_type, c.description, c.location,
                   c.image_path, c.repair_image_path, c.status, c.source, c.detected,
                   c.confidence, c.assigned_to, c.pole_id, c.tech_note,
                   c.repaired_at, c.verified_at, c.created_at,
                   t.name AS assigned_technician_name,
                   p.pole_code
            FROM complaints c
            LEFT JOIN technicians t ON c.assigned_to = t.id
            LEFT JOIN poles p ON c.pole_id = p.id
            {where_sql}
            ORDER BY c.created_at DESC, c.id DESC
        """
        cursor.execute(sql, tuple(params))
        complaints = attach_image_filename(cursor.fetchall())
        histories = fetch_histories_map(cursor, [c["id"] for c in complaints])
        for item in complaints:
            item["history"] = histories.get(item["id"], [])
    except mysql.connector.Error as err:
        error = f"Database error: could not load complaints ({err})."
    finally:
        if cursor is not None:
            cursor.close()

    return render_template(
        "admin.html",
        summary=summary,
        complaints=complaints,
        technicians=technicians,
        rejected_reports=rejected_reports,
        admin_alerts=admin_alerts,
        strict_validation=STRICT_VALIDATION,
        filters=filters,
        statuses=ALLOWED_STATUSES,
        error=error,
    )


@app.route("/admin/alerts/read", methods=["POST"])
@login_required
def admin_mark_alerts_read():
    """Mark all admin verification alerts as read."""
    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("UPDATE admin_notifications SET is_read = TRUE WHERE is_read = FALSE")
        conn.commit()
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Database error: {err}", "error")
    finally:
        if cursor is not None:
            cursor.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/complaint/<int:complaint_id>", methods=["GET"])
@login_required
def admin_complaint_detail(complaint_id):
    """Show full complaint details, before/after photos, and status timeline."""
    complaint = None
    technicians = []
    error = None

    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT c.*, t.name AS assigned_technician_name, p.pole_code, p.location AS pole_location
            FROM complaints c
            LEFT JOIN technicians t ON c.assigned_to = t.id
            LEFT JOIN poles p ON c.pole_id = p.id
            WHERE c.id = %s
            """,
            (complaint_id,),
        )
        row = cursor.fetchone()
        if not row:
            flash(f"Complaint #{complaint_id} was not found.", "error")
            return redirect(url_for("admin_dashboard"))

        complaint = attach_image_filename([row])[0]
        histories = fetch_histories_map(cursor, [complaint_id])
        complaint["history"] = histories.get(complaint_id, [])

        cursor.execute(
            "SELECT id, name, username FROM technicians WHERE is_active = TRUE ORDER BY name ASC"
        )
        technicians = cursor.fetchall()
    except mysql.connector.Error as err:
        error = f"Database error: could not load complaint ({err})."
    finally:
        if cursor is not None:
            cursor.close()

    return render_template(
        "admin_detail.html",
        complaint=complaint,
        technicians=technicians,
        statuses=ALLOWED_STATUSES,
        error=error,
    )


@app.route("/admin/update/<int:complaint_id>", methods=["POST"])
@login_required
def admin_update_status(complaint_id):
    """Verify a complaint (Repaired -> Verified, or manual override) and record history."""
    new_status = (request.form.get("status") or "").strip()
    manual_override = (request.form.get("manual_override") or "").strip() == "1"
    redirect_kwargs = admin_filter_kwargs()

    if new_status not in ALLOWED_STATUSES:
        flash("Invalid status value.", "error")
        return redirect(url_for("admin_dashboard", **redirect_kwargs))

    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, status, pole_id FROM complaints WHERE id = %s", (complaint_id,))
        complaint = cursor.fetchone()
        if not complaint:
            flash(f"Complaint #{complaint_id} was not found.", "error")
            return redirect(url_for("admin_dashboard", **redirect_kwargs))

        old_status = complaint["status"]
        if new_status != "Verified":
            flash("Use Assign to assign a technician, or Verify once Repaired.", "error")
            return redirect(url_for("admin_dashboard", **redirect_kwargs))
        if old_status != "Repaired" and not (manual_override and old_status in ("In Progress", "Repaired")):
            flash("Only tickets in 'Repaired' status can be moved to 'Verified'.", "error")
            return redirect(url_for("admin_dashboard", **redirect_kwargs))

        cursor.execute(
            "UPDATE complaints SET status = %s, verified_at = CURRENT_TIMESTAMP WHERE id = %s",
            ("Verified", complaint_id),
        )
        log_ticket_history(cursor, complaint_id, old_status, "Verified", "admin")

        # If linked to a pole and no other open tickets remain, restore pole to OK
        if complaint.get("pole_id"):
            cursor.execute(
                "SELECT id FROM complaints WHERE pole_id = %s AND status != %s LIMIT 1",
                (complaint["pole_id"], "Verified"),
            )
            if not cursor.fetchone():
                cursor.execute(
                    "UPDATE poles SET status = %s, healthy_streak = 0 WHERE id = %s",
                    ("OK", complaint["pole_id"]),
                )

        conn.commit()
        flash(f"Complaint #{complaint_id} verified.", "success")
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Database error: could not verify complaint ({err}).", "error")
    finally:
        if cursor is not None:
            cursor.close()

    return redirect(url_for("admin_dashboard", **redirect_kwargs))


@app.route("/admin/assign/<int:complaint_id>", methods=["POST"])
@login_required
def admin_assign_task(complaint_id):
    """Assign a complaint (Detected -> Assigned), log history, and notify technician."""
    redirect_kwargs = admin_filter_kwargs()
    try:
        technician_id = int(request.form.get("technician_id") or "")
    except ValueError:
        flash("Please choose a valid technician.", "error")
        return redirect(url_for("admin_dashboard", **redirect_kwargs))

    custom_message = (request.form.get("message") or "").strip()

    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)

        cursor.execute(
            "SELECT id, name FROM technicians WHERE id = %s AND is_active = TRUE",
            (technician_id,),
        )
        tech = cursor.fetchone()
        if not tech:
            flash("Selected active technician was not found.", "error")
            return redirect(url_for("admin_dashboard", **redirect_kwargs))

        cursor.execute(
            "SELECT id, category, location, status FROM complaints WHERE id = %s",
            (complaint_id,),
        )
        complaint = cursor.fetchone()
        if not complaint:
            flash(f"Complaint #{complaint_id} was not found.", "error")
            return redirect(url_for("admin_dashboard", **redirect_kwargs))

        old_status = complaint["status"]
        if old_status in ("Repaired", "Verified"):
            flash(f"Cannot assign a ticket that is already {old_status}.", "error")
            return redirect(url_for("admin_dashboard", **redirect_kwargs))

        next_status = "Assigned" if old_status == "Detected" else old_status
        cursor.execute(
            "UPDATE complaints SET assigned_to = %s, status = %s WHERE id = %s",
            (technician_id, next_status, complaint_id),
        )
        if next_status != old_status:
            log_ticket_history(cursor, complaint_id, old_status, next_status, "admin")

        msg = custom_message or (
            f"New task assigned: Complaint #{complaint_id} ({complaint['category']}) "
            f"at {complaint['location'] or 'unspecified location'}."
        )
        cursor.execute(
            "INSERT INTO notifications (technician_id, complaint_id, message) VALUES (%s, %s, %s)",
            (technician_id, complaint_id, msg),
        )

        conn.commit()
        flash(f"Complaint #{complaint_id} assigned to {tech['name']}. Notification sent.", "success")
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Database error: could not assign technician ({err}).", "error")
    finally:
        if cursor is not None:
            cursor.close()

    return redirect(url_for("admin_dashboard", **redirect_kwargs))


@app.route("/admin/poles", methods=["GET"])
@login_required
def admin_poles():
    """List streetlight poles and show add/edit forms."""
    poles = []
    error = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT id, pole_code, location, latitude, longitude, status, last_heartbeat, created_at
            FROM poles
            ORDER BY pole_code ASC
            """
        )
        poles = cursor.fetchall()
    except mysql.connector.Error as err:
        error = f"Database error: could not load poles ({err})."
    finally:
        if cursor is not None:
            cursor.close()

    return render_template(
        "admin_poles.html",
        poles=poles,
        pole_statuses=ALLOWED_POLE_STATUSES,
        error=error,
    )


@app.route("/admin/poles/add", methods=["POST"])
@login_required
def admin_add_pole():
    """Create a new streetlight pole record."""
    pole_code = (request.form.get("pole_code") or "").strip().upper()
    location = (request.form.get("location") or "").strip()
    status = (request.form.get("status") or "OK").strip()
    lat_raw = request.form.get("latitude")
    lng_raw = request.form.get("longitude")

    if not pole_code or len(pole_code) > 50 or not location or len(location) > 255:
        flash("Pole code (max 50) and location (max 255) are required.", "error")
        return redirect(url_for("admin_poles"))
    if status not in ALLOWED_POLE_STATUSES:
        flash("Invalid pole status.", "error")
        return redirect(url_for("admin_poles"))
    try:
        latitude = parse_optional_coord(lat_raw, -90.0, 90.0)
        longitude = parse_optional_coord(lng_raw, -180.0, 180.0)
    except ValueError:
        flash("Invalid latitude or longitude.", "error")
        return redirect(url_for("admin_poles"))

    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            INSERT INTO poles (pole_code, location, latitude, longitude, status)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (pole_code, location, latitude, longitude, status),
        )
        conn.commit()
        flash(f"Pole {pole_code} added.", "success")
    except mysql.connector.IntegrityError:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Pole code '{pole_code}' already exists.", "error")
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Database error: could not add pole ({err}).", "error")
    finally:
        if cursor is not None:
            cursor.close()

    return redirect(url_for("admin_poles"))


@app.route("/admin/poles/edit/<int:pole_id>", methods=["POST"])
@login_required
def admin_edit_pole(pole_id):
    """Edit an existing streetlight pole record."""
    pole_code = (request.form.get("pole_code") or "").strip().upper()
    location = (request.form.get("location") or "").strip()
    status = (request.form.get("status") or "").strip()
    lat_raw = request.form.get("latitude")
    lng_raw = request.form.get("longitude")

    if not pole_code or len(pole_code) > 50 or not location or len(location) > 255:
        flash("Pole code (max 50) and location (max 255) are required.", "error")
        return redirect(url_for("admin_poles"))
    if status not in ALLOWED_POLE_STATUSES:
        flash("Invalid pole status.", "error")
        return redirect(url_for("admin_poles"))
    try:
        latitude = parse_optional_coord(lat_raw, -90.0, 90.0)
        longitude = parse_optional_coord(lng_raw, -180.0, 180.0)
    except ValueError:
        flash("Invalid latitude or longitude.", "error")
        return redirect(url_for("admin_poles"))

    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            UPDATE poles
            SET pole_code = %s, location = %s, latitude = %s, longitude = %s, status = %s
            WHERE id = %s
            """,
            (pole_code, location, latitude, longitude, status, pole_id),
        )
        conn.commit()
        if cursor.rowcount == 0:
            flash("Pole was not found.", "error")
        else:
            flash(f"Pole {pole_code} updated.", "success")
    except mysql.connector.IntegrityError:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Pole code '{pole_code}' already exists.", "error")
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Database error: could not update pole ({err}).", "error")
    finally:
        if cursor is not None:
            cursor.close()

    return redirect(url_for("admin_poles"))


@app.route("/admin/poles/<pole_code>/qr", methods=["GET"])
@login_required
def admin_pole_qr(pole_code):
    """Generate and serve (or download) a PNG QR code for /report?pole=<pole_code>."""
    clean_code = pole_code.strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{1,50}", clean_code):
        flash("Invalid pole code.", "error")
        return redirect(url_for("admin_poles"))

    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT pole_code FROM poles WHERE pole_code = %s", (clean_code,))
        if not cursor.fetchone():
            flash(f"Pole '{clean_code}' was not found.", "error")
            return redirect(url_for("admin_poles"))
    except mysql.connector.Error as err:
        flash(f"Database error: could not verify pole ({err}).", "error")
        return redirect(url_for("admin_poles"))
    finally:
        if cursor is not None:
            cursor.close()

    target_url = f"{request.url_root.rstrip('/')}/report?pole={quote(clean_code)}"
    qr_img = qrcode.make(target_url)
    buf = io.BytesIO()
    qr_img.save(buf, format="PNG")
    buf.seek(0)

    as_download = request.args.get("download") == "1"
    return send_file(
        buf,
        mimetype="image/png",
        as_attachment=as_download,
        download_name=f"{secure_filename(clean_code)}_qr.png",
    )


@app.route("/admin/poles/qr-sheet", methods=["GET"])
@login_required
def admin_poles_qr_sheet():
    """Render a printable sheet of QR codes for all registered poles."""
    poles = []
    error = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, pole_code, location FROM poles ORDER BY pole_code ASC")
        poles = cursor.fetchall()
        for p in poles:
            p["report_url"] = f"{request.url_root.rstrip('/')}/report?pole={quote(p['pole_code'])}"
    except mysql.connector.Error as err:
        error = f"Database error: could not load poles ({err})."
    finally:
        if cursor is not None:
            cursor.close()

    return render_template("admin_qr_sheet.html", poles=poles, error=error)


@app.route("/admin/scan", methods=["GET", "POST"])
@login_required
def admin_scan():
    """Admin-only road image scanner: auto-create AI complaint if pothole is found."""
    result = None
    error = None
    location = ""

    if request.method == "POST":
        location = (request.form.get("location") or "").strip()
        image = request.files.get("image")
        if not image or not image.filename:
            return render_template("admin_scan.html", result=None, error="Please choose a road image to scan.", location=location), 400

        saved_rel_path, full_save_path, err_msg, err_code = save_uploaded_image(image)
        if err_msg:
            return render_template("admin_scan.html", result=None, error=err_msg, location=location), err_code

        try:
            found, confidence, annotated_path = detect_pothole(full_save_path, conf_threshold=POTHOLE_CONF_THRESHOLD)
        except Exception as err:
            return render_template("admin_scan.html", result=None, error=f"Detection error: {err}", location=location), 500

        complaint_id = None
        if found:
            conn = None
            cursor = None
            try:
                conn = get_db()
                cursor = conn.cursor(dictionary=True)
                sql = """
                    INSERT INTO complaints
                        (name, phone, category, fault_type, description, location, image_path,
                         status, source, detected, confidence)
                    VALUES
                        (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """
                values = (
                    "AI Road Scanner",
                    None,
                    "pothole",
                    "Pothole",
                    f"Pothole detected automatically by YOLOv8 (confidence {confidence:.0%}).",
                    location or "AI Road Scan",
                    annotated_path or saved_rel_path,
                    "Detected",
                    "AI",
                    True,
                    confidence,
                )
                cursor.execute(sql, values)
                complaint_id = cursor.lastrowid
                log_ticket_history(cursor, complaint_id, None, "Detected", "AI")
                conn.commit()
            except mysql.connector.Error as err:
                if conn is not None and conn.is_connected():
                    conn.rollback()
                error = f"Database error: could not create AI complaint ({err})."
                return render_template("admin_scan.html", result=None, error=error, location=location), 500
            finally:
                if cursor is not None:
                    cursor.close()

        preview_path = annotated_path or saved_rel_path
        preview_url = "/" + preview_path.lstrip("/") if preview_path.startswith("static/") else url_for("uploaded_file", filename=os.path.basename(preview_path))
        result = {
            "found": found,
            "confidence": confidence,
            "preview_url": preview_url,
            "complaint_id": complaint_id,
        }

    return render_template("admin_scan.html", result=result, error=error, location=location)


@app.route("/admin/map", methods=["GET"])
@login_required
def admin_map():
    """Render the Leaflet live infrastructure map and Chart.js analytics dashboard."""
    return render_template("admin_map.html", statuses=ALLOWED_STATUSES)


@app.route("/api/map-data", methods=["GET"])
@login_required
def api_map_data():
    """Return poles, pothole markers, summary KPIs, and Chart.js analytics as JSON."""
    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)

        # 1. Poles + latest open ticket on each pole
        cursor.execute(
            """
            SELECT p.id, p.pole_code, p.location, p.latitude, p.longitude,
                   p.status, p.last_heartbeat,
                   t.id AS open_ticket_id, t.fault_type AS open_fault_type,
                   t.status AS open_ticket_status
            FROM poles p
            LEFT JOIN complaints t ON t.id = (
                SELECT c.id
                FROM complaints c
                WHERE c.pole_id = p.id AND c.status != %s
                ORDER BY c.id DESC
                LIMIT 1
            )
            ORDER BY p.pole_code ASC
            """,
            ("Verified",),
        )
        poles = []
        for row in cursor.fetchall():
            poles.append(
                {
                    "id": int(row["id"]),
                    "pole_code": row["pole_code"],
                    "location": row["location"],
                    "latitude": float(row["latitude"]) if row["latitude"] is not None else None,
                    "longitude": float(row["longitude"]) if row["longitude"] is not None else None,
                    "status": row["status"],
                    "last_heartbeat": str(row["last_heartbeat"]) if row["last_heartbeat"] is not None else None,
                    "open_ticket_id": int(row["open_ticket_id"]) if row["open_ticket_id"] is not None else None,
                    "open_fault_type": row["open_fault_type"],
                    "open_ticket_status": row["open_ticket_status"],
                }
            )

        # 2. Pothole markers (complaints with coordinates)
        cursor.execute(
            """
            SELECT id, location, latitude, longitude, status, fault_type, confidence, created_at
            FROM complaints
            WHERE category = %s
              AND latitude IS NOT NULL
              AND longitude IS NOT NULL
            ORDER BY created_at DESC, id DESC
            """,
            ("pothole",),
        )
        potholes = []
        for row in cursor.fetchall():
            potholes.append(
                {
                    "id": int(row["id"]),
                    "location": row["location"],
                    "latitude": float(row["latitude"]),
                    "longitude": float(row["longitude"]),
                    "status": row["status"],
                    "fault_type": row["fault_type"] or "Pothole",
                    "confidence": float(row["confidence"]) if row["confidence"] is not None else None,
                    "created_at": str(row["created_at"]) if row["created_at"] is not None else None,
                }
            )

        # 3. Open tickets count & Mean Time To Repair (Assigned -> Verified in minutes)
        cursor.execute(
            "SELECT COUNT(*) AS open_cnt FROM complaints WHERE status != %s",
            ("Verified",),
        )
        open_tickets = int((cursor.fetchone() or {}).get("open_cnt") or 0)

        cursor.execute(
            """
            SELECT AVG(TIMESTAMPDIFF(SECOND, assigned_at, verified_at)) / 60.0 AS avg_min
            FROM (
                SELECT c.id,
                       MIN(CASE WHEN th.new_status = 'Assigned' THEN th.changed_at END) AS assigned_at,
                       COALESCE(c.verified_at, MAX(CASE WHEN th.new_status = 'Verified' THEN th.changed_at END)) AS verified_at
                FROM complaints c
                LEFT JOIN ticket_history th ON th.complaint_id = c.id
                WHERE c.status = %s
                GROUP BY c.id, c.verified_at
            ) mttr
            WHERE assigned_at IS NOT NULL AND verified_at IS NOT NULL
            """,
            ("Verified",),
        )
        mttr_row = cursor.fetchone() or {}
        avg_repair_min = round(float(mttr_row["avg_min"]), 1) if mttr_row.get("avg_min") is not None else None

        summary = {
            "total_poles": len(poles),
            "faulty_poles": sum(1 for p in poles if p["status"] == "Faulty"),
            "offline_poles": sum(1 for p in poles if p["status"] == "Offline"),
            "open_tickets": open_tickets,
            "avg_repair_time_min": avg_repair_min,
        }

        # 4. Analytics: Tickets by type and status
        cursor.execute(
            """
            SELECT category, status, COUNT(*) AS cnt
            FROM complaints
            GROUP BY category, status
            """
        )
        by_type_status = {cat: {st: 0 for st in ALLOWED_STATUSES} for cat in ("pothole", "streetlight", "other")}
        for row in cursor.fetchall():
            cat = row["category"]
            st = row["status"]
            if cat in by_type_status and st in by_type_status[cat]:
                by_type_status[cat][st] = int(row["cnt"])

        # 5. Analytics: Fault / complaint history over time (daily)
        cursor.execute(
            """
            SELECT DATE(created_at) AS day,
                   COUNT(*) AS total,
                   SUM(CASE WHEN category = 'pothole' THEN 1 ELSE 0 END) AS potholes,
                   SUM(CASE WHEN category = 'streetlight' THEN 1 ELSE 0 END) AS streetlights
            FROM complaints
            GROUP BY DATE(created_at)
            ORDER BY day ASC
            LIMIT 30
            """
        )
        fault_history = [
            {
                "day": str(row["day"]),
                "total": int(row["total"] or 0),
                "potholes": int(row["potholes"] or 0),
                "streetlights": int(row["streetlights"] or 0),
            }
            for row in cursor.fetchall()
        ]

        # 6. Analytics: Technician workload (open & completed per technician)
        cursor.execute(
            """
            SELECT t.id, t.name,
                   COALESCE(SUM(CASE WHEN c.id IS NOT NULL AND c.status != 'Verified' THEN 1 ELSE 0 END), 0) AS open_count,
                   COALESCE(SUM(CASE WHEN c.id IS NOT NULL AND c.status = 'Verified' THEN 1 ELSE 0 END), 0) AS completed_count
            FROM technicians t
            LEFT JOIN complaints c ON c.assigned_to = t.id
            GROUP BY t.id, t.name
            ORDER BY t.name ASC
            """
        )
        technician_workload = [
            {
                "id": int(row["id"]),
                "name": row["name"],
                "open_count": int(row["open_count"] or 0),
                "completed_count": int(row["completed_count"] or 0),
            }
            for row in cursor.fetchall()
        ]

        return (
            jsonify(
                poles=poles,
                potholes=potholes,
                summary=summary,
                analytics={
                    "by_type_status": by_type_status,
                    "fault_history": fault_history,
                    "mttr_minutes": avg_repair_min,
                    "technician_workload": technician_workload,
                },
            ),
            200,
        )
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        return jsonify(error=f"Database error: {err}"), 500
    finally:
        if cursor is not None:
            cursor.close()


@app.route("/technician/map", methods=["GET"])
@technician_required
def technician_map():
    """Show only the logged-in technician's assigned tickets on a Leaflet map."""
    tech_id = session["technician_id"]
    tasks = []
    error = None

    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT c.id, c.category, c.fault_type, c.description, c.location,
                   COALESCE(c.latitude, p.latitude) AS lat,
                   COALESCE(c.longitude, p.longitude) AS lng,
                   c.status, c.created_at, p.pole_code
            FROM complaints c
            LEFT JOIN poles p ON c.pole_id = p.id
            WHERE c.assigned_to = %s
            ORDER BY (c.status = 'Verified'), c.created_at DESC, c.id DESC
            """,
            (tech_id,),
        )
        for row in cursor.fetchall():
            tasks.append(
                {
                    "id": int(row["id"]),
                    "category": row["category"],
                    "fault_type": row["fault_type"] or row["category"],
                    "description": row["description"] or "",
                    "location": row["location"] or "-",
                    "latitude": float(row["lat"]) if row["lat"] is not None else None,
                    "longitude": float(row["lng"]) if row["lng"] is not None else None,
                    "status": row["status"],
                    "pole_code": row["pole_code"],
                    "created_at": str(row["created_at"]) if row["created_at"] is not None else "",
                }
            )
    except mysql.connector.Error as err:
        error = f"Database error: could not load assigned map tasks ({err})."
    finally:
        if cursor is not None:
            cursor.close()

    return render_template("tech_map.html", tasks=tasks, error=error)


@app.route("/api/sensor", methods=["POST"])
def receive_sensor_reading():
    """Accept ESP32 JSON {light_id, ldr_value, status}, log reading, and auto-create fault complaint."""
    if not is_valid_device_token():
        return jsonify(error="Unauthorized device token"), 401

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="JSON body is required"), 400

    light_id = str(data.get("light_id") or "").strip()
    status = str(data.get("status") or "").strip().upper()

    if not light_id or len(light_id) > 50:
        return jsonify(error="light_id is required (max 50 characters)"), 400
    if not status or len(status) > 20:
        return jsonify(error="status is required (max 20 characters)"), 400

    try:
        ldr_value = int(data.get("ldr_value"))
    except (TypeError, ValueError):
        return jsonify(error="ldr_value must be an integer"), 400

    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)

        # 1. Always store the raw sensor reading
        cursor.execute(
            "INSERT INTO sensor_readings (light_id, ldr_value, status) VALUES (%s, %s, %s)",
            (light_id, ldr_value, status),
        )
        reading_id = cursor.lastrowid

        complaint_created = False
        complaint_id = None

        # 2. Match pole by pole_code if registered in poles table
        cursor.execute(
            "SELECT id, pole_code, location, latitude, longitude FROM poles WHERE pole_code = %s",
            (light_id,),
        )
        pole = cursor.fetchone()
        pole_id = pole["id"] if pole else None
        if pole:
            pole_status = "Faulty" if status == "FAULT" else "OK"
            cursor.execute(
                "UPDATE poles SET status = %s, last_heartbeat = CURRENT_TIMESTAMP WHERE id = %s",
                (pole_status, pole_id),
            )

        complaint_created = False
        complaint_id = None

        # 3. If FAULT, create a streetlight complaint unless an unverified one is open
        if status == "FAULT":
            if pole_id is not None:
                cursor.execute(
                    """
                    SELECT id
                    FROM complaints
                    WHERE category = %s
                      AND source = %s
                      AND (pole_id = %s OR location = %s)
                      AND status != %s
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    ("streetlight", "sensor", pole_id, light_id, "Verified"),
                )
            else:
                cursor.execute(
                    """
                    SELECT id
                    FROM complaints
                    WHERE category = %s
                      AND source = %s
                      AND location = %s
                      AND status != %s
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    ("streetlight", "sensor", light_id, "Verified"),
                )
            existing = cursor.fetchone()
            if existing:
                complaint_id = existing["id"]
            else:
                loc_text = pole["location"] if pole else light_id
                lat_val = pole["latitude"] if pole else None
                lng_val = pole["longitude"] if pole else None
                description = f"Streetlight fault detected on {light_id} (LDR value: {ldr_value})."
                cursor.execute(
                    """
                    INSERT INTO complaints
                        (name, phone, category, fault_type, description, location,
                         latitude, longitude, status, source, pole_id)
                    VALUES
                        (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        "Sensor Monitor",
                        None,
                        "streetlight",
                        "Lamp Failure",
                        description,
                        loc_text,
                        lat_val,
                        lng_val,
                        "Detected",
                        "sensor",
                        pole_id,
                    ),
                )
                complaint_id = cursor.lastrowid
                log_ticket_history(cursor, complaint_id, None, "Detected", "sensor")
                complaint_created = True
        elif status == "OK":
            # System auto-verifies any Repaired streetlight complaint for this pole/light
            if pole_id is not None:
                cursor.execute(
                    """
                    SELECT id
                    FROM complaints
                    WHERE category = %s
                      AND (pole_id = %s OR location = %s)
                      AND status = %s
                    """,
                    ("streetlight", pole_id, light_id, "Repaired"),
                )
            else:
                cursor.execute(
                    """
                    SELECT id
                    FROM complaints
                    WHERE category = %s
                      AND location = %s
                      AND status = %s
                    """,
                    ("streetlight", light_id, "Repaired"),
                )
            for row in cursor.fetchall():
                cursor.execute(
                    "UPDATE complaints SET status = %s WHERE id = %s",
                    ("Verified", row["id"]),
                )
                log_ticket_history(cursor, row["id"], "Repaired", "Verified", "system")

        conn.commit()
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        return jsonify(error=f"Database error: {err}"), 500
    finally:
        if cursor is not None:
            cursor.close()

    return (
        jsonify(
            reading_id=reading_id,
            light_id=light_id,
            ldr_value=ldr_value,
            status=status,
            complaint_created=complaint_created,
            complaint_id=complaint_id,
        ),
        201,
    )


@app.route("/api/sensor/latest", methods=["GET"])
@login_required
def latest_sensor_readings():
    """Return the latest sensor reading per light_id as JSON."""
    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT s.id, s.light_id, s.ldr_value, s.status, s.created_at
            FROM sensor_readings s
            INNER JOIN (
                SELECT light_id, MAX(id) AS max_id
                FROM sensor_readings
                WHERE light_id IS NOT NULL
                GROUP BY light_id
            ) latest ON s.id = latest.max_id
            ORDER BY s.light_id ASC
            """
        )
        rows = cursor.fetchall()
        for row in rows:
            if row.get("created_at") is not None:
                row["created_at"] = str(row["created_at"])
        return jsonify(readings=rows), 200
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        return jsonify(error=f"Database error: {err}"), 500
    finally:
        if cursor is not None:
            cursor.close()


@app.route("/technician/login", methods=["GET", "POST"])
def technician_login():
    """Authenticate an active technician against the technicians table."""
    if session.get("role") == "technician" and session.get("technician_id"):
        return redirect(url_for("technician_home"))

    error = None
    username = ""
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        conn = None
        cursor = None
        try:
            conn = get_db()
            cursor = conn.cursor(dictionary=True)
            cursor.execute(
                """
                SELECT id, name, username, password_hash, is_active
                FROM technicians
                WHERE username = %s
                """,
                (username,),
            )
            tech = cursor.fetchone()
            if tech and tech.get("is_active") and check_password_hash(tech["password_hash"], password):
                session.clear()
                session["role"] = "technician"
                session["technician_id"] = tech["id"]
                session["technician_name"] = tech["name"]
                session["technician_username"] = tech["username"]
                return redirect(url_for("technician_home"))
            error = "Invalid username or password"
        except mysql.connector.Error as err:
            error = f"Database error: could not log in ({err})."
            return render_template("technician_login.html", error=error, username=username), 500
        finally:
            if cursor is not None:
                cursor.close()

        return render_template("technician_login.html", error=error, username=username), 401

    return render_template("technician_login.html", error=error, username=username)


@app.route("/technician/logout", methods=["GET"])
def technician_logout():
    """Clear session and redirect to the home page."""
    session.clear()
    return redirect(url_for("home"))


@app.route("/technician", methods=["GET"])
@app.route("/tech", methods=["GET"])
@technician_required
def technician_home():
    """Render technician dashboard with assigned tasks and notification messages."""
    tech_id = session["technician_id"]
    summary = {"total": 0, "assigned": 0, "in_progress": 0, "repaired": 0, "unread": 0}
    tasks = []
    messages = []
    error = None

    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT c.id, c.name, c.phone, c.category, c.fault_type, c.description,
                   c.location, c.latitude, c.longitude, c.image_path, c.repair_image_path,
                   c.status, c.source, c.detected, c.confidence, c.tech_note,
                   c.created_at, p.pole_code
            FROM complaints c
            LEFT JOIN poles p ON c.pole_id = p.id
            WHERE c.assigned_to = %s
            ORDER BY (c.status = 'Verified'), c.created_at DESC, c.id DESC
            """,
            (tech_id,),
        )
        tasks = attach_image_filename(cursor.fetchall())

        cursor.execute(
            """
            SELECT id, complaint_id, message, is_read, created_at
            FROM notifications
            WHERE technician_id = %s
            ORDER BY created_at DESC, id DESC
            LIMIT 25
            """,
            (tech_id,),
        )
        messages = cursor.fetchall()

        summary["total"] = len(tasks)
        summary["assigned"] = sum(1 for t in tasks if t["status"] == "Assigned")
        summary["in_progress"] = sum(1 for t in tasks if t["status"] == "In Progress")
        summary["repaired"] = sum(1 for t in tasks if t["status"] == "Repaired")
        summary["unread"] = sum(1 for m in messages if not m["is_read"])
    except mysql.connector.Error as err:
        error = f"Database error: could not load tasks ({err})."
    finally:
        if cursor is not None:
            cursor.close()

    return render_template(
        "tech.html",
        summary=summary,
        tasks=tasks,
        messages=messages,
        error=error,
    )


@app.route("/tech/login", methods=["GET", "POST"])
def tech_login():
    """Redirect legacy /tech/login URL to /technician/login."""
    return redirect(url_for("technician_login"))


@app.route("/tech/logout", methods=["GET"])
def tech_logout():
    """Clear technician session and redirect to home."""
    session.clear()
    return redirect(url_for("home"))


def tech_dashboard():
    return technician_home()


@app.route("/technician/task/<int:complaint_id>", methods=["GET"])
@technician_required
def tech_task_detail(complaint_id):
    """Show full task details, annotated AI image + confidence, and timeline for technician."""
    tech_id = session["technician_id"]
    task = None
    error = None

    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT c.*, p.pole_code, p.location AS pole_location
            FROM complaints c
            LEFT JOIN poles p ON c.pole_id = p.id
            WHERE c.id = %s AND c.assigned_to = %s
            """,
            (complaint_id, tech_id),
        )
        row = cursor.fetchone()
        if not row:
            flash(f"Task #{complaint_id} is not assigned to you or was not found.", "error")
            return redirect(url_for("technician_home"))

        task = attach_image_filename([row])[0]
        histories = fetch_histories_map(cursor, [complaint_id])
        task["history"] = histories.get(complaint_id, [])
    except mysql.connector.Error as err:
        error = f"Database error: could not load task ({err})."
    finally:
        if cursor is not None:
            cursor.close()

    return render_template("tech_detail.html", task=task, error=error)


@app.route("/technician/update/<int:complaint_id>", methods=["POST"])
@app.route("/tech/update/<int:complaint_id>", methods=["POST"])
@technician_required
def tech_update_status(complaint_id):
    """Allow assigned technician to move Assigned -> In Progress -> Repaired (with remark + photo)."""
    tech_id = session["technician_id"]
    new_status = (request.form.get("status") or "").strip()
    tech_note = (request.form.get("tech_note") or "").strip()

    if new_status == "Verified":
        flash("Technicians cannot set status to Verified. Mark as Repaired for admin/system verification.", "error")
        return redirect(url_for("technician_home"))

    if new_status not in ("In Progress", "Repaired"):
        flash("Technicians can only set status to In Progress or Repaired.", "error")
        return redirect(url_for("technician_home"))

    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT id, category, pole_id, location, status, repair_image_path
            FROM complaints
            WHERE id = %s AND assigned_to = %s
            """,
            (complaint_id, tech_id),
        )
        task = cursor.fetchone()
        if not task:
            flash(f"Task #{complaint_id} is not assigned to you or was not found.", "error")
            return redirect(url_for("technician_home"))

        old_status = task["status"]
        if (old_status, new_status) not in (("Assigned", "In Progress"), ("In Progress", "Repaired")):
            flash(f"Cannot move task #{complaint_id} from '{old_status}' to '{new_status}'.", "error")
            return redirect(url_for("technician_home"))

        repair_rel_path = task["repair_image_path"]
        repair_full_path = None
        if new_status == "Repaired":
            if not tech_note:
                flash("Please enter a repair remark before marking as Repaired.", "error")
                return redirect(url_for("technician_home"))
            repair_img = request.files.get("repair_image")
            if not repair_img or not repair_img.filename:
                flash("Please upload an after-repair photo before marking as Repaired.", "error")
                return redirect(url_for("technician_home"))
            repair_rel_path, repair_full_path, err_msg, _err_code = save_uploaded_image(repair_img)
            if err_msg:
                flash(err_msg, "error")
                return redirect(url_for("technician_home"))

            # Record Repaired state, repaired_at timestamp, and reset pole healthy streak
            cursor.execute(
                """
                UPDATE complaints
                SET status = %s, tech_note = %s, repair_image_path = %s,
                    repaired_at = CURRENT_TIMESTAMP
                WHERE id = %s AND assigned_to = %s
                """,
                ("Repaired", tech_note, repair_rel_path, complaint_id, tech_id),
            )
            log_ticket_history(cursor, complaint_id, old_status, "Repaired", "technician")
            if task.get("pole_id"):
                cursor.execute("UPDATE poles SET healthy_streak = 0 WHERE id = %s", (task["pole_id"],))

            # For pothole tickets, run YOLOv8 on the after-repair photo to verify repair
            if task["category"] == "pothole" and repair_full_path:
                try:
                    still_found, conf, ann_repair_path = detect_pothole(
                        repair_full_path, conf_threshold=POTHOLE_CONF_THRESHOLD
                    )
                    final_repair_img = ann_repair_path or repair_rel_path
                    if still_found and (conf or 0.0) >= POTHOLE_CONF_THRESHOLD:
                        reason = "Pothole still detected after repair"
                        cursor.execute(
                            """
                            UPDATE complaints
                            SET status = %s, tech_note = %s, repair_image_path = %s
                            WHERE id = %s
                            """,
                            ("In Progress", reason, final_repair_img, complaint_id),
                        )
                        log_ticket_history(cursor, complaint_id, "Repaired", "In Progress", "system")
                        notify_admin(
                            cursor,
                            complaint_id,
                            task.get("pole_id"),
                            f"Ticket #{complaint_id}: {reason} ({conf:.0%}). Reverted to In Progress.",
                        )
                        conn.commit()
                        flash(
                            f"Task #{complaint_id}: {reason} (confidence {conf:.0%}). Reverted to In Progress.",
                            "error",
                        )
                        return redirect(url_for("technician_home"))
                    else:
                        cursor.execute(
                            """
                            UPDATE complaints
                            SET status = %s, repair_image_path = %s, verified_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                            """,
                            ("Verified", final_repair_img, complaint_id),
                        )
                        log_ticket_history(cursor, complaint_id, "Repaired", "Verified", "system")
                        conn.commit()
                        flash(
                            f"Task #{complaint_id} repaired and automatically verified (no pothole detected).",
                            "success",
                        )
                        return redirect(url_for("technician_home"))
                except Exception as err:
                    print(f"[AI Warning] After-repair pothole check skipped: {err}")

            conn.commit()
            flash(f"Task #{complaint_id} marked Repaired and awaiting verification.", "success")
        else:
            cursor.execute(
                """
                UPDATE complaints
                SET status = %s, tech_note = %s
                WHERE id = %s AND assigned_to = %s
                """,
                ("In Progress", tech_note or None, complaint_id, tech_id),
            )
            log_ticket_history(cursor, complaint_id, old_status, "In Progress", "technician")
            conn.commit()
            flash(f"Task #{complaint_id} updated to In Progress.", "success")
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Database error: could not update task ({err}).", "error")
    finally:
        if cursor is not None:
            cursor.close()

    return redirect(url_for("technician_home"))


@app.route("/technician/messages/read", methods=["POST"])
@app.route("/tech/messages/read", methods=["POST"])
@technician_required
def tech_mark_messages_read():
    """Mark all notification messages for the logged-in technician as read."""
    tech_id = session["technician_id"]
    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "UPDATE notifications SET is_read = TRUE WHERE technician_id = %s",
            (tech_id,),
        )
        conn.commit()
        flash("All messages marked as read.", "success")
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Database error: could not update messages ({err}).", "error")
    finally:
        if cursor is not None:
            cursor.close()

    return redirect(url_for("technician_home"))


def process_pole_reading(pole_code, data, conn=None):
    """Validate, store, and evaluate a pole telemetry reading (shared by HTTP & MQTT).

    Returns:
        tuple[dict, int]: (response_payload, http_status_code)
    """
    if not isinstance(data, dict):
        return {"error": "JSON object is required"}, 400

    raw_cmd = data.get("lamp_cmd")
    if raw_cmd not in (0, 1, False, True):
        return {"error": "lamp_cmd must be 0 or 1"}, 400
    lamp_cmd = int(bool(raw_cmd))

    try:
        lux = float(data.get("lux"))
        current = float(data.get("current"))
    except (TypeError, ValueError):
        return {"error": "lux and current must be numbers"}, 400
    if not (math.isfinite(lux) and math.isfinite(current)) or lux < 0 or current < 0:
        return {"error": "lux and current must be non-negative finite numbers"}, 400

    raw_day = data.get("is_daytime", False)
    if not isinstance(raw_day, bool):
        return {"error": "is_daytime must be a boolean"}, 400

    reading = {
        "lamp_cmd": lamp_cmd,
        "lux": lux,
        "current": current,
        "is_daytime": raw_day,
    }

    # Optional explicit fault field from MQTT/ESP32 payload
    raw_fault = data.get("fault")
    explicit_fault = None
    if raw_fault is not None:
        cleaned_fault = str(raw_fault).strip().upper()
        if cleaned_fault and cleaned_fault not in ("NONE", "OK", "NULL"):
            explicit_fault = cleaned_fault[:50]

    clean_code = (pole_code or "").strip().upper()
    if not clean_code or len(clean_code) > 50:
        return {"error": "Invalid pole_code"}, 400

    owns_conn = conn is None
    cursor = None
    try:
        if owns_conn:
            conn = mysql.connector.connect(
                host=DB_HOST,
                user=DB_USER,
                password=DB_PASSWORD,
                database=DB_NAME,
            )
        cursor = conn.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT id, pole_code, location, latitude, longitude, status, healthy_streak
            FROM poles
            WHERE pole_code = %s
            """,
            (clean_code,),
        )
        pole = cursor.fetchone()
        if not pole:
            return {"error": f"Unknown pole '{clean_code}'"}, 404

        fault_type = evaluate_pole_reading(reading, pole) or explicit_fault

        # Store raw reading in sensor_readings
        cursor.execute(
            """
            INSERT INTO sensor_readings (pole_id, lamp_cmd, lux, current, fault_type)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (pole["id"], lamp_cmd, lux, current, fault_type),
        )
        reading_id = cursor.lastrowid

        # Check whether an open (non-Verified) ticket already exists for this pole
        cursor.execute(
            """
            SELECT id, status
            FROM complaints
            WHERE pole_id = %s AND status != %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (pole["id"], "Verified"),
        )
        open_ticket = cursor.fetchone()

        ticket_created = False
        complaint_id = open_ticket["id"] if open_ticket else None
        new_pole_status = pole["status"]

        if fault_type:
            new_pole_status = "Faulty"
            cursor.execute(
                """
                UPDATE poles
                SET status = %s, healthy_streak = 0, last_heartbeat = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                ("Faulty", pole["id"]),
            )
            if not open_ticket:
                description = (
                    f"{fault_type} detected on {pole['pole_code']} "
                    f"(lamp_cmd={lamp_cmd}, lux={lux}, current={current}A)."
                )
                cursor.execute(
                    """
                    INSERT INTO complaints
                        (name, phone, category, fault_type, description, location,
                         latitude, longitude, status, source, pole_id)
                    VALUES
                        (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        "Fault Engine",
                        None,
                        "streetlight",
                        fault_type,
                        description,
                        pole["location"],
                        pole["latitude"],
                        pole["longitude"],
                        "Detected",
                        "sensor",
                        pole["id"],
                    ),
                )
                complaint_id = cursor.lastrowid
                log_ticket_history(cursor, complaint_id, None, "Detected", "sensor")
                ticket_created = True
            elif open_ticket["status"] == "Repaired":
                # Repair failed verification: revert to In Progress and notify admin
                cursor.execute(
                    """
                    UPDATE complaints
                    SET status = %s, tech_note = %s
                    WHERE id = %s
                    """,
                    ("In Progress", f"Verification failed: {fault_type} still present", open_ticket["id"]),
                )
                log_ticket_history(cursor, open_ticket["id"], "Repaired", "In Progress", "system")
                notify_admin(
                    cursor,
                    open_ticket["id"],
                    pole["id"],
                    f"Streetlight verification failed on {pole['pole_code']} (Ticket #{open_ticket['id']}): {fault_type} still reported.",
                )
        else:
            if open_ticket and open_ticket["status"] == "Repaired":
                streak = (pole.get("healthy_streak") or 0) + 1
                if streak >= VERIFY_CONSECUTIVE_READINGS:
                    # Consecutive normal readings met -> auto-verify and restore pole to OK
                    cursor.execute(
                        """
                        UPDATE complaints
                        SET status = %s, verified_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        ("Verified", open_ticket["id"]),
                    )
                    log_ticket_history(cursor, open_ticket["id"], "Repaired", "Verified", "system")
                    open_ticket = None
                    complaint_id = None
                    new_pole_status = "OK"
                    cursor.execute(
                        """
                        UPDATE poles
                        SET status = %s, healthy_streak = 0, last_heartbeat = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        ("OK", pole["id"]),
                    )
                else:
                    cursor.execute(
                        """
                        UPDATE poles
                        SET healthy_streak = %s, last_heartbeat = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        (streak, pole["id"]),
                    )
            elif not open_ticket:
                new_pole_status = "OK"
                cursor.execute(
                    """
                    UPDATE poles
                    SET status = %s, healthy_streak = 0, last_heartbeat = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
                    ("OK", pole["id"]),
                )
            else:
                cursor.execute(
                    """
                    UPDATE poles
                    SET healthy_streak = 0, last_heartbeat = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
                    (pole["id"],),
                )

        conn.commit()
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        return {"error": f"Database error: {err}"}, 500
    finally:
        if cursor is not None:
            cursor.close()
        if owns_conn and conn is not None and conn.is_connected():
            conn.close()

    return (
        {
            "reading_id": reading_id,
            "pole_code": clean_code,
            "pole_id": pole["id"],
            "fault_type": fault_type,
            "pole_status": new_pole_status,
            "ticket_created": ticket_created,
            "complaint_id": complaint_id,
        },
        201,
    )


@app.route("/api/pole/<pole_code>/reading", methods=["POST"])
def receive_pole_reading(pole_code):
    """HTTP fallback endpoint for hardware telemetry (uses shared process_pole_reading)."""
    if not is_valid_device_token():
        return jsonify(error="Unauthorized device token"), 401

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="JSON body is required"), 400

    result, status_code = process_pole_reading(pole_code, data, conn=get_db())
    return jsonify(result), status_code


@app.route("/admin/poles/<pole_code>/command", methods=["POST"])
@login_required
def admin_send_pole_command(pole_code):
    """Send an MQTT command (e.g. lamp ON/OFF) to poles/<pole_code>/command."""
    cmd_val = (request.form.get("lamp_cmd") or "").strip()
    if cmd_val not in ("0", "1"):
        flash("Command must be 1 (ON) or 0 (OFF).", "error")
        return redirect(url_for("admin_poles"))

    payload = {"lamp_cmd": int(cmd_val)}
    ok, msg = publish_command(pole_code, payload)
    flash(msg, "success" if ok else "error")
    return redirect(url_for("admin_poles"))


def check_offline_poles():
    """Mark stale poles Offline (>30s since last_heartbeat) and open POLE_OFFLINE tickets."""
    conn = None
    cursor = None
    try:
        conn = mysql.connector.connect(
            host=DB_HOST,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME,
        )
        cursor = conn.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT id, pole_code, location, latitude, longitude, status
            FROM poles
            WHERE last_heartbeat IS NOT NULL
              AND last_heartbeat < (NOW() - INTERVAL %s SECOND)
            """,
            (HEARTBEAT_TIMEOUT_SEC,),
        )
        stale_poles = cursor.fetchall()

        for pole in stale_poles:
            if pole["status"] != "Offline":
                cursor.execute(
                    "UPDATE poles SET status = %s WHERE id = %s",
                    ("Offline", pole["id"]),
                )

            cursor.execute(
                """
                SELECT id
                FROM complaints
                WHERE pole_id = %s AND status != %s
                LIMIT 1
                """,
                (pole["id"], "Verified"),
            )
            if not cursor.fetchone():
                description = (
                    f"No heartbeat received from {pole['pole_code']} "
                    f"for more than {HEARTBEAT_TIMEOUT_SEC} seconds."
                )
                cursor.execute(
                    """
                    INSERT INTO complaints
                        (name, phone, category, fault_type, description, location,
                         latitude, longitude, status, source, pole_id)
                    VALUES
                        (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        "Heartbeat Monitor",
                        None,
                        "streetlight",
                        "POLE_OFFLINE",
                        description,
                        pole["location"],
                        pole["latitude"],
                        pole["longitude"],
                        "Detected",
                        "sensor",
                        pole["id"],
                    ),
                )
                cid = cursor.lastrowid
                log_ticket_history(cursor, cid, None, "Detected", "system")

        conn.commit()
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        print(f"[Heartbeat Warning] Could not check offline poles: {err}")
    finally:
        if cursor is not None:
            cursor.close()
        if conn is not None and conn.is_connected():
            conn.close()


_monitor_started = False
_monitor_stop_event = threading.Event()


def heartbeat_monitor_loop(stop_event):
    """Background loop checking for offline streetlight poles every 10 seconds."""
    while not stop_event.is_set():
        check_offline_poles()
        stop_event.wait(HEARTBEAT_INTERVAL_SEC)


def start_heartbeat_monitor():
    """Start the background heartbeat monitor thread once."""
    global _monitor_started
    if not _monitor_started:
        _monitor_started = True
        thread = threading.Thread(
            target=heartbeat_monitor_loop,
            args=(_monitor_stop_event,),
            daemon=True,
        )
        thread.start()


if __name__ == "__main__":
    start_heartbeat_monitor()
    start_mqtt_client(on_reading=process_pole_reading)
    # Disable the debug reloader so background threads run only once
    app.run(host="127.0.0.1", port=5000, debug=True, use_reloader=False)
