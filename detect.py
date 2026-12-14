"""
YOLOv8 Pothole Detection Helper
Loads models/best.pt once (or falls back to yolov8n.pt with a warning),
runs inference at confidence 0.4, saves an annotated image to static/detected/,
and returns (found, confidence, annotated_path).
"""

from datetime import datetime
import os

from PIL import Image
from ultralytics import YOLO

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "models", "best.pt")
FALLBACK_MODEL = "yolov8n.pt"
DETECTED_DIR = os.path.join(BASE_DIR, "static", "detected")
CONFIDENCE_THRESHOLD = 0.4

os.makedirs(DETECTED_DIR, exist_ok=True)

_model = None


def get_model():
    """Load and cache the YOLOv8 model once."""
    global _model
    if _model is None:
        if os.path.exists(MODEL_PATH):
            _model = YOLO(MODEL_PATH)
        else:
            print(
                f"[WARNING] {MODEL_PATH} not found. Falling back to {FALLBACK_MODEL}. "
                "Place your trained pothole weights at models/best.pt for accurate detection."
            )
            _model = YOLO(FALLBACK_MODEL)
    return _model


def detect_pothole(image_path, conf_threshold=CONFIDENCE_THRESHOLD):
    """Run YOLOv8 inference on image_path and save an annotated image.

    Returns:
        tuple[bool, float, str]: (found, confidence, annotated_path)
    """
    model = get_model()
    results = model.predict(source=image_path, conf=float(conf_threshold), verbose=False)
    result = results[0]

    # Match detections whose class name contains 'pothole'
    pothole_confs = []
    if result.boxes is not None:
        for box in result.boxes:
            cls_id = int(box.cls[0])
            cls_name = str(result.names.get(cls_id, "")).lower()
            if "pothole" in cls_name:
                pothole_confs.append(float(box.conf[0]))

    found = len(pothole_confs) > 0
    confidence = round(max(pothole_confs), 4) if found else 0.0

    # Save annotated image to static/detected/
    os.makedirs(DETECTED_DIR, exist_ok=True)
    base_name = os.path.basename(image_path)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out_filename = f"det_{stamp}_{base_name}"
    out_full_path = os.path.join(DETECTED_DIR, out_filename)

    annotated_bgr = result.plot()
    annotated_rgb = annotated_bgr[:, :, ::-1]
    Image.fromarray(annotated_rgb).save(out_full_path)

    annotated_rel_path = os.path.join("static", "detected", out_filename).replace("\\", "/")
    return found, confidence, annotated_rel_path
