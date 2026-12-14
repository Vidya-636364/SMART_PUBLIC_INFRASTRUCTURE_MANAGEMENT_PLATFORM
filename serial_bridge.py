"""
Serial-to-HTTP Bridge for Arduino Uno Streetlight Monitor
---------------------------------------------------------
Reads lines formatted as "<light_id>,<ldr_value>" (e.g. "LIGHT1,320") from
the Arduino serial port, decides whether the streetlight is "OK" or "FAULT",
and POSTs JSON to the Flask endpoint http://127.0.0.1:5000/api/sensor.

Usage:
  # With Arduino Uno plugged into COM3:
  python serial_bridge.py --port COM3

  # Without hardware (simulation mode):
  python serial_bridge.py --simulate
"""

import argparse
import os
import time

from dotenv import load_dotenv
import requests
import serial

load_dotenv()

DEFAULT_PORT = "COM3"
DEFAULT_BAUD = 9600
DEFAULT_API_URL = "http://127.0.0.1:5000/api/sensor"
DEFAULT_DARK_THRESHOLD = 400  # Below this value means the sensor still reads dark


def evaluate_status(ldr_value, dark_threshold):
    """Return 'FAULT' if the lamp should be on but the sensor still reads dark, else 'OK'."""
    if ldr_value < dark_threshold:
        return "FAULT"
    return "OK"


def parse_serial_line(line):
    """Parse 'LIGHT1,320' into (light_id, ldr_value) or return None if invalid."""
    text = line.strip()
    if not text or "," not in text:
        return None
    parts = text.split(",", 1)
    light_id = parts[0].strip()
    if not light_id:
        return None
    try:
        ldr_value = int(parts[1].strip())
    except ValueError:
        return None
    return light_id, ldr_value


def post_reading(api_url, light_id, ldr_value, status):
    """Send reading JSON to Flask /api/sensor with X-Device-Token and print the result."""
    token = (os.getenv("DEVICE_TOKEN") or "").strip()
    if not token:
        print("[Error] DEVICE_TOKEN is not set in .env. Refusing unauthenticated sensor POST.")
        return None
    payload = {
        "light_id": light_id,
        "ldr_value": ldr_value,
        "status": status,
    }
    headers = {"X-Device-Token": token}
    try:
        resp = requests.post(api_url, json=payload, headers=headers, timeout=5)
        print(f"Sent {payload} -> HTTP {resp.status_code}: {resp.text.strip()}")
        return resp.status_code
    except requests.RequestException as err:
        print(f"[Error] Could not reach {api_url}: {err}")
        return None


def run_simulation(api_url, dark_threshold, interval, max_steps=None):
    """Send fake LDR readings so the platform can be tested without Arduino hardware."""
    fake_readings = [
        ("LIGHT1", 720),  # OK: bright light detected
        ("LIGHT1", 650),  # OK: normal light
        ("LIGHT1", 150),  # FAULT: lamp should be on, but sensor still reads dark
        ("LIGHT1", 740),  # OK: light restored
    ]
    print(f"Running in --simulate mode -> {api_url} (threshold={dark_threshold})")
    step = 0
    try:
        while max_steps is None or step < max_steps:
            light_id, ldr_value = fake_readings[step % len(fake_readings)]
            status = evaluate_status(ldr_value, dark_threshold)
            post_reading(api_url, light_id, ldr_value, status)
            step += 1
            if max_steps is None or step < max_steps:
                time.sleep(interval)
    except KeyboardInterrupt:
        print("\nSimulation stopped.")


def run_serial(port, baud, api_url, dark_threshold):
    """Listen on the configured COM port and forward valid readings to Flask."""
    print(f"Listening on {port} at {baud} baud -> {api_url} (threshold={dark_threshold})")
    with serial.Serial(port, baud, timeout=1) as ser:
        # Arduino resets when serial opens; give it a moment to boot
        time.sleep(2)
        try:
            while True:
                raw = ser.readline().decode("utf-8", errors="ignore")
                parsed = parse_serial_line(raw)
                if not parsed:
                    continue
                light_id, ldr_value = parsed
                status = evaluate_status(ldr_value, dark_threshold)
                post_reading(api_url, light_id, ldr_value, status)
        except KeyboardInterrupt:
            print("\nSerial bridge stopped.")


def main():
    parser = argparse.ArgumentParser(description="Arduino Serial-to-Flask bridge for streetlight monitoring.")
    parser.add_argument("--port", default=DEFAULT_PORT, help="Serial COM port (default: COM3)")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD, help="Serial baud rate (default: 9600)")
    parser.add_argument("--url", default=DEFAULT_API_URL, help="Flask /api/sensor URL")
    parser.add_argument(
        "--threshold",
        type=int,
        default=DEFAULT_DARK_THRESHOLD,
        help="LDR darkness threshold (default: 400; below this = FAULT)",
    )
    parser.add_argument("--simulate", action="store_true", help="Send fake readings without hardware")
    parser.add_argument("--interval", type=float, default=5.0, help="Seconds between simulated readings (default: 5)")
    parser.add_argument("--count", type=int, default=None, help="Optional number of simulated readings before exiting")
    args = parser.parse_args()

    if args.simulate:
        run_simulation(args.url, args.threshold, args.interval, max_steps=args.count)
    else:
        run_serial(args.port, args.baud, args.url, args.threshold)


if __name__ == "__main__":
    main()
