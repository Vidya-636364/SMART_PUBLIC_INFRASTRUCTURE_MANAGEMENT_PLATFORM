"""
MQTT Client for Streetlight Pole Telemetry & Commands
-----------------------------------------------------
Subscribes to poles/+/telemetry in a background thread, parses JSON readings
{lamp_cmd, lux, current, fault}, extracts pole_code from the topic, and passes
the data to the shared pole processing function from app.py.

Also provides publish_command(pole_code, command) to publish commands on
poles/<pole_code>/command (e.g. lamp ON/OFF).
"""

import json
import os
import threading

from dotenv import load_dotenv
import paho.mqtt.client as mqtt
import paho.mqtt.publish as mqtt_publish

load_dotenv()

MQTT_HOST = (os.getenv("MQTT_HOST") or "127.0.0.1").strip()
MQTT_PORT = int(os.getenv("MQTT_PORT") or 1883)
MQTT_USER = (os.getenv("MQTT_USER") or "").strip()
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD") or ""

TELEMETRY_TOPIC = "poles/+/telemetry"

_client = None
_connected = False
_started = False
_stop_event = threading.Event()
_reading_handler = None


def parse_pole_code_from_topic(topic):
    """Extract <pole_code> from 'poles/<pole_code>/telemetry', or return None."""
    parts = (topic or "").strip().split("/")
    if len(parts) == 3 and parts[0] == "poles" and parts[2] == "telemetry" and parts[1].strip():
        return parts[1].strip().upper()
    return None


def _on_connect(client, _userdata, _flags, reason_code, _properties=None):
    """Subscribe to poles/+/telemetry whenever connected or reconnected."""
    global _connected
    if reason_code == 0 or getattr(reason_code, "is_failure", False) is False:
        _connected = True
        client.subscribe(TELEMETRY_TOPIC, qos=1)
        print(f"[MQTT] Connected to {MQTT_HOST}:{MQTT_PORT}; subscribed to '{TELEMETRY_TOPIC}'.")
    else:
        _connected = False
        print(f"[MQTT Warning] Connection failed with reason code: {reason_code}")


def _on_disconnect(_client, _userdata, _disconnect_flags, reason_code, _properties=None):
    """Log broker disconnects cleanly; Paho loop handles automatic reconnects."""
    global _connected
    _connected = False
    print(f"[MQTT Warning] Disconnected from broker (reason={reason_code}). Reconnecting automatically...")


def _on_message(_client, _userdata, msg):
    """Parse telemetry JSON and pass it to the shared pole reading handler."""
    pole_code = parse_pole_code_from_topic(msg.topic)
    if not pole_code:
        print(f"[MQTT Warning] Ignoring unexpected topic '{msg.topic}'.")
        return

    try:
        raw_text = msg.payload.decode("utf-8", errors="replace")
        payload = json.loads(raw_text)
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        print(f"[MQTT Warning] Bad JSON on '{msg.topic}': {err}")
        return

    if not isinstance(payload, dict):
        print(f"[MQTT Warning] Payload on '{msg.topic}' must be a JSON object.")
        return

    if _reading_handler is None:
        print("[MQTT Warning] No reading handler configured; dropping message.")
        return

    try:
        result, status_code = _reading_handler(pole_code, payload)
        if status_code >= 400:
            print(f"[MQTT Warning] Rejected reading for {pole_code} ({status_code}): {result.get('error')}")
        else:
            print(
                f"[MQTT] {pole_code}: fault={result.get('fault_type')}, "
                f"pole_status={result.get('pole_status')}, ticket_created={result.get('ticket_created')}"
            )
    except Exception as err:
        print(f"[MQTT Error] Failed processing message for {pole_code}: {err}")


def _build_client():
    """Create and configure a Paho MQTT v2 client with credentials and reconnect delays."""
    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASSWORD)
    client.reconnect_delay_set(min_delay=2, max_delay=30)
    client.on_connect = _on_connect
    client.on_disconnect = _on_disconnect
    client.on_message = _on_message
    return client


def _mqtt_connect_loop():
    """Connect to the MQTT broker with retry if the broker is not running yet."""
    global _client
    client = _build_client()
    _client = client

    while not _stop_event.is_set():
        try:
            client.connect(MQTT_HOST, MQTT_PORT, keepalive=60)
            client.loop_start()
            return
        except Exception as err:
            print(
                f"[MQTT Warning] Could not connect to {MQTT_HOST}:{MQTT_PORT} ({err}). "
                "Retrying in 10s (HTTP fallback remains active)."
            )
            _stop_event.wait(10)


def start_mqtt_client(on_reading):
    """Start the MQTT subscriber in a background daemon thread once."""
    global _started, _reading_handler
    _reading_handler = on_reading
    if not _started:
        _started = True
        thread = threading.Thread(target=_mqtt_connect_loop, daemon=True)
        thread.start()


def publish_command(pole_code, command):
    """Publish a command (e.g. {'lamp_cmd': 1} or 'ON') to poles/<pole_code>/command."""
    clean_code = pole_code.strip().upper()
    topic = f"poles/{clean_code}/command"
    payload = json.dumps(command) if isinstance(command, dict) else str(command)

    if _client is not None and _connected:
        info = _client.publish(topic, payload, qos=1)
        if info.rc == mqtt.MQTT_ERR_SUCCESS:
            print(f"[MQTT] Published command to '{topic}': {payload}")
            return True, f"Sent command to {topic}"
        return False, f"Publish failed with rc={info.rc}"

    # Fallback one-shot publish when background client is not yet connected
    try:
        auth = {"username": MQTT_USER, "password": MQTT_PASSWORD} if MQTT_USER else None
        mqtt_publish.single(
            topic,
            payload=payload,
            hostname=MQTT_HOST,
            port=MQTT_PORT,
            auth=auth,
            qos=1,
        )
        print(f"[MQTT] Published command (single) to '{topic}': {payload}")
        return True, f"Sent command to {topic}"
    except Exception as err:
        print(f"[MQTT Warning] Could not publish to '{topic}': {err}")
        return False, f"MQTT broker unavailable ({err})"
