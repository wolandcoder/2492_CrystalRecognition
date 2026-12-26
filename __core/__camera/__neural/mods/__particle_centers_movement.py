"""Показывает вектор к трубке в плоскости станка X/Z."""

import json
from pathlib import Path

import cv2

from ..base import FrameContext, NeuralMod


class Mod(NeuralMod):
    """Отображает смещение, рассчитанное по той же цели, что и автоцикл."""

    name = "__particle_centers_movement"

    def __init__(self):
        """Читает смещение трубки относительно камеры из профиля."""
        cfg = json.loads((Path(__file__).resolve().parents[4] / "config.json").read_text("utf-8"))
        self.offset = cfg["movement"]

    def apply(self, frame, context: FrameContext):
        """Публикует и подписывает требуемое перемещение X/Z.

        Args:
            frame: Кадр OpenCV в формате BGR.
            context: Общий контекст текущего кадра.

        Returns:
            Кадр после обработки. Результаты доступны в context.shared.
        """
        target = context.shared.get("particle_nearest")
        if not target or target["unit"] != "mm":
            context.shared["particle_movement"] = None
            return frame
        dx = target["x"] + self.offset["vacuum_offset_x"]
        dz = target["y"] + self.offset["vacuum_offset_z"]
        context.shared["particle_movement"] = {
            "tid": target["tid"], "crystal_world_x": target["x"],
            "crystal_world_y": target["y"], "tube_target_x": dx, "tube_target_z": dz,
        }
        color = (0, 200, 255) if target["stable"] else (100, 100, 100)
        cv2.putText(frame, f"Tube  dX {dx:+.3f}  dZ {dz:+.3f} mm",
                    (12, frame.shape[0] - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
        return frame
