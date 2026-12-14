"""
System Evaluation Script (YOLOv8 + Fault Simulator + Ticket Workflow Timings)
------------------------------------------------------------------------------
Measures and exports evaluation metrics required by the project synopsis:
  1. Pothole detection accuracy, precision, recall, and F1 score on a labelled folder.
  2. Streetlight fault detection accuracy using simulator scenarios with known faults.
  3. Average time from fault telemetry to complaint ticket creation.
  4. Average time to repair verification (repaired -> verified & created -> verified).

Folder layouts supported for --images-dir (default: test_images):
  Option A (subfolders):
    test_images/pothole/*.jpg
    test_images/non_pothole/*.jpg
  Option B (CSV):
    test_images/labels.csv   with columns: filename,label  (pothole/1 or non_pothole/0)

Usage:
  python evaluate.py
  python evaluate.py --images-dir test_images --output evaluation_results.csv
  python evaluate.py --images-dir test_images --mqtt
"""

import argparse
import csv
import os
import time

from dotenv import load_dotenv
import mysql.connector
import requests

from detect import detect_pothole
from fault_engine import evaluate as evaluate_pole_reading
from simulate_pole import (
    FAULT_PAYLOADS,
    post_pole_reading_http,
    publish_pole_reading_mqtt,
)

load_dotenv()

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
POSITIVE_LABELS = {"1", "pothole", "potholes", "pos", "positive", "yes", "true"}
NEGATIVE_LABELS = {"0", "non_pothole", "non-pothole", "clean", "normal", "neg", "negative", "no", "false"}

EVAL_POLE_CODE = "EVAL-POLE-999"


def get_db_connection():
    """Create a MySQL connection using .env settings."""
    return mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "smart_infrastructure"),
    )


def discover_labelled_images(images_dir):
    """Collect (image_path, is_pothole_bool) pairs from subfolders or labels.csv."""
    if not images_dir or not os.path.isdir(images_dir):
        return []

    samples = []
    labels_csv = os.path.join(images_dir, "labels.csv")
    if os.path.isfile(labels_csv):
        with open(labels_csv, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                rel_name = (row.get("filename") or "").strip()
                raw_label = (row.get("label") or "").strip().lower()
                if not rel_name:
                    continue
                img_path = os.path.join(images_dir, rel_name)
                if not os.path.isfile(img_path):
                    continue
                if raw_label in POSITIVE_LABELS:
                    samples.append((img_path, True))
                elif raw_label in NEGATIVE_LABELS:
                    samples.append((img_path, False))
        return samples

    for entry in sorted(os.listdir(images_dir)):
        sub_dir = os.path.join(images_dir, entry)
        if not os.path.isdir(sub_dir):
            continue
        folder_key = entry.strip().lower()
        if folder_key in POSITIVE_LABELS:
            label = True
        elif folder_key in NEGATIVE_LABELS:
            label = False
        else:
            continue

        for root, _dirs, files in os.walk(sub_dir):
            for fname in sorted(files):
                ext = os.path.splitext(fname)[1].lower()
                if ext in IMAGE_EXTENSIONS:
                    samples.append((os.path.join(root, fname), label))

    return samples


def evaluate_potholes(images_dir, conf_threshold):
    """Run YOLOv8 detection over labelled images and compute accuracy/precision/recall."""
    samples = discover_labelled_images(images_dir)
    if not samples:
        return {
            "total": 0,
            "tp": 0,
            "fp": 0,
            "tn": 0,
            "fn": 0,
            "accuracy": None,
            "precision": None,
            "recall": None,
            "f1": None,
            "avg_ms": None,
            "note": f"No labelled images found in '{images_dir}' (add pothole/ and non_pothole/ subfolders).",
        }

    tp = fp = tn = fn = 0
    latencies_ms = []

    for img_path, actual in samples:
        start = time.perf_counter()
        predicted, _conf, _ann = detect_pothole(img_path, conf_threshold=conf_threshold)
        latencies_ms.append((time.perf_counter() - start) * 1000.0)

        if actual and predicted:
            tp += 1
        elif not actual and predicted:
            fp += 1
        elif not actual and not predicted:
            tn += 1
        else:
            fn += 1

    total = len(samples)
    accuracy = (tp + tn) / total if total else None
    precision = tp / (tp + fp) if (tp + fp) > 0 else None
    recall = tp / (tp + fn) if (tp + fn) > 0 else None
    if precision is not None and recall is not None and (precision + recall) > 0:
        f1 = 2 * precision * recall / (precision + recall)
    else:
        f1 = 0.0 if (precision is not None and recall is not None) else None

    return {
        "total": total,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "accuracy": round(accuracy * 100.0, 2) if accuracy is not None else None,
        "precision": round(precision * 100.0, 2) if precision is not None else None,
        "recall": round(recall * 100.0, 2) if recall is not None else None,
        "f1": round(f1 * 100.0, 2) if f1 is not None else None,
        "avg_ms": round(sum(latencies_ms) / len(latencies_ms), 2),
        "note": f"TP={tp}, FP={fp}, TN={tn}, FN={fn} @ conf>={conf_threshold}",
    }


def is_flask_running(base_url):
    """Return True if the Flask server responds on '/'."""
    try:
        resp = requests.get(f"{base_url.rstrip('/')}/", timeout=2)
        return resp.status_code < 500
    except requests.RequestException:
        return False


def build_fault_scenarios():
    """Known ground-truth scenarios built from simulate_pole.FAULT_PAYLOADS."""
    return [
        ("Normal (Night ON)", FAULT_PAYLOADS["none"], None),
        ("Lamp Failure", FAULT_PAYLOADS["lamp_failure"], "LAMP_FAILURE"),
        ("Wiring Power Fault", FAULT_PAYLOADS["wiring"], "WIRING_POWER_FAULT"),
        ("Stuck ON (Night)", FAULT_PAYLOADS["stuck_on"], "STUCK_ON"),
        (
            "Stuck ON (Daytime)",
            {"lamp_cmd": 0, "lux": 75.0, "current": 0.40, "is_daytime": True, "fault": None},
            "STUCK_ON",
        ),
    ]


def ensure_eval_pole(cursor):
    """Create or reset the dedicated EVAL-POLE-999 row used for isolated testing."""
    cursor.execute("SELECT id FROM poles WHERE pole_code = %s", (EVAL_POLE_CODE,))
    row = cursor.fetchone()
    if row:
        pole_id = row["id"]
        cursor.execute("DELETE FROM complaints WHERE pole_id = %s", (pole_id,))
        cursor.execute("DELETE FROM sensor_readings WHERE pole_id = %s", (pole_id,))
        cursor.execute(
            "UPDATE poles SET status = %s, healthy_streak = 0, last_heartbeat = NULL WHERE id = %s",
            ("OK", pole_id),
        )
        return pole_id

    cursor.execute(
        """
        INSERT INTO poles (pole_code, location, latitude, longitude, status)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (EVAL_POLE_CODE, "Evaluation Test Bench", 13.2150000, 74.7430000, "OK"),
    )
    return cursor.lastrowid


def cleanup_eval_pole(cursor, pole_id):
    """Remove temporary evaluation rows from MySQL."""
    if not pole_id:
        return
    cursor.execute("DELETE FROM complaints WHERE pole_id = %s", (pole_id,))
    cursor.execute("DELETE FROM sensor_readings WHERE pole_id = %s", (pole_id,))
    cursor.execute("DELETE FROM poles WHERE id = %s", (pole_id,))


def clear_eval_open_tickets(conn, cursor, pole_id):
    """Remove open tickets on EVAL-POLE-999 between fault scenarios."""
    cursor.execute("DELETE FROM complaints WHERE pole_id = %s", (pole_id,))
    cursor.execute("UPDATE poles SET status = %s, healthy_streak = 0 WHERE id = %s", ("OK", pole_id))
    conn.commit()


def wait_for_latest_reading(conn, cursor, pole_id, min_reading_id, timeout_sec=5.0):
    """Poll sensor_readings (for MQTT async delivery) until a new row arrives."""
    deadline = time.perf_counter() + timeout_sec
    while time.perf_counter() < deadline:
        conn.commit()
        cursor.execute(
            """
            SELECT id, fault_type
            FROM sensor_readings
            WHERE pole_id = %s AND id > %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (pole_id, min_reading_id),
        )
        row = cursor.fetchone()
        if row:
            return row
        time.sleep(0.05)
    return None


def evaluate_faults_and_workflow(base_url, use_mqtt=False, keep_db_rows=False):
    """Evaluate fault accuracy with known scenarios plus ticket creation & verification timings."""
    scenarios = build_fault_scenarios()
    token = (os.getenv("DEVICE_TOKEN") or "").strip()
    mqtt_host = (os.getenv("MQTT_HOST") or "127.0.0.1").strip()
    mqtt_port = int(os.getenv("MQTT_PORT") or 1883)
    mqtt_user = (os.getenv("MQTT_USER") or "").strip()
    mqtt_password = os.getenv("MQTT_PASSWORD") or ""
    verify_n = max(1, int(os.getenv("VERIFY_CONSECUTIVE_READINGS", "3")))

    server_up = is_flask_running(base_url)
    conn = None
    cursor = None
    pole_id = None

    fault_correct = 0
    fault_total = len(scenarios)
    creation_times_ms = []
    sim_verification_times_ms = []
    mode_used = "local_fault_engine"

    try:
        conn = get_db_connection()
    except mysql.connector.Error:
        conn = None

    # Use live simulator path if Flask + MySQL are running and credentials allow
    can_run_live = bool(conn is not None and server_up and (use_mqtt or token))

    try:
        if can_run_live:
            cursor = conn.cursor(dictionary=True)
            pole_id = ensure_eval_pole(cursor)
            conn.commit()
            mode_used = "live_mqtt" if use_mqtt else "live_http"

            for _label, raw_payload, expected_fault in scenarios:
                # Strip pre-labelled 'fault' key so the server's fault_engine is genuinely tested
                payload = {
                    "lamp_cmd": raw_payload["lamp_cmd"],
                    "lux": raw_payload["lux"],
                    "current": raw_payload["current"],
                    "is_daytime": raw_payload["is_daytime"],
                }

                cursor.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM sensor_readings WHERE pole_id = %s", (pole_id,))
                max_id = (cursor.fetchone() or {}).get("max_id") or 0

                t_start = time.perf_counter()
                actual_fault = None
                ticket_created = False

                if use_mqtt:
                    published = publish_pole_reading_mqtt(
                        mqtt_host, mqtt_port, mqtt_user, mqtt_password, EVAL_POLE_CODE, payload
                    )
                    if published:
                        reading_row = wait_for_latest_reading(conn, cursor, pole_id, max_id)
                        if reading_row:
                            actual_fault = reading_row["fault_type"]
                        cursor.execute(
                            "SELECT id FROM complaints WHERE pole_id = %s AND status != %s LIMIT 1",
                            (pole_id, "Verified"),
                        )
                        ticket_created = cursor.fetchone() is not None
                else:
                    resp = post_pole_reading_http(base_url, EVAL_POLE_CODE, token, payload)
                    if resp is not None and resp.status_code == 201:
                        data = resp.json()
                        actual_fault = data.get("fault_type")
                        ticket_created = bool(data.get("ticket_created"))

                elapsed_ms = (time.perf_counter() - t_start) * 1000.0
                if actual_fault == expected_fault:
                    fault_correct += 1
                if expected_fault is not None and ticket_created:
                    creation_times_ms.append(elapsed_ms)

                clear_eval_open_tickets(conn, cursor, pole_id)

            # Live verification cycle test: inject fault -> mark Repaired -> send N healthy readings
            if not use_mqtt:
                resp = post_pole_reading_http(base_url, EVAL_POLE_CODE, token, FAULT_PAYLOADS["lamp_failure"])
                if resp is not None and resp.status_code == 201:
                    cid = resp.json().get("complaint_id")
                    if cid:
                        cursor.execute(
                            "UPDATE complaints SET status = %s, repaired_at = CURRENT_TIMESTAMP WHERE id = %s",
                            ("Repaired", cid),
                        )
                        conn.commit()
                        t_ver_start = time.perf_counter()
                        verified_ok = False
                        for _ in range(verify_n):
                            post_pole_reading_http(base_url, EVAL_POLE_CODE, token, FAULT_PAYLOADS["none"])
                        cursor.execute("SELECT status FROM complaints WHERE id = %s", (cid,))
                        row = cursor.fetchone()
                        if row and row["status"] == "Verified":
                            verified_ok = True
                        if verified_ok:
                            sim_verification_times_ms.append((time.perf_counter() - t_ver_start) * 1000.0)
                clear_eval_open_tickets(conn, cursor, pole_id)
        else:
            # Offline fallback: evaluate directly against fault_engine.evaluate()
            for _label, payload, expected_fault in scenarios:
                t_start = time.perf_counter()
                actual_fault = evaluate_pole_reading(payload)
                elapsed_ms = (time.perf_counter() - t_start) * 1000.0
                if actual_fault == expected_fault:
                    fault_correct += 1
                if expected_fault is not None:
                    creation_times_ms.append(elapsed_ms)

        # Query historical timings from real MySQL data (before cleanup or excluding eval pole)
        db_fault_to_ticket_sec = None
        db_repaired_to_verified_sec = None
        db_created_to_verified_sec = None
        verified_count = 0

        if conn is not None:
            if cursor is None:
                cursor = conn.cursor(dictionary=True)

            if not keep_db_rows and pole_id is not None:
                cleanup_eval_pole(cursor, pole_id)
                conn.commit()
                pole_id = None

            # Average time from earliest matching fault reading to sensor ticket creation
            cursor.execute(
                """
                SELECT AVG(TIMESTAMPDIFF(SECOND, sr.first_fault_at, c.created_at)) AS avg_sec
                FROM complaints c
                INNER JOIN (
                    SELECT pole_id, fault_type, MIN(created_at) AS first_fault_at
                    FROM sensor_readings
                    WHERE pole_id IS NOT NULL AND fault_type IS NOT NULL
                    GROUP BY pole_id, fault_type
                ) sr ON sr.pole_id = c.pole_id AND sr.fault_type = c.fault_type
                WHERE c.source = %s AND c.created_at >= sr.first_fault_at
                """,
                ("sensor",),
            )
            row = cursor.fetchone() or {}
            if row.get("avg_sec") is not None:
                db_fault_to_ticket_sec = round(float(row["avg_sec"]), 3)

            # Average time from Repaired -> Verified and Created -> Verified
            cursor.execute(
                """
                SELECT COUNT(*) AS verified_cnt,
                       AVG(CASE WHEN repaired_at IS NOT NULL AND verified_at IS NOT NULL
                                THEN TIMESTAMPDIFF(SECOND, repaired_at, verified_at) END) AS avg_rep_to_ver,
                       AVG(CASE WHEN verified_at IS NOT NULL
                                THEN TIMESTAMPDIFF(SECOND, created_at, verified_at) END) AS avg_cre_to_ver
                FROM complaints
                WHERE status = %s
                """,
                ("Verified",),
            )
            vrow = cursor.fetchone() or {}
            verified_count = int(vrow.get("verified_cnt") or 0)
            if vrow.get("avg_rep_to_ver") is not None:
                db_repaired_to_verified_sec = round(float(vrow["avg_rep_to_ver"]), 3)
            if vrow.get("avg_cre_to_ver") is not None:
                db_created_to_verified_sec = round(float(vrow["avg_cre_to_ver"]), 3)
    finally:
        if cursor is not None:
            try:
                if not keep_db_rows and pole_id is not None and conn is not None and conn.is_connected():
                    cleanup_eval_pole(cursor, pole_id)
                    conn.commit()
            except mysql.connector.Error:
                pass
            cursor.close()
        if conn is not None and conn.is_connected():
            conn.close()

    fault_acc = round((fault_correct / fault_total) * 100.0, 2) if fault_total else None
    avg_sim_creation_ms = (
        round(sum(creation_times_ms) / len(creation_times_ms), 2) if creation_times_ms else None
    )
    avg_sim_verify_ms = (
        round(sum(sim_verification_times_ms) / len(sim_verification_times_ms), 2)
        if sim_verification_times_ms
        else None
    )

    return {
        "mode": mode_used,
        "fault_correct": fault_correct,
        "fault_total": fault_total,
        "fault_accuracy": fault_acc,
        "sim_fault_to_ticket_ms": avg_sim_creation_ms,
        "sim_repaired_to_verified_ms": avg_sim_verify_ms,
        "db_fault_to_ticket_sec": db_fault_to_ticket_sec,
        "db_repaired_to_verified_sec": db_repaired_to_verified_sec,
        "db_created_to_verified_sec": db_created_to_verified_sec,
        "db_verified_tickets": verified_count,
    }


def format_metric_rows(pothole_metrics, fault_metrics):
    """Build normalized rows for both terminal table and CSV output."""
    def fmt(val):
        return "N/A" if val is None else str(val)

    return [
        {
            "section": "YOLOv8 Pothole",
            "metric": "Labelled Images Evaluated",
            "value": fmt(pothole_metrics["total"]),
            "unit": "images",
            "details": pothole_metrics["note"],
        },
        {
            "section": "YOLOv8 Pothole",
            "metric": "Pothole Detection Accuracy",
            "value": fmt(pothole_metrics["accuracy"]),
            "unit": "%",
            "details": pothole_metrics["note"],
        },
        {
            "section": "YOLOv8 Pothole",
            "metric": "Pothole Precision",
            "value": fmt(pothole_metrics["precision"]),
            "unit": "%",
            "details": f"TP={pothole_metrics['tp']}, FP={pothole_metrics['fp']}",
        },
        {
            "section": "YOLOv8 Pothole",
            "metric": "Pothole Recall",
            "value": fmt(pothole_metrics["recall"]),
            "unit": "%",
            "details": f"TP={pothole_metrics['tp']}, FN={pothole_metrics['fn']}",
        },
        {
            "section": "YOLOv8 Pothole",
            "metric": "Pothole F1 Score",
            "value": fmt(pothole_metrics["f1"]),
            "unit": "%",
            "details": "Harmonic mean of precision and recall",
        },
        {
            "section": "YOLOv8 Pothole",
            "metric": "Average Inference Time",
            "value": fmt(pothole_metrics["avg_ms"]),
            "unit": "ms",
            "details": "Per-image predict() latency",
        },
        {
            "section": "Fault Simulator",
            "metric": "Fault Detection Accuracy",
            "value": fmt(fault_metrics["fault_accuracy"]),
            "unit": "%",
            "details": f"{fault_metrics['fault_correct']}/{fault_metrics['fault_total']} scenarios matched ({fault_metrics['mode']})",
        },
        {
            "section": "Fault Simulator",
            "metric": "Avg Fault-to-Ticket Creation (Simulator)",
            "value": fmt(fault_metrics["sim_fault_to_ticket_ms"]),
            "unit": "ms",
            "details": f"Measured via {fault_metrics['mode']}",
        },
        {
            "section": "Fault Simulator",
            "metric": "Avg Verification Time (Simulator)",
            "value": fmt(fault_metrics["sim_repaired_to_verified_ms"]),
            "unit": "ms",
            "details": "Repaired -> Verified after N consecutive healthy readings",
        },
        {
            "section": "Database History",
            "metric": "Avg Fault-to-Ticket Creation (MySQL)",
            "value": fmt(fault_metrics["db_fault_to_ticket_sec"]),
            "unit": "sec",
            "details": "Historical sensor_readings -> complaints delay",
        },
        {
            "section": "Database History",
            "metric": "Avg Repaired-to-Verified Time (MySQL)",
            "value": fmt(fault_metrics["db_repaired_to_verified_sec"]),
            "unit": "sec",
            "details": f"Across {fault_metrics['db_verified_tickets']} verified ticket(s)",
        },
        {
            "section": "Database History",
            "metric": "Avg Created-to-Verified Time (MySQL)",
            "value": fmt(fault_metrics["db_created_to_verified_sec"]),
            "unit": "sec",
            "details": f"End-to-end lifecycle across {fault_metrics['db_verified_tickets']} verified ticket(s)",
        },
    ]


def write_csv_report(output_path, rows):
    """Write evaluation summary metrics to a CSV file."""
    with open(output_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["section", "metric", "value", "unit", "details"])
        writer.writeheader()
        writer.writerows(rows)


def print_summary_table(rows):
    """Print an aligned summary table to stdout."""
    headers = ("Section", "Metric", "Value", "Unit", "Details")
    col_w = [
        max(len(headers[0]), *(len(r["section"]) for r in rows)),
        max(len(headers[1]), *(len(r["metric"]) for r in rows)),
        max(len(headers[2]), *(len(r["value"]) for r in rows)),
        max(len(headers[3]), *(len(r["unit"]) for r in rows)),
        max(len(headers[4]), *(len(r["details"]) for r in rows)),
    ]

    sep = "+-" + "-+-".join("-" * w for w in col_w) + "-+"
    fmt_row = "| " + " | ".join(f"{{:<{w}}}" for w in col_w) + " |"

    print("\n=== SYSTEM EVALUATION SUMMARY ===")
    print(sep)
    print(fmt_row.format(*headers))
    print(sep)
    for r in rows:
        print(fmt_row.format(r["section"], r["metric"], r["value"], r["unit"], r["details"]))
    print(sep)


def main():
    parser = argparse.ArgumentParser(description="Evaluate YOLOv8 pothole detection, fault engine, and ticket timings.")
    parser.add_argument("--images-dir", default="test_images", help="Folder of labelled test images (default: test_images)")
    parser.add_argument("--url", default="http://127.0.0.1:5000", help="Flask base URL (default: http://127.0.0.1:5000)")
    parser.add_argument("--conf", type=float, default=float(os.getenv("POTHOLE_CONF_THRESHOLD", "0.4")), help="YOLO confidence threshold")
    parser.add_argument("--mqtt", action="store_true", help="Send simulator fault tests over MQTT instead of HTTP")
    parser.add_argument("--skip-images", action="store_true", help="Skip YOLOv8 image evaluation")
    parser.add_argument("--no-cleanup", action="store_true", help="Keep EVAL-POLE-999 test rows in MySQL")
    parser.add_argument("--output", default="evaluation_results.csv", help="Output CSV path (default: evaluation_results.csv)")
    args = parser.parse_args()

    if args.skip_images:
        pothole_metrics = {
            "total": 0,
            "tp": 0,
            "fp": 0,
            "tn": 0,
            "fn": 0,
            "accuracy": None,
            "precision": None,
            "recall": None,
            "f1": None,
            "avg_ms": None,
            "note": "Skipped via --skip-images",
        }
    else:
        pothole_metrics = evaluate_potholes(args.images_dir, args.conf)

    fault_metrics = evaluate_faults_and_workflow(
        args.url,
        use_mqtt=args.mqtt,
        keep_db_rows=args.no_cleanup,
    )

    rows = format_metric_rows(pothole_metrics, fault_metrics)
    write_csv_report(args.output, rows)
    print_summary_table(rows)
    print(f"\nSaved CSV report to: {os.path.abspath(args.output)}")


if __name__ == "__main__":
    main()
