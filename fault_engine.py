"""
Streetlight Fault Detection Engine
Evaluates incoming pole sensor readings against tunable hardware thresholds.
"""

# ---- Tunable Fault Thresholds ----
LUX_MIN = 20.0         # Below this lux while commanded ON indicates dark / no light output
LUX_HIGH = 30.0        # At or above this lux while OFF or daytime indicates lamp is shining
CURRENT_MIN = 0.05     # Below this amperage means near-zero current is flowing
CURRENT_ON_MIN = 0.15  # Minimum expected current (A) for a healthy ON streetlight
CURRENT_MAX = 1.50     # Above this amperage indicates an over-current / wiring short


def evaluate(reading, pole=None):
    """Evaluate a pole reading and return a fault type string or None.

    Args:
        reading (dict): Expected keys:
            - lamp_cmd (0/1): Commanded relay state (1 = ON, 0 = OFF)
            - lux (float): Ambient/lamp light level
            - current (float): Measured current in amps
            - is_daytime (bool): True during daylight hours
        pole (dict | None): Optional pole row from the database for context.

    Returns:
        str | None: One of 'LAMP_FAILURE', 'WIRING_POWER_FAULT', 'STUCK_ON', or None.
    """
    lamp_cmd = 1 if int(reading.get("lamp_cmd", 0)) else 0
    lux = float(reading.get("lux", 0.0))
    current = float(reading.get("current", 0.0))
    is_daytime = bool(reading.get("is_daytime", False))

    # 1. Over-current anytime is always a wiring/power fault
    if current > CURRENT_MAX:
        return "WIRING_POWER_FAULT"

    # 2. Lamp commanded OFF or daytime, yet lux is high and current is flowing -> stuck ON
    if (lamp_cmd == 0 or is_daytime) and lux >= LUX_HIGH and current >= CURRENT_MIN:
        return "STUCK_ON"

    # 3. Lamp commanded ON at night
    if lamp_cmd == 1 and not is_daytime:
        # Dark + near-zero current -> bulb / lamp failure
        if lux < LUX_MIN and current < CURRENT_MIN:
            return "LAMP_FAILURE"
        # Current outside the healthy operating band [CURRENT_ON_MIN, CURRENT_MAX]
        if current < CURRENT_ON_MIN or current > CURRENT_MAX:
            return "WIRING_POWER_FAULT"

    return None
