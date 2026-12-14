"""
Smart Public Infrastructure Management Platform
Flask backend configured with MySQL (.env) and citizen complaint submission.
"""

from datetime import datetime
from functools import wraps
import math
import os
import secrets

from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
import mysql.connector
from PIL import Image, UnidentifiedImageError
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash
from werkzeug.utils import secure_filename

from detect import detect_pothole

# Load environment variables from .env
load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg"}
ALLOWED_CATEGORIES = {"pothole", "streetlight", "other"}
ALLOWED_STATUSES = {"Pending", "In Progress", "Resolved"}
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
    """Validate extension, size, and real image bytes, then save into uploads/.

    Returns:
        tuple[str | None, str | None, str | None, int]:
            (relative_path, full_path, error_message, http_status)
    """
    if not is_allowed_image(image.filename):
        return None, None, "Only PNG, JPG, and JPEG images are allowed.", 400

    image.stream.seek(0, os.SEEK_END)
    file_size = image.stream.tell()
    image.stream.seek(0)
    if file_size == 0:
        return None, None, "Uploaded image file is empty.", 400
    if file_size > MAX_IMAGE_BYTES:
        return None, None, "Uploaded image is too large. Maximum allowed size is 5 MB.", 400

    # Verify actual image headers/bytes using Pillow so disguised non-images are rejected
    try:
        with Image.open(image.stream) as img:
            img_format = (img.format or "").upper()
            img.verify()
        if img_format not in {"PNG", "JPEG"}:
            return None, None, "Uploaded file is not a valid PNG or JPEG image.", 400
    except (UnidentifiedImageError, OSError, ValueError, ImportError):
        return None, None, "Uploaded file is not a valid PNG or JPEG image.", 400
    finally:
        image.stream.seek(0)

    ext = image.filename.rsplit(".", 1)[1].lower()
    safe_name = secure_filename(image.filename)
    if not safe_name or "." not in safe_name:
        safe_name = f"upload.{ext}"

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    unique_filename = f"{timestamp}_{safe_name}"
    full_save_path = os.path.join(app.config["UPLOAD_FOLDER"], unique_filename)
    image.save(full_save_path)
    saved_rel_path = os.path.join("uploads", unique_filename).replace("\\", "/")
    return saved_rel_path, full_save_path, None, 200


@app.errorhandler(RequestEntityTooLarge)
def handle_large_file(_err):
    """Show a friendly validation error when an uploaded image exceeds 5 MB."""
    msg = "Uploaded image is too large. Maximum allowed size is 5 MB."
    if request.path.startswith("/admin/scan"):
        return render_template("admin_scan.html", result=None, error=msg, location=""), 413
    return render_template("index.html", error=msg, form_data={}), 413


@app.route("/", methods=["GET"])
def home():
    """Render the citizen complaint submission form."""
    return render_template("index.html", error=None, form_data={})


@app.route("/uploads/<filename>", methods=["GET"])
def uploaded_file(filename):
    """Serve uploaded complaint images safely from the uploads folder."""
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


@app.route("/track", methods=["GET", "POST"])
def track_complaints():
    """Search complaints by complaint ID or phone number and render results."""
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
            if clean_query.isdigit():
                sql = """
                    SELECT id, category, description, location, image_path, status, created_at
                    FROM complaints
                    WHERE id = %s OR phone = %s
                    ORDER BY created_at DESC, id DESC
                """
                cursor.execute(sql, (int(clean_query), clean_query))
            else:
                sql = """
                    SELECT id, category, description, location, image_path, status, created_at
                    FROM complaints
                    WHERE phone = %s
                    ORDER BY created_at DESC, id DESC
                """
                cursor.execute(sql, (clean_query,))

            complaints = attach_image_filename(cursor.fetchall())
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
    )


@app.route("/submit", methods=["POST"])
def submit_complaint():
    """Validate citizen complaint form, save image, insert into MySQL, show ID."""
    name = (request.form.get("name") or "").strip()
    phone = (request.form.get("phone") or "").strip()
    category = (request.form.get("category") or "").strip().lower()
    description = (request.form.get("description") or "").strip()
    location = (request.form.get("location") or "").strip()
    lat_raw = request.form.get("latitude")
    lng_raw = request.form.get("longitude")

    form_data = {
        "name": name,
        "phone": phone,
        "category": category,
        "description": description,
        "location": location,
        "latitude": lat_raw or "",
        "longitude": lng_raw or "",
    }

    # Validate required text inputs and column lengths
    if not name or not phone or not description or not location:
        return (
            render_template(
                "index.html",
                error="Please fill in your name, phone, description, and location.",
                form_data=form_data,
            ),
            400,
        )

    if len(name) > 100 or len(phone) > 20 or len(location) > 255:
        return (
            render_template(
                "index.html",
                error="Name (max 100), phone (max 20), or location (max 255) is too long.",
                form_data=form_data,
            ),
            400,
        )

    if category not in ALLOWED_CATEGORIES:
        return (
            render_template(
                "index.html",
                error="Please choose a valid category (pothole, streetlight, or other).",
                form_data=form_data,
            ),
            400,
        )

    # Validate optional GPS coordinates
    try:
        latitude = parse_optional_coord(lat_raw, -90.0, 90.0)
        longitude = parse_optional_coord(lng_raw, -180.0, 180.0)
    except ValueError:
        return (
            render_template(
                "index.html",
                error="Invalid GPS coordinates received.",
                form_data=form_data,
            ),
            400,
        )

    # Validate and save uploaded image (if provided)
    image = request.files.get("image")
    saved_image_path = None
    full_save_path = None
    if image and image.filename:
        saved_image_path, full_save_path, err_msg, err_code = save_uploaded_image(image)
        if err_msg:
            return render_template("index.html", error=err_msg, form_data=form_data), err_code

    # Run YOLOv8 pothole detection automatically for pothole complaints
    detected = False
    confidence = None
    if category == "pothole" and full_save_path:
        try:
            found, conf, annotated_path = detect_pothole(full_save_path)
            detected = bool(found)
            confidence = conf
            if annotated_path:
                saved_image_path = annotated_path
        except Exception as err:
            print(f"[AI Warning] Pothole detection skipped: {err}")

    # Insert complaint into MySQL using %s placeholders
    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        sql = """
            INSERT INTO complaints
                (name, phone, category, description, location, latitude, longitude,
                 image_path, status, source, detected, confidence)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
        values = (
            name,
            phone,
            category,
            description,
            location,
            latitude,
            longitude,
            saved_image_path,
            "Pending",
            "citizen",
            detected,
            confidence,
        )
        cursor.execute(sql, values)
        conn.commit()
        complaint_id = cursor.lastrowid
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        return (
            render_template(
                "index.html",
                error=f"Database error: could not save complaint ({err}).",
                form_data=form_data,
            ),
            500,
        )
    finally:
        if cursor is not None:
            cursor.close()

    return (
        render_template(
            "success.html",
            complaint_id=complaint_id,
            category=category,
            status="Pending",
        ),
        201,
    )


def login_required(view):
    """Redirect unauthenticated users to the admin login page."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("admin_id"):
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapped


def attach_image_filename(rows):
    """Attach image_filename and image_url for /uploads/ or /static/detected/ paths."""
    for row in rows:
        img = row.get("image_path")
        if not img:
            row["image_filename"] = None
            row["image_url"] = None
        elif img.startswith("static/"):
            row["image_filename"] = os.path.basename(img)
            row["image_url"] = "/" + img.lstrip("/")
        else:
            row["image_filename"] = os.path.basename(img)
            row["image_url"] = url_for("uploaded_file", filename=row["image_filename"])
    return rows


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
    """Render admin summary cards and filtered complaints table."""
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
        "pending_count": 0,
        "in_progress_count": 0,
        "resolved_count": 0,
    }
    complaints = []
    error = None

    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)

        # Summary counts across all complaints
        cursor.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN status = 'Pending' THEN 1 ELSE 0 END), 0) AS pending_count,
                COALESCE(SUM(CASE WHEN status = 'In Progress' THEN 1 ELSE 0 END), 0) AS in_progress_count,
                COALESCE(SUM(CASE WHEN status = 'Resolved' THEN 1 ELSE 0 END), 0) AS resolved_count
            FROM complaints
            """
        )
        row = cursor.fetchone()
        if row:
            summary = row

        # Filtered complaints using parameterized %s clauses
        clauses = []
        params = []
        if filters["category"]:
            clauses.append("category = %s")
            params.append(filters["category"])
        if filters["status"]:
            clauses.append("status = %s")
            params.append(filters["status"])
        if filters["source"]:
            clauses.append("source = %s")
            params.append(filters["source"])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT id, name, phone, category, description, location, image_path,
                   status, source, detected, confidence, created_at
            FROM complaints
            {where_sql}
            ORDER BY created_at DESC, id DESC
        """
        cursor.execute(sql, tuple(params))
        complaints = attach_image_filename(cursor.fetchall())
    except mysql.connector.Error as err:
        error = f"Database error: could not load complaints ({err})."
    finally:
        if cursor is not None:
            cursor.close()

    return render_template(
        "admin.html",
        summary=summary,
        complaints=complaints,
        filters=filters,
        error=error,
    )


@app.route("/admin/update/<int:complaint_id>", methods=["POST"])
@login_required
def admin_update_status(complaint_id):
    """Update complaint status by ID using %s placeholders."""
    new_status = (request.form.get("status") or "").strip()
    redirect_params = {
        "category": (request.args.get("category") or "").strip(),
        "status": (request.args.get("status") or "").strip(),
        "source": (request.args.get("source") or "").strip(),
    }
    redirect_kwargs = {k: v for k, v in redirect_params.items() if v}

    if new_status not in ALLOWED_STATUSES:
        flash("Invalid status value.", "error")
        return redirect(url_for("admin_dashboard", **redirect_kwargs))

    conn = None
    cursor = None
    try:
        conn = get_db()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "UPDATE complaints SET status = %s WHERE id = %s",
            (new_status, complaint_id),
        )
        conn.commit()
        if cursor.rowcount == 0:
            flash(f"Complaint #{complaint_id} was not found.", "error")
        else:
            flash(f"Complaint #{complaint_id} updated to {new_status}.", "success")
    except mysql.connector.Error as err:
        if conn is not None and conn.is_connected():
            conn.rollback()
        flash(f"Database error: could not update status ({err}).", "error")
    finally:
        if cursor is not None:
            cursor.close()

    return redirect(url_for("admin_dashboard", **redirect_kwargs))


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
            found, confidence, annotated_path = detect_pothole(full_save_path)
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
                        (name, phone, category, description, location, image_path, status, source, detected, confidence)
                    VALUES
                        (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """
                values = (
                    "AI Road Scanner",
                    None,
                    "pothole",
                    f"Pothole detected automatically by YOLOv8 (confidence {confidence:.0%}).",
                    location or "AI Road Scan",
                    annotated_path or saved_rel_path,
                    "Pending",
                    "AI",
                    True,
                    confidence,
                )
                cursor.execute(sql, values)
                conn.commit()
                complaint_id = cursor.lastrowid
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


@app.route("/api/sensor", methods=["POST"])
def receive_sensor_reading():
    """Accept ESP32 JSON {light_id, ldr_value, status}, log reading, and auto-create fault complaint."""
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

        # 2. If FAULT, create a streetlight complaint unless one is already open for this light
        if status == "FAULT":
            cursor.execute(
                """
                SELECT id
                FROM complaints
                WHERE category = %s
                  AND source = %s
                  AND location = %s
                  AND status IN (%s, %s)
                ORDER BY id DESC
                LIMIT 1
                """,
                ("streetlight", "sensor", light_id, "Pending", "In Progress"),
            )
            existing = cursor.fetchone()
            if existing:
                complaint_id = existing["id"]
            else:
                description = f"Streetlight fault detected on {light_id} (LDR value: {ldr_value})."
                cursor.execute(
                    """
                    INSERT INTO complaints
                        (name, phone, category, description, location, status, source)
                    VALUES
                        (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    ("ESP32 Sensor", None, "streetlight", description, light_id, "Pending", "sensor"),
                )
                complaint_id = cursor.lastrowid
                complaint_created = True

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


if __name__ == "__main__":
    # Start the local development server on http://127.0.0.1:5000
    app.run(host="127.0.0.1", port=5000, debug=True)
