/*
 * Smart Public Infrastructure - Arduino Uno Streetlight Monitor
 * --------------------------------------------------------------
 * Reads an LDR on analog pin A0, turns an LED (streetlight) on pin 8
 * ON when it is dark, and sends "LIGHT1,<ldr_value>" over USB Serial
 * every 5 seconds.
 *
 * Wiring (Arduino Uno):
 *   1. LDR Voltage Divider:
 *        5V --- [LDR] --- A0 --- [10k Ohm Resistor] --- GND
 *      - Bright light -> lower LDR resistance -> HIGHER A0 reading (~600-950)
 *      - Darkness     -> higher LDR resistance -> LOWER A0 reading (~50-350)
 *      (If you swap the LDR and 10k resistor, reverse `<` to `>` below.)
 *
 *   2. Streetlight LED:
 *        Pin 8 --- [220 Ohm Resistor] --- LED (+) --- LED (-) --- GND
 *
 * Tuning DARK_THRESHOLD:
 *   1. Upload this sketch and open Serial Monitor at 9600 baud.
 *   2. Note the LDR value in normal light (e.g., 700) and when covered/dark (e.g., 150).
 *   3. Set DARK_THRESHOLD halfway between those two readings (default: 400).
 */

const int LDR_PIN = A0;            // Analog input for the LDR voltage divider
const int LED_PIN = 8;             // Digital output driving the streetlight LED
const char* LIGHT_ID = "LIGHT1";   // Identifier sent to serial_bridge.py

// Tune this value based on your room/ambient lighting (0 to 1023)
const int DARK_THRESHOLD = 400;

// Send serial reading every 5 seconds (5000 ms)
const unsigned long SEND_INTERVAL_MS = 5000;
unsigned long lastSendTime = 0;

void setup() {
  Serial.begin(9600);
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);
}

void loop() {
  // Read LDR value (0 = completely dark, 1023 = very bright)
  int ldrValue = analogRead(LDR_PIN);

  // Turn the streetlight LED ON when it is dark
  if (ldrValue < DARK_THRESHOLD) {
    digitalWrite(LED_PIN, HIGH);
  } else {
    digitalWrite(LED_PIN, LOW);
  }

  // Send "LIGHT1,<ldr_value>" over serial every 5 seconds
  unsigned long now = millis();
  if (now - lastSendTime >= SEND_INTERVAL_MS) {
    lastSendTime = now;
    Serial.print(LIGHT_ID);
    Serial.print(",");
    Serial.println(ldrValue);
  }

  delay(100);
}
