"""
Streetlight Pole Hardware Simulator (HTTP & MQTT)
-------------------------------------------------
Posts fake telemetry readings either via:
  - HTTP fallback: POST /api/pole/<pole_code>/reading (with X-Device-Token)
  - MQTT broker  : --mqtt publishes to poles/<pole_code>/telemetry

Usage:
  # HTTP mode:
  python simulate_pole.py --pole POLE-001 --fault lamp_failure

  # MQTT mode:
  python simulate_pole.py --pole POLE-001 --mqtt
  python simulate_pole.py --pole POLE-001 --fault lamp_failure --mqtt
  python simulate_pole.py --pole POLE-002 --fault wiring --mqtt
  python simulate_pole.py --pole POLE-003 --fault stuck_on --mqtt
  python simulate_pole.py --pole POLE-001 --fault offline --mqtt
"""

import argparse
import json
import os
import sys
import time

from dotenv import load_dotenv
import paho.mqtt.publish as mqtt_publish
import requests

load_dotenv()

DEFAULT_URL = "http://127.0.0.1:5000"

FAULT_PAYLOADS = {
    "none": {"lamp_cmd": 1, "lux": 85.0, "current": 0.45, "is_daytime": False, "fault": None},
    "lamp_failure": {"lamp_cmd": 1, "lux": 4.0, "current": 0.01, "is_daytime": False, "fault": "LAMP_FAILURE"},
    "wiring": {"lamp_cmd": 1, "lux": 12.0, "current": 2.40, "is_daytime": False, "fault": "WIRING_POWER_FAULT"},
    "stuck_on": {"lamp_cmd": 0, "lux": 85.0, "current": 0.45, "is_daytime": False, "fault": "STUCK_ON"},
}


def post_pole_reading_http(base_url, pole_code, token, payload):
    """Send one telemetry reading over HTTP with X-Device-Token header."""
    endpoint = f"{base_url.rstrip('/')}/api/pole/{pole_code}/reading"
    headers = {"X-Device-Token": token}
    try:
        resp = requests.post(endpoint, json=payload, headers=headers, timeout=5)
        print(f"[HTTP {pole_code}] Sent {payload} -> HTTP {resp.status_code}: {resp.text.strip()}")
        return resp
    except requests.RequestException as err:
        print(f"[HTTP Error] Could not reach {endpoint}: {err}")
        return None


def publish_pole_reading_mqtt(mqtt_host, mqtt_port, mqtt_user, mqtt_password, pole_code, payload):
    """Publish one telemetry JSON reading to poles/<pole_code>/telemetry."""
    topic = f"poles/{pole_code}/telemetry"
    auth = {"username": mqtt_user, "password": mqtt_password} if mqtt_user else None
    body = json.dumps(payload)
    try:
        mqtt_publish.single(
            topic,
            payload=body,
            hostname=mqtt_host,
            port=mqtt_port,
            auth=auth,
            qos=1,
        )
        print(f"[MQTT {pole_code}] Published to '{topic}': {body}")
        return True
    except Exception as err:
        print(f"[MQTT Error] Could not publish to {mqtt_host}:{mqtt_port} ({err})")
        return False


def main():
    parser = argparse.ArgumentParser(description="Simulate streetlight pole telemetry via HTTP or MQTT.")
    parser.add_argument("--pole", default="POLE-001", help="Pole code (default: POLE-001)")
    parser.add_argument(
        "--fault",
        choices=["none", "lamp_failure", "wiring", "stuck_on", "offline"],
        default="none",
        help="Fault scenario to simulate (default: none)",
    )
    parser.add_argument("--mqtt", action="store_true", help="Publish to MQTT broker instead of HTTP")
    parser.add_argument("--url", default=DEFAULT_URL, help="Flask server base URL (HTTP mode)")
    parser.add_argument("--interval", type=float, default=5.0, help="Seconds between readings (default: 5)")
    parser.add_argument("--count", type=int, default=None, help="Optional number of readings before exiting")
    args = parser.parse_args()

    pole_code = args.pole.strip().upper()

    mqtt_host = (os.getenv("MQTT_HOST") or "127.0.0.1").strip()
    mqtt_port = int(os.getenv("MQTT_PORT") or 1883)
    mqtt_user = (os.getenv("MQTT_USER") or "").strip()
    mqtt_password = os.getenv("MQTT_PASSWORD") or ""

    token = (os.getenv("DEVICE_TOKEN") or "").strip()
    if not args.mqtt and not token:
        print("[Error] DEVICE_TOKEN is not set in .env. Set DEVICE_TOKEN for HTTP mode (or use --mqtt).")
        sys.exit(1)

    def send_once(payload):
        if args.mqtt:
            publish_pole_reading_mqtt(mqtt_host, mqtt_port, mqtt_user, mqtt_password, pole_code, payload)
        else:
            post_pole_reading_http(args.url, pole_code, token, payload)

    if args.fault == "offline":
        print(f"Simulating offline pole for {pole_code}: sending 1 initial heartbeat, then going silent...")
        send_once(FAULT_PAYLOADS["none"])
        wait_sec = 35
        print(f"Waiting {wait_sec}s without heartbeats so the background monitor marks {pole_code} Offline...")
        try:
            time.sleep(wait_sec)
        except KeyboardInterrupt:
            print("\nStopped.")
            return
        print(f"Done waiting. Check /admin and /admin/poles for {pole_code} ('Offline' / 'POLE_OFFLINE').")
        return

    payload = FAULT_PAYLOADS[args.fault]
    mode = f"MQTT ({mqtt_host}:{mqtt_port})" if args.mqtt else f"HTTP ({args.url})"
    print(f"Simulating '{args.fault}' on {pole_code} via {mode} (Ctrl+C to stop)")
    sent = 0
    try:
        while args.count is None or sent < args.count:
            send_once(payload)
            sent += 1
            if args.count is None or sent < args.count:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nSimulation stopped.")


if __name__ == "__main__":
    main()
