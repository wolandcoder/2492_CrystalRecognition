"""Сверяет центры на двух записях от 24 декабря без GUI и оборудования."""

import argparse
import hashlib
import json
from math import dist
from pathlib import Path

import cv2

from __core.__camera.__neural.base import FrameContext
from __core.__camera.__neural.manager import NeuralManager


def compare(points, centers):
    """Сопоставляет центры один к одному в центральной области 560 × 280.

    Args:
        points: Размеченные центры в координатах 640 × 360.
        centers: Наблюдаемые центры в тех же координатах.

    Returns:
        Число совпадений, лишних наблюдений и пропусков, сумма расстояний.
    """
    visible = [(x, y) for x, y in centers if 40 <= x <= 600 and 40 <= y <= 320]
    pairs = sorted((dist(a, b), i, j) for i, a in enumerate(points) for j, b in enumerate(visible))
    hits, used = set(), set()
    error = 0.0
    for distance, i, j in pairs:
        if distance <= 15 and i not in hits and j not in used:
            hits.add(i)
            used.add(j)
            error += distance
    return len(hits), len(visible) - len(used), len(points) - len(hits), error


def evaluate(folder, clip):
    """Обрабатывает запись последовательно, включая кадры между метками.

    Args:
        folder: Каталог с исходными MP4.
        clip: Описание записи и размеченные координаты.

    Returns:
        Сводка и номера кадров с расхождениями по каждой выборке.

    Raises:
        ValueError: Контрольная сумма или длина не совпала с исходной записью.
        RuntimeError: Не удалось обработать все кадры.
    """
    path = folder / clip["file"]
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != clip["sha256"]:
            raise ValueError(f"Другая запись: {path.name}")
    config = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text("utf-8"))
    manager = NeuralManager(config["neural"]["mods"])
    video = cv2.VideoCapture(str(path))
    indexes = {
        int(k): (group, points)
        for group in ("tuning", "validation")
        for k, points in clip[group].items()
    }
    report = {
        name: dict(frames=0, tp=0, fp=0, fn=0, error_px=0.0, miss_or_extra=[])
        for name in ("tuning", "validation")
    }
    try:
        for i in range(clip["frames"]):
            ok, frame = video.read()
            if not ok:
                raise ValueError(f"Не прочитан кадр {i} файла {path.name}")
            height, width = frame.shape[:2]
            ctx = FrameContext(video.get(cv2.CAP_PROP_FPS), "file", path.name, width, height, i + 1)
            ctx.shared["_pin_request"] = 0
            manager.apply(frame, ctx)
            if i not in indexes:
                continue
            group, points = indexes[i]
            centers = [
                (p["cx"] * 640 / width, p["cy"] * 360 / height)
                for p in ctx.shared["particle_centers"]
                if not p["predicted"]
            ]
            tp, fp, fn, error = compare(points, centers)
            row = report[group]
            row["frames"] += 1
            row["tp"] += tp
            row["fp"] += fp
            row["fn"] += fn
            row["error_px"] += error
            if fp or fn:
                row["miss_or_extra"].append(i)
        metrics = manager.metrics.snapshot()
        if video.grab() or metrics["dropped_frames"] or any(m["errors"] for m in metrics["mods"]):
            raise RuntimeError(f"Проверка конвейера не пройдена: {path.name}")
        for row in report.values():
            error = row.pop("error_px")
            row["mean_error_px"] = round(error / row["tp"], 3) if row["tp"] else None
        return dict(file=path.name, frames=metrics["total_frames"], **report)
    finally:
        video.release()
        manager.shutdown()


def main():
    """Печатает результаты по каждой записи и группе меток в JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Каталог с двумя исходными MP4")
    args = parser.parse_args()
    cv2.setNumThreads(1)
    cv2.setRNGSeed(123)
    clips = json.loads(Path(__file__).with_name("dec24.json").read_text("utf-8"))
    print(json.dumps([evaluate(args.folder, clip) for clip in clips], indent=2))


if __name__ == "__main__":
    main()
