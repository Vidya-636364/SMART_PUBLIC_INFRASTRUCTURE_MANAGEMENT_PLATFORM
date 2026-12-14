"""
Train a beginner-friendly YOLOv8 pothole detector and save models/pothole.pt.

Usage (inside venv):
  python train_pothole.py --data path/to/data.yaml --epochs 30
"""
import argparse
import os
import shutil
from ultralytics import YOLO

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TARGET_MODEL = os.path.join(BASE_DIR, "models", "pothole.pt")


def main():
    parser = argparse.ArgumentParser(description="Train YOLOv8n on a pothole dataset.")
    parser.add_argument("--data", required=True, help="Path to YOLO dataset data.yaml file")
    parser.add_argument("--epochs", type=int, default=30, help="Number of training epochs (default: 30)")
    parser.add_argument("--imgsz", type=int, default=640, help="Training image size (default: 640)")
    args = parser.parse_args()

    # Start from the lightweight pretrained YOLOv8 nano model
    model = YOLO("yolov8n.pt")
    results = model.train(data=args.data, epochs=args.epochs, imgsz=args.imgsz)

    # Copy the best checkpoint into models/pothole.pt so app.py picks it up automatically
    best_pt = os.path.join(str(results.save_dir), "weights", "best.pt")
    if os.path.exists(best_pt):
        os.makedirs(os.path.dirname(TARGET_MODEL), exist_ok=True)
        shutil.copy2(best_pt, TARGET_MODEL)
        print(f"Saved trained model to {TARGET_MODEL}")
    else:
        print(f"Training finished, but could not find {best_pt}")


if __name__ == "__main__":
    main()
