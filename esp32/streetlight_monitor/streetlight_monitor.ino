/*
 * Smart Public Infrastructure - ESP32 Streetlight Monitor (LDR Only)
 * ------------------------------------------------------------------
 * Reads an LDR light sensor on the ESP32 and sends JSON telemetry
 * to the Flask backend every 5 seconds:
 *   POST http://<SERVER_IP>:5000/api/readings
 *   {"pole_id": "P1", "lamp_state": "ON", "light": 85}
 *
 * Wiring (simple voltage divider for LDR):
 *   3.3V --- [LDR] ---+--- GPIO 34 (ADC input)
 *                     |
 *                 [10k Ohm]
 *                     |
 *                    GND
 *   Optional LED / Relay indicator: GPIO 2 (built-in LED on most ESP32 boards)
 */

#include <WiFi.h>
#include <HTTPClient.h>

// 1. Wi-Fi credentials (ESP32 only supports 2.4 GHz Wi-Fi)
const char* WIFI_SSID = "YOUR_WIFI_NAME";
const char* WIFI_PASS = "YOUR_WIFI_PASSWORD";

// 2. Flask server address (use your Windows PC's local IPv4 address, e.g. from `ipconfig`)
const char* SERVER_URL = "http://192.168.1.100:5000/api/readings";

// 3. Pole ID (must match a pole in app.py SEED_POLES: P1, P2, or P3)
const char* POLE_ID = "P1";

// 4. Pin definitions
const int LDR_PIN = 34;      // Analog input pin (ADC1) connected to the LDR divider
const int LAMP_PIN = 2;      // Built-in LED or relay control pin

// 5. Lamp state & send interval
// Set to true while testing lamp failure (covering the LDR triggers "Lamp failure")
bool lampCommandedOn = true;
const unsigned long SEND_INTERVAL_MS = 5000;
unsigned long lastSendTime = 0;

void connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("Connecting to Wi-Fi");

  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }

  Serial.println();
  Serial.print("Connected! ESP32 IP: ");
  Serial.println(WiFi.localIP());
}

int readLightPercent() {
  // Average 10 samples to smooth noisy ADC readings
  long total = 0;
  for (int i = 0; i < 10; i++) {
    total += analogRead(LDR_PIN);
    delay(10);
  }
  int raw = total / 10;  // ESP32 ADC range is 0..4095

  // Convert 0..4095 to 0..100 (higher = brighter).
  // If your LDR wiring gives LOWER numbers in bright light, swap 0, 100 to 100, 0.
  int percent = map(raw, 0, 4095, 0, 100);
  return constrain(percent, 0, 100);
}

void sendReading(const char* lampState, int lightPercent) {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("Wi-Fi disconnected, reconnecting...");
    connectWiFi();
  }

  HTTPClient http;
  http.begin(SERVER_URL);
  http.addHeader("Content-Type", "application/json");

  // Build simple JSON payload (current is omitted because we use LDR only)
  String payload = "{";
  payload += "\"pole_id\":\"" + String(POLE_ID) + "\",";
  payload += "\"lamp_state\":\"" + String(lampState) + "\",";
  payload += "\"light\":" + String(lightPercent);
  payload += "}";

  int httpCode = http.POST(payload);
  Serial.print("Sent: ");
  Serial.println(payload);

  if (httpCode > 0) {
    Serial.print("Server status ");
    Serial.print(httpCode);
    Serial.print(": ");
    Serial.println(http.getString());
  } else {
    Serial.print("HTTP error: ");
    Serial.println(http.errorToString(httpCode));
  }

  http.end();
}

void setup() {
  Serial.begin(115200);
  pinMode(LAMP_PIN, OUTPUT);
  digitalWrite(LAMP_PIN, lampCommandedOn ? HIGH : LOW);

  connectWiFi();
}

void loop() {
  unsigned long now = millis();
  if (now - lastSendTime >= SEND_INTERVAL_MS) {
    lastSendTime = now;

    int lightPercent = readLightPercent();
    const char* lampState = lampCommandedOn ? "ON" : "OFF";
    sendReading(lampState, lightPercent);
  }
}
