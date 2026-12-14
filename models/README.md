# Pothole Detection Model (`models/best.pt`)

Place your trained YOLOv8 weights file here as:
`models/best.pt`

## How it works with Flask
- When `models/best.pt` exists, `detect.py` loads it once and runs inference at `conf=0.4`.
- If `models/best.pt` is missing, `detect.py` prints a warning and falls back to `yolov8n.pt` so the app does not crash.

## How to train `best.pt`
1. Open `train_pothole.ipynb` in **Google Colab** (`T4 GPU`).
2. Download a YOLOv8-format pothole dataset from Roboflow Universe and train for 50 epochs (`imgsz=640`).
3. Download `best.pt` and move it to `models/best.pt`.
