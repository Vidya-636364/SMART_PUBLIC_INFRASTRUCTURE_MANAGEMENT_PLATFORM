/*
 * Smart Public Infrastructure - ESP32 Streetlight Pole Firmware (MQTT)
 * =====================================================================
 * Hardware:
 *   - ESP32 DevKit (use ADC1 pins only: GPIO 32-39, because ADC2 conflicts with Wi-Fi)
 *   - LDR + 10k Ohm resistor (light sensor)
 *   - ACS712 Current Sensor (5V module -> MUST use a voltage divider to stay <= 3.3V!)
 *   - Relay module controlling a low-voltage DC LED streetlight lamp
 *
 * Libraries required in Arduino IDE:
 *   - Built-in: WiFi.h
 *   - Install via Library Manager: PubSubClient by Nick O'Leary
 *
 * =====================================================================
 * WIRING TABLE (LOW-VOLTAGE DC LED LAMP DEMO ONLY - DO NOT USE MAINS AC)
 * =====================================================================
 *   ESP32 Pin     -> Connected To
 *   -------------------------------------------------------------------
 *   3.3V          -> LDR leg 1
 *   GPIO 34 (ADC) -> LDR leg 2 + 10k Ohm resistor to GND (voltage divider)
 *   GPIO 35 (ADC) -> Middle of ACS712 voltage divider:
 *                      ACS712 OUT --- [10k Ohm] ---+--- [10k Ohm] --- GND
 *                                                  |
 *                                              GPIO 35
 *   GPIO 26       -> Relay IN pin
 *   VIN (5V)      -> ACS712 VCC + Relay VCC (if 5V relay module)
 *   GND           -> Common GND (ESP32, LDR divider, ACS712 GND, Relay GND, Lamp -)
 *   Lamp circuit  -> Low-voltage DC supply (+) -> Relay COM -> Relay NO -> LED Lamp (+)
 *                    ACS712 IP+ / IP- wired in series with the LED Lamp (+) wire.
 *
 * =====================================================================
 * ESP32 ADC LIMITS & VOLTAGE DIVIDER NOTE
 * =====================================================================
 *   - ESP32 ADC pins accept 0.0 V to 3.3 V MAXIMUM (12-bit: 0..4095).
 *   - ACS712 runs on 5 V and outputs 2.5 V at 0 A (up to ~4.5 V at high load).
 *   - NEVER wire ACS712 OUT straight to an ESP32 GPIO pin (can damage the ADC!).
 *   - With two equal 10k Ohm resistors (1:2 divider, DIVIDER_RATIO = 0.5),
 *     5.0 V scales to 2.5 V and 2.5 V (0 A) scales to 1.25 V (safe for ESP32).
 *
 * =====================================================================
 * HOW TO CALIBRATE THRESHOLDS
 * =====================================================================
 *   1. Upload this sketch and open Serial Monitor at 115200 baud.
 *   2. Cover the LDR and note the printed "lux" value; uncover it in room light
 *      and daylight and note those values. Tune DARK_ON_LUX and LUX_MIN / LUX_HIGH.
 *   3. With the lamp OFF, check the printed zero-current voltage in Serial Monitor.
 *      The setup() routine auto-calibrates ACS_ZERO_OFFSET_V while the lamp is OFF.
 *   4. Turn the lamp ON and read normal "current" (e.g. 0.40 A). Set CURRENT_ON_MIN
 *      below normal (e.g. 0.15 A) and CURRENT_MAX safely above normal (e.g. 1.50 A).
 *
 * =====================================================================
 * HOW TO TEST EACH FAULT
 * =====================================================================
 *   1. LAMP_FAILURE:
 *        Cover the LDR (so lamp_cmd becomes 1), and disconnect one wire of the LED
 *        lamp so current drops near 0 A while dark -> publishes "LAMP_FAILURE".
 *   2. WIRING_POWER_FAULT:
 *        With the lamp ON, add a lower resistance / extra test load (or lower
 *        CURRENT_MAX temporarily for testing) so current exceeds CURRENT_MAX
 *        or sits outside [CURRENT_ON_MIN, CURRENT_MAX] -> publishes "WIRING_POWER_FAULT".
 *   3. STUCK_ON:
 *        In bright light (lamp_cmd = 0), bypass/force the relay ON (or connect the
 *        LED lamp directly to power while LDR sees bright light) -> publishes "STUCK_ON".
 *   4. POLE_OFFLINE:
 *        Unplug the ESP32 USB power. After 30 seconds without telemetry, the Flask
 *        heartbeat monitor marks the pole Offline and opens a POLE_OFFLINE ticket.
 */

#include <WiFi.h>
#include <PubSubClient.h>
#include <math.h>

// ==================== 1. CONFIGURATION (EDIT THESE) ====================
const char* WIFI_SSID     = "YOUR_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
const char* MQTT_BROKER   = "192.168.1.100";   // IP of PC running Mosquitto & Flask
const int   MQTT_PORT     = 1883;
const char* MQTT_USER     = "";                // Leave "" if Mosquitto allows anonymous
const char* MQTT_PASS     = "";
const char* POLE_CODE     = "POLE-001";        // Must match poles.pole_code in MySQL

// ==================== 2. PIN & HARDWARE SETTINGS =======================
const int LDR_PIN         = 34;                // ADC1 pin for LDR voltage divider
const int ACS_PIN         = 35;                // ADC1 pin for ACS712 divider output
const int RELAY_PIN       = 26;                // Digital pin driving relay IN
const bool RELAY_ACTIVE_LOW = true;            // Most relay modules turn ON when LOW

// ESP32 ADC & ACS712 calibration constants
const float ADC_REF_V       = 3.3;
const int   ADC_MAX         = 4095;
const float DIVIDER_RATIO   = 0.5;             // 10k + 10k divider -> V_adc = 0.5 * V_acs
const float ACS_SENSITIVITY = 0.185;           // 0.185 V/A (5A), 0.100 (20A), 0.066 (30A)
const int   ACS_SAMPLES     = 50;              // Samples to average per reading
float       acsZeroOffsetV  = 2.50;            // Calibrated automatically at startup

// ==================== 3. FAULT & CONTROL THRESHOLDS ====================
const float DARK_ON_LUX      = 25.0;           // Turn lamp ON automatically when lux < 25
const float DAYLIGHT_OFF_LUX = 60.0;           // Turn lamp OFF / detect daytime when lux >= 60
const float LUX_MIN          = 20.0;           // Low-light threshold for LAMP_FAILURE
const float LUX_HIGH         = 30.0;           // High-light threshold for STUCK_ON
const float CURRENT_MIN      = 0.05;           // Near-zero current threshold (A)
const float CURRENT_ON_MIN   = 0.15;           // Minimum healthy ON current (A)
const float CURRENT_MAX      = 1.50;           // Over-current fault threshold (A)

const unsigned long PUBLISH_INTERVAL_MS   = 5000;
const unsigned long RECONNECT_INTERVAL_MS = 5000;

// ==================== 4. GLOBAL STATE ==================================
WiFiClient wifiClient;
PubSubClient mqttClient(wifiClient);

String telemetryTopic;
String commandTopic;

int  lampCmd        = 0;                       // 0 = OFF, 1 = ON
bool manualOverride = false;                   // True when controlled via MQTT command

unsigned long lastPublishMs   = 0;
unsigned long lastReconnectMs = 0;

// ==================== 5. HARDWARE HELPERS ==============================
void setRelay(int cmd) {
  lampCmd = (cmd != 0) ? 1 : 0;
  bool pinHigh = RELAY_ACTIVE_LOW ? (lampCmd == 0) : (lampCmd == 1);
  digitalWrite(RELAY_PIN, pinHigh ? HIGH : LOW);
}

float readLux() {
  long sum = 0;
  for (int i = 0; i < 10; i++) {
    sum += analogRead(LDR_PIN);
    delay(5);
  }
  int raw = sum / 10;

  // Convert 0..4095 ADC value to a 0..100 lux-like scale (higher = brighter).
  // If your LDR reads lower in bright light, swap 0.0 and 100.0 below.
  float lux = ((float)raw / (float)ADC_MAX) * 100.0;
  if (lux < 0.0) lux = 0.0;
  if (lux > 100.0) lux = 100.0;
  return lux;
}

float readAcsVoltage() {
  long sum = 0;
  for (int i = 0; i < ACS_SAMPLES; i++) {
    sum += analogRead(ACS_PIN);
    delay(2);
  }
  float avgRaw = (float)sum / (float)ACS_SAMPLES;
  float vAdc = (avgRaw / (float)ADC_MAX) * ADC_REF_V;
  return vAdc / DIVIDER_RATIO;  // Undo voltage divider to get ACS712 output voltage
}

float readCurrentAmps() {
  float vAcs = readAcsVoltage();
  float amps = fabs(vAcs - acsZeroOffsetV) / ACS_SENSITIVITY;
  if (amps < 0.01) amps = 0.0;  // Suppress tiny ADC noise around 0 A
  return amps;
}

const char* evaluateFault(int cmd, float lux, float current) {
  bool isDaytime = (lux >= DAYLIGHT_OFF_LUX);

  // 1. Over-current anytime -> WIRING_POWER_FAULT
  if (current > CURRENT_MAX) {
    return "WIRING_POWER_FAULT";
  }

  // 2. Commanded OFF or bright daytime, yet light is high and current flows -> STUCK_ON
  if ((cmd == 0 || isDaytime) && lux >= LUX_HIGH && current >= CURRENT_MIN) {
    return "STUCK_ON";
  }

  // 3. Commanded ON at night
  if (cmd == 1 && !isDaytime) {
    if (lux < LUX_MIN && current < CURRENT_MIN) {
      return "LAMP_FAILURE";
    }
    if (current < CURRENT_ON_MIN || current > CURRENT_MAX) {
      return "WIRING_POWER_FAULT";
    }
  }

  return "none";
}

// ==================== 6. WIFI & MQTT HELPERS ===========================
void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;

  Serial.print("Connecting to Wi-Fi ");
  Serial.println(WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 15000) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("Wi-Fi connected! IP: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("Wi-Fi connection timed out; will retry.");
  }
}

void onMqttMessage(char* topic, byte* payload, unsigned int length) {
  String msg;
  for (unsigned int i = 0; i < length; i++) {
    msg += (char)payload[i];
  }
  msg.trim();
  String upper = msg;
  upper.toUpperCase();

  Serial.print("[MQTT Command] ");
  Serial.print(topic);
  Serial.print(" -> ");
  Serial.println(msg);

  // Supports {"lamp_cmd": 1}, {"lamp_cmd": 0}, "ON", "OFF", "1", "0", or "AUTO"
  if (upper.indexOf("AUTO") >= 0) {
    manualOverride = false;
    Serial.println("Switched relay to AUTO LDR control.");
  } else if (upper == "1" || upper == "ON" || upper.indexOf("\"LAMP_CMD\":1") >= 0 || upper.indexOf("\"LAMP_CMD\": 1") >= 0) {
    manualOverride = true;
    setRelay(1);
    Serial.println("Manual command: Lamp forced ON.");
  } else if (upper == "0" || upper == "OFF" || upper.indexOf("\"LAMP_CMD\":0") >= 0 || upper.indexOf("\"LAMP_CMD\": 0") >= 0) {
    manualOverride = true;
    setRelay(0);
    Serial.println("Manual command: Lamp forced OFF.");
  }
}

void ensureMqttConnected() {
  if (mqttClient.connected()) return;

  unsigned long now = millis();
  if (now - lastReconnectMs < RECONNECT_INTERVAL_MS) return;
  lastReconnectMs = now;

  String clientId = String("esp32-") + POLE_CODE + "-" + String((uint32_t)ESP.getEfuseMac(), HEX);
  Serial.print("Connecting to MQTT broker ");
  Serial.print(MQTT_BROKER);
  Serial.print("...");

  bool ok;
  if (strlen(MQTT_USER) > 0) {
    ok = mqttClient.connect(clientId.c_str(), MQTT_USER, MQTT_PASS);
  } else {
    ok = mqttClient.connect(clientId.c_str());
  }

  if (ok) {
    Serial.println("connected!");
    mqttClient.subscribe(commandTopic.c_str(), 1);
    Serial.print("Subscribed to: ");
    Serial.println(commandTopic);
  } else {
    Serial.print("failed, rc=");
    Serial.println(mqttClient.state());
  }
}

void publishTelemetry(float lux, float current, const char* fault) {
  char json[180];
  snprintf(
    json,
    sizeof(json),
    "{\"lamp_cmd\":%d,\"lux\":%.1f,\"current\":%.2f,\"fault\":\"%s\"}",
    lampCmd,
    lux,
    current,
    fault
  );

  Serial.print("Publish -> ");
  Serial.print(telemetryTopic);
  Serial.print(" : ");
  Serial.println(json);

  if (mqttClient.connected()) {
    mqttClient.publish(telemetryTopic.c_str(), json);
  } else {
    Serial.println("MQTT not connected; telemetry skipped.");
  }
}

// ==================== 7. SETUP & LOOP ==================================
void setup() {
  Serial.begin(115200);
  delay(200);

  pinMode(RELAY_PIN, OUTPUT);
  setRelay(0);  // Start OFF so ACS712 zero-current calibration has no load

  analogReadResolution(12);  // 0..4095 on ESP32

  // Calibrate zero-current voltage offset while lamp is OFF
  delay(200);
  acsZeroOffsetV = readAcsVoltage();
  Serial.print("Calibrated ACS712 zero offset: ");
  Serial.print(acsZeroOffsetV, 3);
  Serial.println(" V");

  telemetryTopic = String("poles/") + POLE_CODE + "/telemetry";
  commandTopic   = String("poles/") + POLE_CODE + "/command";

  connectWiFi();
  mqttClient.setServer(MQTT_BROKER, MQTT_PORT);
  mqttClient.setCallback(onMqttMessage);
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    connectWiFi();
  }
  ensureMqttConnected();
  mqttClient.loop();

  unsigned long now = millis();
  if (now - lastPublishMs >= PUBLISH_INTERVAL_MS) {
    lastPublishMs = now;

    float lux = readLux();

    // Automatic relay control from LDR unless overridden by MQTT command
    if (!manualOverride) {
      if (lux < DARK_ON_LUX) {
        setRelay(1);
      } else if (lux >= DAYLIGHT_OFF_LUX) {
        setRelay(0);
      }
    }

    // Small settle time if relay just switched
    delay(50);
    float current = readCurrentAmps();
    const char* fault = evaluateFault(lampCmd, lux, current);

    publishTelemetry(lux, current, fault);
  }
}
