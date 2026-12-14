"""
ESP32 Streetlight Simulator (for testing without hardware)
----------------------------------------------------------
Sends sample LDR readings to the Flask server's /api/readings endpoint.

Usage:
  1. Start Flask in one terminal:   python app.py
  2. Run this script in another:    python simulator.py
"""
import time
import requests

SERVER_URL = "http://127.0.0.1:5000/api/readings"


def send_reading(pole_id, lamp_state, light):
    """Send one simulated ESP32 reading to Flask and print the response."""
    payload = {
        "pole_id": pole_id,
        "lamp_state": lamp_state,
        "light": light,
    }
    try:
        res = requests.post(SERVER_URL, json=payload, timeout=5)
        print(f"[{pole_id}] light={light}, lamp={lamp_state} -> {res.status_code} {res.json()}")
    except requests.RequestException as err:
        print(f"Could not reach Flask server at {SERVER_URL}: {err}")


if __name__ == "__main__":
    print("Sending simulated ESP32 LDR readings... Press Ctrl+C to stop.\n")

    # P1: healthy pole (lamp ON and bright light)
    # P2: faulty pole (lamp ON but light < 20 -> triggers 'Lamp failure' ticket)
    # P3: healthy pole
    scenarios = [
        ("P1", "ON", 82),
        ("P2", "ON", 8),
        ("P3", "ON", 75),
    ]

    while True:
        for pole_id, lamp_state, light in scenarios:
            send_reading(pole_id, lamp_state, light)
        print("--- waiting 5 seconds ---")
        time.sleep(5)
